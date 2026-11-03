"""v0.9.6 regression suite (jmap layer) — mailbox_create / mailbox_update (#89)."""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from courier.jmap import JMAPClient

MAILBOXES = [
    {"id": "mb-inbox", "name": "Inbox", "role": "inbox", "parentId": None, "isSubscribed": True},
    {"id": "mb-sent", "name": "Sent", "role": "sent", "parentId": None, "isSubscribed": True},
    {"id": "mb-proj", "name": "01-Projects", "role": None, "parentId": None,
     "isSubscribed": True},
    {"id": "mb-carg", "name": "Cargill", "role": None, "parentId": "mb-proj",
     "isSubscribed": True},
    {"id": "mb-hi", "name": "Hi Team", "role": None, "parentId": "mb-proj",
     "isSubscribed": False},
    {"id": "mb-other", "name": "Other", "role": None, "parentId": None, "isSubscribed": True},
]


def _client(set_response=None, mailboxes=None) -> MagicMock:
    """Mock JMAPClient. Real _call routing is replaced by a recorder."""
    client = MagicMock(spec=JMAPClient)
    client.session = MagicMock(account_id="acct")
    client.get_mailboxes = AsyncMock(return_value=[dict(m) for m in (mailboxes or MAILBOXES)])
    client.set_calls = []

    async def _call(method_calls, extra_using=None):
        client.set_calls.append(method_calls[0])
        return [["Mailbox/set", set_response or {}, "0"]]

    client._call = _call
    # Bind real helpers (spec mocks swallow them otherwise).
    client._mailbox_set = lambda args, action: JMAPClient._mailbox_set(client, args, action)
    for n in ("_resolve_mailbox", "_compute_path", "_normalize_mailbox_name",
              "_mailbox_name_key", "_mailbox_view", "_check_mailbox_name_free",
              "_raise_mailbox_set_error"):
        setattr(client, n, getattr(JMAPClient, n))
    client._RESERVED_ROLE_NAMES = JMAPClient._RESERVED_ROLE_NAMES
    return client


def _created(mb_id="new-1", **extra):
    return {"created": {"new": {"id": mb_id, **extra}}}


# ── create ───────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_create_new_subscribed_by_default():
    c = _client(_created())
    out = await JMAPClient.mailbox_create(c, "Acme")
    args = c.set_calls[0][1]
    assert c.set_calls[0][0] == "Mailbox/set"
    assert args["create"]["new"] == {"name": "Acme", "isSubscribed": True}
    assert out == {
        "id": "new-1", "name": "Acme", "path": "Acme", "parent_id": "",
        "isSubscribed": True, "created": True,
    }


@pytest.mark.asyncio
async def test_create_subscribe_false_honored():
    c = _client(_created())
    out = await JMAPClient.mailbox_create(c, "Acme", subscribe=False)
    assert c.set_calls[0][1]["create"]["new"]["isSubscribed"] is False
    assert out["isSubscribed"] is False


@pytest.mark.asyncio
async def test_create_stores_trimmed_collapsed_name():
    c = _client(_created())
    out = await JMAPClient.mailbox_create(c, "  New   Client  ")
    assert c.set_calls[0][1]["create"]["new"]["name"] == "New Client"
    assert out["name"] == "New Client"


@pytest.mark.asyncio
@pytest.mark.parametrize("variant", ["hi team", " Hi  Team ", "HI TEAM", "Hi Team"])
async def test_create_duplicate_variants_return_existing(variant):
    c = _client()
    out = await JMAPClient.mailbox_create(c, variant, parent="01-Projects")
    assert c.set_calls == []  # no Mailbox/set at all
    assert out["id"] == "mb-hi"
    assert out["name"] == "Hi Team"  # not renamed to the new spelling
    assert out["path"] == "01-Projects/Hi Team"
    assert out["created"] is False


@pytest.mark.asyncio
async def test_create_same_name_different_parent_creates_new():
    c = _client(_created("new-2"))
    out = await JMAPClient.mailbox_create(c, "Cargill")  # exists only under 01-Projects
    assert c.set_calls[0][1]["create"]["new"]["name"] == "Cargill"
    assert "parentId" not in c.set_calls[0][1]["create"]["new"]
    assert out["created"] is True and out["path"] == "Cargill"


@pytest.mark.asyncio
@pytest.mark.parametrize("parent", ["01-Projects", "mb-proj"])
async def test_create_parent_by_name_or_id(parent):
    c = _client(_created("new-3"))
    out = await JMAPClient.mailbox_create(c, "Acme", parent=parent)
    assert c.set_calls[0][1]["create"]["new"]["parentId"] == "mb-proj"
    assert out["path"] == "01-Projects/Acme"
    assert out["parent_id"] == "mb-proj"


@pytest.mark.asyncio
async def test_create_parent_by_path():
    c = _client(_created("new-4"))
    out = await JMAPClient.mailbox_create(c, "Notes", parent="01-Projects/Cargill")
    assert c.set_calls[0][1]["create"]["new"]["parentId"] == "mb-carg"
    assert out["path"] == "01-Projects/Cargill/Notes"


@pytest.mark.asyncio
async def test_create_unknown_parent_raises():
    c = _client()
    with pytest.raises(ValueError, match="not found"):
        await JMAPClient.mailbox_create(c, "X", parent="Nope")
    assert c.set_calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", ["", "   ", "\t\n"])
async def test_create_empty_name_rejected(bad):
    c = _client()
    with pytest.raises(ValueError, match="empty"):
        await JMAPClient.mailbox_create(c, bad)
    assert c.set_calls == []


@pytest.mark.asyncio
async def test_create_name_with_slash_rejected():
    c = _client()
    with pytest.raises(ValueError, match="path separator"):
        await JMAPClient.mailbox_create(c, "Clients/Acme")
    assert c.set_calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["inbox", " SENT ", "Archive", "Trash", "Drafts"])
async def test_create_role_name_collision_refused_at_top_level(name):
    c = _client()
    with pytest.raises(ValueError, match="system"):
        await JMAPClient.mailbox_create(c, name)
    assert c.set_calls == []


@pytest.mark.asyncio
async def test_create_role_name_allowed_under_parent():
    c = _client(_created("new-5"))
    out = await JMAPClient.mailbox_create(c, "Archive", parent="01-Projects")
    assert out["created"] is True and out["path"] == "01-Projects/Archive"


@pytest.mark.asyncio
async def test_create_forbidden_surfaces_permission_error():
    c = _client({"notCreated": {"new": {"type": "forbidden", "description": "no way"}}})
    with pytest.raises(RuntimeError) as ei:
        await JMAPClient.mailbox_create(c, "Acme")
    msg = str(ei.value)
    assert "forbidden" in msg and "no way" in msg
    assert "lacks permission to modify mailboxes" in msg


@pytest.mark.asyncio
async def test_create_invalid_properties_names_type_without_permission_text():
    c = _client({"notCreated": {"new": {"type": "invalidProperties", "description": "bad"}}})
    with pytest.raises(RuntimeError) as ei:
        await JMAPClient.mailbox_create(c, "Acme")
    assert "invalidProperties" in str(ei.value)
    assert "permission" not in str(ei.value)


@pytest.mark.asyncio
async def test_create_method_level_error_not_silent():
    c = _client()

    async def _call(mc, extra_using=None):
        return [["error", {"type": "accountReadOnly", "description": "ro"}, "0"]]

    c._call = _call
    with pytest.raises(RuntimeError, match="accountReadOnly"):
        await JMAPClient.mailbox_create(c, "Acme")


# ── update ───────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_update_rename_keeps_id():
    c = _client({"updated": {"mb-carg": None}})
    out = await JMAPClient.mailbox_update(c, "01-Projects/Cargill", name="  Cargill   Corp ")
    assert c.set_calls[0][1]["update"] == {"mb-carg": {"name": "Cargill Corp"}}
    assert out["id"] == "mb-carg"
    assert out["path"] == "01-Projects/Cargill Corp"
    assert out["updated_fields"] == ["name"]


@pytest.mark.asyncio
async def test_update_case_only_rename_of_self_allowed():
    c = _client({"updated": {"mb-carg": None}})
    out = await JMAPClient.mailbox_update(c, "mb-carg", name="CARGILL")
    assert out["name"] == "CARGILL"


@pytest.mark.asyncio
@pytest.mark.parametrize("flag", [True, False])
async def test_update_subscribe_toggle(flag):
    c = _client({"updated": {"mb-hi": None}})
    out = await JMAPClient.mailbox_update(c, "mb-hi", subscribe=flag)
    assert c.set_calls[0][1]["update"] == {"mb-hi": {"isSubscribed": flag}}
    assert out["isSubscribed"] is flag
    assert out["updated_fields"] == ["isSubscribed"]


@pytest.mark.asyncio
async def test_update_move_to_parent_and_to_top_level():
    c = _client({"updated": {"mb-other": None}})
    out = await JMAPClient.mailbox_update(c, "Other", parent="01-Projects")
    assert c.set_calls[0][1]["update"] == {"mb-other": {"parentId": "mb-proj"}}
    assert out["path"] == "01-Projects/Other"
    c2 = _client({"updated": {"mb-carg": None}})
    out2 = await JMAPClient.mailbox_update(c2, "mb-carg", parent="")
    assert c2.set_calls[0][1]["update"] == {"mb-carg": {"parentId": None}}
    assert out2["path"] == "Cargill" and out2["parent_id"] == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("target", ["mb-inbox", "Sent", "Inbox"])
async def test_update_refused_on_role_mailbox(target):
    c = _client()
    with pytest.raises(ValueError, match="system mailbox"):
        await JMAPClient.mailbox_update(c, target, name="Whatever")
    assert c.set_calls == []


@pytest.mark.asyncio
async def test_update_rename_colliding_with_sibling_refused():
    c = _client()
    with pytest.raises(ValueError, match="already exists"):
        await JMAPClient.mailbox_update(c, "mb-carg", name=" hi   team")
    assert c.set_calls == []


@pytest.mark.asyncio
async def test_update_move_colliding_with_sibling_refused():
    mbs = [*MAILBOXES, {"id": "mb-hi2", "name": "hi team", "role": None,
                        "parentId": None, "isSubscribed": True}]
    c = _client(mailboxes=mbs)
    with pytest.raises(ValueError, match="already exists"):
        await JMAPClient.mailbox_update(c, "mb-hi", parent="")
    assert c.set_calls == []


@pytest.mark.asyncio
async def test_update_rename_to_role_name_at_top_level_refused():
    c = _client()
    with pytest.raises(ValueError, match="system"):
        await JMAPClient.mailbox_update(c, "mb-other", name="Trash")


@pytest.mark.asyncio
async def test_update_move_under_own_child_refused():
    c = _client()
    with pytest.raises(ValueError, match="own subfolders"):
        await JMAPClient.mailbox_update(c, "mb-proj", parent="01-Projects/Cargill")


@pytest.mark.asyncio
async def test_update_requires_a_change():
    c = _client()
    with pytest.raises(ValueError, match="at least one"):
        await JMAPClient.mailbox_update(c, "mb-carg")


@pytest.mark.asyncio
async def test_update_name_with_slash_rejected():
    c = _client()
    with pytest.raises(ValueError, match="path separator"):
        await JMAPClient.mailbox_update(c, "mb-carg", name="a/b")


@pytest.mark.asyncio
async def test_update_forbidden_surfaces_permission_error():
    c = _client({"notUpdated": {"mb-carg": {"type": "forbidden"}}})
    with pytest.raises(RuntimeError) as ei:
        await JMAPClient.mailbox_update(c, "mb-carg", subscribe=False)
    assert "forbidden" in str(ei.value)
    assert "lacks permission to modify mailboxes" in str(ei.value)

"""v0.8.2 regression suite — contact_delete (closes #59).

Completes contact CRUD. Delete is the one destructive contact operation:
ContactCard/set ``destroy`` is permanent (no trash can for contacts), so
the implementation fetches the card first — a bad id fails with a clean
"not found" before anything is destroyed — and the tool description tells
the agent to confirm before deleting anything it didn't just create.
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from courier.jmap import JMAPClient
from courier.server import TOOLS

RAW_CARD = {
    "id": "card-1", "uid": "u1",
    "name": {"components": [{"kind": "given", "value": "Peg"},
                            {"kind": "surname", "value": "Ruppert"}],
             "isOrdered": True},
    "emails": {"e0": {"address": "pruppert@advantageperformance.com"}},
}


def _contacts_client() -> MagicMock:
    client = MagicMock(spec=JMAPClient)
    client.CONTACTS_CAPABILITY = JMAPClient.CONTACTS_CAPABILITY
    client._require_contacts_account = lambda: "contacts-acct"
    client._get_card_raw = AsyncMock(return_value=RAW_CARD)
    return client


# ---------------------------------------------------------------------------
# JMAPClient.delete_contact
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_delete_contact_destroy_shape():
    client = _contacts_client()
    client._call = AsyncMock(return_value=[
        ["ContactCard/set", {"destroyed": ["card-1"]}, "0"],
    ])
    result = await JMAPClient.delete_contact(client, "card-1")

    method, args, _tag = client._call.await_args.args[0][0]
    assert method == "ContactCard/set"
    assert args == {"accountId": "contacts-acct", "destroy": ["card-1"]}
    assert client._call.await_args.kwargs["extra_using"] == [JMAPClient.CONTACTS_CAPABILITY]
    assert result == {"deleted": True, "contact_id": "card-1", "name": "Peg Ruppert"}


@pytest.mark.asyncio
async def test_delete_contact_not_found_fails_before_destroy():
    """A bad id raises from the pre-fetch — nothing is ever destroyed."""
    client = _contacts_client()
    client._get_card_raw = AsyncMock(side_effect=ValueError("Contact 'ghost' not found"))
    client._call = AsyncMock()
    with pytest.raises(ValueError, match="not found"):
        await JMAPClient.delete_contact(client, "ghost")
    client._call.assert_not_awaited()


@pytest.mark.asyncio
async def test_delete_contact_server_rejection_raises_with_reason():
    client = _contacts_client()
    client._call = AsyncMock(return_value=[
        ["ContactCard/set", {"notDestroyed": {"card-1": {
            "type": "forbidden", "description": "read-only address book"}}}, "0"],
    ])
    with pytest.raises(ValueError, match="forbidden"):
        await JMAPClient.delete_contact(client, "card-1")


@pytest.mark.asyncio
async def test_delete_contact_unconfirmed_destroy_raises():
    """No notDestroyed error but no destroy confirmation either → loud."""
    client = _contacts_client()
    client._call = AsyncMock(return_value=[
        ["ContactCard/set", {"destroyed": []}, "0"],
    ])
    with pytest.raises(ValueError, match="did not confirm"):
        await JMAPClient.delete_contact(client, "card-1")


# ---------------------------------------------------------------------------
# MCP surface
# ---------------------------------------------------------------------------


def test_contact_delete_tool_registered_and_marked_permanent():
    tool = next(t for t in TOOLS if t.name == "contact_delete")
    assert tool.inputSchema["required"] == ["contact_id"]
    assert "PERMANENT" in tool.description


@pytest.mark.asyncio
async def test_call_tool_contact_delete_passes_through():
    from courier.server import call_tool

    mock_jmap = MagicMock()
    mock_jmap.delete_contact = AsyncMock(return_value={
        "deleted": True, "contact_id": "card-1", "name": "Peg Ruppert",
    })

    async def fake_get_jmap():
        return mock_jmap

    with patch("courier.server._get_jmap", side_effect=fake_get_jmap):
        result = await call_tool("contact_delete", {"contact_id": "card-1"})

    assert mock_jmap.delete_contact.await_args.args == ("card-1",)
    payload = json.loads(result[0].text)
    assert payload["deleted"] is True
    assert payload["name"] == "Peg Ruppert"


# ---------------------------------------------------------------------------
# contact_create card shape + null-safe /set parsing — closes #61
#
# Found by the first live contact_create call ever made: Fastmail rejected
# the card (missing required @type/version, RFC 9553 §2.1.2) and returned
# "created": null — which .get("created", {}) does NOT default away, so the
# parser crashed before it could surface the notCreated reason.
# ---------------------------------------------------------------------------


def _create_client() -> MagicMock:
    client = MagicMock(spec=JMAPClient)
    client.CONTACTS_CAPABILITY = JMAPClient.CONTACTS_CAPABILITY
    client._require_contacts_account = lambda: "contacts-acct"
    client._split_name = JMAPClient._split_name
    client._default_addressbook_id = AsyncMock(return_value="ab-default")
    client._get_card_raw = AsyncMock(return_value=RAW_CARD)
    return client


@pytest.mark.asyncio
async def test_create_contact_card_carries_required_jscontact_props():
    """RFC 9553 §2.1.2: @type and version are REQUIRED — Fastmail rejects without."""
    client = _create_client()
    client._call = AsyncMock(return_value=[
        ["ContactCard/set", {"created": {"new": {"id": "card-1"}}}, "0"],
    ])
    await JMAPClient.create_contact(client, name="Bonnie Pizarro")
    card = client._call.await_args.args[0][0][1]["create"]["new"]
    assert card["@type"] == "Card"
    assert card["version"] == "1.0"


@pytest.mark.asyncio
async def test_create_contact_null_created_surfaces_server_reason():
    """The exact live-failure shape: created is null, reason in notCreated."""
    client = _create_client()
    client._call = AsyncMock(return_value=[
        ["ContactCard/set", {
            "created": None,
            "notCreated": {"new": {
                "type": "invalidProperties", "description": "version is required"}},
        }, "0"],
    ])
    with pytest.raises(ValueError, match="invalidProperties.*version is required"):
        await JMAPClient.create_contact(client, name="Bonnie Pizarro")


@pytest.mark.asyncio
async def test_create_contact_null_created_null_notcreated_raises_clean():
    client = _create_client()
    client._call = AsyncMock(return_value=[
        ["ContactCard/set", {"created": None, "notCreated": None}, "0"],
    ])
    with pytest.raises(ValueError, match="unknown error"):
        await JMAPClient.create_contact(client, name="Bonnie Pizarro")


@pytest.mark.asyncio
async def test_create_draft_rejection_raises_not_empty_string():
    """create_draft used to return '' on a rejected create — success-shaped failure."""
    client = MagicMock(spec=JMAPClient)
    client.session = MagicMock(account_id="acct")
    client.get_mailbox_id = AsyncMock(return_value="drafts-id")
    client._call = AsyncMock(return_value=[
        ["Email/set", {
            "created": None,
            "notCreated": {"draft": {
                "type": "invalidProperties", "description": "bad header"}},
        }, "0"],
    ])
    with pytest.raises(ValueError, match="invalidProperties.*bad header"):
        await JMAPClient.create_draft(
            client, to=[{"email": "x@y.com"}], subject="s", body="b",
        )


# ---------------------------------------------------------------------------
# add_emails/add_phones key collision + idempotent append — closes #64
#
# Found live: the morning sweep appended rhodge@advantageperformance.com as
# e_new0; an evening append generated e_new0 again and silently clobbered it.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_add_email_skips_keys_from_previous_appends():
    """The exact live regression: existing e_new0 must NOT be overwritten."""
    client = _create_client()
    client._get_card_raw = AsyncMock(return_value={
        "id": "DaPV",
        "name": {"full": "Richard Hodge"},
        "emails": {
            "0108b7": {"address": "richard@1st90.com"},
            "e_new0": {"address": "rhodge@advantageperformance.com"},
        },
    })
    client._call = AsyncMock(return_value=[
        ["ContactCard/set", {"updated": {"DaPV": None}}, "0"],
    ])
    await JMAPClient.update_contact(client, "DaPV", add_emails=["richard@hi-team.net"])
    merged = client._call.await_args.args[0][0][1]["update"]["DaPV"]["emails"]
    assert merged["e_new0"] == {"address": "rhodge@advantageperformance.com"}
    assert merged["e_new1"] == {"address": "richard@hi-team.net"}
    assert len(merged) == 3


@pytest.mark.asyncio
async def test_add_email_already_present_is_noop_not_error():
    """Idempotent append: re-adding an existing address makes no server write."""
    client = _create_client()
    client._get_card_raw = AsyncMock(return_value={
        "id": "card-1",
        "name": {"full": "Peg Ruppert"},
        "emails": {"e0": {"address": "PRuppert@AdvantagePerformance.com"}},
    })
    client._call = AsyncMock()
    result = await JMAPClient.update_contact(
        client, "card-1", add_emails=["pruppert@advantageperformance.com"],
    )
    client._call.assert_not_awaited()
    assert result.full_name == "Peg Ruppert"


@pytest.mark.asyncio
async def test_add_phone_skips_keys_and_dedupes_by_digits():
    client = _create_client()
    client._get_card_raw = AsyncMock(return_value={
        "id": "card-1",
        "name": {"full": "Lori Urban"},
        "phones": {"p_new0": {"number": "(215) 435-2720"}},
    })
    client._call = AsyncMock(return_value=[
        ["ContactCard/set", {"updated": {"card-1": None}}, "0"],
    ])
    await JMAPClient.update_contact(client, "card-1", add_phones=[
        {"number": "215.435.2720", "label": "work"},   # same digits → skipped
        {"number": "609 555-0100", "label": "mobile"},  # new → p_new1
    ])
    merged = client._call.await_args.args[0][0][1]["update"]["card-1"]["phones"]
    assert merged["p_new0"] == {"number": "(215) 435-2720"}
    assert merged["p_new1"] == {"number": "609 555-0100", "label": "mobile"}
    assert len(merged) == 2


@pytest.mark.asyncio
async def test_update_contact_no_args_still_raises():
    client = _create_client()
    client._call = AsyncMock()
    with pytest.raises(ValueError, match="nothing to update"):
        await JMAPClient.update_contact(client, "card-1")
    client._call.assert_not_awaited()

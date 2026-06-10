"""v0.7 regression suite — send-from-identity (closes #47).

The capability that lets Joan sign letters with the right letterhead:
`from` on all four write tools + `list_identities` discovery + reply-from-
alias defaulting (mail TO claude@hi-team.net answered FROM claude@hi-team.net).
Before #47, every Courier send wore the primary identity and claude@-voiced
sends had to route around Courier via the Fastmail MCP.
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from courier.jmap import Email, JMAPClient
from courier.server import TOOLS

IDENTITIES = [
    {"id": "ident-jim", "name": "Jim Perry", "email": "jim@hi-team.net"},
    {"id": "ident-claude", "name": "Claude", "email": "claude@hi-team.net"},
    {"id": "ident-ew", "name": "Jim Perry", "email": "jim@engagewith.us"},
]


def _client(identities=None) -> MagicMock:
    client = MagicMock(spec=JMAPClient)
    client._identities = None
    client._call = AsyncMock(return_value=[
        ["Identity/get", {"list": identities if identities is not None else IDENTITIES}, "0"],
    ])
    client.session = MagicMock(account_id="acct")
    # Bind real implementations against the mock self
    client.list_identities = lambda: JMAPClient.list_identities(client)
    client._resolve_identity = lambda from_addr=None: JMAPClient._resolve_identity(
        client, from_addr
    )
    return client


def _email(to=None, cc=None) -> Email:
    return Email(
        id="orig-1", thread_id="t1", mailbox_ids=["inbox"],
        from_address="richard@hi-team.net", from_name="Richard",
        to=to or [], cc=cc or [], subject="Hello",
        date="2026-06-10T10:00:00Z", preview="", body_text="hi",
        is_unread=True, is_flagged=False, has_attachment=False,
    )


# ---------------------------------------------------------------------------
# list_identities + _resolve_identity
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_list_identities_caches():
    """Identity/get fires once per client lifetime."""
    client = _client()
    a = await client.list_identities()
    b = await client.list_identities()
    assert a == b == IDENTITIES
    client._call.assert_awaited_once()


@pytest.mark.asyncio
async def test_resolve_identity_default_is_first():
    client = _client()
    ident = await client._resolve_identity(None)
    assert ident["id"] == "ident-jim"


@pytest.mark.asyncio
async def test_resolve_identity_case_insensitive_match():
    client = _client()
    ident = await client._resolve_identity("Claude@HI-Team.NET")
    assert ident["id"] == "ident-claude"


@pytest.mark.asyncio
async def test_resolve_identity_unknown_raises_listing_valid():
    """No silent fallback to primary — sending as the wrong person is a
    trust failure. The error names the valid identities."""
    client = _client()
    with pytest.raises(ValueError) as exc:
        await client._resolve_identity("nobody@example.com")
    msg = str(exc.value)
    assert "nobody@example.com" in msg
    assert "claude@hi-team.net" in msg  # lists valid options


@pytest.mark.asyncio
async def test_resolve_identity_no_identities_raises():
    client = _client(identities=[])
    with pytest.raises(ValueError, match="No sending identities"):
        await client._resolve_identity(None)


# ---------------------------------------------------------------------------
# send_email — From header and identityId must agree
# ---------------------------------------------------------------------------


def _sendable_client() -> MagicMock:
    """Client mock able to run the real send_email."""
    client = _client()
    client.create_draft = AsyncMock(return_value="draft-1")
    client.get_mailbox_id = AsyncMock(side_effect=lambda role: f"mb-{role}")
    # _call already mocked for Identity/get; send_email also uses it for
    # EmailSubmission/set — same AsyncMock records all calls.
    return client


@pytest.mark.asyncio
async def test_send_email_from_addr_sets_header_and_identity():
    client = _sendable_client()
    await JMAPClient.send_email(
        client,
        to=[{"email": "richard@hi-team.net"}],
        subject="s", body="b",
        from_addr="claude@hi-team.net",
    )
    # From header passed to create_draft
    draft_kwargs = client.create_draft.await_args.kwargs
    assert draft_kwargs["from_addr"] == {"email": "claude@hi-team.net", "name": "Claude"}
    # identityId on the submission
    submission_call = client._call.await_args_list[-1].args[0][0]
    assert submission_call[0] == "EmailSubmission/set"
    assert (
        submission_call[1]["create"]["send"]["identityId"] == "ident-claude"
    )


@pytest.mark.asyncio
async def test_send_email_default_identity_when_no_from():
    client = _sendable_client()
    await JMAPClient.send_email(
        client, to=[{"email": "x@y.com"}], subject="s", body="b",
    )
    submission_call = client._call.await_args_list[-1].args[0][0]
    assert submission_call[1]["create"]["send"]["identityId"] == "ident-jim"
    # Default identity still stamps an explicit From header
    assert client.create_draft.await_args.kwargs["from_addr"]["email"] == "jim@hi-team.net"


@pytest.mark.asyncio
async def test_send_email_unknown_from_raises_before_draft():
    client = _sendable_client()
    with pytest.raises(ValueError, match="No sending identity"):
        await JMAPClient.send_email(
            client, to=[{"email": "x@y.com"}], subject="s", body="b",
            from_addr="impostor@evil.com",
        )
    client.create_draft.assert_not_awaited()  # fail BEFORE creating anything


# ---------------------------------------------------------------------------
# reply_to — reply-from-alias defaulting
# ---------------------------------------------------------------------------


def _replyable_client(original: Email) -> MagicMock:
    client = _client()
    client.get_email = AsyncMock(return_value=original)
    client.create_draft = AsyncMock(return_value="draft-9")
    client.send_email = AsyncMock(return_value="sent-9")
    client._build_reply_headers = lambda *a, **k: {
        "to": [{"email": original.from_address}],
        "subject": "Re: Hello", "body": k.get("body", ""),
        "cc": None, "in_reply_to": "<m1>", "references": ["<m1>"],
    }
    return client


@pytest.mark.asyncio
async def test_reply_defaults_to_alias_when_addressed_to_it():
    """Mail TO claude@hi-team.net → reply FROM claude@hi-team.net."""
    client = _replyable_client(_email(to=["claude@hi-team.net"]))
    result = await JMAPClient.reply_to(client, "orig-1", "body", send=False)
    assert result["from"] == "claude@hi-team.net"
    assert client.create_draft.await_args.kwargs["from_addr"]["email"] == "claude@hi-team.net"


@pytest.mark.asyncio
async def test_reply_defaults_to_primary_when_addressed_to_primary():
    client = _replyable_client(_email(to=["jim@hi-team.net"]))
    result = await JMAPClient.reply_to(client, "orig-1", "body", send=False)
    assert result["from"] == "jim@hi-team.net"


@pytest.mark.asyncio
async def test_reply_multiple_identity_matches_falls_back_to_default():
    """to: jim@ + cc: claude@ is ambiguous → account default, no guessing."""
    client = _replyable_client(
        _email(to=["jim@hi-team.net"], cc=["claude@hi-team.net"])
    )
    result = await JMAPClient.reply_to(client, "orig-1", "body", send=False)
    assert result["from"] == "jim@hi-team.net"


@pytest.mark.asyncio
async def test_reply_explicit_from_overrides_defaulting():
    client = _replyable_client(_email(to=["claude@hi-team.net"]))
    result = await JMAPClient.reply_to(
        client, "orig-1", "body", send=False, from_addr="jim@engagewith.us"
    )
    assert result["from"] == "jim@engagewith.us"


@pytest.mark.asyncio
async def test_reply_send_branch_threads_from_to_send_email():
    client = _replyable_client(_email(to=["claude@hi-team.net"]))
    result = await JMAPClient.reply_to(client, "orig-1", "body", send=True)
    assert result["status"] == "sent"
    assert client.send_email.await_args.kwargs["from_addr"] == "claude@hi-team.net"


# ---------------------------------------------------------------------------
# MCP surface
# ---------------------------------------------------------------------------


def test_from_param_on_all_four_write_tools():
    for tool_name in ("email_send", "email_reply", "email_forward", "email_draft"):
        tool = next(t for t in TOOLS if t.name == tool_name)
        props = tool.inputSchema["properties"]
        assert "from" in props, f"{tool_name} missing `from`"
        assert "from" not in tool.inputSchema.get("required", [])


def test_list_identities_tool_registered():
    assert "list_identities" in {t.name for t in TOOLS}


@pytest.mark.asyncio
async def test_call_tool_list_identities_returns_trimmed_list():
    from courier.server import call_tool

    mock_jmap = MagicMock()
    mock_jmap.list_identities = AsyncMock(return_value=IDENTITIES)

    async def fake_get_jmap():
        return mock_jmap

    with patch("courier.server._get_jmap", side_effect=fake_get_jmap):
        result = await call_tool("list_identities", {})

    payload = json.loads(result[0].text)
    assert {i["email"] for i in payload} == {
        "jim@hi-team.net", "claude@hi-team.net", "jim@engagewith.us"
    }
    assert all(set(i.keys()) == {"id", "name", "email"} for i in payload)


@pytest.mark.asyncio
async def test_call_tool_email_reply_passes_from():
    from courier.server import call_tool

    mock_jmap = MagicMock()
    mock_jmap.reply_to = AsyncMock(
        return_value={"id": "d1", "status": "draft", "from": "claude@hi-team.net"}
    )

    async def fake_get_jmap():
        return mock_jmap

    with patch("courier.server._get_jmap", side_effect=fake_get_jmap):
        result = await call_tool(
            "email_reply",
            {"email_id": "e1", "body": "b", "from": "claude@hi-team.net"},
        )

    assert mock_jmap.reply_to.await_args.kwargs["from_addr"] == "claude@hi-team.net"
    payload = json.loads(result[0].text)
    assert payload["from"] == "claude@hi-team.net"


@pytest.mark.asyncio
async def test_call_tool_email_send_passes_from():
    from courier.server import call_tool

    mock_jmap = MagicMock()
    mock_jmap.send_email = AsyncMock(return_value="sent-1")

    async def fake_get_jmap():
        return mock_jmap

    with patch("courier.server._get_jmap", side_effect=fake_get_jmap):
        result = await call_tool(
            "email_send",
            {"to": [{"email": "a@b.c"}], "subject": "s", "body": "b",
             "from": "claude@hi-team.net"},
        )

    assert mock_jmap.send_email.await_args.kwargs["from_addr"] == "claude@hi-team.net"
    payload = json.loads(result[0].text)
    assert payload["from"] == "claude@hi-team.net"


@pytest.mark.asyncio
async def test_call_tool_email_draft_resolves_from():
    from courier.server import call_tool

    mock_jmap = MagicMock()
    mock_jmap._resolve_identity = AsyncMock(return_value=IDENTITIES[1])
    mock_jmap.create_draft = AsyncMock(return_value="d1")

    async def fake_get_jmap():
        return mock_jmap

    with patch("courier.server._get_jmap", side_effect=fake_get_jmap):
        result = await call_tool(
            "email_draft",
            {"to": [{"email": "a@b.c"}], "subject": "s", "body": "b",
             "from": "claude@hi-team.net"},
        )

    assert mock_jmap.create_draft.await_args.kwargs["from_addr"] == {
        "email": "claude@hi-team.net", "name": "Claude"
    }
    payload = json.loads(result[0].text)
    assert payload["from"] == "claude@hi-team.net"


# ---------------------------------------------------------------------------
# contact_create / update_contact — closes #51
# ---------------------------------------------------------------------------

RAW_CARD = {
    "id": "card-1", "uid": "u1",
    "name": {"components": [{"kind": "given", "value": "Peg"},
                            {"kind": "surname", "value": "Ruppert"}],
             "isOrdered": True},
    "emails": {"e0": {"address": "pruppert@advantageperformance.com"}},
    "notes": {"n1": {"note": "Hi vault: [[peg-ruppert]]"}},
}


def _contacts_client() -> MagicMock:
    client = MagicMock(spec=JMAPClient)
    client.CONTACTS_CAPABILITY = JMAPClient.CONTACTS_CAPABILITY
    client._require_contacts_account = lambda: "contacts-acct"
    client._split_name = JMAPClient._split_name
    client._default_addressbook_id = AsyncMock(return_value="ab-default")
    client._get_card_raw = AsyncMock(return_value=RAW_CARD)
    return client


def test_split_name_two_tokens():
    n = JMAPClient._split_name("Peg Ruppert")
    assert n["full"] == "Peg Ruppert"
    assert n["components"] == [
        {"kind": "given", "value": "Peg"},
        {"kind": "surname", "value": "Ruppert"},
    ]


def test_split_name_multiword_given():
    n = JMAPClient._split_name("Mary Jo Steiner")
    assert n["components"][0] == {"kind": "given", "value": "Mary Jo"}
    assert n["components"][1] == {"kind": "surname", "value": "Steiner"}


def test_split_name_single_token():
    n = JMAPClient._split_name("Juanita")
    assert n["components"] == [{"kind": "given", "value": "Juanita"}]
    assert n["full"] == "Juanita"


@pytest.mark.asyncio
async def test_create_contact_card_shape():
    client = _contacts_client()
    client._call = AsyncMock(return_value=[
        ["ContactCard/set", {"created": {"new": {"id": "card-1"}}}, "0"],
    ])
    await JMAPClient.create_contact(
        client, name="Peg Ruppert",
        emails=["pruppert@advantageperformance.com"],
        phones=[{"number": "+1-555", "label": "work"}],
        organization="APG", title="Partner",
        notes="Hi vault: [[peg-ruppert]]",
    )
    card = client._call.await_args.args[0][0][1]["create"]["new"]
    assert card["addressBookIds"] == {"ab-default": True}
    assert card["kind"] == "individual"
    assert card["name"]["full"] == "Peg Ruppert"
    assert card["emails"] == {"e0": {"address": "pruppert@advantageperformance.com"}}
    assert card["phones"] == {"p0": {"number": "+1-555", "label": "work"}}
    assert card["organizations"] == {"o1": {"name": "APG"}}
    assert card["titles"] == {"t1": {"name": "Partner"}}
    assert card["notes"] == {"n1": {"note": "Hi vault: [[peg-ruppert]]"}}
    # capability declared
    assert client._call.await_args.kwargs["extra_using"] == [JMAPClient.CONTACTS_CAPABILITY]


@pytest.mark.asyncio
async def test_create_contact_failure_raises_with_server_reason():
    client = _contacts_client()
    client._call = AsyncMock(return_value=[
        ["ContactCard/set", {"notCreated": {"new": {
            "type": "invalidProperties", "description": "bad email"}}}, "0"],
    ])
    with pytest.raises(ValueError, match="invalidProperties"):
        await JMAPClient.create_contact(client, name="X")


@pytest.mark.asyncio
async def test_update_contact_add_email_merges_existing():
    """add_emails APPENDS — existing entries fetched and preserved."""
    client = _contacts_client()
    client._call = AsyncMock(return_value=[
        ["ContactCard/set", {"updated": {"card-1": None}}, "0"],
    ])
    await JMAPClient.update_contact(
        client, "card-1", add_emails=["peg@personal.example"],
    )
    patch = client._call.await_args.args[0][0][1]["update"]["card-1"]
    assert patch["emails"]["e0"] == {"address": "pruppert@advantageperformance.com"}
    assert patch["emails"]["e_new0"] == {"address": "peg@personal.example"}


@pytest.mark.asyncio
async def test_update_contact_notes_replace_wholesale():
    client = _contacts_client()
    client._call = AsyncMock(return_value=[
        ["ContactCard/set", {"updated": {"card-1": None}}, "0"],
    ])
    await JMAPClient.update_contact(client, "card-1", notes="new note")
    patch = client._call.await_args.args[0][0][1]["update"]["card-1"]
    assert patch["notes"] == {"n1": {"note": "new note"}}
    # No read-modify-write needed for replace-fields
    client._get_card_raw.assert_not_awaited
    # (refresh fetch happens after update; assert patch had no emails key)
    assert "emails" not in patch


@pytest.mark.asyncio
async def test_update_contact_nothing_to_update_raises():
    client = _contacts_client()
    client._call = AsyncMock()
    with pytest.raises(ValueError, match="nothing to update"):
        await JMAPClient.update_contact(client, "card-1")
    client._call.assert_not_awaited()


@pytest.mark.asyncio
async def test_update_contact_server_rejection_raises():
    client = _contacts_client()
    client._call = AsyncMock(return_value=[
        ["ContactCard/set", {"notUpdated": {"card-1": {
            "type": "notFound", "description": ""}}}, "0"],
    ])
    with pytest.raises(ValueError, match="notFound"):
        await JMAPClient.update_contact(client, "card-1", title="VP")


def test_contact_write_tools_registered():
    names = {t.name for t in TOOLS}
    assert "contact_create" in names
    assert "contact_update" in names
    create = next(t for t in TOOLS if t.name == "contact_create")
    assert create.inputSchema["required"] == ["name"]
    update = next(t for t in TOOLS if t.name == "contact_update")
    assert update.inputSchema["required"] == ["contact_id"]


@pytest.mark.asyncio
async def test_call_tool_contact_create_passes_through():
    from courier.jmap import Contact
    from courier.server import call_tool

    mock_jmap = MagicMock()
    mock_jmap.create_contact = AsyncMock(return_value=Contact(
        id="card-9", full_name="Peg Ruppert",
        emails=[{"address": "p@a.com", "label": ""}],
    ))

    async def fake_get_jmap():
        return mock_jmap

    with patch("courier.server._get_jmap", side_effect=fake_get_jmap):
        result = await call_tool("contact_create", {
            "name": "Peg Ruppert", "emails": ["p@a.com"],
        })

    assert mock_jmap.create_contact.await_args.kwargs["name"] == "Peg Ruppert"
    payload = json.loads(result[0].text)
    assert payload["created"] is True
    assert payload["name"] == "Peg Ruppert"


@pytest.mark.asyncio
async def test_call_tool_contact_update_passes_through():
    from courier.jmap import Contact
    from courier.server import call_tool

    mock_jmap = MagicMock()
    mock_jmap.update_contact = AsyncMock(return_value=Contact(
        id="card-1", full_name="Peg Ruppert", titles=["Partner"],
    ))

    async def fake_get_jmap():
        return mock_jmap

    with patch("courier.server._get_jmap", side_effect=fake_get_jmap):
        result = await call_tool("contact_update", {
            "contact_id": "card-1", "title": "Partner",
        })

    assert mock_jmap.update_contact.await_args.kwargs["title"] == "Partner"
    payload = json.loads(result[0].text)
    assert payload["updated"] is True
    assert payload["title"] == "Partner"


# ---------------------------------------------------------------------------
# _send_event_invitations + calendar_create notify wiring — closes #48
# ---------------------------------------------------------------------------

EVENT_ICAL_FOR_INVITE = (
    "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\n"
    "UID:evt-9\r\nSUMMARY:Planning\r\n"
    "DTSTART:20260615T150000Z\r\nDTEND:20260615T160000Z\r\n"
    "ORGANIZER:mailto:jim@hi-team.net\r\n"
    "ATTENDEE;RSVP=TRUE;PARTSTAT=NEEDS-ACTION:mailto:peg@apg.com\r\n"
    "END:VEVENT\r\nEND:VCALENDAR\r\n"
)


def _invite_fixtures():
    from courier.cal import CalDAVClient

    cal = MagicMock()
    cal.account = MagicMock(username="jim@hi-team.net")
    raw_event = MagicMock(data=EVENT_ICAL_FOR_INVITE)
    cal._find_event_by_uid = MagicMock(return_value=(MagicMock(), raw_event))
    cal._build_itip_request = CalDAVClient._build_itip_request
    cal._extract_event_summary = CalDAVClient._extract_event_summary

    jmap = MagicMock()
    jmap.upload_blob = AsyncMock(return_value={"blobId": "B-req", "size": 100})
    jmap.send_email = AsyncMock(return_value="invite-email-1")
    return cal, jmap


@pytest.mark.asyncio
async def test_send_event_invitations_happy_path():
    from courier.server import _send_event_invitations

    cal, jmap = _invite_fixtures()
    result = await _send_event_invitations(cal, jmap, "evt-9", ["peg@apg.com"])

    assert result["notify_status"] == "sent"
    assert result["invited"] == ["peg@apg.com"]
    # Blob uploaded with method=REQUEST content type
    upload_kwargs = jmap.upload_blob.await_args.kwargs
    assert "method=REQUEST" in upload_kwargs["content_type"]
    # The uploaded payload IS an iTIP REQUEST
    payload = jmap.upload_blob.await_args.args[0].decode()
    assert "METHOD:REQUEST" in payload
    # Email addressed to the attendee, invite.ics attached
    send_kwargs = jmap.send_email.await_args.kwargs
    assert send_kwargs["to"] == [{"email": "peg@apg.com"}]
    assert send_kwargs["subject"] == "Invitation: Planning"
    assert send_kwargs["attachments"][0]["name"] == "invite.ics"
    assert send_kwargs["attachments"][0]["type"] == "text/calendar"


@pytest.mark.asyncio
async def test_send_event_invitations_failure_does_not_raise():
    """Calendar write is authoritative — invitation failure surfaces in
    notify_status, never as an exception."""
    from courier.server import _send_event_invitations

    cal, jmap = _invite_fixtures()
    jmap.upload_blob = AsyncMock(side_effect=ConnectionError("smtp down"))
    result = await _send_event_invitations(cal, jmap, "evt-9", ["peg@apg.com"])
    assert result["notify_status"].startswith("failed:")
    assert result["invited"] == []


@pytest.mark.asyncio
async def test_send_event_invitations_event_vanished():
    from courier.server import _send_event_invitations

    cal, jmap = _invite_fixtures()
    cal._find_event_by_uid = MagicMock(return_value=None)
    result = await _send_event_invitations(cal, jmap, "evt-9", ["peg@apg.com"])
    assert result["notify_status"].startswith("skipped:")


def test_calendar_create_schema_has_notify_attendees():
    tool = next(t for t in TOOLS if t.name == "calendar_create")
    props = tool.inputSchema["properties"]
    assert props["notify_attendees"]["default"] is True


@pytest.mark.asyncio
async def test_calendar_create_handler_sends_invitations_by_default():
    from courier.server import call_tool

    fake_event = MagicMock(uid="evt-9")
    fake_event.summary_dict = MagicMock(return_value={"uid": "evt-9"})
    mock_cal = MagicMock()
    mock_cal.create_event = MagicMock(return_value=fake_event)
    mock_cal.local_tz = None
    mock_jmap = MagicMock()

    async def fake_invites(cal, jmap, uid, attendees):
        return {"notify_status": "sent", "invited": attendees}

    async def fake_get_jmap():
        return mock_jmap

    with patch("courier.server._get_caldav", return_value=mock_cal), \
         patch("courier.server._get_jmap", side_effect=fake_get_jmap), \
         patch("courier.server._send_event_invitations", side_effect=fake_invites):
        result = await call_tool("calendar_create", {
            "summary": "s", "start": "2026-06-15T15:00:00",
            "end": "2026-06-15T16:00:00", "attendees": ["peg@apg.com"],
        })

    payload = json.loads(result[0].text)
    assert payload["notify_status"] == "sent"
    assert payload["invited"] == ["peg@apg.com"]


@pytest.mark.asyncio
async def test_calendar_create_handler_notify_false_skips():
    from courier.server import call_tool

    fake_event = MagicMock(uid="evt-9")
    fake_event.summary_dict = MagicMock(return_value={"uid": "evt-9"})
    mock_cal = MagicMock()
    mock_cal.create_event = MagicMock(return_value=fake_event)
    mock_cal.local_tz = None

    with patch("courier.server._get_caldav", return_value=mock_cal):
        result = await call_tool("calendar_create", {
            "summary": "s", "start": "2026-06-15T15:00:00",
            "end": "2026-06-15T16:00:00", "attendees": ["peg@apg.com"],
            "notify_attendees": False,
        })

    payload = json.loads(result[0].text)
    assert payload["notify_status"] == "skipped: notify_attendees=false"

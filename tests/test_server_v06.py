"""v0.6 regression suite — email_search mailbox filter (closes #38),
email_drafts() primitive (closes #39), and contact_lookup/contact_search
(closes #40 Phase 1)."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from courier.jmap import Contact, Draft, Email, JMAPClient
from courier.server import TOOLS

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

FAKE_MAILBOXES = [
    {"id": "mb-inbox", "name": "Inbox", "parentId": None, "role": "inbox"},
    {"id": "mb-auto", "name": "auto-filed", "parentId": "mb-inbox", "role": None},
    {"id": "mb-archive", "name": "Archive", "parentId": None, "role": "archive"},
]


def _fake_email(id_: str = "msg-001") -> Email:
    return Email(
        id=id_,
        thread_id="thread-001",
        mailbox_ids=["mb-auto"],
        from_address="noreply@example.com",
        from_name="Example",
        to=["jim@example.com"],
        cc=[],
        subject="Auto-filed test",
        date="2026-05-01T10:00:00Z",
        preview="preview",
        body_text="body",
        is_unread=False,
        is_flagged=False,
        has_attachment=False,
        has_calendar_invite=False,
        in_reply_to=None,
        references=[],
        size=500,
        message_id=[],
        reply_to_addrs=[],
        blob_id="",
    )


# ---------------------------------------------------------------------------
# Schema
# ---------------------------------------------------------------------------


def test_email_search_schema_exposes_mailbox_param():
    """email_search tool schema must expose the mailbox parameter."""
    tool = next(t for t in TOOLS if t.name == "email_search")
    props = tool.inputSchema["properties"]
    assert "mailbox" in props
    desc = props["mailbox"]["description"]
    assert "email_mailboxes" in desc  # agent is told how to discover IDs


def test_email_search_mailbox_param_is_optional():
    """mailbox must not appear in 'required'."""
    tool = next(t for t in TOOLS if t.name == "email_search")
    required = tool.inputSchema.get("required", [])
    assert "mailbox" not in required


# ---------------------------------------------------------------------------
# _resolve_mailbox — the resolution logic email_search now relies on
# ---------------------------------------------------------------------------


def test_resolve_mailbox_by_id():
    assert JMAPClient._resolve_mailbox("mb-auto", FAKE_MAILBOXES) == "mb-auto"


def test_resolve_mailbox_by_leaf_name():
    assert JMAPClient._resolve_mailbox("auto-filed", FAKE_MAILBOXES) == "mb-auto"


def test_resolve_mailbox_by_path():
    assert JMAPClient._resolve_mailbox("Inbox/auto-filed", FAKE_MAILBOXES) == "mb-auto"


def test_resolve_mailbox_unknown_raises():
    with pytest.raises(ValueError, match="not found"):
        JMAPClient._resolve_mailbox("nonexistent", FAKE_MAILBOXES)


# ---------------------------------------------------------------------------
# call_tool handler
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_call_tool_email_search_passes_mailbox_id():
    """Handler resolves the mailbox arg and forwards mailbox_id to search_emails."""
    from courier.server import call_tool

    mock_jmap = MagicMock()
    mock_jmap.get_mailboxes = AsyncMock(return_value=FAKE_MAILBOXES)
    mock_jmap.search_emails = AsyncMock(return_value=[_fake_email()])
    # _resolve_mailbox is a static method; use the real impl on the mock
    mock_jmap._resolve_mailbox = JMAPClient._resolve_mailbox

    async def fake_get_jmap():
        return mock_jmap

    with patch("courier.server._get_jmap", side_effect=fake_get_jmap):
        await call_tool("email_search", {"mailbox": "auto-filed", "limit": 5})

    mock_jmap.search_emails.assert_awaited_once()
    kwargs = mock_jmap.search_emails.call_args.kwargs
    assert kwargs["mailbox_id"] == "mb-auto"


@pytest.mark.asyncio
async def test_call_tool_email_search_no_mailbox_skips_get_mailboxes():
    """Without mailbox param, get_mailboxes is never called (no extra round-trip)."""
    from courier.server import call_tool

    mock_jmap = MagicMock()
    mock_jmap.get_mailboxes = AsyncMock(return_value=FAKE_MAILBOXES)
    mock_jmap.search_emails = AsyncMock(return_value=[])

    async def fake_get_jmap():
        return mock_jmap

    with patch("courier.server._get_jmap", side_effect=fake_get_jmap):
        await call_tool("email_search", {"query": "hello"})

    mock_jmap.get_mailboxes.assert_not_called()
    kwargs = mock_jmap.search_emails.call_args.kwargs
    assert kwargs.get("mailbox_id") is None


# ---------------------------------------------------------------------------
# email_drafts — closes #39
# ---------------------------------------------------------------------------


def _fake_draft(id_: str = "draft-001", date: str = "2026-05-20T14:00:00Z") -> Draft:
    return Draft.from_email(
        Email(
            id=id_,
            thread_id=f"thread-{id_}",
            mailbox_ids=["mb-drafts"],
            from_address="you@example.com",
            from_name="Jim",
            to=["kristina@example.com"],
            cc=[],
            subject="Re: AstraZeneca",
            date=date,
            preview="Hi Kristina,",
            body_text="Hi Kristina, just following up on...",
            is_unread=False,
            is_flagged=False,
            has_attachment=False,
            has_calendar_invite=False,
            in_reply_to=None,
            references=[],
            size=500,
            message_id=[],
            reply_to_addrs=[],
            blob_id="",
        )
    )


def test_email_drafts_tool_registered():
    """``email_drafts`` must appear in the TOOLS list (MCP surface)."""
    names = {t.name for t in TOOLS}
    assert "email_drafts" in names


def test_email_drafts_schema_documents_role_resolution():
    """Schema description should mention authoritative-list semantics so the
    LLM doesn't fall back to heuristic draft detection."""
    tool = next(t for t in TOOLS if t.name == "email_drafts")
    desc = tool.description
    assert "Drafts" in desc
    assert "role" in desc.lower()  # by role, not hardcoded ID


def test_email_drafts_schema_exposes_body_mode():
    """body_mode must mirror email_inbox semantics for budget control."""
    tool = next(t for t in TOOLS if t.name == "email_drafts")
    props = tool.inputSchema["properties"]
    assert "body_mode" in props
    assert props["body_mode"]["enum"] == ["snippet", "none"]
    assert props["body_mode"]["default"] == "snippet"


def test_email_drafts_schema_has_no_required_params():
    """All params optional — calling email_drafts() with no args must work."""
    tool = next(t for t in TOOLS if t.name == "email_drafts")
    assert tool.inputSchema.get("required", []) == []


@pytest.mark.asyncio
async def test_call_tool_email_drafts_returns_summaries():
    """Handler calls list_drafts and returns one summary per draft."""
    from courier.server import call_tool

    mock_jmap = MagicMock()
    mock_jmap.list_drafts = AsyncMock(return_value=[
        _fake_draft("draft-001"),
        _fake_draft("draft-002", date="2026-05-19T09:00:00Z"),
    ])

    async def fake_get_jmap():
        return mock_jmap

    with patch("courier.server._get_jmap", side_effect=fake_get_jmap):
        result = await call_tool("email_drafts", {"limit": 50})

    mock_jmap.list_drafts.assert_awaited_once_with(limit=50)
    payload = json.loads(result[0].text)
    assert len(payload) == 2
    # Draft-specific fields must round-trip through summary
    assert payload[0]["created_at"] == "2026-05-20T14:00:00Z"
    assert payload[0]["has_been_sent"] is False


@pytest.mark.asyncio
async def test_call_tool_email_drafts_empty_returns_empty_list():
    """Empty drafts → ``[]``, not error. The trust-corrosive bug we're
    solving needs an unambiguous "nothing pending" signal."""
    from courier.server import call_tool

    mock_jmap = MagicMock()
    mock_jmap.list_drafts = AsyncMock(return_value=[])

    async def fake_get_jmap():
        return mock_jmap

    with patch("courier.server._get_jmap", side_effect=fake_get_jmap):
        result = await call_tool("email_drafts", {})

    payload = json.loads(result[0].text)
    assert payload == []


@pytest.mark.asyncio
async def test_call_tool_email_drafts_body_mode_none_omits_body():
    from courier.server import call_tool

    mock_jmap = MagicMock()
    mock_jmap.list_drafts = AsyncMock(return_value=[_fake_draft()])

    async def fake_get_jmap():
        return mock_jmap

    with patch("courier.server._get_jmap", side_effect=fake_get_jmap):
        result = await call_tool("email_drafts", {"body_mode": "none"})

    payload = json.loads(result[0].text)
    assert "body" not in payload[0]
    # Draft-specific metadata still present
    assert "created_at" in payload[0]


@pytest.mark.asyncio
async def test_call_tool_email_drafts_invalid_body_mode_returns_error():
    """``call_tool`` wraps exceptions into an error payload (MCP contract)
    rather than letting them bubble — assert that contract holds."""
    from courier.server import call_tool

    mock_jmap = MagicMock()
    mock_jmap.list_drafts = AsyncMock(return_value=[])

    async def fake_get_jmap():
        return mock_jmap

    with patch("courier.server._get_jmap", side_effect=fake_get_jmap):
        result = await call_tool("email_drafts", {"body_mode": "full"})

    payload = json.loads(result[0].text)
    assert "error" in payload
    assert "body_mode" in payload["error"]


# ---------------------------------------------------------------------------
# list_drafts — JMAP layer wiring
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_list_drafts_resolves_drafts_mailbox_by_role():
    """Critical: resolves by role, NOT a hardcoded mailbox ID. This makes
    the method work across accounts whose drafts mailbox has different IDs."""
    client = MagicMock(spec=JMAPClient)
    client.get_mailbox_id = AsyncMock(return_value="mb-drafts-id-varies")
    client.search_emails = AsyncMock(return_value=[])

    # Use the unbound method so the mock plays the role of `self`.
    await JMAPClient.list_drafts(client, limit=25)

    client.get_mailbox_id.assert_awaited_once_with("drafts")
    client.search_emails.assert_awaited_once_with(
        mailbox_id="mb-drafts-id-varies", limit=25,
    )


@pytest.mark.asyncio
async def test_list_drafts_wraps_emails_as_drafts():
    """Returned items are ``Draft`` instances with created_at populated."""
    fake_email = Email(
        id="d1", thread_id="t1", mailbox_ids=["mb-drafts"],
        from_address="you@example.com", from_name="Jim",
        to=[], cc=[], subject="", date="2026-05-20T14:00:00Z",
        preview="", body_text="", is_unread=False, is_flagged=False,
        has_attachment=False,
    )
    client = MagicMock(spec=JMAPClient)
    client.get_mailbox_id = AsyncMock(return_value="mb-drafts")
    client.search_emails = AsyncMock(return_value=[fake_email])

    drafts = await JMAPClient.list_drafts(client, limit=50)

    assert len(drafts) == 1
    assert isinstance(drafts[0], Draft)
    assert drafts[0].created_at == "2026-05-20T14:00:00Z"
    assert drafts[0].has_been_sent is False

# contact_lookup / contact_search — closes #40 Phase 1
# ---------------------------------------------------------------------------


def _fake_contact(id_: str = "card-001", name: str = "Joe Bloggs") -> Contact:
    return Contact(
        id=id_,
        uid=f"uid-{id_}",
        full_name=name,
        given=name.split()[0] if " " in name else name,
        surname=name.split()[-1] if " " in name else "",
        emails=[{"address": "joe@bloggs.co", "label": "work"}],
        organizations=["Bloggs Industries"],
        titles=["VP of Sprockets"],
        updated="2026-05-20T09:00:00Z",
    )


# ── Schema ──────────────────────────────────────────────────────────────────


def test_contact_lookup_tool_registered():
    assert "contact_lookup" in {t.name for t in TOOLS}


def test_contact_lookup_schema_requires_address():
    tool = next(t for t in TOOLS if t.name == "contact_lookup")
    assert tool.inputSchema["required"] == ["address"]


def test_contact_search_tool_registered():
    assert "contact_search" in {t.name for t in TOOLS}


def test_contact_search_schema_requires_query():
    tool = next(t for t in TOOLS if t.name == "contact_search")
    assert tool.inputSchema["required"] == ["query"]
    # Limit is optional with default
    props = tool.inputSchema["properties"]
    assert props["limit"]["default"] == 20


# ── contact_lookup handler ──────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_call_tool_contact_lookup_found():
    from courier.server import call_tool

    mock_jmap = MagicMock()
    mock_jmap.lookup_contact = AsyncMock(return_value=_fake_contact())

    async def fake_get_jmap():
        return mock_jmap

    with patch("courier.server._get_jmap", side_effect=fake_get_jmap):
        result = await call_tool("contact_lookup", {"address": "joe@bloggs.co"})

    mock_jmap.lookup_contact.assert_awaited_once_with("joe@bloggs.co")
    payload = json.loads(result[0].text)
    assert payload["found"] is True
    assert payload["name"] == "Joe Bloggs"
    assert payload["organization"] == "Bloggs Industries"
    assert payload["title"] == "VP of Sprockets"


@pytest.mark.asyncio
async def test_call_tool_contact_lookup_not_found_returns_found_false():
    """Unknown sender → explicit ``{"found": false, "address": "..."}``.
    Joan/Don pattern: telling the agent "not in the Rolodex" beats silence."""
    from courier.server import call_tool

    mock_jmap = MagicMock()
    mock_jmap.lookup_contact = AsyncMock(return_value=None)

    async def fake_get_jmap():
        return mock_jmap

    with patch("courier.server._get_jmap", side_effect=fake_get_jmap):
        result = await call_tool("contact_lookup", {"address": "stranger@example.com"})

    payload = json.loads(result[0].text)
    assert payload == {"found": False, "address": "stranger@example.com"}


# ── contact_search handler ──────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_call_tool_contact_search_returns_list_of_summaries():
    from courier.server import call_tool

    mock_jmap = MagicMock()
    mock_jmap.search_contacts = AsyncMock(return_value=[
        _fake_contact("c1", "Joe Bloggs"),
        _fake_contact("c2", "Jane Smith"),
    ])

    async def fake_get_jmap():
        return mock_jmap

    with patch("courier.server._get_jmap", side_effect=fake_get_jmap):
        result = await call_tool("contact_search", {"query": "bloggs", "limit": 5})

    mock_jmap.search_contacts.assert_awaited_once_with("bloggs", limit=5)
    payload = json.loads(result[0].text)
    assert len(payload) == 2
    assert {c["name"] for c in payload} == {"Joe Bloggs", "Jane Smith"}


@pytest.mark.asyncio
async def test_call_tool_contact_search_empty():
    from courier.server import call_tool

    mock_jmap = MagicMock()
    mock_jmap.search_contacts = AsyncMock(return_value=[])

    async def fake_get_jmap():
        return mock_jmap

    with patch("courier.server._get_jmap", side_effect=fake_get_jmap):
        result = await call_tool("contact_search", {"query": "nobody"})

    assert json.loads(result[0].text) == []


@pytest.mark.asyncio
async def test_call_tool_contact_search_uses_default_limit():
    """Schema says default 20 — the handler must use it when arg omitted."""
    from courier.server import call_tool

    mock_jmap = MagicMock()
    mock_jmap.search_contacts = AsyncMock(return_value=[])

    async def fake_get_jmap():
        return mock_jmap

    with patch("courier.server._get_jmap", side_effect=fake_get_jmap):
        await call_tool("contact_search", {"query": "x"})

    mock_jmap.search_contacts.assert_awaited_once_with("x", limit=20)


# ---------------------------------------------------------------------------
# courier_status live probe + version — closes #37
# ---------------------------------------------------------------------------


def _status_patches(jmap_behavior, caldav_behavior):
    """Common patch set for courier_status tests.

    ``jmap_behavior`` / ``caldav_behavior``: a mock client, or an Exception
    instance to raise (probing a dead backend must yield False, not error).
    """
    mock_account = MagicMock(account_id="fastmail", provider="fastmail")
    mock_config = MagicMock()
    mock_config.get_account.return_value = mock_account
    mock_config.trust_level = "manage"
    mock_state = MagicMock()
    mock_state.get_watermark.return_value = None

    async def fake_get_jmap():
        if isinstance(jmap_behavior, Exception):
            raise jmap_behavior
        return jmap_behavior

    def fake_get_caldav():
        if isinstance(caldav_behavior, Exception):
            raise caldav_behavior
        return caldav_behavior

    return (
        patch("courier.server._get_config", return_value=mock_config),
        patch("courier.server._get_state", return_value=mock_state),
        patch("courier.server._get_jmap", side_effect=fake_get_jmap),
        patch("courier.server._get_caldav", side_effect=fake_get_caldav),
    )


@pytest.mark.asyncio
async def test_courier_status_reports_version():
    """`version` lets the caller verify which build is live after upgrades."""
    import courier
    from courier.server import call_tool

    mock_jmap = MagicMock()
    mock_jmap.session = MagicMock()
    mock_cal = MagicMock(_calendars=[MagicMock()])
    p1, p2, p3, p4 = _status_patches(mock_jmap, mock_cal)
    with p1, p2, p3, p4:
        result = await call_tool("courier_status", {})

    payload = json.loads(result[0].text)
    assert payload["version"] == courier.__version__


@pytest.mark.asyncio
async def test_courier_status_probes_cold_start():
    """The #37 bug: a cold-started server answered false-false because the
    handler read the lazy singletons instead of probing. The probe must
    CALL _get_jmap/_get_caldav (which connect) and report their results."""
    from courier.server import call_tool

    mock_jmap = MagicMock()
    mock_jmap.session = MagicMock()  # connect succeeded
    mock_cal = MagicMock(_calendars=[MagicMock()])
    p1, p2, p3, p4 = _status_patches(mock_jmap, mock_cal)
    with p1, p2, p3, p4:
        result = await call_tool("courier_status", {})

    payload = json.loads(result[0].text)
    assert payload["jmap_connected"] is True
    assert payload["caldav_connected"] is True


@pytest.mark.asyncio
async def test_courier_status_dead_backends_report_false_not_error():
    """Probing a dead backend yields False flags — never an error payload.
    Reporting liveness is this tool's one job (Client.status() contract)."""
    from courier.server import call_tool

    p1, p2, p3, p4 = _status_patches(
        ConnectionError("jmap down"), ConnectionError("caldav down")
    )
    with p1, p2, p3, p4:
        result = await call_tool("courier_status", {})

    payload = json.loads(result[0].text)
    assert payload["jmap_connected"] is False
    assert payload["caldav_connected"] is False
    assert "error" not in payload
    assert "version" in payload  # version still reported when backends are down

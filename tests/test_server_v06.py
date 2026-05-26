"""v0.6 regression suite — email_search mailbox filter (closes #38)."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from courier.jmap import Email, JMAPClient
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

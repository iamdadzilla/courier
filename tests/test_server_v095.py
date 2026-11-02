"""v0.9.5 regression suite (server layer) — consumer-scoped email_new (#87).

The acceptance scenario from the issue, end to end through the MCP
handler: a message that arrives at 14:20 appears in triage's 14:30 call
AND in sweep-mid's 15:08 call, against one shared database.
"""
from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import courier.server as server
from courier.server import TOOLS, call_tool
from courier.state import StateStore
from tests.conftest import make_email


def _jmap_with(emails):
    jmap = MagicMock()
    jmap.session = MagicMock(account_id="acct")
    jmap.get_mailbox_id = AsyncMock(return_value="inbox-id")
    jmap.list_emails = AsyncMock(return_value=emails)
    return jmap


def _patched(jmap, state):
    async def fake_get_jmap():
        return jmap

    return (
        patch.object(server, "_get_jmap", side_effect=fake_get_jmap),
        patch.object(server, "_get_state", return_value=state),
    )


ARRIVALS = [
    make_email(id="m-1", date="2026-11-02T14:12:00Z", subject="first"),
    make_email(id="m-2", date="2026-11-02T14:20:00Z", subject="second"),
]


@pytest.mark.asyncio
async def test_two_consumers_both_see_the_same_new_mail(tmp_path):
    """#87 acceptance: triage's check does not hide mail from sweep-mid."""
    state = StateStore(tmp_path / "state.db")
    jmap = _jmap_with(ARRIVALS)
    p1, p2 = _patched(jmap, state)
    with p1, p2:
        # triage checks at 14:30 — sees both, advances ITS watermark
        out = json.loads((await call_tool(
            "email_new", {"consumer": "triage"},
        ))[0].text)
        assert out["new_emails"] == 2
        assert out["consumer"] == "triage"

        # sweep-mid checks at 15:08 — must ALSO see both (the old bug: 0)
        out = json.loads((await call_tool(
            "email_new", {"consumer": "sweep-mid"},
        ))[0].text)
        assert out["new_emails"] == 2
        assert out["consumer"] == "sweep-mid"

        # Each consumer's second call is idempotent — nothing new for them.
        for consumer in ("triage", "sweep-mid"):
            out = json.loads((await call_tool(
                "email_new", {"consumer": consumer},
            ))[0].text)
            assert out["new_emails"] == 0, consumer


@pytest.mark.asyncio
async def test_peek_mode_does_not_consume(tmp_path):
    state = StateStore(tmp_path / "state.db")
    jmap = _jmap_with(ARRIVALS)
    p1, p2 = _patched(jmap, state)
    with p1, p2:
        for _ in range(2):  # peeking twice returns the same mail twice
            out = json.loads((await call_tool(
                "email_new", {"consumer": "sweep-mid", "advance": False},
            ))[0].text)
            assert out["new_emails"] == 2
            assert out["watermark_advanced"] is False
        # The real pass afterwards still sees and then consumes it.
        out = json.loads((await call_tool(
            "email_new", {"consumer": "sweep-mid"},
        ))[0].text)
        assert out["new_emails"] == 2
        assert out["watermark_advanced"] is True


@pytest.mark.asyncio
async def test_no_consumer_is_the_shared_default(tmp_path):
    """Back-compat: callers passing nothing keep today's shared behavior."""
    state = StateStore(tmp_path / "state.db")
    jmap = _jmap_with(ARRIVALS)
    p1, p2 = _patched(jmap, state)
    with p1, p2:
        out = json.loads((await call_tool("email_new", {}))[0].text)
        assert out["new_emails"] == 2
        out = json.loads((await call_tool("email_new", {}))[0].text)
        assert out["new_emails"] == 0  # same (default) consumer → consumed


def test_email_new_schema_documents_scoping():
    tool = next(t for t in TOOLS if t.name == "email_new")
    props = tool.inputSchema["properties"]
    assert "consumer" in props and "advance" in props
    assert "PER CONSUMER" in tool.description.upper() or "consumer" in tool.description

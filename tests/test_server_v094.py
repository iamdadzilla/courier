"""v0.9.4 regression suite (server layer) — draft lifecycle tools (#82)."""
from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from courier.server import TOOLS
from courier.trust import TOOL_MIN_TIER, tools_visible_at


def test_draft_tools_registered_with_right_schemas():
    names = {t.name for t in TOOLS}
    assert {"draft_send", "draft_update", "draft_discard"} <= names
    send = next(t for t in TOOLS if t.name == "draft_send")
    update = next(t for t in TOOLS if t.name == "draft_update")
    discard = next(t for t in TOOLS if t.name == "draft_discard")
    assert send.inputSchema["required"] == ["draft_id"]
    assert update.inputSchema["required"] == ["draft_id"]
    assert discard.inputSchema["required"] == ["draft_ids"]
    # The id-changes contract is stated where the agent reads it.
    assert "NEW draft_id" in update.description
    assert "exactly as stored" in send.description.lower()


def test_draft_tool_trust_tiers():
    """#82 acceptance: send = correspond (same as email_send);
    update/discard = file (draft housekeeping)."""
    assert TOOL_MIN_TIER["draft_send"] == "correspond"
    assert TOOL_MIN_TIER["draft_update"] == "file"
    assert TOOL_MIN_TIER["draft_discard"] == "file"
    file_tools = {t.name for t in tools_visible_at(TOOLS, "file")}
    assert "draft_update" in file_tools and "draft_discard" in file_tools
    assert "draft_send" not in file_tools
    assert "draft_send" in {t.name for t in tools_visible_at(TOOLS, "correspond")}


@pytest.mark.asyncio
async def test_call_tool_draft_send_passthrough():
    from courier.server import call_tool

    mock_jmap = MagicMock()
    mock_jmap.send_draft = AsyncMock(return_value="d-1")

    async def fake_get_jmap():
        return mock_jmap

    with patch("courier.server._get_jmap", side_effect=fake_get_jmap):
        out = await call_tool("draft_send", {"draft_id": "d-1"})
    mock_jmap.send_draft.assert_awaited_once_with("d-1")
    payload = json.loads(out[0].text)
    assert payload == {"sent": True, "email_id": "d-1"}


@pytest.mark.asyncio
async def test_call_tool_draft_update_passes_named_fields_only():
    from courier.server import call_tool

    mock_jmap = MagicMock()
    mock_jmap.update_draft = AsyncMock(return_value={
        "draft_id": "d-2", "replaced_draft_id": "d-1",
    })

    async def fake_get_jmap():
        return mock_jmap

    with patch("courier.server._get_jmap", side_effect=fake_get_jmap):
        out = await call_tool("draft_update", {
            "draft_id": "d-1", "body": "new body",
        })
    kwargs = mock_jmap.update_draft.await_args.kwargs
    assert kwargs == {"body": "new body"}  # unnamed fields NOT passed as None
    payload = json.loads(out[0].text)
    assert payload["draft_id"] == "d-2"


@pytest.mark.asyncio
async def test_call_tool_draft_discard_coerces_list():
    from courier.server import call_tool

    mock_jmap = MagicMock()
    mock_jmap.discard_drafts = AsyncMock(return_value={
        "discarded": ["d-1"], "moved_to": "Trash",
    })

    async def fake_get_jmap():
        return mock_jmap

    with patch("courier.server._get_jmap", side_effect=fake_get_jmap):
        # Cowork-style array-as-string survives via _ensure_list.
        await call_tool("draft_discard", {"draft_ids": '["d-1"]'})
    mock_jmap.discard_drafts.assert_awaited_once_with(["d-1"])


def test_instructions_point_approved_sends_at_draft_send():
    from courier.server import app
    text = app.instructions or ""
    assert "draft_send" in text
    assert "never " in text and "re-type" in text

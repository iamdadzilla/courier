"""v0.9.6 regression suite (server layer) — mailbox_create / mailbox_update (#89)."""
from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from courier.server import TOOLS, app
from courier.trust import TOOL_MIN_TIER, tools_visible_at


def test_mailbox_tools_registered_with_right_schemas():
    create = next(t for t in TOOLS if t.name == "mailbox_create")
    update = next(t for t in TOOLS if t.name == "mailbox_update")
    assert create.inputSchema["required"] == ["name"]
    assert update.inputSchema["required"] == ["mailbox"]
    for t in (create, update):
        assert "no delete" in t.description.lower()
        assert "path" in t.description.lower()
    assert "idempotent" in create.description.lower()
    assert "subscribed by default" in create.description.lower()
    assert "system mailbox" in update.description.lower()
    assert not any("delete" in t.name and "mailbox" in t.name for t in TOOLS)


def test_mailbox_tools_trust_tier_file():
    assert TOOL_MIN_TIER["mailbox_create"] == "file"
    assert TOOL_MIN_TIER["mailbox_update"] == "file"
    read_tools = {t.name for t in tools_visible_at(TOOLS, "read")}
    assert "mailbox_create" not in read_tools and "mailbox_update" not in read_tools
    file_tools = {t.name for t in tools_visible_at(TOOLS, "file")}
    assert {"mailbox_create", "mailbox_update"} <= file_tools


def test_instructions_route_mailbox_create_before_email_label():
    assert "mailbox_create" in app.instructions


@pytest.mark.asyncio
async def test_call_tool_mailbox_create_dispatch():
    from courier.server import call_tool

    mock_jmap = MagicMock()
    mock_jmap.mailbox_create = AsyncMock(return_value={"id": "m1", "created": True})

    async def fake_get_jmap():
        return mock_jmap

    with patch("courier.server._get_jmap", side_effect=fake_get_jmap):
        out = await call_tool("mailbox_create", {"name": "Acme", "parent": "01-Projects"})
    mock_jmap.mailbox_create.assert_awaited_once_with(
        "Acme", parent="01-Projects", subscribe=True
    )
    assert json.loads(out[0].text) == {"id": "m1", "created": True}


@pytest.mark.asyncio
async def test_call_tool_mailbox_update_dispatch():
    from courier.server import call_tool

    mock_jmap = MagicMock()
    mock_jmap.mailbox_update = AsyncMock(return_value={"id": "m1", "updated_fields": ["name"]})

    async def fake_get_jmap():
        return mock_jmap

    with patch("courier.server._get_jmap", side_effect=fake_get_jmap):
        out = await call_tool("mailbox_update", {"mailbox": "m1", "name": "New"})
    mock_jmap.mailbox_update.assert_awaited_once_with(
        "m1", name="New", parent=None, subscribe=None
    )
    assert json.loads(out[0].text)["updated_fields"] == ["name"]


@pytest.mark.asyncio
@pytest.mark.parametrize("tool,args", [
    ("mailbox_create", {"name": "X"}),
    ("mailbox_update", {"mailbox": "X", "name": "Y"}),
])
async def test_call_tool_mailbox_tools_denied_at_read(monkeypatch, tool, args):
    """Trust enforcement at call time: a read-tier config cannot call them."""
    import courier.server as server
    from courier.config import CourierConfig

    monkeypatch.setattr(server, "_config", CourierConfig(trust_level="read"))
    mock_jmap = MagicMock()

    async def fake_get_jmap():
        return mock_jmap

    with patch("courier.server._get_jmap", side_effect=fake_get_jmap):
        out = await server.call_tool(tool, args)
    payload = json.loads(out[0].text)
    assert payload["trust_denied"] is True
    assert payload["tool"] == tool
    assert "file" in payload["error"]
    assert not mock_jmap.mock_calls

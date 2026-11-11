"""v0.9.1 / #70 — MCP + CLI + trust for reply/draft attachments."""

from __future__ import annotations

import json
from argparse import Namespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from courier.config import AccountConfig, CourierConfig
from courier.server import TOOLS, _attachment_paths_arg
from courier.trust import TrustDeniedError, require, required_tier


def _tool(name: str):
    return next(t for t in TOOLS if t.name == name)


# ---------------------------------------------------------------------------
# MCP schema
# ---------------------------------------------------------------------------


def test_attachment_paths_on_reply_and_draft_match_send():
    send = _tool("email_send").inputSchema["properties"]["attachment_paths"]
    reply = _tool("email_reply").inputSchema["properties"]["attachment_paths"]
    draft = _tool("email_draft").inputSchema["properties"]["attachment_paths"]
    assert send == reply == draft
    assert send["type"] == "array"
    assert send["items"] == {"type": "string"}
    for name in ("email_send", "email_reply", "email_draft"):
        assert "attachment_paths" not in _tool(name).inputSchema.get("required", [])


def test_attachment_paths_arg_none_and_json_string():
    assert _attachment_paths_arg({}) is None
    assert _attachment_paths_arg({"attachment_paths": None}) is None
    assert _attachment_paths_arg({"attachment_paths": ["/a", "/b"]}) == ["/a", "/b"]
    assert _attachment_paths_arg({"attachment_paths": '["/a","/b"]'}) == ["/a", "/b"]


# ---------------------------------------------------------------------------
# Trust — attaching files must not bypass the send gate
# ---------------------------------------------------------------------------


def test_reply_draft_with_attachments_ok_at_file():
    require("file", "email_reply", {
        "send": False,
        "attachment_paths": ["/tmp/a.pdf"],
    })
    require("file", "email_draft", {
        "attachment_paths": ["/tmp/a.pdf"],
    })


def test_reply_send_with_attachments_still_requires_correspond():
    with pytest.raises(TrustDeniedError, match="correspond"):
        require("file", "email_reply", {
            "send": True,
            "attachment_paths": ["/tmp/a.pdf"],
        })
    assert required_tier(
        "email_reply", {"send": True, "attachment_paths": ["x"]}
    ) == "correspond"
    assert required_tier(
        "email_draft", {"attachment_paths": ["x"]}
    ) == "file"
    assert required_tier("email_send", {"attachment_paths": ["x"]}) == "correspond"


def test_read_cannot_draft_even_with_attachments():
    with pytest.raises(TrustDeniedError, match="file"):
        require("read", "email_draft", {"attachment_paths": ["/tmp/a.pdf"]})
    with pytest.raises(TrustDeniedError, match="file"):
        require("read", "email_reply", {
            "send": False, "attachment_paths": ["/tmp/a.pdf"],
        })


# ---------------------------------------------------------------------------
# call_tool wiring
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_call_tool_email_reply_passes_attachment_paths():
    from courier.server import call_tool

    mock_jmap = MagicMock()
    mock_jmap.reply_to = AsyncMock(
        return_value={"id": "d1", "status": "draft", "from": "you@example.com"}
    )

    async def fake_get_jmap():
        return mock_jmap

    with patch("courier.server._get_jmap", side_effect=fake_get_jmap):
        await call_tool(
            "email_reply",
            {
                "email_id": "e1",
                "body": "b",
                "attachment_paths": ["/tmp/a.pdf"],
            },
        )

    assert mock_jmap.reply_to.await_args.kwargs["attachment_paths"] == [
        "/tmp/a.pdf"
    ]


@pytest.mark.asyncio
async def test_call_tool_email_draft_passes_attachment_paths():
    from courier.server import call_tool

    mock_jmap = MagicMock()
    mock_jmap.create_draft = AsyncMock(return_value="d1")

    async def fake_get_jmap():
        return mock_jmap

    with patch("courier.server._get_jmap", side_effect=fake_get_jmap):
        result = await call_tool(
            "email_draft",
            {
                "to": [{"email": "a@b.c"}],
                "subject": "s",
                "body": "b",
                "attachment_paths": ["/tmp/a.pdf"],
            },
        )

    assert mock_jmap.create_draft.await_args.kwargs["attachment_paths"] == [
        "/tmp/a.pdf"
    ]
    payload = json.loads(result[0].text)
    assert payload["draft_id"] == "d1"


@pytest.mark.asyncio
async def test_call_tool_email_reply_coerces_json_string_paths():
    from courier.server import call_tool

    mock_jmap = MagicMock()
    mock_jmap.reply_to = AsyncMock(
        return_value={"id": "d1", "status": "draft", "from": "you@example.com"}
    )

    async def fake_get_jmap():
        return mock_jmap

    with patch("courier.server._get_jmap", side_effect=fake_get_jmap):
        await call_tool(
            "email_reply",
            {
                "email_id": "e1",
                "body": "b",
                "attachment_paths": '["/tmp/a.pdf"]',
            },
        )

    assert mock_jmap.reply_to.await_args.kwargs["attachment_paths"] == [
        "/tmp/a.pdf"
    ]


# ---------------------------------------------------------------------------
# CLI — courier reply --attach (no courier draft command exists)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_cmd_reply_passes_attachment_paths(monkeypatch, capsys):
    from courier import cli

    monkeypatch.setattr(cli, "_check_trust", lambda *a, **k: None)
    cfg = CourierConfig(
        accounts={
            "fastmail": AccountConfig(
                account_id="fastmail",
                provider="fastmail",
                api_token="t",
                username="a@example.com",
            ),
        },
        default_account="fastmail",
    )
    monkeypatch.setattr(cli.CourierConfig, "load", staticmethod(lambda path=None: cfg))

    mock_jmap = MagicMock()
    mock_jmap.reply_to = AsyncMock(
        return_value={"id": "d1", "status": "draft"}
    )

    class FakeCM:
        async def __aenter__(self):
            return mock_jmap

        async def __aexit__(self, *a):
            return None

    monkeypatch.setattr(cli, "JMAPClient", lambda _acct: FakeCM())

    await cli.cmd_reply(Namespace(
        email_id="e1",
        body="hi",
        send=False,
        stdin=False,
        include_quote=False,
        html=False,
        attachment_paths=["/tmp/a.pdf", "/tmp/b.txt"],
    ))
    assert mock_jmap.reply_to.await_args.kwargs["attachment_paths"] == [
        "/tmp/a.pdf", "/tmp/b.txt",
    ]
    assert "draft" in capsys.readouterr().out

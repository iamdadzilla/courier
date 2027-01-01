"""Read-only List-Unsubscribe / List-Unsubscribe-Post header exposure.

Hermetic: no network. Headers are fetched as JMAP ``asText`` properties
and surfaced on the email model, summaries, and MCP read views.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import courier.server as server
from courier.jmap import (
    LIST_UNSUBSCRIBE_POST_PROP,
    LIST_UNSUBSCRIBE_PROP,
    Draft,
    JMAPClient,
)
from courier.server import TOOLS, call_tool
from courier.trust import TOOL_MIN_TIER
from tests.conftest import make_email

UNSUB = "<https://news.example.com/unsub?id=abc>, <mailto:leave@example.com>"
UNSUB_POST = "List-Unsubscribe=One-Click"


def _parse_client() -> JMAPClient:
    from courier.config import AccountConfig

    acct = AccountConfig(account_id="x", provider="fastmail", api_token="x")
    return JMAPClient(acct)


def _raw_email(**overrides: Any) -> dict[str, Any]:
    raw: dict[str, Any] = {
        "id": "msg-1",
        "threadId": "thread-1",
        "mailboxIds": {"inbox-id": True},
        "from": [{"name": "News", "email": "news@example.com"}],
        "to": [{"email": "me@example.com"}],
        "cc": [],
        "bcc": None,
        "subject": "Weekly digest",
        "receivedAt": "2026-04-13T18:42:22Z",
        "preview": "This week",
        "textBody": [{"partId": "1"}],
        "bodyValues": {"1": {"value": "This week in widgets."}},
        "keywords": {},
        "hasAttachment": False,
        "inReplyTo": None,
        "references": [],
        "size": 100,
        LIST_UNSUBSCRIBE_PROP: UNSUB,
        LIST_UNSUBSCRIBE_POST_PROP: UNSUB_POST,
    }
    raw.update(overrides)
    return raw


async def _call(jmap, name: str, arguments: dict[str, Any] | None = None):
    async def fake_get_jmap():
        return jmap

    with patch.object(server, "_get_jmap", side_effect=fake_get_jmap):
        result = await call_tool(name, arguments or {})
    return json.loads(result[0].text)


class TestParseUnsubscribeHeaders:
    def test_mail_properties_request_header_as_text(self):
        assert LIST_UNSUBSCRIBE_PROP in JMAPClient.MAIL_PROPERTIES
        assert LIST_UNSUBSCRIBE_POST_PROP in JMAPClient.MAIL_PROPERTIES

    def test_parse_present_headers(self):
        email = _parse_client()._parse_email(_raw_email())
        assert email.list_unsubscribe == UNSUB
        assert email.list_unsubscribe_post == UNSUB_POST

    def test_parse_null_headers_are_none(self):
        raw = _raw_email(**{
            LIST_UNSUBSCRIBE_PROP: None,
            LIST_UNSUBSCRIBE_POST_PROP: None,
        })
        email = _parse_client()._parse_email(raw)
        assert email.list_unsubscribe is None
        assert email.list_unsubscribe_post is None

    def test_parse_missing_keys_are_none(self):
        """Legacy fixtures omit the JMAP header properties."""
        raw = _raw_email()
        del raw[LIST_UNSUBSCRIBE_PROP]
        del raw[LIST_UNSUBSCRIBE_POST_PROP]
        email = _parse_client()._parse_email(raw)
        assert email.list_unsubscribe is None
        assert email.list_unsubscribe_post is None

    def test_parse_strips_whitespace(self):
        raw = _raw_email(**{
            LIST_UNSUBSCRIBE_PROP: f"  {UNSUB}  ",
            LIST_UNSUBSCRIBE_POST_PROP: "  List-Unsubscribe=One-Click\n",
        })
        email = _parse_client()._parse_email(raw)
        assert email.list_unsubscribe == UNSUB
        assert email.list_unsubscribe_post == UNSUB_POST

    def test_parse_rejects_non_string_header(self):
        raw = _raw_email(**{LIST_UNSUBSCRIBE_PROP: ["<https://example.com>"]})
        with pytest.raises(ValueError, match="must be a string or null"):
            _parse_client()._parse_email(raw)

    def test_make_email_defaults_keep_constructors_working(self):
        email = make_email()
        assert email.list_unsubscribe is None
        assert email.list_unsubscribe_post is None


class TestSummaryUnsubscribeHeaders:
    def test_summary_always_includes_keys(self):
        summary = make_email().summary()
        assert "list_unsubscribe" in summary
        assert "list_unsubscribe_post" in summary
        assert summary["list_unsubscribe"] is None
        assert summary["list_unsubscribe_post"] is None

    def test_summary_returns_header_values(self):
        email = make_email(
            list_unsubscribe=UNSUB,
            list_unsubscribe_post=UNSUB_POST,
        )
        summary = email.summary(max_body=10000)
        assert summary["list_unsubscribe"] == UNSUB
        assert summary["list_unsubscribe_post"] == UNSUB_POST

    def test_summary_include_body_false_still_has_headers(self):
        email = make_email(list_unsubscribe=UNSUB)
        summary = email.summary(include_body=False)
        assert "body" not in summary
        assert summary["list_unsubscribe"] == UNSUB
        assert summary["list_unsubscribe_post"] is None

    def test_draft_summary_includes_headers(self):
        email = make_email(
            list_unsubscribe=UNSUB,
            list_unsubscribe_post=UNSUB_POST,
        )
        summary = Draft.from_email(email).summary()
        assert summary["list_unsubscribe"] == UNSUB
        assert summary["list_unsubscribe_post"] == UNSUB_POST


@pytest.mark.asyncio
async def test_get_email_requests_unsubscribe_header_properties():
    client = _parse_client()
    client.session = MagicMock(account_id="acct")
    captured: dict[str, Any] = {}

    async def fake_call(methods):
        captured["properties"] = methods[0][1]["properties"]
        return [["Email/get", {"list": [_raw_email()]}, "0"]]

    client._call = fake_call  # type: ignore[method-assign]
    email = await client.get_email("msg-1")
    assert LIST_UNSUBSCRIBE_PROP in captured["properties"]
    assert LIST_UNSUBSCRIBE_POST_PROP in captured["properties"]
    assert email.list_unsubscribe == UNSUB
    assert email.list_unsubscribe_post == UNSUB_POST


@pytest.mark.asyncio
async def test_email_read_returns_unsubscribe_headers():
    jmap = MagicMock()
    jmap.get_email = AsyncMock(return_value=make_email(
        id="in-1",
        list_unsubscribe=UNSUB,
        list_unsubscribe_post=UNSUB_POST,
    ))
    payload = await _call(jmap, "email_read", {"email_id": "in-1"})
    assert payload["list_unsubscribe"] == UNSUB
    assert payload["list_unsubscribe_post"] == UNSUB_POST


@pytest.mark.asyncio
async def test_email_read_absent_headers_are_null():
    jmap = MagicMock()
    jmap.get_email = AsyncMock(return_value=make_email(id="in-2"))
    payload = await _call(jmap, "email_read", {"email_id": "in-2"})
    assert payload["list_unsubscribe"] is None
    assert payload["list_unsubscribe_post"] is None
    assert "list_unsubscribe" in payload
    assert "list_unsubscribe_post" in payload


def test_no_unsubscribe_write_tool():
    """Headers are metadata only — no MCP tool executes unsubscribe."""
    names = {t.name for t in TOOLS}
    banned = {n for n in names if "unsub" in n.lower()}
    assert banned == set()
    assert not any("unsub" in n.lower() for n in TOOL_MIN_TIER)

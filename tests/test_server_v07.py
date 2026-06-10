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

"""v0.9.4 regression suite (jmap layer) — draft lifecycle (#82).

The approval-integrity feature: what Jim reviewed is what goes out.
send/update/discard act only on real drafts, loudly refuse everything
else, and update never risks losing a reviewed draft (create is verified
before the old copy is destroyed).
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from courier.jmap import JMAPClient

DRAFT_PROPS = {
    "id": "d-1",
    "keywords": {"$draft": True},
    "mailboxIds": {"mb-drafts": True},
    "from": [{"email": "assistant@example.com", "name": "Assistant"}],
    "to": [{"email": "amy@example.com", "name": "Amy"}],
    "cc": [{"email": "tom@example.com"}],
    "subject": "Re: pilot edits",
    "messageId": ["<msg-1@example.com>"],
    "inReplyTo": ["<orig-9@example.com>"],
    "references": ["<root@example.com>", "<orig-9@example.com>"],
    "textBody": [{"partId": "t1", "type": "text/plain"}],
    "htmlBody": [{"partId": "h1", "type": "text/html"}],
    "attachments": [
        {"blobId": "B9", "type": "application/pdf", "name": "plan.pdf", "size": 10},
    ],
    "bodyValues": {
        "t1": {"value": "plain twin"},
        "h1": {"value": "<p>Hi Amy</p>"},
    },
}


def _client() -> MagicMock:
    client = MagicMock(spec=JMAPClient)
    client.session = MagicMock(account_id="acct")
    mailbox_ids = {"drafts": "mb-drafts", "sent": "mb-sent", "trash": "mb-trash"}
    client.get_mailbox_id = AsyncMock(side_effect=lambda role="inbox": mailbox_ids[role])
    client._require_draft = lambda eid: JMAPClient._require_draft(client, eid)
    client._resolve_identity = AsyncMock(
        return_value={"id": "ident-a", "email": "assistant@example.com", "name": "Assistant"}
    )
    client._attachments_from_paths = AsyncMock(return_value=[])
    client.trash = AsyncMock()
    return client


def _email_get_response(emails):
    return ["Email/get", {"list": emails}, "0"]


# ── _require_draft guard ─────────────────────────────────────────────


@pytest.mark.asyncio
async def test_require_draft_rejects_non_draft():
    client = _client()
    inbox_mail = {"id": "e-1", "keywords": {"$seen": True}, "mailboxIds": {"mb-inbox": True}}
    client._call = AsyncMock(return_value=[_email_get_response([inbox_mail])])
    with pytest.raises(ValueError, match="not a draft"):
        await JMAPClient.send_draft(client, "e-1")


@pytest.mark.asyncio
async def test_require_draft_rejects_missing():
    client = _client()
    client._call = AsyncMock(return_value=[_email_get_response([])])
    with pytest.raises(ValueError, match="not found"):
        await JMAPClient.send_draft(client, "ghost")


# ── send_draft ───────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_send_draft_submits_stored_email_with_draft_identity():
    client = _client()
    client._call = AsyncMock(side_effect=[
        [_email_get_response([DRAFT_PROPS])],
        [["EmailSubmission/set", {"created": {"send": {"id": "sub-1"}}}, "0"]],
    ])
    sent_id = await JMAPClient.send_draft(client, "d-1")
    assert sent_id == "d-1"

    # Identity resolved from the DRAFT's From header — not the default.
    client._resolve_identity.assert_awaited_once_with("assistant@example.com")

    sub_call = client._call.await_args_list[1].args[0][0]
    assert sub_call[0] == "EmailSubmission/set"
    args = sub_call[1]
    assert args["create"]["send"] == {"identityId": "ident-a", "emailId": "d-1"}
    patch = args["onSuccessUpdateEmail"]["#send"]
    assert patch["mailboxIds/mb-drafts"] is None
    assert patch["mailboxIds/mb-sent"] is True
    assert patch["keywords/$draft"] is None


@pytest.mark.asyncio
async def test_send_draft_submission_rejection_raises():
    client = _client()
    client._call = AsyncMock(side_effect=[
        [_email_get_response([DRAFT_PROPS])],
        [["EmailSubmission/set", {
            "created": None,
            "notCreated": {"send": {"type": "forbiddenFrom", "description": "identity mismatch"}},
        }, "0"]],
    ])
    with pytest.raises(ValueError, match="forbiddenFrom"):
        await JMAPClient.send_draft(client, "d-1")


# ── update_draft ─────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_update_body_only_carries_everything_else():
    client = _client()
    client._call = AsyncMock(side_effect=[
        [_email_get_response([DRAFT_PROPS])],
        [["Email/set", {"created": {"new": {"id": "d-2"}}}, "0"]],
        [["Email/set", {"destroyed": ["d-1"]}, "0"]],
    ])
    out = await JMAPClient.update_draft(
        client, "d-1", body="<p>Hi Amy — with the extra paragraph.</p>",
    )
    assert out == {"draft_id": "d-2", "replaced_draft_id": "d-1"}

    create_args = client._call.await_args_list[1].args[0][0][1]
    obj = create_args["create"]["new"]
    # Carried verbatim: recipients, subject, threading, identity, attachments.
    assert obj["to"] == DRAFT_PROPS["to"]
    assert obj["cc"] == DRAFT_PROPS["cc"]
    assert obj["subject"] == "Re: pilot edits"
    assert obj["messageId"] == ["<msg-1@example.com>"]
    assert obj["inReplyTo"] == ["<orig-9@example.com>"]
    assert obj["references"] == DRAFT_PROPS["references"]
    assert obj["from"] == DRAFT_PROPS["from"]
    assert obj["attachments"][0]["blobId"] == "B9"
    # Format inferred from the stored draft: HTML stays HTML.
    assert obj["htmlBody"] is not None
    assert obj["bodyValues"]["html"]["value"].startswith("<p>Hi Amy — with")
    assert obj["keywords"] == {"$draft": True}
    assert obj["mailboxIds"] == {"mb-drafts": True}


@pytest.mark.asyncio
async def test_update_is_create_then_destroy_never_one_call():
    """Data safety: the old draft is destroyed only AFTER the replacement
    is confirmed — a combined create+destroy would lose the reviewed draft
    when the create fails."""
    client = _client()
    client._call = AsyncMock(side_effect=[
        [_email_get_response([DRAFT_PROPS])],
        [["Email/set", {"created": {"new": {"id": "d-2"}}}, "0"]],
        [["Email/set", {"destroyed": ["d-1"]}, "0"]],
    ])
    await JMAPClient.update_draft(client, "d-1", subject="new subject")
    create_args = client._call.await_args_list[1].args[0][0][1]
    destroy_args = client._call.await_args_list[2].args[0][0][1]
    assert "destroy" not in create_args
    assert "create" not in destroy_args
    assert destroy_args["destroy"] == ["d-1"]


@pytest.mark.asyncio
async def test_update_create_failure_leaves_original_untouched():
    client = _client()
    client._call = AsyncMock(side_effect=[
        [_email_get_response([DRAFT_PROPS])],
        [["Email/set", {
            "created": None,
            "notCreated": {"new": {"type": "tooLarge", "description": ""}},
        }, "0"]],
    ])
    with pytest.raises(ValueError, match="original draft untouched"):
        await JMAPClient.update_draft(client, "d-1", body="x")
    assert client._call.await_count == 2  # no destroy call ever made


@pytest.mark.asyncio
async def test_update_destroy_failure_warns_about_stale_copy():
    client = _client()
    client._call = AsyncMock(side_effect=[
        [_email_get_response([DRAFT_PROPS])],
        [["Email/set", {"created": {"new": {"id": "d-2"}}}, "0"]],
        [["Email/set", {"destroyed": [], "notDestroyed": {"d-1": {"type": "serverFail"}}}, "0"]],
    ])
    out = await JMAPClient.update_draft(client, "d-1", subject="s")
    assert out["draft_id"] == "d-2"
    assert "stale pending draft" in out["warning"]


@pytest.mark.asyncio
async def test_update_content_type_without_body_raises():
    client = _client()
    client._call = AsyncMock(return_value=[_email_get_response([DRAFT_PROPS])])
    with pytest.raises(ValueError, match="pass body too"):
        await JMAPClient.update_draft(client, "d-1", content_type="text/html")


# ── discard_drafts ───────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_discard_moves_drafts_to_trash():
    client = _client()
    client._call = AsyncMock(return_value=[_email_get_response([
        {"id": "d-1", "keywords": {"$draft": True}, "mailboxIds": {"mb-drafts": True}},
        {"id": "d-2", "keywords": {"$draft": True}, "mailboxIds": {"mb-drafts": True}},
    ])])
    out = await JMAPClient.discard_drafts(client, ["d-1", "d-2"])
    assert out == {"discarded": ["d-1", "d-2"], "moved_to": "Trash"}
    client.trash.assert_awaited_once_with(["d-1", "d-2"])


@pytest.mark.asyncio
async def test_discard_refuses_whole_batch_on_any_non_draft():
    client = _client()
    client._call = AsyncMock(return_value=[_email_get_response([
        {"id": "d-1", "keywords": {"$draft": True}, "mailboxIds": {"mb-drafts": True}},
        {"id": "real-mail", "keywords": {"$seen": True}, "mailboxIds": {"mb-inbox": True}},
    ])])
    with pytest.raises(ValueError, match="not drafts: \\['real-mail'\\]"):
        await JMAPClient.discard_drafts(client, ["d-1", "real-mail"])
    client.trash.assert_not_awaited()

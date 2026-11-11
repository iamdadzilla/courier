"""v0.9.1 / #70 — attachment_paths on reply and draft.

Reuse the send_email upload helper; missing files fail loud; threading
headers stay intact when files are attached.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from courier.jmap import Email, JMAPClient

IDENTITIES = [
    {"id": "ident-jim", "name": "Jim Perry", "email": "you@example.com"},
    {"id": "ident-claude", "name": "Claude", "email": "assistant@example.com"},
]


def _client() -> MagicMock:
    client = MagicMock(spec=JMAPClient)
    client._identities = None
    client._call = AsyncMock(return_value=[
        ["Identity/get", {"list": IDENTITIES}, "0"],
    ])
    client.session = MagicMock(account_id="acct")
    client.list_identities = lambda: JMAPClient.list_identities(client)
    client._resolve_identity = lambda from_addr=None: JMAPClient._resolve_identity(
        client, from_addr
    )
    return client


def _email(to=None) -> Email:
    return Email(
        id="orig-1", thread_id="t1", mailbox_ids=["inbox"],
        from_address="colleague@example.com", from_name="Colleague",
        to=to or [], cc=[], subject="Hello",
        date="2026-06-10T10:00:00Z", preview="", body_text="hi",
        is_unread=True, is_flagged=False, has_attachment=False,
    )


def _bind_attachments_helper(client: MagicMock) -> None:
    client._attachments_from_paths = (
        lambda paths=None, existing=None: JMAPClient._attachments_from_paths(
            client, paths, existing
        )
    )


def _draft_client() -> MagicMock:
    client = MagicMock(spec=JMAPClient)
    client.session = MagicMock(account_id="acct")
    client.get_mailbox_id = AsyncMock(return_value="drafts-id")
    client.upload_blob = AsyncMock(return_value={
        "blobId": "blob-1", "type": "text/plain", "size": 5,
    })
    _bind_attachments_helper(client)
    client._call = AsyncMock(return_value=[
        ["Email/set", {"created": {"draft": {"id": "d1"}}}, "0"],
    ])
    return client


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


def _sendable_client() -> MagicMock:
    client = _client()
    client.create_draft = AsyncMock(return_value="draft-1")
    client.get_mailbox_id = AsyncMock(side_effect=lambda role: f"mb-{role}")
    client.upload_blob = AsyncMock(return_value={
        "blobId": "blob-1", "type": "text/plain", "size": 5,
    })
    _bind_attachments_helper(client)
    return client


# ---------------------------------------------------------------------------
# _attachments_from_paths — the shared helper
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_attachments_from_paths_uploads_and_names(tmp_path):
    src = tmp_path / "note.txt"
    src.write_bytes(b"hello")
    client = _draft_client()
    resolved = await JMAPClient._attachments_from_paths(client, [str(src)])
    client.upload_blob.assert_awaited_once()
    assert client.upload_blob.await_args.kwargs["content_type"] == "text/plain"
    assert resolved == [{
        "blobId": "blob-1",
        "type": "text/plain",
        "name": "note.txt",
        "size": 5,
        "disposition": "attachment",
    }]


@pytest.mark.asyncio
async def test_attachments_from_paths_merges_existing_blobs(tmp_path):
    src = tmp_path / "extra.bin"
    src.write_bytes(b"xx")
    client = _draft_client()
    client.upload_blob = AsyncMock(return_value={
        "blobId": "blob-2", "type": "application/octet-stream", "size": 2,
    })
    existing = [{"blobId": "blob-0", "type": "text/plain", "name": "old.txt"}]
    resolved = await JMAPClient._attachments_from_paths(
        client, [str(src)], existing,
    )
    assert [a["blobId"] for a in resolved] == ["blob-0", "blob-2"]


@pytest.mark.asyncio
async def test_attachments_from_paths_missing_file_is_loud(tmp_path):
    client = _draft_client()
    missing = tmp_path / "no-such.pdf"
    with pytest.raises(FileNotFoundError):
        await JMAPClient._attachments_from_paths(client, [str(missing)])
    client.upload_blob.assert_not_awaited()


@pytest.mark.asyncio
async def test_attachments_from_paths_none_or_empty_is_noop():
    client = _draft_client()
    assert await JMAPClient._attachments_from_paths(client, None) == []
    assert await JMAPClient._attachments_from_paths(client, []) == []
    client.upload_blob.assert_not_awaited()


@pytest.mark.asyncio
async def test_attachments_from_paths_expands_user(tmp_path, monkeypatch):
    src = tmp_path / "home-file.txt"
    src.write_bytes(b"hi")
    monkeypatch.setenv("HOME", str(tmp_path))
    client = _draft_client()
    resolved = await JMAPClient._attachments_from_paths(
        client, ["~/home-file.txt"],
    )
    assert resolved[0]["name"] == "home-file.txt"
    client.upload_blob.assert_awaited_once()


# ---------------------------------------------------------------------------
# create_draft
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_create_draft_attaches_uploaded_paths(tmp_path):
    src = tmp_path / "note.txt"
    src.write_bytes(b"hello")
    client = _draft_client()
    draft_id = await JMAPClient.create_draft(
        client, to=[{"email": "x@y.com"}], subject="s", body="b",
        attachment_paths=[str(src)],
    )
    assert draft_id == "d1"
    email_obj = client._call.await_args.args[0][0][1]["create"]["draft"]
    assert email_obj["attachments"] == [{
        "blobId": "blob-1",
        "type": "text/plain",
        "name": "note.txt",
        "disposition": "attachment",
        "size": 5,
    }]


@pytest.mark.asyncio
async def test_create_draft_missing_file_does_not_create(tmp_path):
    client = _draft_client()
    with pytest.raises(FileNotFoundError):
        await JMAPClient.create_draft(
            client, to=[{"email": "x@y.com"}], subject="s", body="b",
            attachment_paths=[str(tmp_path / "missing.pdf")],
        )
    client._call.assert_not_awaited()
    client.upload_blob.assert_not_awaited()


# ---------------------------------------------------------------------------
# send_email still uses the helper (no duplicate uploader)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_send_email_uploads_paths_then_create_draft(tmp_path):
    src = tmp_path / "note.txt"
    src.write_bytes(b"hello")
    client = _sendable_client()
    await JMAPClient.send_email(
        client, to=[{"email": "x@y.com"}], subject="s", body="b",
        attachment_paths=[str(src)],
    )
    client.upload_blob.assert_awaited_once()
    atts = client.create_draft.await_args.kwargs["attachments"]
    assert atts[0]["blobId"] == "blob-1"
    assert atts[0]["name"] == "note.txt"


# ---------------------------------------------------------------------------
# reply_to — thread headers + attachment_paths forwarded
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_reply_draft_forwards_attachment_paths_and_keeps_thread():
    client = _replyable_client(_email(to=["assistant@example.com"]))
    result = await JMAPClient.reply_to(
        client, "orig-1", "body", send=False,
        attachment_paths=["/tmp/a.pdf"],
    )
    assert result["status"] == "draft"
    kw = client.create_draft.await_args.kwargs
    assert kw["attachment_paths"] == ["/tmp/a.pdf"]
    assert kw["in_reply_to"] == "<m1>"
    assert kw["references"] == ["<m1>"]
    client.send_email.assert_not_awaited()


@pytest.mark.asyncio
async def test_reply_send_forwards_attachment_paths():
    client = _replyable_client(_email(to=["assistant@example.com"]))
    result = await JMAPClient.reply_to(
        client, "orig-1", "body", send=True,
        attachment_paths=["/tmp/a.pdf", "/tmp/b.txt"],
    )
    assert result["status"] == "sent"
    kw = client.send_email.await_args.kwargs
    assert kw["attachment_paths"] == ["/tmp/a.pdf", "/tmp/b.txt"]
    assert kw["in_reply_to"] == "<m1>"
    assert kw["references"] == ["<m1>"]
    client.create_draft.assert_not_awaited()

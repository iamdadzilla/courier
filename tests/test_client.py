"""Tests for courier.client — synchronous library mode (v0.5.4)."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from courier import Client, Email
from courier.client import _to_client_email
from courier.jmap import Email as _JMAPEmail
from tests.conftest import make_email


@pytest.fixture
def config_file(tmp_path) -> Path:
    """Single-account config JSON the Client can load."""
    db = tmp_path / "courier.db"
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({
        "accounts": {
            "fastmail": {
                "provider": "fastmail",
                "api_token": "fake-token",
                "app_password": "fake-password",
                "jmap_url": "https://api.fastmail.com/jmap/session",
                "caldav_url": "",
                "username": "test@example.com",
                "timezone": "America/Chicago",
            }
        },
        "db_path": str(db),
        "default_account": "",
        "delegate_accounts": [],
    }))
    return cfg


def _make_fake_jmap(
    emails: list[_JMAPEmail] | None = None,
    sent_emails: list[_JMAPEmail] | None = None,
    mailboxes: list[dict] | None = None,
    account_id: str = "test-account",
    inbox_id: str = "inbox-id",
) -> MagicMock:
    """Build a MagicMock JMAPClient that satisfies the Client surface."""
    fake = MagicMock()
    fake.session = MagicMock()
    fake.session.account_id = account_id
    fake.get_mailbox_id = AsyncMock(return_value=inbox_id)
    fake.get_mailboxes = AsyncMock(return_value=mailboxes or [
        {"id": "inbox-id", "name": "Inbox"},
        {"id": "archive-id", "name": "Archive"},
    ])
    fake.list_emails = AsyncMock(return_value=emails or [])
    fake.list_sent = AsyncMock(return_value=sent_emails or [])
    fake.archive = AsyncMock()
    fake.mark_read = AsyncMock()
    fake.set_mailbox_memberships = AsyncMock(
        return_value={"updated": 0, "labels": []}
    )
    fake.close = AsyncMock()
    return fake


# ── Email conversion ─────────────────────────────────────────────────


class TestEmailConversion:
    def test_basic_conversion(self):
        e = make_email(
            id="m1",
            from_address="alice@example.com",
            subject="Test",
            body_text="Hello world",
            mailbox_ids=["inbox-id"],
            is_unread=True,
            has_calendar_invite=False,
        )
        c = _to_client_email(e, {"inbox-id": "Inbox"})
        assert c.id == "m1"
        assert c.thread_id == "thread-001"
        assert c.from_address == "alice@example.com"
        assert c.subject == "Test"
        assert c.body_snippet == "Hello world"
        assert c.received_at == "2026-04-13T12:00:00Z"
        assert c.is_read is False
        assert c.labels == ["Inbox"]
        assert c.has_ics is False
        assert c.classification == "unknown"
        assert c.confidence == 0.0
        assert c.to == ["bob@example.com"]
        assert c.cc == []
        assert c.bcc == []
        assert c.list_unsubscribe is None
        assert c.list_unsubscribe_post is None

    def test_conversion_copies_cc_and_bcc(self):
        e = make_email(cc=["carol@example.com"], bcc=["erin@example.com"])
        c = _to_client_email(e, {"inbox-id": "Inbox"})
        assert c.cc == ["carol@example.com"]
        assert c.bcc == ["erin@example.com"]

    def test_conversion_copies_unsubscribe_headers(self):
        e = make_email(
            list_unsubscribe="<https://example.com/unsub>, <mailto:leave@example.com>",
            list_unsubscribe_post="List-Unsubscribe=One-Click",
        )
        c = _to_client_email(e, {"inbox-id": "Inbox"})
        assert c.list_unsubscribe == (
            "<https://example.com/unsub>, <mailto:leave@example.com>"
        )
        assert c.list_unsubscribe_post == "List-Unsubscribe=One-Click"

    def test_body_snippet_truncated_at_500(self):
        e = make_email(body_text="x" * 1000)
        c = _to_client_email(e, {})
        assert len(c.body_snippet) == 500
        assert c.body_snippet == "x" * 500

    def test_unknown_mailbox_id_falls_back_to_id(self):
        e = make_email(mailbox_ids=["unknown-id"])
        c = _to_client_email(e, {})
        assert c.labels == ["unknown-id"]

    def test_has_ics_from_calendar_invite(self):
        e = make_email(has_calendar_invite=True)
        c = _to_client_email(e, {})
        assert c.has_ics is True

    def test_is_read_inverts_is_unread(self):
        seen = make_email(is_unread=False)
        unseen = make_email(is_unread=True)
        assert _to_client_email(seen, {}).is_read is True
        assert _to_client_email(unseen, {}).is_read is False


# ── Construction & account resolution ────────────────────────────────


class TestClientInit:
    def test_init_default_account(self, config_file):
        c = Client(config_path=config_file)
        try:
            assert c._account.account_id == "fastmail"
            assert c._account.username == "test@example.com"
        finally:
            c.close()

    def test_init_named_account(self, config_file):
        c = Client(config_path=config_file, account="fastmail")
        try:
            assert c._account.account_id == "fastmail"
        finally:
            c.close()

    def test_init_unknown_account_raises_when_ambiguous(self, tmp_path):
        # CourierConfig.get_account falls back to the only account when
        # there's just one, so to exercise the ValueError path we need
        # at least two accounts and an unknown lookup.
        cfg = tmp_path / "config.json"
        cfg.write_text(json.dumps({
            "accounts": {
                "fastmail": {
                    "provider": "fastmail",
                    "api_token": "t1",
                    "app_password": "p1",
                    "username": "a@example.com",
                },
                "other": {
                    "provider": "fastmail",
                    "api_token": "t2",
                    "app_password": "p2",
                    "username": "b@example.com",
                },
            },
            "db_path": str(tmp_path / "courier.db"),
            "default_account": "",
            "delegate_accounts": [],
        }))
        with pytest.raises(ValueError):
            Client(config_path=cfg, account="missing")


# ── status() ──────────────────────────────────────────────────────────


class TestStatus:
    def test_status_succeeds_when_jmap_reachable(self, config_file):
        c = Client(config_path=config_file)
        try:
            c._jmap = _make_fake_jmap()  # bypass real connect
            s = c.status()
            assert s == {
                "account": "fastmail",
                "trust_level": "manage",
                "jmap_connected": True,
                "caldav_connected": True,
            }
        finally:
            c.close()

    def test_status_swallows_jmap_failure(self, config_file, monkeypatch):
        c = Client(config_path=config_file)
        try:
            class BadJMAP:
                def __init__(self, _account):
                    pass

                async def connect(self):
                    raise RuntimeError("network down")

            from courier import client as client_mod
            monkeypatch.setattr(client_mod, "JMAPClient", BadJMAP)
            s = c.status()
            assert s["jmap_connected"] is False
            # caldav_connected is configured-only — still True.
            assert s["caldav_connected"] is True
        finally:
            c.close()

    def test_status_caldav_false_when_no_app_password(self, tmp_path):
        cfg = tmp_path / "config.json"
        cfg.write_text(json.dumps({
            "accounts": {
                "fastmail": {
                    "provider": "fastmail",
                    "api_token": "fake-token",
                    "app_password": "",
                    "username": "x@example.com",
                }
            },
            "db_path": str(tmp_path / "courier.db"),
            "default_account": "",
            "delegate_accounts": [],
        }))
        c = Client(config_path=cfg)
        try:
            c._jmap = _make_fake_jmap()
            s = c.status()
            assert s["caldav_connected"] is False
        finally:
            c.close()


# ── Read methods ──────────────────────────────────────────────────────


class TestEmailReads:
    def test_email_inbox_returns_converted_emails(self, config_file):
        c = Client(config_path=config_file)
        try:
            fake = _make_fake_jmap(emails=[
                make_email(id="m1", body_text="Hi", mailbox_ids=["inbox-id"]),
                make_email(id="m2", body_text="Bye", mailbox_ids=["inbox-id"]),
            ])
            c._jmap = fake
            result = c.email_inbox(limit=10)
            assert len(result) == 2
            assert all(isinstance(r, Email) for r in result)
            assert [r.id for r in result] == ["m1", "m2"]
            assert result[0].labels == ["Inbox"]
            fake.list_emails.assert_awaited_with(mailbox_id="inbox-id", limit=10)

        finally:
            c.close()

    def test_email_sent_since(self, config_file):
        c = Client(config_path=config_file)
        try:
            fake = _make_fake_jmap(sent_emails=[
                make_email(id="s1", date="2026-04-13T12:00:00Z"),
            ])
            c._jmap = fake
            result = c.email_sent_since("2026-04-01T00:00:00Z", limit=50)
            assert len(result) == 1
            assert result[0].id == "s1"
            fake.list_sent.assert_awaited_with(
                after="2026-04-01T00:00:00Z", limit=50,
            )
        finally:
            c.close()


# ── email_new() and watermarks ────────────────────────────────────────


class TestEmailNew:
    def test_first_call_returns_all_and_sets_watermark(self, config_file):
        c = Client(config_path=config_file)
        try:
            emails = [
                make_email(id="m1", date="2026-04-13T10:00:00Z",
                           mailbox_ids=["inbox-id"]),
                make_email(id="m2", date="2026-04-13T12:00:00Z",
                           mailbox_ids=["inbox-id"]),
            ]
            c._jmap = _make_fake_jmap(emails=emails, account_id="acct")
            result = c.email_new(limit=50)
            assert len(result) == 2
            wm = c._state.get_watermark("acct", "inbox-id")
            assert wm is not None
            assert wm.last_seen_date == "2026-04-13T12:00:00Z"
            assert wm.last_seen_email_id == "m2"
        finally:
            c.close()

    def test_subsequent_call_filters_by_watermark(self, config_file):
        c = Client(config_path=config_file)
        try:
            c._state.set_watermark(
                "acct", "inbox-id", "2026-04-13T12:00:00Z", "m2",
            )
            emails = [
                make_email(id="m1", date="2026-04-13T10:00:00Z",
                           mailbox_ids=["inbox-id"]),
                make_email(id="m2", date="2026-04-13T12:00:00Z",
                           mailbox_ids=["inbox-id"]),
                make_email(id="m3", date="2026-04-13T14:00:00Z",
                           mailbox_ids=["inbox-id"]),
            ]
            c._jmap = _make_fake_jmap(emails=emails, account_id="acct")
            result = c.email_new()
            assert [r.id for r in result] == ["m3"]
            wm = c._state.get_watermark("acct", "inbox-id")
            assert wm.last_seen_email_id == "m3"
        finally:
            c.close()

    def test_no_new_emails_leaves_watermark_unchanged(self, config_file):
        c = Client(config_path=config_file)
        try:
            c._state.set_watermark(
                "acct", "inbox-id", "2026-04-13T12:00:00Z", "m2",
            )
            emails = [
                make_email(id="m2", date="2026-04-13T12:00:00Z",
                           mailbox_ids=["inbox-id"]),
            ]
            c._jmap = _make_fake_jmap(emails=emails, account_id="acct")
            result = c.email_new()
            assert result == []
            wm = c._state.get_watermark("acct", "inbox-id")
            assert wm.last_seen_email_id == "m2"
        finally:
            c.close()


# ── Mutations pass through to the JMAP client ─────────────────────────


class TestEmailMutations:
    def test_email_label_passes_through(self, config_file):
        c = Client(config_path=config_file)
        try:
            fake = _make_fake_jmap()
            c._jmap = fake
            c.email_label(["m1", "m2"], ["auto-filed"], add=True)
            fake.set_mailbox_memberships.assert_awaited_once_with(
                ["m1", "m2"], ["auto-filed"], add=True,
            )
        finally:
            c.close()

    def test_email_label_remove(self, config_file):
        c = Client(config_path=config_file)
        try:
            fake = _make_fake_jmap()
            c._jmap = fake
            c.email_label(["m1"], ["auto-filed"], add=False)
            fake.set_mailbox_memberships.assert_awaited_once_with(
                ["m1"], ["auto-filed"], add=False,
            )
        finally:
            c.close()

    def test_email_archive_passes_through(self, config_file):
        c = Client(config_path=config_file)
        try:
            fake = _make_fake_jmap()
            c._jmap = fake
            c.email_archive(["m1", "m2"])
            fake.archive.assert_awaited_once_with(["m1", "m2"], label_names=None)
        finally:
            c.close()

    def test_email_archive_with_labels_passes_through(self, config_file):
        c = Client(config_path=config_file)
        try:
            fake = _make_fake_jmap()
            c._jmap = fake
            c.email_archive(["m1"], labels=["auto-filed"])
            fake.archive.assert_awaited_once_with(
                ["m1"], label_names=["auto-filed"]
            )
        finally:
            c.close()

    def test_email_mark_read_passes_through(self, config_file):
        c = Client(config_path=config_file)
        try:
            fake = _make_fake_jmap()
            c._jmap = fake
            c.email_mark_read(["m1"])
            fake.mark_read.assert_awaited_once_with(["m1"])
        finally:
            c.close()


# ── Lifecycle ─────────────────────────────────────────────────────────


class TestLifecycle:
    def test_close_is_idempotent(self, config_file):
        c = Client(config_path=config_file)
        c.close()
        c.close()  # second call no-ops

    def test_method_after_close_raises(self, config_file):
        c = Client(config_path=config_file)
        c.close()
        with pytest.raises(RuntimeError, match="closed"):
            c.email_inbox()

    def test_context_manager(self, config_file):
        with Client(config_path=config_file) as c:
            c._jmap = _make_fake_jmap()
            c.email_archive(["m1"])
        with pytest.raises(RuntimeError):
            c.email_inbox()

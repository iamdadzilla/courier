"""v0.9.5 regression suite (state layer) — consumer-scoped watermarks (#87).

The October/November failure: triage's :00/:15/:30/:45 `email_new` calls
advanced the one shared watermark, so sweep-mid's :08 call saw 0 while
undecided mail sat in Inbox (caught only by the email_inbox fallback).
Watermarks are now keyed (account_id, mailbox_id, consumer); pre-0.9.5
rows migrate to consumer='default'.
"""
from __future__ import annotations

import sqlite3

from courier.state import StateStore


def _fresh(tmp_path):
    return StateStore(tmp_path / "state.db")


# ── scoping ──────────────────────────────────────────────────────────


def test_consumers_do_not_share_watermarks(tmp_path):
    """The #87 core: one consumer's advance never hides mail from another."""
    s = _fresh(tmp_path)
    s.set_watermark("acct", "inbox", "2026-11-02T14:30:00Z", "e-1", consumer="triage")

    assert s.get_watermark("acct", "inbox", "triage").last_seen_date == "2026-11-02T14:30:00Z"
    # sweep-mid has never checked — it must see NO watermark, not triage's.
    assert s.get_watermark("acct", "inbox", "sweep-mid") is None
    assert s.get_watermark("acct", "inbox") is None  # default consumer too

    s.set_watermark("acct", "inbox", "2026-11-02T15:08:00Z", "e-2", consumer="sweep-mid")
    # Independent rows, independent advancement.
    assert s.get_watermark("acct", "inbox", "triage").last_seen_email_id == "e-1"
    assert s.get_watermark("acct", "inbox", "sweep-mid").last_seen_email_id == "e-2"


def test_default_consumer_is_the_implicit_one(tmp_path):
    s = _fresh(tmp_path)
    s.set_watermark("acct", "inbox", "2026-11-02T10:00:00Z", "e-9")
    wm = s.get_watermark("acct", "inbox")
    assert wm.consumer == "default"
    assert wm.last_seen_email_id == "e-9"


def test_list_watermarks_labels_every_row(tmp_path):
    s = _fresh(tmp_path)
    s.set_watermark("acct", "inbox", "2026-11-02T10:00:00Z", "a", consumer="triage")
    s.set_watermark("acct", "inbox", "2026-11-02T11:00:00Z", "b", consumer="sweep-mid")
    s.set_watermark("acct", "inbox", "2026-11-02T12:00:00Z", "c")
    rows = s.list_watermarks("acct")
    assert [(w.consumer, w.last_seen_email_id) for w in rows] == [
        ("default", "c"), ("sweep-mid", "b"), ("triage", "a"),
    ]


# ── migration from the pre-0.9.5 schema ──────────────────────────────

OLD_SCHEMA = """
    CREATE TABLE watermarks (
        account_id TEXT NOT NULL,
        mailbox_id TEXT NOT NULL,
        last_seen_date TEXT NOT NULL,
        last_seen_email_id TEXT NOT NULL DEFAULT '',
        updated_at TEXT NOT NULL,
        PRIMARY KEY (account_id, mailbox_id)
    );
"""


def test_migration_preserves_old_rows_as_default_consumer(tmp_path):
    """A DT-shaped database (two-column key, a live triage watermark)
    upgrades in place: the row survives as consumer='default'."""
    db = tmp_path / "state.db"
    conn = sqlite3.connect(db)
    conn.executescript(OLD_SCHEMA)
    conn.execute(
        "INSERT INTO watermarks VALUES (?, ?, ?, ?, ?)",
        ("u5fbe4046", "P-F", "2026-11-02T18:53:02Z", "Stlikq7gGQB7", "2026-11-02T19:00:07Z"),
    )
    conn.commit()
    conn.close()

    s = StateStore(db)
    wm = s.get_watermark("u5fbe4046", "P-F")  # default consumer
    assert wm is not None
    assert wm.consumer == "default"
    assert wm.last_seen_email_id == "Stlikq7gGQB7"
    assert wm.last_seen_date == "2026-11-02T18:53:02Z"
    # Scoped consumers start fresh on the migrated database.
    assert s.get_watermark("u5fbe4046", "P-F", "sweep-mid") is None
    # And the rebuilt table accepts scoped writes.
    s.set_watermark("u5fbe4046", "P-F", "2026-11-02T19:08:00Z", "x", consumer="sweep-mid")
    assert len(s.list_watermarks("u5fbe4046")) == 2


def test_migration_is_idempotent(tmp_path):
    db = tmp_path / "state.db"
    s1 = StateStore(db)
    s1.set_watermark("a", "m", "2026-11-02T10:00:00Z", "e", consumer="triage")
    # Re-opening (fresh StateStore) must not rebuild or lose rows.
    s2 = StateStore(db)
    assert s2.get_watermark("a", "m", "triage").last_seen_email_id == "e"

"""v0.9.3 regression suite (cal layer) — iTIP on the full event lifecycle.

Closes #78/#81: updates and deletes must notify attendees. The October
incident: Jim moved a 1:1 with an accepted attendee; nothing was sent, the
attendee's calendar kept the old time, and the workaround (new event + bare
delete) left him with two stale entries and no CANCEL.
"""
from __future__ import annotations

from unittest.mock import MagicMock

import pytest
import vobject

from courier.cal import CalDAVClient
from courier.config import AccountConfig


def _account() -> AccountConfig:
    return AccountConfig(
        account_id="t", provider="fastmail", api_token="x",
        app_password="x", username="jim@example.com",
    )


BASE_ICAL = (
    "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\n"
    "UID:evt-78\r\n"
    "SUMMARY:1:1 Rob\r\n"
    "DTSTART:20261103T180000Z\r\n"
    "DTEND:20261103T183000Z\r\n"
    "DTSTAMP:20261001T000000Z\r\n"
    "ORGANIZER:mailto:jim@example.com\r\n"
    "ATTENDEE;RSVP=TRUE;PARTSTAT=ACCEPTED:mailto:rob@example.com\r\n"
    "ATTENDEE;RSVP=TRUE:mailto:lee@example.com\r\n"
    "SEQUENCE:2\r\n"
    "END:VEVENT\r\nEND:VCALENDAR"
)

NO_SEQ_ICAL = BASE_ICAL.replace("SEQUENCE:2\r\n", "").replace(
    "DTSTAMP:20261001T000000Z\r\n", ""
)


# ── _bump_sequence_and_dtstamp ───────────────────────────────────────


def test_bump_increments_existing_sequence_and_dtstamp():
    out = CalDAVClient._bump_sequence_and_dtstamp(BASE_ICAL, now_iso="20261102T120000Z")
    assert "SEQUENCE:3" in out
    assert "SEQUENCE:2" not in out
    assert "DTSTAMP:20261102T120000Z" in out
    assert "DTSTAMP:20261001T000000Z" not in out
    # Everything else is untouched.
    assert "SUMMARY:1:1 Rob" in out
    assert out.count("ATTENDEE") == 2


def test_bump_inserts_when_absent():
    """RFC 5545 §3.8.7.4: absent SEQUENCE means 0 — first bump writes 1."""
    out = CalDAVClient._bump_sequence_and_dtstamp(NO_SEQ_ICAL, now_iso="20261102T120000Z")
    assert "SEQUENCE:1" in out
    assert "DTSTAMP:20261102T120000Z" in out
    # Inserted inside the VEVENT, before its END line.
    assert out.index("SEQUENCE:1") < out.index("END:VEVENT")


# ── _build_itip_cancel ───────────────────────────────────────────────


def test_cancel_all_attendees_default():
    out = CalDAVClient._build_itip_cancel(
        BASE_ICAL, organizer_email="jim@example.com", now_iso="20261102T120000Z",
    )
    assert "METHOD:CANCEL" in out
    assert "STATUS:CANCELLED" in out
    assert "SEQUENCE:3" in out  # source 2, cancel supersedes
    assert "mailto:rob@example.com" in out
    assert "mailto:lee@example.com" in out
    assert "UID:evt-78" in out


def test_cancel_subset_filters_and_synthesizes():
    out = CalDAVClient._build_itip_cancel(
        BASE_ICAL, organizer_email="jim@example.com",
        attendees=["lee@example.com", "gone@example.com"],
    )
    # Kept: lee's original line (with its params). Dropped: rob.
    assert "mailto:lee@example.com" in out
    assert "rob@example.com" not in out
    # gone@ has no line in the source — synthesized, because the caller
    # (the update orchestrator) knows who was invited.
    assert "ATTENDEE:mailto:gone@example.com" in out


def test_cancel_requires_uid_and_recipients():
    with pytest.raises(ValueError, match="UID"):
        CalDAVClient._build_itip_cancel(
            "BEGIN:VEVENT\r\nSUMMARY:x\r\nEND:VEVENT", organizer_email="j@x.com",
        )
    with pytest.raises(ValueError, match="No attendees"):
        CalDAVClient._build_itip_cancel(
            "BEGIN:VEVENT\r\nUID:u\r\nEND:VEVENT", organizer_email="j@x.com",
        )


# ── update_event auto-bumps SEQUENCE for organizer-owned changes ─────


def _client_with_event(ical: str) -> tuple[CalDAVClient, dict]:
    c = CalDAVClient(_account())
    saved = {}
    event = MagicMock()
    event.data = ical

    def save():
        saved["ical"] = event.data

    event.save = save
    cal = MagicMock()
    cal.courier_name = "Hi-Team"

    def event_by_uid(uid):
        refetched = MagicMock()
        refetched.data = saved.get("ical", ical)
        refetched.url = "https://example/e"
        refetched.vobject_instance = vobject.readOne(saved.get("ical", ical))
        return refetched

    cal.event_by_uid = event_by_uid
    c._find_event_by_uid = lambda uid: (cal, event)
    return c, saved


def test_update_bumps_sequence_when_organizer_with_attendees():
    c, saved = _client_with_event(BASE_ICAL)
    c.update_event("evt-78", summary="1:1 Rob — moved to 11am")
    assert "SEQUENCE:3" in saved["ical"]


def test_update_no_bump_when_not_organizer():
    ical = BASE_ICAL.replace(
        "ORGANIZER:mailto:jim@example.com", "ORGANIZER:mailto:boss@example.com",
    )
    c, saved = _client_with_event(ical)
    c.update_event("evt-78", summary="renamed")
    assert "SEQUENCE:2" in saved["ical"]  # unchanged


def test_update_no_bump_without_attendees():
    ical = (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\n"
        "UID:solo-1\r\nSUMMARY:Focus block\r\n"
        "DTSTART:20261103T180000Z\r\nDTEND:20261103T190000Z\r\n"
        "END:VEVENT\r\nEND:VCALENDAR"
    )
    c, saved = _client_with_event(ical)
    c.update_event("solo-1", summary="Deep work")
    assert "SEQUENCE" not in saved["ical"]


def test_update_no_bump_for_show_as_only():
    """TRANSP is local display, not a scheduling change — no new SEQUENCE."""
    ical = BASE_ICAL.replace("SEQUENCE:2\r\n", "SEQUENCE:2\r\nTRANSP:OPAQUE\r\n")
    c, saved = _client_with_event(ical)
    c.update_event("evt-78", show_as="free")
    assert "SEQUENCE:2" in saved["ical"]

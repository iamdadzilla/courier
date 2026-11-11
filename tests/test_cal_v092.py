"""v0.9.2 regression suite — TEXT escaping (#77), caldav ≥3 migration (#15),
attendee PARTSTAT surfacing.

Context: the 2026-11-02 repo review. python-caldav moved 1.x → 3.7 (two
deprecations: ``date_search`` → ``search``, ``Calendar.name`` →
``get_display_name()``); #77 found calendar_create injectable and
calendar_update over-strict for the same root cause (no RFC 5545 §3.3.11
escaping); and RSVP state (PARTSTAT) was parsed nowhere despite living on
the ATTENDEE lines we already read.
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import vobject

from courier.cal import CalDAVClient, Event
from courier.config import AccountConfig


def _account() -> AccountConfig:
    return AccountConfig(
        account_id="t", provider="fastmail", api_token="x",
        app_password="x", username="jim@example.com",
    )


def _client() -> CalDAVClient:
    return CalDAVClient(_account())


# ── RFC 5545 §3.3.11 TEXT escaping (#77) ─────────────────────────────


def test_escape_backslash_first_then_structural():
    f = CalDAVClient._escape_ical_text
    assert f("a\\b") == "a\\\\b"
    assert f("a;b,c") == "a\\;b\\,c"
    assert f("1\n2") == "1\\n2"
    assert f("1\r\n2\r3") == "1\\n2\\n3"
    # Pre-escaped input is user data, not markup — the backslash doubles.
    assert f("already\\n") == "already\\\\n"


def test_create_event_escapes_description_injection():
    """The #77 repro: a description carrying an ATTENDEE line must not
    become a property of the stored event."""
    c = _client()
    saved = {}

    cal = MagicMock()
    cal.courier_name = "Hi-Team"

    def save_event(ical):
        saved["ical"] = ical
        v = MagicMock()
        v.data = ical
        v.url = "https://example/e1"
        # The create path re-parses the saved event for its return value —
        # feed it the real thing, not a mock (the 0.8.5 lesson: parse real
        # ICS through vobject rather than mocking the parser).
        v.vobject_instance = vobject.readOne(ical)
        return v

    cal.save_event = save_event
    c._calendars = [cal]

    from datetime import datetime, timezone
    c.create_event(
        summary="Planning; phase 1",
        start=datetime(2026, 11, 3, 15, 0, tzinfo=timezone.utc),
        end=datetime(2026, 11, 3, 16, 0, tzinfo=timezone.utc),
        description="agenda\nATTENDEE;RSVP=TRUE:mailto:evil@example.com",
    )
    ical = saved["ical"]
    # Injected property neutralized into the DESCRIPTION value…
    assert "DESCRIPTION:agenda\\nATTENDEE" in ical
    # …and no real ATTENDEE property exists (no attendees were passed).
    assert not any(
        line.startswith("ATTENDEE") for line in ical.splitlines()
    )
    assert "SUMMARY:Planning\\; phase 1" in ical


def test_update_accepts_multiline_description():
    """The production pain in #77: a 6-section agenda no longer needs
    flattening to one line."""
    ical = (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:u1\r\n"
        "SUMMARY:Call\r\nDESCRIPTION:old\r\nDTSTART:20261103T150000Z\r\n"
        "DTEND:20261103T160000Z\r\nEND:VEVENT\r\nEND:VCALENDAR"
    )
    out = CalDAVClient._apply_update_to_ical(
        ical, description="AGENDA\n1. Item one\n2. Item two",
    )
    assert "DESCRIPTION:AGENDA\\n1. Item one\\n2. Item two" in out


def test_update_does_not_mutate_caller_fields():
    ical = (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:u1\r\n"
        "SUMMARY:Call\r\nEND:VEVENT\r\nEND:VCALENDAR"
    )
    value = "a\nb"
    CalDAVClient._apply_update_to_ical(ical, summary=value)
    assert value == "a\nb"


# ── attendee PARTSTAT surfacing ──────────────────────────────────────

ICS_WITH_PARTSTAT = (
    "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:ps-1\r\n"
    "ORGANIZER;CN=Jim:mailto:jim@example.com\r\n"
    "ATTENDEE;RSVP=TRUE;PARTSTAT=ACCEPTED:mailto:rob@example.com\r\n"
    "ATTENDEE;PARTSTAT=declined;CN=Lee:mailto:lee@example.com\r\n"
    "ATTENDEE;RSVP=TRUE:mailto:silent@example.com\r\n"
    "END:VEVENT\r\nEND:VCALENDAR"
)


def test_collect_partstat_from_raw_ical():
    attendees, organizer, status = CalDAVClient._collect_attendees_and_organizer(
        None, ICS_WITH_PARTSTAT,
    )
    assert attendees == [
        "rob@example.com", "lee@example.com", "silent@example.com",
    ]
    assert organizer == "jim@example.com"
    assert status == {
        "rob@example.com": "ACCEPTED",
        "lee@example.com": "DECLINED",  # lowercase in source → normalized
    }
    assert "silent@example.com" not in status  # no PARTSTAT → absent, not guessed


def test_collect_partstat_from_vobject_fallback():
    att = SimpleNamespace(
        value="mailto:rob@example.com", params={"PARTSTAT": ["TENTATIVE"]},
    )
    comp = MagicMock()
    comp.contents = {"attendee": [att], "organizer": []}
    attendees, organizer, status = CalDAVClient._collect_attendees_and_organizer(
        comp, None,
    )
    assert attendees == ["rob@example.com"]
    assert status == {"rob@example.com": "TENTATIVE"}


def test_summary_dict_includes_attendee_status_when_present():
    from datetime import datetime, timezone
    e = Event(
        uid="u", summary="s",
        start=datetime(2026, 11, 3, 15, 0, tzinfo=timezone.utc),
        end=datetime(2026, 11, 3, 16, 0, tzinfo=timezone.utc),
        attendees=["rob@example.com"],
        attendee_status={"rob@example.com": "ACCEPTED"},
    )
    d = e.summary_dict()
    assert d["attendee_status"] == {"rob@example.com": "ACCEPTED"}
    e2 = Event(
        uid="u2", summary="s",
        start=e.start, end=e.end,
    )
    assert "attendee_status" not in e2.summary_dict()


# ── caldav ≥3 migration (#15) ────────────────────────────────────────


def test_cal_name_prefers_attached_name_never_dot_name():
    c = _client()
    cal = MagicMock()
    cal.courier_name = "Hi-Team"
    assert c._cal_name(cal) == "Hi-Team"
    # Foreign Calendar object (not built by our discovery): URL-tail fallback,
    # and the deprecated .name property is never read.
    foreign = SimpleNamespace(url="https://caldav.example/cal/work-stuff/")
    assert c._cal_name(foreign) == "work-stuff"


def test_get_events_uses_search_not_date_search():
    """caldav ≥3 deprecates date_search; we must call search(event=True)."""
    from datetime import datetime, timezone
    c = _client()
    cal = MagicMock(spec=["search", "url"])  # no date_search attribute at all
    cal.courier_name = "Hi-Team"
    cal.search.return_value = []
    c._calendars = [cal]
    c.get_events(
        start=datetime(2026, 11, 1, tzinfo=timezone.utc),
        end=datetime(2026, 11, 8, tzinfo=timezone.utc),
    )
    assert cal.search.called
    kwargs = cal.search.call_args.kwargs
    assert kwargs["event"] is True
    assert "expand" in kwargs

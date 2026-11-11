"""v0.8.5 regression suite — multi-attendee / organizer parse.

vobject exposes ``comp.attendee`` as the *first* ContentLine only, not a
list. The pre-0.8.5 ``hasattr`` + getattr walk therefore invented
one-person "mystery" meetings (production, Sep 2026). These fixtures pin
the fix: every ATTENDEE line and the ORGANIZER are collected, including
when RFC 5545 folding splits a mailto across physical lines.
"""

from __future__ import annotations

from types import SimpleNamespace

import vobject

from courier.cal import CalDAVClient
from courier.config import AccountConfig

MULTI_ATTENDEE_ICAL = (
    "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\n"
    "UID:multi-1\r\n"
    "SUMMARY:Team standup\r\n"
    "DTSTART:20260910T150000Z\r\n"
    "DTEND:20260910T153000Z\r\n"
    "ORGANIZER;CN=Jim:mailto:jim@example.com\r\n"
    "ATTENDEE;CN=Alice;PARTSTAT=ACCEPTED:mailto:alice@example.com\r\n"
    "ATTENDEE;CN=Bob;PARTSTAT=NEEDS-ACTION:mailto:bob@example.com\r\n"
    "ATTENDEE;CN=Carol;RSVP=TRUE:mailto:carol@example.com\r\n"
    "END:VEVENT\r\nEND:VCALENDAR\r\n"
)

# RFC 5545 §3.1: fold at ~75 octets with CRLF + single space.
FOLDED_ICAL = (
    "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\n"
    "UID:fold-1\r\n"
    "SUMMARY:Folded invite\r\n"
    "DTSTART:20260910T150000Z\r\n"
    "DTEND:20260910T160000Z\r\n"
    "ORGANIZER;CN=Very Long Organizer Name That Will Fold:\r\n"
    " mailto:organizer@example.com\r\n"
    "ATTENDEE;CN=Very Long Attendee Name That Causes Folding;RSVP=TRUE:\r\n"
    " mailto:folded.attendee@example.com\r\n"
    "ATTENDEE:mailto:second@example.com\r\n"
    "END:VEVENT\r\nEND:VCALENDAR\r\n"
)

MAILTO_UPPER_ICAL = (
    "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\n"
    "UID:upper-1\r\n"
    "SUMMARY:Uppercase scheme\r\n"
    "DTSTART:20260910T150000Z\r\n"
    "DTEND:20260910T160000Z\r\n"
    "ORGANIZER:MAILTO:org@example.com\r\n"
    "ATTENDEE:MAILTO:one@example.com\r\n"
    "ATTENDEE:MAILTO:two@example.com\r\n"
    "END:VEVENT\r\nEND:VCALENDAR\r\n"
)

NO_ATTENDEES_ICAL = (
    "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\n"
    "UID:solo-1\r\n"
    "SUMMARY:Focus time\r\n"
    "DTSTART:20260910T150000Z\r\n"
    "DTEND:20260910T160000Z\r\n"
    "END:VEVENT\r\nEND:VCALENDAR\r\n"
)


def _client() -> CalDAVClient:
    return CalDAVClient(
        AccountConfig(account_id="x", provider="fastmail", api_token="x")
    )


def _fake_vevent(ical: str, include_data: bool = True) -> SimpleNamespace:
    """caldav.Event-shaped wrapper around a vobject-parsed iCal blob."""
    return SimpleNamespace(
        vobject_instance=vobject.readOne(ical),
        data=ical if include_data else None,
        url="https://cal.example.com/event.ics",
    )


class TestVobjectAttendeeQuirk:
    """Pin the upstream API so we don't regress to getattr(comp, 'attendee')."""

    def test_attendee_attr_is_first_contentline_only(self):
        ve = vobject.readOne(MULTI_ATTENDEE_ICAL).vevent
        assert not isinstance(ve.attendee, list)
        assert str(ve.attendee.value) == "mailto:alice@example.com"
        assert len(ve.contents["attendee"]) == 3


class TestParseEventAttendees:
    def test_multi_attendee_and_organizer_from_raw_ical(self):
        event = _client()._parse_event(_fake_vevent(MULTI_ATTENDEE_ICAL), "Work")
        assert event.attendees == [
            "alice@example.com",
            "bob@example.com",
            "carol@example.com",
        ]
        assert event.organizer == "jim@example.com"
        assert event.summary == "Team standup"
        d = event.summary_dict()
        assert d["attendees"] == event.attendees
        assert d["organizer"] == "jim@example.com"

    def test_multi_attendee_via_vobject_contents_when_data_missing(self):
        """caldav Event without ``.data`` still collects every ATTENDEE."""
        event = _client()._parse_event(
            _fake_vevent(MULTI_ATTENDEE_ICAL, include_data=False), "Work"
        )
        assert event.attendees == [
            "alice@example.com",
            "bob@example.com",
            "carol@example.com",
        ]
        assert event.organizer == "jim@example.com"

    def test_folded_attendee_and_organizer_unfolded(self):
        event = _client()._parse_event(_fake_vevent(FOLDED_ICAL), "Work")
        assert event.attendees == [
            "folded.attendee@example.com",
            "second@example.com",
        ]
        assert event.organizer == "organizer@example.com"

    def test_folded_via_vobject_contents(self):
        event = _client()._parse_event(
            _fake_vevent(FOLDED_ICAL, include_data=False), "Work"
        )
        assert event.attendees == [
            "folded.attendee@example.com",
            "second@example.com",
        ]
        assert event.organizer == "organizer@example.com"

    def test_mailto_scheme_case_insensitive(self):
        event = _client()._parse_event(_fake_vevent(MAILTO_UPPER_ICAL), "Work")
        assert event.attendees == ["one@example.com", "two@example.com"]
        assert event.organizer == "org@example.com"

    def test_no_attendees_or_organizer(self):
        event = _client()._parse_event(_fake_vevent(NO_ATTENDEES_ICAL), "Work")
        assert event.attendees == []
        assert event.organizer == ""
        d = event.summary_dict()
        assert "attendees" not in d
        assert "organizer" not in d


class TestExtractOrganizerEmailUnfold:
    def test_folded_organizer(self):
        assert (
            CalDAVClient._extract_organizer_email(FOLDED_ICAL)
            == "organizer@example.com"
        )

    def test_mailto_uppercase(self):
        assert (
            CalDAVClient._extract_organizer_email(MAILTO_UPPER_ICAL)
            == "org@example.com"
        )

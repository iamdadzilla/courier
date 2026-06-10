"""v0.7 regression suite — iTIP REQUEST invitations (closes #48).

Probe finding (2026-06-10, mirrors the v0.5.0 REPLY probe): Fastmail does
NOT auto-send scheduling messages on CalDAV writes. Worse, pre-#48
``create_event`` stored ATTENDEE lines with no ORGANIZER — not even a
valid scheduling object. These tests pin the two fixes: ORGANIZER on
attendee events, and the REQUEST generator.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytest

from courier.cal import CalDAVClient

SOURCE_ICAL = (
    "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\n"
    "UID:evt-1\r\n"
    "SUMMARY:Impact Lab planning\r\n"
    "DTSTART:20260615T150000Z\r\n"
    "DTEND:20260615T160000Z\r\n"
    "LOCATION:Zoom\r\n"
    "ORGANIZER:mailto:jim@hi-team.net\r\n"
    "ATTENDEE;RSVP=TRUE;PARTSTAT=NEEDS-ACTION:mailto:peg@apg.com\r\n"
    "ATTENDEE;RSVP=TRUE;PARTSTAT=NEEDS-ACTION:mailto:amy@apg.com\r\n"
    "SEQUENCE:0\r\n"
    "END:VEVENT\r\nEND:VCALENDAR\r\n"
)


class TestBuildItipRequest:
    def test_full_request_shape(self):
        out = CalDAVClient._build_itip_request(
            SOURCE_ICAL, organizer_email="jim@hi-team.net",
            now_iso="20260610T180000Z",
        )
        assert "METHOD:REQUEST" in out
        assert "UID:evt-1" in out
        assert "ORGANIZER:mailto:jim@hi-team.net" in out
        assert out.count("ATTENDEE") == 2  # ALL attendees carried
        assert "SUMMARY:Impact Lab planning" in out
        assert "DTSTART:20260615T150000Z" in out
        assert "DTEND:20260615T160000Z" in out
        assert "LOCATION:Zoom" in out
        assert "DTSTAMP:20260610T180000Z" in out
        assert out.endswith("END:VCALENDAR\r\n")

    def test_synthesizes_organizer_when_source_lacks_one(self):
        """Pre-#48 events have ATTENDEE but no ORGANIZER."""
        src = SOURCE_ICAL.replace("ORGANIZER:mailto:jim@hi-team.net\r\n", "")
        out = CalDAVClient._build_itip_request(src, organizer_email="jim@hi-team.net")
        assert "ORGANIZER:mailto:jim@hi-team.net" in out

    def test_missing_uid_raises(self):
        src = SOURCE_ICAL.replace("UID:evt-1\r\n", "")
        with pytest.raises(ValueError, match="missing UID"):
            CalDAVClient._build_itip_request(src, organizer_email="x@y.z")

    def test_no_attendees_raises(self):
        src = "\r\n".join(
            line for line in SOURCE_ICAL.split("\r\n")
            if not line.startswith("ATTENDEE")
        )
        with pytest.raises(ValueError, match="no ATTENDEE"):
            CalDAVClient._build_itip_request(src, organizer_email="x@y.z")

    def test_folded_attendee_unfolded_not_truncated(self):
        """#45-class: folded ATTENDEE must be carried whole."""
        folded = SOURCE_ICAL.replace(
            "ATTENDEE;RSVP=TRUE;PARTSTAT=NEEDS-ACTION:mailto:peg@apg.com\r\n",
            "ATTENDEE;RSVP=TRUE;CN=Peg Ruppert Of Advantage Performance Gr"
            "\r\n oup;PARTSTAT=NEEDS-ACTION:mailto:peg@apg.com\r\n",
        )
        out = CalDAVClient._build_itip_request(folded, organizer_email="x@y.z")
        assert "mailto:peg@apg.com" in out
        assert "\r\n oup" not in out  # unfolded, not orphaned


class TestCreateEventOrganizer:
    """create_event must write ORGANIZER when attendees are present."""

    def _create(self, attendees):
        client = MagicMock(spec=CalDAVClient)
        client.account = MagicMock(username="jim@hi-team.net")
        client._ensure_connected = lambda: None
        fake_cal = MagicMock(name="cal")
        fake_cal.name = "Hi-Team"
        captured = {}
        def save_event(ical):
            captured["ical"] = ical
            return MagicMock()
        fake_cal.save_event = save_event
        client._calendars = [fake_cal]
        client._parse_event = lambda v, n: MagicMock()
        start = datetime(2026, 6, 15, 15, 0, tzinfo=timezone.utc)
        CalDAVClient.create_event(
            client, summary="Test", start=start,
            end=start + timedelta(hours=1), attendees=attendees,
        )
        return captured["ical"]

    def test_attendee_event_gets_organizer_and_needs_action(self):
        ical = self._create(["peg@apg.com", "amy@apg.com"])
        assert "ORGANIZER:mailto:jim@hi-team.net" in ical
        assert ical.count("ATTENDEE;RSVP=TRUE;PARTSTAT=NEEDS-ACTION:mailto:") == 2

    def test_no_attendees_no_organizer(self):
        """Self-events stay plain — no scheduling properties."""
        ical = self._create(None)
        assert "ORGANIZER" not in ical
        assert "ATTENDEE" not in ical

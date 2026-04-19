"""v0.4 unit tests — pure helpers on CalDAVClient."""
from __future__ import annotations

import pytest

from courier.cal import CalDAVClient

# ── _update_partstat ────────────────────────────────────────────────


class TestUpdatePartstat:
    """Rewrite the PARTSTAT parameter on the ATTENDEE line matching an email."""

    def _ical(self, attendee_line: str) -> str:
        return (
            "BEGIN:VCALENDAR\r\n"
            "VERSION:2.0\r\n"
            "BEGIN:VEVENT\r\n"
            "UID:evt-001\r\n"
            "SUMMARY:Test\r\n"
            f"{attendee_line}\r\n"
            "END:VEVENT\r\n"
            "END:VCALENDAR\r\n"
        )

    def test_adds_partstat_when_missing(self):
        ical = self._ical("ATTENDEE;RSVP=TRUE:mailto:jim@example.com")
        out = CalDAVClient._update_partstat(ical, "jim@example.com", "ACCEPTED")
        assert "PARTSTAT=ACCEPTED" in out
        # RSVP param should survive
        assert "RSVP=TRUE" in out

    def test_replaces_existing_partstat(self):
        ical = self._ical(
            "ATTENDEE;PARTSTAT=NEEDS-ACTION;RSVP=TRUE:mailto:jim@example.com"
        )
        out = CalDAVClient._update_partstat(ical, "jim@example.com", "DECLINED")
        assert "PARTSTAT=DECLINED" in out
        assert "PARTSTAT=NEEDS-ACTION" not in out
        assert "RSVP=TRUE" in out

    def test_replaces_partstat_at_any_position(self):
        """PARTSTAT can be any position among the params."""
        ical = self._ical(
            "ATTENDEE;CN=Jim;RSVP=TRUE;PARTSTAT=TENTATIVE:mailto:jim@example.com"
        )
        out = CalDAVClient._update_partstat(ical, "jim@example.com", "ACCEPTED")
        assert "PARTSTAT=ACCEPTED" in out
        assert "PARTSTAT=TENTATIVE" not in out
        # Other params preserved
        assert "CN=Jim" in out
        assert "RSVP=TRUE" in out

    def test_case_insensitive_email_match(self):
        ical = self._ical("ATTENDEE;RSVP=TRUE:mailto:Jim@Example.COM")
        out = CalDAVClient._update_partstat(ical, "jim@example.com", "ACCEPTED")
        assert "PARTSTAT=ACCEPTED" in out

    def test_only_matching_attendee_updated(self):
        ical = (
            "BEGIN:VCALENDAR\r\n"
            "VERSION:2.0\r\n"
            "BEGIN:VEVENT\r\n"
            "UID:evt-002\r\n"
            "SUMMARY:Multi-attendee\r\n"
            "ATTENDEE;PARTSTAT=ACCEPTED:mailto:alice@example.com\r\n"
            "ATTENDEE;PARTSTAT=NEEDS-ACTION:mailto:jim@example.com\r\n"
            "ATTENDEE;PARTSTAT=TENTATIVE:mailto:bob@example.com\r\n"
            "END:VEVENT\r\n"
            "END:VCALENDAR\r\n"
        )
        out = CalDAVClient._update_partstat(ical, "jim@example.com", "DECLINED")
        # Jim's status updated
        assert "PARTSTAT=DECLINED:mailto:jim@example.com" in out
        # Others untouched
        assert "PARTSTAT=ACCEPTED:mailto:alice@example.com" in out
        assert "PARTSTAT=TENTATIVE:mailto:bob@example.com" in out

    def test_raises_when_no_attendee_matches(self):
        ical = self._ical("ATTENDEE;RSVP=TRUE:mailto:alice@example.com")
        with pytest.raises(ValueError, match="no ATTENDEE"):
            CalDAVClient._update_partstat(ical, "jim@example.com", "ACCEPTED")

    def test_raises_when_no_attendees_at_all(self):
        ical = (
            "BEGIN:VCALENDAR\r\n"
            "VERSION:2.0\r\n"
            "BEGIN:VEVENT\r\n"
            "UID:evt-003\r\n"
            "SUMMARY:No attendees\r\n"
            "END:VEVENT\r\n"
            "END:VCALENDAR\r\n"
        )
        with pytest.raises(ValueError, match="no ATTENDEE"):
            CalDAVClient._update_partstat(ical, "jim@example.com", "ACCEPTED")

    def test_preserves_line_structure(self):
        """Other lines around the attendee should be unchanged."""
        ical = self._ical("ATTENDEE;RSVP=TRUE:mailto:jim@example.com")
        out = CalDAVClient._update_partstat(ical, "jim@example.com", "ACCEPTED")
        assert "BEGIN:VCALENDAR" in out
        assert "UID:evt-001" in out
        assert "SUMMARY:Test" in out
        assert "END:VCALENDAR" in out

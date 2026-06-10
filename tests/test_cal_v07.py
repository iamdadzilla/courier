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


# ---------------------------------------------------------------------------
# #53 — input timezone normalization (offsets honored, naive = account-local)
# ---------------------------------------------------------------------------

from zoneinfo import ZoneInfo  # noqa: E402

CT = ZoneInfo("America/Chicago")


def _tz_client():
    client = MagicMock(spec=CalDAVClient)
    client.local_tz = CT
    client._to_utc_input = lambda v: CalDAVClient._to_utc_input(client, v)
    return client


class TestToUtcInput:
    def test_offset_bearing_honored(self):
        """The #53 repro: 10:30-05:00 must become 15:30Z, not 10:30Z."""
        client = _tz_client()
        from datetime import timedelta as td
        from datetime import timezone as tz
        v = datetime(2026, 6, 10, 10, 30, tzinfo=tz(td(hours=-5)))
        out = client._to_utc_input(v)
        assert out.strftime("%Y%m%dT%H%M%SZ") == "20260610T153000Z"

    def test_naive_interpreted_as_account_local(self):
        """Naive 10:30 in June (CDT, UTC-5) → 15:30Z."""
        client = _tz_client()
        out = client._to_utc_input(datetime(2026, 6, 10, 10, 30))
        assert out.strftime("%Y%m%dT%H%M%SZ") == "20260610T153000Z"

    def test_explicit_utc_unchanged(self):
        client = _tz_client()
        v = datetime(2026, 6, 10, 15, 30, tzinfo=timezone.utc)
        out = client._to_utc_input(v)
        assert out.strftime("%Y%m%dT%H%M%SZ") == "20260610T153000Z"


class TestCreateEventTimezone:
    """End-to-end through create_event: the stored DTSTART must be the
    right INSTANT regardless of how the input expressed it."""

    def _create_ical(self, start):
        client = MagicMock(spec=CalDAVClient)
        client.account = MagicMock(username="jim@hi-team.net")
        client.local_tz = CT
        client._to_utc_input = lambda v: CalDAVClient._to_utc_input(client, v)
        client._ensure_connected = lambda: None
        fake_cal = MagicMock()
        fake_cal.name = "Hi-Team"
        captured = {}
        fake_cal.save_event = lambda ical: (captured.__setitem__("ical", ical), MagicMock())[1]
        client._calendars = [fake_cal]
        client._parse_event = lambda v, n: MagicMock()
        CalDAVClient.create_event(
            client, summary="TZ test", start=start,
            end=start + timedelta(minutes=45),
        )
        return captured["ical"]

    def test_offset_input_lands_at_correct_instant(self):
        """The calibration-booking bug: 10:30-05:00 used to store 10:30Z."""
        from datetime import timedelta as td
        from datetime import timezone as tz
        ical = self._create_ical(
            datetime(2026, 6, 10, 10, 30, tzinfo=tz(td(hours=-5)))
        )
        assert "DTSTART:20260610T153000Z" in ical
        assert "DTSTART:20260610T103000Z" not in ical

    def test_naive_input_means_account_local(self):
        ical = self._create_ical(datetime(2026, 6, 10, 10, 30))
        assert "DTSTART:20260610T153000Z" in ical


# ---------------------------------------------------------------------------
# #49 — calendar text search
# ---------------------------------------------------------------------------


def _evt(summary="", location="", description="", start_h=10):
    e = MagicMock()
    e.summary = summary
    e.location = location
    e.description = description
    e.start = datetime(2026, 6, 15, start_h, 0, tzinfo=timezone.utc)
    return e


def _search_client(events):
    client = MagicMock(spec=CalDAVClient)
    client.get_events = MagicMock(return_value=events)
    return client


class TestSearchEvents:
    def test_matches_summary_case_insensitive(self):
        client = _search_client([
            _evt(summary="Guardian Cadence Call"),
            _evt(summary="Dentist"),
        ])
        hits = CalDAVClient.search_events(client, "guardian cadence")
        assert len(hits) == 1
        assert hits[0].summary == "Guardian Cadence Call"

    def test_matches_location_and_description(self):
        client = _search_client([
            _evt(summary="Sync", location="Krewe Restaurant"),
            _evt(summary="Planning", description="Impact Lab webinar prep"),
            _evt(summary="Other"),
        ])
        assert len(CalDAVClient.search_events(client, "krewe")) == 1
        assert len(CalDAVClient.search_events(client, "impact lab")) == 1

    def test_sorted_by_start_and_limited(self):
        client = _search_client([
            _evt(summary="Guardian B", start_h=14),
            _evt(summary="Guardian A", start_h=9),
            _evt(summary="Guardian C", start_h=11),
        ])
        hits = CalDAVClient.search_events(client, "guardian", limit=2)
        assert [h.summary for h in hits] == ["Guardian A", "Guardian C"]

    def test_default_window_30d_back_365d_ahead(self):
        client = _search_client([])
        CalDAVClient.search_events(client, "x")
        kwargs = client.get_events.call_args.kwargs
        span = kwargs["end"] - kwargs["start"]
        assert timedelta(days=394) <= span <= timedelta(days=396)

    def test_empty_query_raises(self):
        client = _search_client([])
        with pytest.raises(ValueError, match="non-empty"):
            CalDAVClient.search_events(client, "   ")

    def test_no_matches_returns_empty(self):
        client = _search_client([_evt(summary="Dentist")])
        assert CalDAVClient.search_events(client, "guardian") == []


def test_calendar_search_tool_registered():
    from courier.server import TOOLS
    tool = next(t for t in TOOLS if t.name == "calendar_search")
    assert tool.inputSchema["required"] == ["query"]

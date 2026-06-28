"""Tests for courier watch (JMAP push). Network-free."""

from __future__ import annotations

from courier.watch import WatchFilter, parse_sse_frames
from tests.conftest import make_email


class TestWatchFilter:
    def test_matches_recipient_in_to(self):
        f = WatchFilter(recipient="claude@hi-team.net")
        e = make_email(to=["claude@hi-team.net"])
        assert f.matches(e) is True

    def test_matches_recipient_in_cc_case_insensitive(self):
        f = WatchFilter(recipient="claude@hi-team.net")
        e = make_email(to=["x@y.com"], cc=["Claude@Hi-Team.net"])
        assert f.matches(e) is True

    def test_rejects_when_recipient_absent(self):
        f = WatchFilter(recipient="claude@hi-team.net")
        e = make_email(to=["someone@else.com"], cc=[])
        assert f.matches(e) is False

    def test_allowlist_admits_listed_sender(self):
        f = WatchFilter(recipient="claude@hi-team.net",
                        sender_allowlist=["alice@example.com"])
        e = make_email(to=["claude@hi-team.net"], from_address="alice@example.com")
        assert f.matches(e) is True

    def test_allowlist_rejects_unlisted_sender(self):
        f = WatchFilter(recipient="claude@hi-team.net",
                        sender_allowlist=["alice@example.com"])
        e = make_email(to=["claude@hi-team.net"], from_address="mallory@evil.com")
        assert f.matches(e) is False

    def test_no_allowlist_admits_any_sender(self):
        f = WatchFilter(recipient="claude@hi-team.net", sender_allowlist=None)
        e = make_email(to=["claude@hi-team.net"], from_address="anyone@x.com")
        assert f.matches(e) is True


class TestParseSSEFrames:
    def test_single_complete_frame(self):
        payloads, rest = parse_sse_frames("data: {\"a\":1}\n\n")
        assert payloads == ['{"a":1}']
        assert rest == ""

    def test_comment_heartbeat_yields_no_payload(self):
        payloads, rest = parse_sse_frames(": keep-alive comment\n\n")
        assert payloads == []
        assert rest == ""

    def test_partial_frame_held_in_buffer(self):
        payloads, rest = parse_sse_frames("data: {\"a\":1}")
        assert payloads == []
        assert rest == 'data: {"a":1}'

    def test_two_frames_in_one_chunk(self):
        buf = "data: one\n\ndata: two\n\n"
        payloads, rest = parse_sse_frames(buf)
        assert payloads == ["one", "two"]
        assert rest == ""

    def test_multiline_data_joined(self):
        payloads, rest = parse_sse_frames("data: a\ndata: b\n\n")
        assert payloads == ["a\nb"]
        assert rest == ""

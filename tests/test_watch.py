"""Tests for courier watch (JMAP push). Network-free."""

from __future__ import annotations

from courier.watch import WatchFilter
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

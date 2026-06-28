"""Tests for courier watch (JMAP push). Network-free."""

from __future__ import annotations

import subprocess

from courier.watch import (
    ExecDispatcher,
    WatchFilter,
    backoff_delay,
    build_event_source_url,
    parse_sse_frames,
)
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


class TestBackoffDelay:
    def test_exponential_growth(self):
        assert backoff_delay(0) == 1.0
        assert backoff_delay(1) == 2.0
        assert backoff_delay(2) == 4.0

    def test_capped(self):
        assert backoff_delay(10, cap=60.0) == 60.0

    def test_custom_base(self):
        assert backoff_delay(2, base=0.5) == 2.0


class TestBuildEventSourceURL:
    def test_fills_template_placeholders(self):
        tmpl = "https://x/event/?types={types}&closeafter={closeafter}&ping={ping}"
        url = build_event_source_url(tmpl, types="EmailDelivery", ping=30)
        assert url == "https://x/event/?types=EmailDelivery&closeafter=no&ping=30"


class TestExecDispatcher:
    def test_passes_argv_list_and_context_env(self):
        calls = []

        def fake_runner(command, env=None):
            calls.append((command, env))

        d = ExecDispatcher(command=["/bin/handler", "--flag"], runner=fake_runner)
        e = make_email(
            id="m-1", thread_id="t-1", from_address="alice@example.com",
            subject="Subject; rm -rf ~", date="2026-06-28T10:00:00Z",
        )
        d.dispatch(e, matched_recipient="claude@hi-team.net")

        assert len(calls) == 1
        command, env = calls[0]
        assert command == ["/bin/handler", "--flag"]
        assert env["COURIER_EMAIL_ID"] == "m-1"
        assert env["COURIER_THREAD_ID"] == "t-1"
        assert env["COURIER_FROM"] == "alice@example.com"
        assert env["COURIER_SUBJECT"] == "Subject; rm -rf ~"
        assert env["COURIER_TO"] == "claude@hi-team.net"
        assert env["COURIER_DATE"] == "2026-06-28T10:00:00Z"

    def test_inherits_parent_environment(self, monkeypatch):
        monkeypatch.setenv("PATH", "/custom/bin")
        captured = {}
        d = ExecDispatcher(
            command=["/bin/handler"],
            runner=lambda command, env=None: captured.update(env),
        )
        d.dispatch(make_email(), matched_recipient="x@y.com")
        assert captured["PATH"] == "/custom/bin"

    def test_default_runner_is_popen(self):
        d = ExecDispatcher(command=["/bin/noop"])
        assert d.runner is subprocess.Popen

    def test_reaps_finished_children(self):
        class FakeProc:
            def __init__(self, alive):
                self._alive = alive
            def poll(self):
                return None if self._alive else 0

        finished, alive = FakeProc(alive=False), FakeProc(alive=True)
        procs = iter([finished, alive])
        d = ExecDispatcher(
            command=["/bin/handler"],
            runner=lambda command, env=None: next(procs),
        )
        d.dispatch(make_email(), matched_recipient="x@y.com")  # spawns `finished`
        d.dispatch(make_email(), matched_recipient="x@y.com")  # reaps `finished`, spawns `alive`
        assert d._children == [alive]

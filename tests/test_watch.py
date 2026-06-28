"""Tests for courier watch (JMAP push). Network-free."""

from __future__ import annotations

import subprocess

from courier.state import StateStore
from courier.watch import (
    EmailWatcher,
    ExecDispatcher,
    WatchFilter,
    backoff_delay,
    build_event_source_url,
    build_watcher,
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

    def test_coerces_null_fields_to_empty_string(self):
        captured = {}
        d = ExecDispatcher(
            command=["/bin/handler"],
            runner=lambda command, env=None: captured.update(env),
        )
        e = make_email(subject=None)
        d.dispatch(e, matched_recipient="x@y.com")
        assert captured["COURIER_SUBJECT"] == ""


class _FakeDispatcher:
    def __init__(self):
        self.fired = []

    def dispatch(self, email, matched_recipient):
        self.fired.append(email.id)


class _FakeClient:
    """Stands in for JMAPClient: records search args, returns canned emails."""

    def __init__(self, emails):
        self._emails = emails
        self.search_calls = []

    async def get_mailbox_id(self, role="inbox"):
        return "inbox-id"

    async def search_emails(self, mailbox_id=None, after=None, limit=50):
        self.search_calls.append({"mailbox_id": mailbox_id, "after": after, "limit": limit})
        return list(self._emails)


def _watcher(client, state, dispatcher, recipient="claude@hi-team.net", allowlist=None):
    return EmailWatcher(
        client=client,
        state=state,
        account_id="test-account",
        watch_filter=WatchFilter(recipient=recipient, sender_allowlist=allowlist),
        dispatcher=dispatcher,
    )


class TestEmailWatcherProcess:
    async def test_fires_matching_and_advances_watermark(self, tmp_path):
        state = StateStore(tmp_path / "c.db")
        e = make_email(id="m-1", to=["claude@hi-team.net"], date="2026-06-28T10:00:00Z")
        client, disp = _FakeClient([e]), _FakeDispatcher()
        w = _watcher(client, state, disp)

        fired = await w._handle_wake()

        assert [x.id for x in fired] == ["m-1"]
        assert disp.fired == ["m-1"]
        wm = state.get_watermark("test-account", "watch:claude@hi-team.net")
        assert wm.last_seen_date == "2026-06-28T10:00:00Z"
        assert wm.last_seen_email_id == "m-1"

    async def test_ignores_non_matching(self, tmp_path):
        state = StateStore(tmp_path / "c.db")
        e = make_email(id="m-2", to=["someone@else.com"])
        client, disp = _FakeClient([e]), _FakeDispatcher()
        w = _watcher(client, state, disp)

        fired = await w._handle_wake()

        assert fired == []
        assert disp.fired == []

    async def test_seen_set_dedups_within_session(self, tmp_path):
        state = StateStore(tmp_path / "c.db")
        e = make_email(id="m-3", to=["claude@hi-team.net"], date="2026-06-28T11:00:00Z")
        client, disp = _FakeClient([e]), _FakeDispatcher()
        w = _watcher(client, state, disp)

        await w._handle_wake()
        await w._handle_wake()  # same email returned again (overlapping query)

        assert disp.fired == ["m-3"]  # fired exactly once

    async def test_restart_does_not_refire_watermark_email(self, tmp_path):
        state = StateStore(tmp_path / "c.db")
        state.set_watermark("test-account", "watch:claude@hi-team.net",
                            "2026-06-28T12:00:00Z", "m-4")
        boundary = make_email(id="m-4", to=["claude@hi-team.net"], date="2026-06-28T12:00:00Z")
        client, disp = _FakeClient([boundary]), _FakeDispatcher()
        w = _watcher(client, state, disp)  # fresh seen-set, seeded from watermark

        fired = await w._handle_wake()

        assert fired == []
        assert disp.fired == []

    async def test_fetch_delta_queries_inbox_from_watermark(self, tmp_path):
        state = StateStore(tmp_path / "c.db")
        state.set_watermark("test-account", "watch:claude@hi-team.net",
                            "2026-06-28T09:00:00Z", "m-prev")
        client, disp = _FakeClient([]), _FakeDispatcher()
        w = _watcher(client, state, disp)

        await w._fetch_delta()

        assert client.search_calls[0]["mailbox_id"] == "inbox-id"
        assert client.search_calls[0]["after"] == "2026-06-28T09:00:00Z"

    async def test_non_matching_still_advances_watermark(self, tmp_path):
        state = StateStore(tmp_path / "c.db")
        e = make_email(id="m-x", to=["someone@else.com"], date="2026-06-28T13:00:00Z")
        client, disp = _FakeClient([e]), _FakeDispatcher()
        w = _watcher(client, state, disp)

        await w._handle_wake()

        wm = state.get_watermark("test-account", "watch:claude@hi-team.net")
        assert wm is not None
        assert wm.last_seen_date == "2026-06-28T13:00:00Z"
        assert wm.last_seen_email_id == "m-x"


class TestEmailWatcherListen:
    async def test_each_data_frame_triggers_one_wake(self, tmp_path):
        state = StateStore(tmp_path / "c.db")
        client, disp = _FakeClient([]), _FakeDispatcher()
        w = _watcher(client, state, disp)

        wakes = []

        async def counting_wake():
            wakes.append(1)
            return []

        w._handle_wake = counting_wake  # type: ignore[assignment]

        async def fake_sse():
            # one comment heartbeat (no wake), then two data frames, split mid-frame
            yield ": ping\n\n"
            yield "data: {\"changed\":1}\n\n"
            yield "data: {\"chan"
            yield "ged\":2}\n\n"

        await w.listen(fake_sse())

        assert sum(wakes) == 2  # heartbeat ignored; two data frames → two wakes

    async def test_listen_reports_liveness(self, tmp_path):
        state = StateStore(tmp_path / "c.db")
        w = _watcher(_FakeClient([]), state, _FakeDispatcher())

        async def empty():
            return
            yield  # unreachable — makes this an async generator

        async def one_heartbeat():
            yield ": ping\n\n"

        assert await w.listen(empty()) is False
        assert await w.listen(one_heartbeat()) is True

    async def test_listen_sets_got_data_flag(self, tmp_path):
        state = StateStore(tmp_path / "c.db")
        w = _watcher(_FakeClient([]), state, _FakeDispatcher())
        assert w._got_data is False

        async def one_heartbeat():
            yield ": ping\n\n"

        await w.listen(one_heartbeat())
        assert w._got_data is True


class TestBuildWatcher:
    async def test_wires_filter_and_dispatcher(self, tmp_path, account):
        state = StateStore(tmp_path / "c.db")
        client = _FakeClient([])
        w = build_watcher(
            client=client,
            state=state,
            account_id="test-account",
            to="claude@hi-team.net",
            from_allow="alice@example.com, bob@example.com",
            exec_cmd="/bin/handler --json",
        )
        assert w.filter.recipient == "claude@hi-team.net"
        assert w.filter.sender_allowlist == ["alice@example.com", "bob@example.com"]
        assert w.dispatcher.command == ["/bin/handler", "--json"]

    async def test_no_allowlist_when_blank(self, tmp_path):
        state = StateStore(tmp_path / "c.db")
        w = build_watcher(
            client=_FakeClient([]), state=state, account_id="a",
            to="x@y.com", from_allow=None, exec_cmd="/bin/h",
        )
        assert w.filter.sender_allowlist is None

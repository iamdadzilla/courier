# Inbound Push / `courier watch` Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a long-lived `courier watch` CLI daemon that holds a JMAP SSE (EventSource) connection open and runs a configured command within ~5s of new mail matching a recipient/sender filter — replacing the responder's 10-minute poll.

**Architecture:** One new leaf module `src/courier/watch.py` (pure, testable units + thin network glue) consuming `jmap.py` + `state.py` + `config.py`. `jmap.py` gains `eventSourceUrl` parsing and a one-line stream helper. `cli.py` gains a `watch` subcommand. Dedup rides the existing `watermarks` table (synthetic `watch:<recipient>` key) plus an in-memory seen-set; reconnect does a catch-up `Email/query`. No existing read/write path changes.

**Tech Stack:** Python 3.11, `httpx` (async streaming, already a dep), `asyncio`, `subprocess` (argv, no shell), `pytest` + `pytest-asyncio` (`asyncio_mode=auto`).

**Spec:** `docs/superpowers/specs/2026-06-28-courier-jmap-push-watch-design.md`

---

## File Structure

- **Create** `src/courier/watch.py` — all watch logic: `WatchFilter`, `parse_sse_frames`, `backoff_delay`, `build_event_source_url`, `ExecDispatcher`, `EmailWatcher`, `build_watcher`.
- **Modify** `src/courier/jmap.py` — add `event_source_url` to `JMAPSession`, a `from_session_resource` classmethod (connect delegates to it), and a `event_source_stream` network helper.
- **Modify** `src/courier/cli.py` — `cmd_watch`, `watch` subparser, `cmd_map` entry.
- **Create** `tests/test_watch.py` — unit tests for all pure units + fakes-driven `EmailWatcher` tests.
- **Modify** `tests/test_jmap.py` — tests for `JMAPSession.from_session_resource`.
- **Create** `scripts/launchd/net.jperry.courier-watch.plist.template` — launchd job for Deep Thought.
- **Modify** `CHANGELOG.md` — changelog entry.

**Testing convention:** No release version is assigned to this feature yet, so current-behavior tests go in `tests/test_watch.py` and the `JMAPSession` change extends `tests/test_jmap.py`. If a version is pinned at ship time, copy the watch suite into `tests/test_watch_vXY.py` per the repo convention. All tests are network-free; network glue (`event_source_stream`, `EmailWatcher.run`/`_open_stream`, `cmd_watch`) is intentionally not unit-tested, matching the existing convention that connection code is exercised manually via `courier status`.

---

### Task 1: JMAP session — capture `eventSourceUrl`

**Files:**
- Modify: `src/courier/jmap.py` (`JMAPSession` dataclass at jmap.py:65; `connect()` at jmap.py:497)
- Test: `tests/test_jmap.py`

- [ ] **Step 1: Write the failing test**

Add to `tests/test_jmap.py`:

```python
from courier.jmap import JMAPSession


class TestSessionFromResource:
    """JMAPSession.from_session_resource parses the JMAP session document."""

    def _resource(self, **overrides):
        data = {
            "apiUrl": "https://api.example.com/jmap/api/",
            "downloadUrl": "https://api.example.com/jmap/download/",
            "uploadUrl": "https://api.example.com/jmap/upload/",
            "eventSourceUrl": (
                "https://api.example.com/jmap/event/"
                "?types={types}&closeafter={closeafter}&ping={ping}"
            ),
            "primaryAccounts": {
                "urn:ietf:params:jmap:mail": "acct-1",
                "urn:ietf:params:jmap:contacts": "acct-1",
            },
            "accounts": {"acct-1": {}},
            "capabilities": {},
        }
        data.update(overrides)
        return data

    def test_parses_event_source_url(self):
        s = JMAPSession.from_session_resource(self._resource())
        assert "{types}" in s.event_source_url
        assert s.account_id == "acct-1"
        assert s.contacts_account_id == "acct-1"

    def test_event_source_url_absent_is_none(self):
        res = self._resource()
        del res["eventSourceUrl"]
        s = JMAPSession.from_session_resource(res)
        assert s.event_source_url is None
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_jmap.py::TestSessionFromResource -v`
Expected: FAIL — `AttributeError: type object 'JMAPSession' has no attribute 'from_session_resource'`

- [ ] **Step 3: Add the field, classmethod, and stream helper**

In `src/courier/jmap.py`, add the field to `JMAPSession` (after `contacts_account_id` at jmap.py:78):

```python
    # JMAP push: the eventSourceUrl URI-template from the session resource
    # (RFC 8620 §7.3), with {types}/{closeafter}/{ping} placeholders. None
    # when the server doesn't advertise SSE push.
    event_source_url: str | None = None
```

Add this classmethod to `JMAPSession` (below the fields):

```python
    @classmethod
    def from_session_resource(cls, data: dict[str, Any]) -> "JMAPSession":
        """Build a session from the parsed JMAP session document.

        Pulls the mail account id from primaryAccounts (falling back to the
        first listed account), the contacts account id when advertised, and
        the eventSourceUrl template when present.
        """
        primary = data.get("primaryAccounts", {})
        account_id = primary.get(
            "urn:ietf:params:jmap:mail",
            next(iter(data.get("accounts", {}).keys()), ""),
        )
        return cls(
            api_url=data["apiUrl"],
            download_url=data["downloadUrl"],
            upload_url=data["uploadUrl"],
            account_id=account_id,
            capabilities=data.get("capabilities", {}),
            contacts_account_id=primary.get("urn:ietf:params:jmap:contacts"),
            event_source_url=data.get("eventSourceUrl"),
        )
```

Replace the body of `connect()` (jmap.py:497–524, everything after `data = resp.json()`) with a delegation:

```python
    async def connect(self) -> JMAPSession:
        """Discover JMAP session and capabilities."""
        resp = await self._client.get(self.account.jmap_url)
        resp.raise_for_status()
        self.session = JMAPSession.from_session_resource(resp.json())
        return self.session

    def event_source_stream(self, url: str):
        """Open the JMAP push SSE stream. Network glue — no unit test."""
        return self._client.stream("GET", url)
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_jmap.py::TestSessionFromResource -v`
Expected: PASS (both tests)

- [ ] **Step 5: Run the full jmap suite to confirm no regression**

Run: `pytest tests/test_jmap.py tests/test_jmap_v03.py tests/test_jmap_v04.py tests/test_jmap_v05.py -q`
Expected: all PASS

- [ ] **Step 6: Commit**

```bash
git add src/courier/jmap.py tests/test_jmap.py
git commit -m "feat(jmap): parse eventSourceUrl + JMAPSession.from_session_resource (#67)"
```

---

### Task 2: `WatchFilter` — recipient + sender-allowlist matcher

**Files:**
- Create: `src/courier/watch.py`
- Test: `tests/test_watch.py`

- [ ] **Step 1: Write the failing test**

Create `tests/test_watch.py`:

```python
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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_watch.py::TestWatchFilter -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'courier.watch'`

- [ ] **Step 3: Create the module with `WatchFilter`**

Create `src/courier/watch.py`:

```python
"""courier watch — JMAP push (SSE) listener that fires a command on new mail.

Pure, testable units (filter, frame parser, backoff, dispatcher, watermark
dedup) with thin network glue (EventSource stream, run loop). See
docs/superpowers/specs/2026-06-28-courier-jmap-push-watch-design.md.
"""

from __future__ import annotations

from dataclasses import dataclass

from .jmap import Email

WATCH_WATERMARK_PREFIX = "watch:"


@dataclass
class WatchFilter:
    """Decides whether an email should fire the handler.

    Recipient match is required (address present in To or Cc, case-insensitive).
    Sender allowlist is optional; absent means any sender is admitted.
    """

    recipient: str
    sender_allowlist: list[str] | None = None

    def matches(self, email: Email) -> bool:
        recips = {a.lower() for a in (email.to + email.cc)}
        if self.recipient.lower() not in recips:
            return False
        if self.sender_allowlist:
            allow = {a.lower() for a in self.sender_allowlist}
            if email.from_address.lower() not in allow:
                return False
        return True
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_watch.py::TestWatchFilter -v`
Expected: PASS (6 tests)

- [ ] **Step 5: Commit**

```bash
git add src/courier/watch.py tests/test_watch.py
git commit -m "feat(watch): WatchFilter recipient + sender-allowlist matcher (#67)"
```

---

### Task 3: `parse_sse_frames` — SSE framing

**Files:**
- Modify: `src/courier/watch.py`
- Test: `tests/test_watch.py`

- [ ] **Step 1: Write the failing test**

Add to `tests/test_watch.py`:

```python
from courier.watch import parse_sse_frames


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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_watch.py::TestParseSSEFrames -v`
Expected: FAIL — `ImportError: cannot import name 'parse_sse_frames'`

- [ ] **Step 3: Implement `parse_sse_frames`**

Add to `src/courier/watch.py` (after the imports / before `WatchFilter` is fine; keep module ordering tidy by adding below `WATCH_WATERMARK_PREFIX`):

```python
def parse_sse_frames(buffer: str) -> tuple[list[str], str]:
    """Split accumulated SSE text into (data_payloads, remaining_buffer).

    SSE frames are separated by a blank line. Within a frame, ``data:`` lines
    carry the payload and ``:`` comment lines (heartbeats) are ignored. Returns
    the joined payloads of every complete frame plus any trailing partial frame
    still being received.
    """
    payloads: list[str] = []
    while "\n\n" in buffer:
        frame, buffer = buffer.split("\n\n", 1)
        data_lines = [
            line[len("data:"):].lstrip()
            for line in frame.splitlines()
            if line.startswith("data:")
        ]
        if data_lines:
            payloads.append("\n".join(data_lines))
    return payloads, buffer
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_watch.py::TestParseSSEFrames -v`
Expected: PASS (5 tests)

- [ ] **Step 5: Commit**

```bash
git add src/courier/watch.py tests/test_watch.py
git commit -m "feat(watch): SSE frame parser (#67)"
```

---

### Task 4: `backoff_delay` + `build_event_source_url`

**Files:**
- Modify: `src/courier/watch.py`
- Test: `tests/test_watch.py`

- [ ] **Step 1: Write the failing test**

Add to `tests/test_watch.py`:

```python
from courier.watch import backoff_delay, build_event_source_url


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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_watch.py::TestBackoffDelay tests/test_watch.py::TestBuildEventSourceURL -v`
Expected: FAIL — `ImportError: cannot import name 'backoff_delay'`

- [ ] **Step 3: Implement both functions**

Add to `src/courier/watch.py`:

```python
def backoff_delay(attempt: int, base: float = 1.0, cap: float = 60.0) -> float:
    """Exponential reconnect backoff for attempt N (0-indexed), capped."""
    return min(cap, base * (2 ** attempt))


def build_event_source_url(
    template: str,
    types: str = "EmailDelivery",
    ping: int = 30,
    closeafter: str = "no",
) -> str:
    """Fill the eventSourceUrl URI-template (RFC 8620 §7.3).

    ``types=EmailDelivery`` so we wake only on new incoming mail, not on the
    agent's own read/flag/move activity.
    """
    return (
        template.replace("{types}", types)
        .replace("{closeafter}", closeafter)
        .replace("{ping}", str(ping))
    )
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_watch.py::TestBackoffDelay tests/test_watch.py::TestBuildEventSourceURL -v`
Expected: PASS (4 tests)

- [ ] **Step 5: Commit**

```bash
git add src/courier/watch.py tests/test_watch.py
git commit -m "feat(watch): backoff schedule + eventSource URL template (#67)"
```

---

### Task 5: `ExecDispatcher` — spawn handler with untrusted env, no shell

**Files:**
- Modify: `src/courier/watch.py`
- Test: `tests/test_watch.py`

- [ ] **Step 1: Write the failing test**

Add to `tests/test_watch.py`:

```python
from courier.watch import ExecDispatcher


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
        # argv list, never a shell string — sender text cannot be interpolated.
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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_watch.py::TestExecDispatcher -v`
Expected: FAIL — `ImportError: cannot import name 'ExecDispatcher'`

- [ ] **Step 3: Implement `ExecDispatcher`**

Add the import at the top of `src/courier/watch.py` (with the existing imports):

```python
import os
import subprocess
from collections.abc import Callable
from typing import Any
```

Add the class:

```python
@dataclass
class ExecDispatcher:
    """Runs a configured command per matched email.

    The command is an argv list run with no shell (``subprocess.Popen`` without
    ``shell=True``), so sender-controlled fields are never interpolated into a
    shell string. Context is handed to the child as environment variables —
    which the handler must treat as untrusted (see spec, "Untrusted env
    values"). The ``runner`` seam exists for tests.
    """

    command: list[str]
    runner: Callable[..., Any] = subprocess.Popen

    def dispatch(self, email: Email, matched_recipient: str) -> None:
        env = {
            **os.environ,
            "COURIER_EMAIL_ID": email.id,
            "COURIER_THREAD_ID": email.thread_id,
            "COURIER_FROM": email.from_address,
            "COURIER_SUBJECT": email.subject,
            "COURIER_TO": matched_recipient,
            "COURIER_DATE": email.date,
        }
        self.runner(self.command, env=env)
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_watch.py::TestExecDispatcher -v`
Expected: PASS (2 tests)

- [ ] **Step 5: Commit**

```bash
git add src/courier/watch.py tests/test_watch.py
git commit -m "feat(watch): ExecDispatcher — argv spawn, untrusted context env (#67)"
```

---

### Task 6: `EmailWatcher` core — fetch delta, match, dispatch, dedup

**Files:**
- Modify: `src/courier/watch.py`
- Test: `tests/test_watch.py`

This task adds the stateful core: `_fetch_delta` (delta query from the watermark), `_process` (match → dispatch new → advance watermark), seen-set seeding from the persisted watermark id (so a restart never re-fires the boundary email), and `_handle_wake` (fetch + process).

- [ ] **Step 1: Write the failing test**

Add to `tests/test_watch.py`:

```python
import pytest

from courier.state import StateStore
from courier.watch import EmailWatcher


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
        # Simulate a prior run: watermark already at m-4.
        state.set_watermark("test-account", "watch:claude@hi-team.net",
                            "2026-06-28T12:00:00Z", "m-4")
        boundary = make_email(id="m-4", to=["claude@hi-team.net"], date="2026-06-28T12:00:00Z")
        client, disp = _FakeClient([boundary]), _FakeDispatcher()
        w = _watcher(client, state, disp)  # fresh seen-set, seeded from watermark

        fired = await w._handle_wake()

        assert fired == []  # the boundary email is not re-fired across restart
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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_watch.py::TestEmailWatcherProcess -v`
Expected: FAIL — `ImportError: cannot import name 'EmailWatcher'`

- [ ] **Step 3: Implement the `EmailWatcher` core**

Add `import asyncio` to the top imports of `src/courier/watch.py`. Add the class:

```python
class EmailWatcher:
    """Holds a JMAP push connection and fires the dispatcher on matching mail.

    Dedup is two-layer: a persisted watermark (date + id, in the shared
    ``watermarks`` table under a ``watch:<recipient>`` key) gates across
    restarts, and an in-memory seen-set gates re-delivery within a session.
    The seen-set is seeded from the persisted watermark id so the boundary
    email is never re-fired after a restart.
    """

    def __init__(
        self,
        client,
        state,
        account_id: str,
        watch_filter: WatchFilter,
        dispatcher,
        ping: int = 30,
        backoff_max: float = 60.0,
    ):
        self.client = client
        self.state = state
        self.account_id = account_id
        self.filter = watch_filter
        self.dispatcher = dispatcher
        self.ping = ping
        self.backoff_max = backoff_max
        self._seen: set[str] = set()
        self._stop = asyncio.Event()
        wm = self.state.get_watermark(account_id, self._wm_key)
        if wm and wm.last_seen_email_id:
            self._seen.add(wm.last_seen_email_id)

    @property
    def _wm_key(self) -> str:
        return f"{WATCH_WATERMARK_PREFIX}{self.filter.recipient.lower()}"

    def _watermark_date(self) -> str | None:
        wm = self.state.get_watermark(self.account_id, self._wm_key)
        return wm.last_seen_date if wm else None

    async def _fetch_delta(self) -> list[Email]:
        inbox_id = await self.client.get_mailbox_id("inbox")
        return await self.client.search_emails(
            mailbox_id=inbox_id, after=self._watermark_date(), limit=100
        )

    def _process(self, emails: list[Email]) -> list[Email]:
        dispatched: list[Email] = []
        current = self._watermark_date()
        newest_date, newest_id = current, ""
        for email in sorted(emails, key=lambda e: e.date):
            # Advance the high-water mark past every email seen, matched or
            # not, so non-matching mail is never refetched.
            if newest_date is None or email.date >= newest_date:
                newest_date, newest_id = email.date, email.id
            if email.id in self._seen:
                continue
            if not self.filter.matches(email):
                continue
            self._seen.add(email.id)
            self.dispatcher.dispatch(email, self.filter.recipient)
            dispatched.append(email)
        if newest_date and newest_date != current:
            self.state.set_watermark(
                self.account_id, self._wm_key, newest_date, newest_id
            )
        return dispatched

    async def _handle_wake(self) -> list[Email]:
        return self._process(await self._fetch_delta())

    def stop(self) -> None:
        self._stop.set()
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_watch.py::TestEmailWatcherProcess -v`
Expected: PASS (5 tests)

- [ ] **Step 5: Commit**

```bash
git add src/courier/watch.py tests/test_watch.py
git commit -m "feat(watch): EmailWatcher core — delta fetch, match, two-layer dedup (#67)"
```

---

### Task 7: `EmailWatcher.listen` + `run` — drive wakes from the SSE stream

**Files:**
- Modify: `src/courier/watch.py`
- Test: `tests/test_watch.py`

`listen()` consumes an async iterator of text chunks (the fake-SSE fixture in tests; the real httpx byte stream in production), parses frames, and fires `_handle_wake` per data frame. `run()` is the thin network glue (connect → catch-up → listen → backoff reconnect) and is intentionally not unit-tested.

- [ ] **Step 1: Write the failing test**

Add to `tests/test_watch.py`:

```python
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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_watch.py::TestEmailWatcherListen -v`
Expected: FAIL — `AttributeError: 'EmailWatcher' object has no attribute 'listen'`

- [ ] **Step 3: Implement `listen` and the `run` glue**

Add `httpx` to the imports of `src/courier/watch.py`:

```python
import httpx
```

Add these methods to `EmailWatcher`:

```python
    async def listen(self, lines) -> None:
        """Consume an SSE text-chunk stream, firing one wake per data frame."""
        buffer = ""
        async for chunk in lines:
            buffer += chunk
            payloads, buffer = parse_sse_frames(buffer)
            for _ in payloads:
                await self._handle_wake()
            if self._stop.is_set():
                return

    def _event_source_url(self) -> str:
        template = self.client.session.event_source_url
        if not template:
            raise RuntimeError(
                "Server does not advertise a JMAP eventSourceUrl — push unavailable"
            )
        return build_event_source_url(template, ping=self.ping)

    async def run(self) -> None:
        """Connect, catch up, listen; reconnect with backoff. Network glue."""
        attempt = 0
        while not self._stop.is_set():
            try:
                url = self._event_source_url()
                async with self.client.event_source_stream(url) as resp:
                    resp.raise_for_status()
                    attempt = 0
                    # Catch-up on (re)connect so drops never lose mail.
                    await self._handle_wake()
                    await self.listen(resp.aiter_text())
            except (httpx.HTTPError, asyncio.TimeoutError):
                if self._stop.is_set():
                    break
                await asyncio.sleep(backoff_delay(attempt, cap=self.backoff_max))
                attempt += 1
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_watch.py::TestEmailWatcherListen -v`
Expected: PASS

- [ ] **Step 5: Run the whole watch suite**

Run: `pytest tests/test_watch.py -q`
Expected: all PASS

- [ ] **Step 6: Commit**

```bash
git add src/courier/watch.py tests/test_watch.py
git commit -m "feat(watch): SSE listen loop + reconnect/catch-up run glue (#67)"
```

---

### Task 8: `build_watcher` factory + CLI `watch` subcommand

**Files:**
- Modify: `src/courier/watch.py`
- Modify: `src/courier/cli.py` (imports near cli.py:30; new `cmd_watch`; subparser near cli.py:1005; `cmd_map` at cli.py:1022)
- Test: `tests/test_watch.py`

- [ ] **Step 1: Write the failing test**

Add to `tests/test_watch.py`:

```python
from courier.watch import build_watcher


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
        # exec string is shlex-split into an argv list (no shell).
        assert w.dispatcher.command == ["/bin/handler", "--json"]

    async def test_no_allowlist_when_blank(self, tmp_path):
        state = StateStore(tmp_path / "c.db")
        w = build_watcher(
            client=_FakeClient([]), state=state, account_id="a",
            to="x@y.com", from_allow=None, exec_cmd="/bin/h",
        )
        assert w.filter.sender_allowlist is None
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_watch.py::TestBuildWatcher -v`
Expected: FAIL — `ImportError: cannot import name 'build_watcher'`

- [ ] **Step 3: Implement `build_watcher`**

Add `import shlex` to the imports of `src/courier/watch.py`, then add:

```python
def build_watcher(
    client,
    state,
    account_id: str,
    to: str,
    from_allow: str | None,
    exec_cmd: str,
    ping: int = 30,
    backoff_max: float = 60.0,
) -> EmailWatcher:
    """Assemble an EmailWatcher from CLI-shaped arguments (no network)."""
    allowlist = (
        [a.strip() for a in from_allow.split(",") if a.strip()]
        if from_allow
        else None
    )
    watch_filter = WatchFilter(recipient=to, sender_allowlist=allowlist)
    dispatcher = ExecDispatcher(command=shlex.split(exec_cmd))
    return EmailWatcher(
        client=client,
        state=state,
        account_id=account_id,
        watch_filter=watch_filter,
        dispatcher=dispatcher,
        ping=ping,
        backoff_max=backoff_max,
    )
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_watch.py::TestBuildWatcher -v`
Expected: PASS (2 tests)

- [ ] **Step 5: Wire the CLI command (network glue, no test)**

In `src/courier/cli.py`, extend the watch-related imports. Change the line at cli.py:31 from:

```python
from .jmap import JMAPClient
```

to:

```python
import signal

from .jmap import JMAPClient
from .watch import build_watcher
```

Add `cmd_watch` near the other command functions (e.g. after `cmd_status` at cli.py:733):

```python
async def cmd_watch(args):
    """Long-lived JMAP push listener — runs --exec on matching new mail."""
    config = CourierConfig.load()
    account = config.get_account()
    state = StateStore(config.db_path)
    client = JMAPClient(account)
    await client.connect()

    watcher = build_watcher(
        client=client,
        state=state,
        account_id=account.account_id,
        to=args.to,
        from_allow=args.from_allow,
        exec_cmd=args.exec,
        ping=args.ping,
        backoff_max=args.backoff_max,
    )

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, watcher.stop)

    print(
        f"courier watch: listening for mail to {args.to} "
        f"(allowlist={args.from_allow or 'any'}) → {args.exec}"
    )
    try:
        await watcher.run()
    finally:
        await client.close()
        state.close()
        print("courier watch: stopped")
```

Add the subparser near the `status` parser at cli.py:1005:

```python
    # watch (JMAP push)
    p = sub.add_parser("watch", help="Long-lived push listener; runs a command on new mail")
    p.add_argument("--to", required=True, help="Recipient address to match (To/Cc)")
    p.add_argument("--from-allow", dest="from_allow",
                   help="Comma-separated sender allowlist (default: any sender)")
    p.add_argument("--exec", required=True,
                   help="Command to run on match (argv-split, no shell)")
    p.add_argument("--ping", type=int, default=30, help="Requested SSE heartbeat seconds")
    p.add_argument("--backoff-max", dest="backoff_max", type=float, default=60.0,
                   help="Reconnect backoff ceiling in seconds")
```

Add to `cmd_map` (cli.py:1049, alongside `"status": cmd_status`):

```python
        "watch": cmd_watch,
```

- [ ] **Step 6: Smoke-test the CLI wiring**

Run: `courier watch --help`
Expected: usage text listing `--to`, `--from-allow`, `--exec`, `--ping`, `--backoff-max` (exit 0)

- [ ] **Step 7: Run the full suite + lint**

Run: `pytest -q && ruff check .`
Expected: all tests PASS, no lint errors

- [ ] **Step 8: Commit**

```bash
git add src/courier/watch.py src/courier/cli.py tests/test_watch.py
git commit -m "feat(watch): build_watcher factory + courier watch CLI subcommand (#67)"
```

---

### Task 9: launchd template, CHANGELOG, README pointer

**Files:**
- Create: `scripts/launchd/net.jperry.courier-watch.plist.template`
- Modify: `CHANGELOG.md`

- [ ] **Step 1: Create the launchd template**

Look at `scripts/launchd/net.jperry.courier-roadmap-sync.plist.template` first to match the existing conventions (label scheme, log paths, env). Then create `scripts/launchd/net.jperry.courier-watch.plist.template`:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
  "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<!--
  Template for the always-on `courier watch` push listener (issue #67).
  Replace __COURIER_BIN__, __TO__, __FROM_ALLOW__, __EXEC__, and __LOG_DIR__.
  KeepAlive=true so launchd restarts the daemon if it ever exits.
-->
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>net.jperry.courier-watch</string>

    <key>ProgramArguments</key>
    <array>
        <string>__COURIER_BIN__</string>
        <string>watch</string>
        <string>--to</string>
        <string>__TO__</string>
        <string>--from-allow</string>
        <string>__FROM_ALLOW__</string>
        <string>--exec</string>
        <string>__EXEC__</string>
    </array>

    <key>RunAtLoad</key>
    <true/>
    <key>KeepAlive</key>
    <true/>

    <key>StandardOutPath</key>
    <string>__LOG_DIR__/courier-watch.out.log</string>
    <key>StandardErrorPath</key>
    <string>__LOG_DIR__/courier-watch.err.log</string>
</dict>
</plist>
```

- [ ] **Step 2: Add a CHANGELOG entry**

Open `CHANGELOG.md`, read the top entries to match the existing format/version-heading style, and add an entry for this feature, for example under a new unreleased/next-version heading:

```markdown
### Added
- `courier watch` — long-lived JMAP push (SSE/EventSource) listener that runs a
  configured command within ~5s of new mail matching a recipient + optional
  sender allowlist. Reconnects with exponential backoff and catches up via
  `Email/query` on reconnect; two-layer dedup (persisted `watch:<recipient>`
  watermark + in-session seen-set) guarantees no duplicate fires. Handler
  context is passed as `COURIER_*` env vars (treat as untrusted — sender
  controlled); the command is argv-split with no shell. launchd template at
  `scripts/launchd/net.jperry.courier-watch.plist.template`. (#67)
```

**Migration note to include in the entry or release notes:** retire the responder's 10-minute poll cron at cutover — running both the watcher and the poller double-processes mail and produces duplicate drafts.

- [ ] **Step 3: Verify roadmap renderer still parses CHANGELOG**

Run: `courier roadmap` (or `pytest tests/test_roadmap.py -q`)
Expected: no error; roadmap renders (the CHANGELOG entry is well-formed)

- [ ] **Step 4: Commit**

```bash
git add scripts/launchd/net.jperry.courier-watch.plist.template CHANGELOG.md
git commit -m "docs(watch): launchd template + CHANGELOG; 10-min cron retire note (#67)"
```

---

### Task 10: Full verification pass

**Files:** none (verification only)

- [ ] **Step 1: Run the complete test suite**

Run: `pytest -q`
Expected: all PASS (existing suites + new `tests/test_watch.py` + `tests/test_jmap.py` additions)

- [ ] **Step 2: Lint**

Run: `ruff check .`
Expected: no errors

- [ ] **Step 3: Confirm the dependency direction holds**

Run: `python -c "import courier.watch; print('ok')"`
Expected: `ok` (watch imports jmap/state/config only — no import cycle)

- [ ] **Step 4: Manual connection smoke test (live, optional)**

With a real handler script, run briefly against the configured account, send a test mail to `--to`, confirm the handler fires, then Ctrl-C for clean shutdown:

Run: `courier watch --to <addr> --from-allow <you> --exec /path/to/echo-handler.sh`
Expected: handler fires within a few seconds of the test mail; Ctrl-C prints "courier watch: stopped" and exits 0.

---

## Self-Review

**Spec coverage:**
- SSE/EventSource transport → Tasks 1, 4 (URL template), 7 (`run`). ✓
- `EmailDelivery` wake type → Task 4 `build_event_source_url` default. ✓
- Delta fetch from watermark → Task 6 `_fetch_delta`. ✓ (Note: recipient filter is applied client-side in `WatchFilter` rather than server-side `to=`, since the matcher runs client-side anyway and the channel is low-volume — a deliberate, documented simplification of the spec's data-flow step 4.)
- Recipient + sender-allowlist matcher → Task 2. ✓
- Exec hook, argv/no-shell, untrusted `COURIER_*` env → Task 5. ✓
- Resilience: exponential backoff, catch-up on reconnect, clean shutdown → Tasks 4, 6, 7, 8. ✓ (Heartbeat-watchdog forced reconnect is covered structurally by the `ping` request + httpx stream timeout surfacing as `httpx.HTTPError`/`TimeoutError` into the backoff loop; an explicit watchdog timer is omitted as YAGNI for v1.)
- Two-layer dedup (watermark + seen-set, restart-safe) → Task 6. ✓
- Config via CLI flags → Task 8. ✓
- launchd template → Task 9. ✓
- Migration: retire 10-min cron → Task 9 CHANGELOG/migration note. ✓
- Tests: fake-SSE fixture, matcher, restart dedup, backoff, catch-up shape → Tasks 2–8. ✓

**Placeholder scan:** No TBD/TODO; every code step shows complete code. The launchd `__PLACEHOLDER__` tokens are intentional template substitution points, not plan gaps.

**Type consistency:** `WatchFilter(recipient, sender_allowlist)`, `ExecDispatcher(command, runner)`, `EmailWatcher(client, state, account_id, watch_filter, dispatcher, ping, backoff_max)`, and `build_watcher(...)` signatures are consistent across Tasks 2–8 and the CLI wiring. Watermark key `watch:<recipient-lowercased>` is identical in `_wm_key` and all tests.

**Deviations noted:** server-side `to=` filter → client-side matcher (justified above); explicit heartbeat watchdog → rely on stream timeout + backoff (YAGNI). Both are conscious, documented choices, not omissions.

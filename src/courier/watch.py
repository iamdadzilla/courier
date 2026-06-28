"""courier watch — JMAP push (SSE) listener that fires a command on new mail.

Pure, testable units (filter, frame parser, backoff, dispatcher, watermark
dedup) with thin network glue (EventSource stream, run loop). See
docs/superpowers/specs/2026-06-28-courier-jmap-push-watch-design.md.
"""

from __future__ import annotations

import asyncio
import os
import shlex
import subprocess
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from typing import Any

import httpx

from .jmap import Email, JMAPClient
from .state import StateStore

WATCH_WATERMARK_PREFIX = "watch:"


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


@dataclass
class ExecDispatcher:
    """Runs a configured command per matched email.

    The command is an argv list run with no shell (``subprocess.Popen`` without
    ``shell=True``), so sender-controlled fields are never interpolated into a
    shell string. Context is handed to the child as environment variables —
    which the handler must treat as untrusted (see spec, "Untrusted env
    values"). Dispatch is fire-and-forget (non-blocking) so a slow handler
    cannot stall the listener; finished children are reaped on the next
    dispatch and on ``reap()`` so the long-lived daemon accumulates no zombies.
    The ``runner`` seam exists for tests.
    """

    command: list[str]
    runner: Callable[..., Any] = subprocess.Popen
    _children: list[Any] = field(default_factory=list, repr=False)

    def dispatch(self, email: Email, matched_recipient: str) -> None:
        self.reap()
        env = {
            **os.environ,
            "COURIER_EMAIL_ID": str(email.id or ""),
            "COURIER_THREAD_ID": str(email.thread_id or ""),
            "COURIER_FROM": str(email.from_address or ""),
            "COURIER_SUBJECT": str(email.subject or ""),
            "COURIER_TO": str(matched_recipient or ""),
            "COURIER_DATE": str(email.date or ""),
        }
        proc = self.runner(self.command, env=env)
        if proc is not None and hasattr(proc, "poll"):
            self._children.append(proc)

    def reap(self) -> None:
        """Drop child handles whose process has exited (poll() reaps it)."""
        self._children = [p for p in self._children if p.poll() is None]


class EmailWatcher:
    """Holds a JMAP push connection and fires the dispatcher on matching mail.

    Dedup is two-layer: a persisted watermark (date + id, in the shared
    ``watermarks`` table under a ``watch:<recipient>`` key) gates across
    restarts, and an in-memory seen-set gates re-delivery within a session.
    The seen-set is seeded from the persisted watermark id so the boundary
    email is never re-fired after a restart. NOTE: this single-id restart
    guarantee assumes JMAP's ``after=`` filter is exclusive (RFC 8621 — only
    receivedAt strictly after the watermark is returned). If a provider
    treats ``after=`` as inclusive, other emails sharing the exact watermark
    timestamp could re-fire once after a restart. Verify against the provider
    before relying on it for high-frequency same-second delivery.
    """

    def __init__(
        self,
        client: JMAPClient,
        state: StateStore,
        account_id: str,
        watch_filter: WatchFilter,
        dispatcher: ExecDispatcher,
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
        self._stop = asyncio.Event()  # consumed by the run loop (Task 7)
        self._got_data = False  # set in listen(); read by run() to reset backoff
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
            # _seen grows per matched email; fine for expected volumes — revisit
            # only if the daemon runs for months without restart.
            self._seen.add(email.id)
            self.dispatcher.dispatch(email, self.filter.recipient)
            dispatched.append(email)
        # Watermark stores only the newest id; restart-dedup of co-timestamped
        # mail relies on exclusive `after=` semantics (see class docstring).
        if newest_date and newest_date != current:
            self.state.set_watermark(
                self.account_id, self._wm_key, newest_date, newest_id
            )
        return dispatched

    async def _handle_wake(self) -> list[Email]:
        return self._process(await self._fetch_delta())

    async def listen(self, lines: AsyncIterator[str]) -> bool:
        """Consume an SSE text-chunk stream, firing one wake per data frame.

        Returns True if any chunk (data or heartbeat) arrived. ``run`` reads
        the ``_got_data`` flag (also set here) rather than this return value,
        since that flag survives the read-timeout exception path; the return
        is retained as a directly-testable signal of stream liveness.
        """
        buffer = ""
        received = False
        async for chunk in lines:
            received = True
            self._got_data = True
            buffer += chunk
            payloads, buffer = parse_sse_frames(buffer)
            for _ in payloads:
                await self._handle_wake()
                if self._stop.is_set():
                    return received
            if self._stop.is_set():
                return received
        return received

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
            self._got_data = False
            try:
                url = self._event_source_url()
                # Read timeout tracks the requested heartbeat: no frame or ping
                # within 2x ping means the connection is dead → reconnect.
                timeout = httpx.Timeout(self.ping * 2, connect=10.0)
                async with self.client.event_source_stream(url, timeout=timeout) as resp:
                    resp.raise_for_status()
                    # Catch-up on (re)connect so drops never lose mail.
                    await self._handle_wake()
                    await self.listen(resp.aiter_text())
            except (httpx.HTTPError, asyncio.TimeoutError):
                pass  # transient — fall through to backoff
            if self._stop.is_set():
                break
            # Reset backoff only if the connection received data (was live),
            # even if it later errored; an immediate drop/empty close backs off.
            attempt = 0 if self._got_data else attempt + 1
            await asyncio.sleep(backoff_delay(attempt, cap=self.backoff_max))

    def stop(self) -> None:
        self._stop.set()


def build_watcher(
    client: JMAPClient,
    state: StateStore,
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

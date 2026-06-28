"""courier watch — JMAP push (SSE) listener that fires a command on new mail.

Pure, testable units (filter, frame parser, backoff, dispatcher, watermark
dedup) with thin network glue (EventSource stream, run loop). See
docs/superpowers/specs/2026-06-28-courier-jmap-push-watch-design.md.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from .jmap import Email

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
            "COURIER_EMAIL_ID": email.id,
            "COURIER_THREAD_ID": email.thread_id,
            "COURIER_FROM": email.from_address,
            "COURIER_SUBJECT": email.subject,
            "COURIER_TO": matched_recipient,
            "COURIER_DATE": email.date,
        }
        proc = self.runner(self.command, env=env)
        if proc is not None and hasattr(proc, "poll"):
            self._children.append(proc)

    def reap(self) -> None:
        """Drop child handles whose process has exited (poll() reaps it)."""
        self._children = [p for p in self._children if p.poll() is None]

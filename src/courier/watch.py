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

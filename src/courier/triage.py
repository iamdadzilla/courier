"""Rule-based email triage classification.

No ML. Just signals that are obvious from headers and metadata.
Learn what rules matter from usage, then improve.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from .jmap import Email
from .state import StateStore

URGENT = "urgent"
NEEDS_REPLY = "needs_reply"
ACTIONABLE = "actionable"
FYI = "fyi"
BULK = "bulk"

URGENCY_KEYWORDS = re.compile(
    r"\b(urgent|asap|emergency|critical|deadline|by eod|by end of day|time.?sensitive|immediate)\b",
    re.IGNORECASE,
)

QUESTION_PATTERNS = re.compile(
    r"(\?|can you|could you|would you|will you|please .+|let me know|thoughts\??|feedback\??|your take)",
    re.IGNORECASE,
)

NOREPLY_PATTERNS = re.compile(
    r"(noreply|no-reply|donotreply|do-not-reply|notifications?@|alerts?@|updates?@|news@|newsletter@|marketing@)",
    re.IGNORECASE,
)

CALENDAR_PATTERNS = re.compile(
    r"(invitation|invite|calendar|\.ics|accepted|declined|tentative|rsvp)",
    re.IGNORECASE,
)


@dataclass
class TriageResult:
    classification: str
    confidence: float
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "classification": self.classification,
            "confidence": self.confidence,
            "reason": self.reason,
        }


def classify_email(
    email: Email,
    state: StateStore | None = None,
    account_id: str = "",
) -> TriageResult:
    """Classify a single email using rule-based signals."""
    subject_and_preview = f"{email.subject} {email.preview}"

    if NOREPLY_PATTERNS.search(email.from_address):
        return TriageResult(BULK, 0.9, f"sender pattern: {email.from_address}")

    if URGENCY_KEYWORDS.search(subject_and_preview):
        match = URGENCY_KEYWORDS.search(subject_and_preview)
        return TriageResult(URGENT, 0.8, f"keyword: '{match.group()}'")

    if QUESTION_PATTERNS.search(email.body_text[:500]) and email.size < 50000:
        confidence = 0.7
        if state and account_id:
            signal = state.get_contact_signal(account_id, email.from_address)
            if signal and signal.get("total_sent", 0) > 0:
                confidence = 0.85
        return TriageResult(NEEDS_REPLY, confidence, "contains question or request")

    if CALENDAR_PATTERNS.search(subject_and_preview):
        return TriageResult(ACTIONABLE, 0.75, "calendar-related")

    if email.in_reply_to and email.size < 50000:
        return TriageResult(ACTIONABLE, 0.6, "part of active thread")

    if email.is_flagged:
        return TriageResult(ACTIONABLE, 0.9, "user-flagged")

    return TriageResult(FYI, 0.5, "no strong signals detected")


def classify_batch(
    emails: list[Email],
    state: StateStore | None = None,
    account_id: str = "",
) -> dict[str, list[tuple[Email, TriageResult]]]:
    """Classify a batch of emails and return them grouped by classification."""
    buckets: dict[str, list[tuple[Email, TriageResult]]] = {
        URGENT: [], NEEDS_REPLY: [], ACTIONABLE: [], FYI: [], BULK: [],
    }

    for email in emails:
        result = classify_email(email, state, account_id)
        buckets[result.classification].append((email, result))

        if state and account_id:
            state.classify_email(
                account_id, email.id, result.classification,
                result.confidence, result.reason,
            )

    return buckets

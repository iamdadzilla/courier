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


# Classification levels
URGENT = "urgent"          # Needs immediate attention
NEEDS_REPLY = "needs_reply"  # Someone is waiting for a response
ACTIONABLE = "actionable"  # Has a clear action item but not urgent
FYI = "fyi"                # Informational, no action needed
BULK = "bulk"              # Newsletters, notifications, marketing

URGENCY_KEYWORDS = re.compile(
    r"\b(urgent|asap|emergency|critical|deadline|by eod|by end of day|time.?sensitive|immediate)\b",
    re.IGNORECASE,
)

QUESTION_PATTERNS = re.compile(
    r"(\?|can you|could you|would you|will you|please .+|let me know|thoughts\??|feedback\??|your take)",
    re.IGNORECASE,
)

NOREPLY_PATTERNS = re.compile(
    r"(noreply|no-reply|donotreply|do-not-reply|notifications?@|alerts?@|updates?@|news@|newsletter@|marketing@|promo(tions?)?@|offers?@|deals@|rewards@|digest@|mailer@|campaign@|bounce@|info@.*\.com)",
    re.IGNORECASE,
)

# Domains that are almost always bulk/marketing — even if they don't match NOREPLY_PATTERNS
BULK_DOMAINS = re.compile(
    r"@(.*\.)?(skymiles|delta\.com|united\.com|aa\.com|marriott|hilton|hyatt|linkedin\.com|glassdoor|indeed|substack|mailchimp|sendgrid|constantcontact|hubspot|marketo)",
    re.IGNORECASE,
)

# Cold outreach signals — sender patterns and subject keywords
COLD_OUTREACH_PATTERNS = re.compile(
    r"\b(raising capital|venture|invest(ment|or|ing)|pitch deck|funding|series [a-d]|angel|startup|partnership opportunity|business opportunity|quick question|intro call|mutual connect|reaching out|thought you.d be interested)\b",
    re.IGNORECASE,
)

CALENDAR_PATTERNS = re.compile(
    r"(invitation|invite|calendar|\.ics|accepted|declined|tentative|rsvp)",
    re.IGNORECASE,
)


@dataclass
class TriageResult:
    """Result of triage classification."""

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
    """Classify a single email using rule-based signals.

    Priority order: urgent > needs_reply > actionable > fyi > bulk
    """
    subject_and_preview = f"{email.subject} {email.preview}"

    # ── Bulk detection (check first — most emails are bulk) ──────
    if NOREPLY_PATTERNS.search(email.from_address):
        return TriageResult(BULK, 0.9, f"sender pattern: {email.from_address}")

    if BULK_DOMAINS.search(email.from_address):
        return TriageResult(BULK, 0.85, f"bulk domain: {email.from_address}")

    # ── Cold outreach detection ─────────────────────────────
    if COLD_OUTREACH_PATTERNS.search(subject_and_preview):
        # Check contact history — if we've never emailed this person, it's cold outreach
        is_known = False
        if state and account_id:
            signal = state.get_contact_signal(account_id, email.from_address)
            if signal and signal.get("total_sent", 0) > 0:
                is_known = True
        if not is_known:
            return TriageResult(BULK, 0.8, f"cold outreach: {email.subject[:50]}")

    # ── Urgent signals ─────────────────────────────────────
    if URGENCY_KEYWORDS.search(subject_and_preview):
        match = URGENCY_KEYWORDS.search(subject_and_preview)
        return TriageResult(URGENT, 0.8, f"keyword: '{match.group()}'")

    # ── Needs reply detection ────────────────────────────────
    # Direct question or explicit request in a short email (not a newsletter)
    if QUESTION_PATTERNS.search(email.body_text[:500]) and email.size < 50000:
        # Check contact history — unknown senders with questions are fyi, not needs_reply
        is_known = False
        confidence = 0.7
        if state and account_id:
            signal = state.get_contact_signal(account_id, email.from_address)
            if signal and signal.get("total_sent", 0) > 0:
                is_known = True
                confidence = 0.85  # We've replied to this person before
        if is_known or email.in_reply_to:
            # Known contact or active thread — this genuinely needs a reply
            return TriageResult(NEEDS_REPLY, confidence, "contains question or request")
        # Unknown sender with a question — demote to fyi (likely cold outreach or marketing)
        return TriageResult(FYI, 0.5, "question from unknown sender")

    # ── Calendar items ─────────────────────────────────────
    if CALENDAR_PATTERNS.search(subject_and_preview):
        return TriageResult(ACTIONABLE, 0.75, "calendar-related")

    # ── Thread participation ───────────────────────────────
    # If we're in the references/in-reply-to chain, it's at least actionable
    if email.in_reply_to and email.size < 50000:
        return TriageResult(ACTIONABLE, 0.6, "part of active thread")

    # ── Flagged by user ────────────────────────────────────
    if email.is_flagged:
        return TriageResult(ACTIONABLE, 0.9, "user-flagged")

    # ── Default: FYI ───────────────────────────────────────
    return TriageResult(FYI, 0.5, "no strong signals detected")


def classify_batch(
    emails: list[Email],
    state: StateStore | None = None,
    account_id: str = "",
) -> dict[str, list[tuple[Email, TriageResult]]]:
    """Classify a batch of emails and return them grouped by classification.

    Returns dict with keys: urgent, needs_reply, actionable, fyi, bulk
    Each value is a list of (email, triage_result) tuples.
    """
    buckets: dict[str, list[tuple[Email, TriageResult]]] = {
        URGENT: [],
        NEEDS_REPLY: [],
        ACTIONABLE: [],
        FYI: [],
        BULK: [],
    }

    for email in emails:
        result = classify_email(email, state, account_id)
        buckets[result.classification].append((email, result))

        # Persist if state store available
        if state and account_id:
            state.classify_email(
                account_id, email.id, result.classification,
                result.confidence, result.reason,
            )

    return buckets

"""Thin JMAP client for Fastmail.

JMAP is JSON-over-HTTP with a session discovery endpoint. This module implements
just enough of RFC 8620/8621 to be a complete email client — no more.
"""

from __future__ import annotations

import contextlib
import html as _html
import mimetypes
import os
import re
from dataclasses import dataclass, field, fields
from datetime import datetime, timezone
from typing import Any

import httpx

from .config import AccountConfig

# ── v0.5.2: HTML email body support ─────────────────────────────────


_VALID_CONTENT_TYPES = ("text/plain", "text/html")


def _validate_content_type(content_type: str) -> None:
    """Raise ValueError if content_type isn't one of the two allowed values."""
    if content_type not in _VALID_CONTENT_TYPES:
        raise ValueError(
            f"content_type must be one of {_VALID_CONTENT_TYPES!r} "
            f"(got {content_type!r})"
        )


def _build_email_body(
    body: str, content_type: str
) -> tuple[list[dict[str, str]], list[dict[str, str]] | None, dict[str, dict[str, str]]]:
    """Build the (textBody, htmlBody, bodyValues) triple for an Email/set payload.

    Plain mode: textBody only, single part.
    HTML mode: multipart/alternative — htmlBody holds the raw HTML, textBody
    gets an auto-generated plain-text twin via ``JMAPClient._strip_to_text``.

    Pure function — no network, no JMAP client needed. Feeds directly into
    the email_obj dict inside create_draft / reply_to / forward.
    """
    _validate_content_type(content_type)
    if content_type == "text/plain":
        return (
            [{"partId": "body", "type": "text/plain"}],
            None,
            {"body": {"value": body}},
        )
    # text/html: multipart/alternative
    plain_fallback = JMAPClient._strip_to_text(body)
    return (
        [{"partId": "text", "type": "text/plain"}],
        [{"partId": "html", "type": "text/html"}],
        {
            "text": {"value": plain_fallback},
            "html": {"value": body},
        },
    )


@dataclass
class JMAPSession:
    """Parsed JMAP session resource."""

    api_url: str
    download_url: str
    upload_url: str
    account_id: str  # primaryAccounts[urn:ietf:params:jmap:mail]
    capabilities: dict[str, Any] = field(default_factory=dict)
    # Per-capability account ids — Fastmail's "personal" account usually
    # serves mail + contacts + calendar from the same accountId, but the
    # JMAP spec allows them to differ, so we discover and store each
    # explicitly. Read from primaryAccounts at connect time.
    contacts_account_id: str | None = None
    # JMAP push: the eventSourceUrl URI-template from the session resource
    # (RFC 8620 §7.3), with {types}/{closeafter}/{ping} placeholders. None
    # when the server doesn't advertise SSE push.
    event_source_url: str | None = None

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


@dataclass
class Attachment:
    """A single attachment on an email (inline or regular)."""

    blob_id: str
    name: str
    type: str  # MIME type
    size: int
    part_id: str = ""
    disposition: str = "attachment"  # "attachment" or "inline"
    cid: str | None = None  # Content-ID for inline images

    def summary_dict(self) -> dict[str, Any]:
        return {
            "blob_id": self.blob_id,
            "name": self.name,
            "type": self.type,
            "size": self.size,
            "disposition": self.disposition,
        }


@dataclass
class Email:
    """Context-window-optimized email representation.

    Not a MIME tree. Just what an AI agent needs to understand and act on an email.
    """

    id: str
    thread_id: str
    mailbox_ids: list[str]
    from_address: str
    from_name: str
    to: list[str]
    cc: list[str]
    subject: str
    date: str
    preview: str  # First ~256 chars
    body_text: str  # Full plain-text body
    is_unread: bool
    is_flagged: bool
    has_attachment: bool
    has_calendar_invite: bool = False  # True if any MIME part is text/calendar
    in_reply_to: str | None = None
    references: list[str] = field(default_factory=list)
    size: int = 0
    attachments: list[Attachment] = field(default_factory=list)
    message_id: list[str] = field(default_factory=list)
    reply_to_addrs: list[str] = field(default_factory=list)
    blob_id: str = ""  # RFC 8621 §4.1.1 — reference to the raw RFC 5322 MIME
    # Bcc is visible to the sender (drafts + sent mail this account created).
    # Default [] keeps older Email(...) constructors working; live fetches
    # always populate this from JMAP. A missing JMAP ``bcc`` key is not
    # coerced to [] — see ``_parse_address_list``.
    bcc: list[str] = field(default_factory=list)
    # RFC 2369 / RFC 8058 unsubscribe metadata. Read-only: Courier never
    # acts on these headers. ``None`` means the header was absent (or the
    # JMAP object did not include the property). Defaults keep older
    # Email(...) constructors working.
    list_unsubscribe: str | None = None
    list_unsubscribe_post: str | None = None

    def summary(
        self,
        max_body: int = 200,
        include_body: bool = True,
    ) -> dict[str, Any]:
        """Token-efficient representation for context windows.

        ``max_body`` defaults to 200 for snippet semantics (v0.5.1) — a tight
        triage-surface bound that keeps ``email_inbox(limit=50)`` inline-readable
        even on HTML-heavy inboxes. Callers that need more characters should
        use ``email_read(email_id)`` instead; that's the full-read path.

        ``include_body=False`` omits the body entirely (v0.5.1 — used by
        ``email_inbox(body_mode="none")``). Metadata only; useful when triage
        can decide from sender/subject/reason alone.
        """
        result: dict[str, Any] = {
            "id": self.id,
            "thread_id": self.thread_id,
            "from": (
                f"{self.from_name} <{self.from_address}>" if self.from_name else self.from_address
            ),
            "to": self.to,
            "cc": self.cc,
            "bcc": self.bcc,
            "subject": self.subject,
            "date": self.date,
            "unread": self.is_unread,
            "flagged": self.is_flagged,
            "has_attachment": self.has_attachment,
            "attachments": [a.summary_dict() for a in self.attachments],
            # Always present so callers can tell "no unsubscribe header"
            # (null) from "not returned". Read-only metadata.
            "list_unsubscribe": self.list_unsubscribe,
            "list_unsubscribe_post": self.list_unsubscribe_post,
        }
        if include_body:
            body = self.body_text[:max_body] + (
                "..." if len(self.body_text) > max_body else ""
            )
            result["body"] = body
        return result


@dataclass
class Draft(Email):
    """A draft email — an Email that's currently sitting in the drafts mailbox.

    Adds three fields beyond Email to support stale-draft alerting (closes #39).

    ``created_at`` reflects the JMAP ``receivedAt`` property — for items
    composed locally via ``Email/set`` (i.e. drafts), this is the first-saved
    time. That's the contract the sweep skill depends on for "draft has been
    sitting unsent for N days" alerting: ``now - created_at`` is the right
    number to threshold.

    ``last_modified_at`` is included for API completeness but currently equals
    ``created_at`` — the JMAP spec does not surface a per-Email modification
    timestamp (you can detect *that* a change happened via ``Email/changes``,
    but not *when* a specific Email was last touched). When/if Fastmail or the
    JMAP spec exposes this, populate it here. For now, document the limitation
    and don't fabricate.

    ``has_been_sent`` is always ``False`` by construction — if an Email is in
    the drafts role mailbox, it hasn't been sent. The field is explicit (not
    inferred from mailbox membership at the call site) so downstream tooling
    doesn't need to re-check.
    """

    created_at: str = ""
    last_modified_at: str = ""
    has_been_sent: bool = False

    @classmethod
    def from_email(cls, email: Email) -> Draft:
        """Wrap an ``Email`` as a ``Draft``, deriving the three extra fields.

        Use this when loading from JMAP — every field on Email is preserved,
        and ``created_at`` / ``last_modified_at`` are seeded from ``date``
        (which itself comes from JMAP ``receivedAt``).
        """
        base = {f.name: getattr(email, f.name) for f in fields(Email)}
        return cls(
            **base,
            created_at=email.date,
            last_modified_at=email.date,
            has_been_sent=False,
        )

    def summary(
        self,
        max_body: int = 200,
        include_body: bool = True,
    ) -> dict[str, Any]:
        """Extends ``Email.summary()`` with the three draft-specific fields."""
        result = super().summary(max_body=max_body, include_body=include_body)
        result["created_at"] = self.created_at
        result["last_modified_at"] = self.last_modified_at
        result["has_been_sent"] = self.has_been_sent
        return result


@dataclass
class Contact:
    """Context-window-optimized representation of a JMAP ContactCard.

    Closes #40 — Phase 1 of sender→contact reconciliation.

    Implemented against RFC 9610 (JMAP for Contacts), which builds on
    RFC 9553 (JSContact). The from_jmap() factory is intentionally
    *defensive*: every JSContact sub-field is optional and structured as
    indexed-objects (``{"0": {...}, "1": {...}}``) rather than arrays, so
    we walk them tolerantly and extract what we can. When Fastmail returns
    a partial card, we don't fail — we return whatever's there with the
    rest as empty defaults.

    Not a faithful round-trip — this is an agent-shaped view for "who is
    this sender?" lookups. For full ContactCard manipulation, call JMAP
    directly.
    """

    id: str
    uid: str = ""
    full_name: str = ""
    given: str = ""
    surname: str = ""
    emails: list[dict[str, str]] = field(default_factory=list)  # [{"address", "label"}]
    phones: list[dict[str, str]] = field(default_factory=list)  # [{"number", "label"}]
    organizations: list[str] = field(default_factory=list)  # company names
    titles: list[str] = field(default_factory=list)  # job titles
    addresses: list[str] = field(default_factory=list)  # formatted address strings
    online_services: list[dict[str, str]] = field(default_factory=list)  # [{"service", "uri"}]
    notes: str = ""
    kind: str = "individual"
    created: str = ""
    updated: str = ""

    @classmethod
    def from_jmap(cls, raw: dict[str, Any]) -> Contact:
        """Parse a JMAP ContactCard response into a flat Contact.

        Tolerant to missing fields — JSContact only requires ``id`` and
        ``addressBookIds``. Everything else is optional.
        """
        # Name — assemble full_name from components (RFC 9553 §2.2.1)
        name_obj = raw.get("name") or {}
        components = name_obj.get("components") or []
        given_parts: list[str] = []
        surname_parts: list[str] = []
        full_parts: list[str] = []
        for c in components:
            kind = c.get("kind", "")
            value = c.get("value", "")
            if not value:
                continue
            full_parts.append(value)
            if kind == "given":
                given_parts.append(value)
            elif kind == "surname":
                surname_parts.append(value)
        # Prefer JSContact's explicit "full" name if provided; otherwise compose
        full_name = name_obj.get("full") or " ".join(full_parts)

        # Emails — indexed object → list of {address, label}
        emails: list[dict[str, str]] = []
        for entry in (raw.get("emails") or {}).values():
            addr = entry.get("address") or ""
            if not addr:
                continue
            label = entry.get("label") or _contexts_to_label(entry.get("contexts"))
            emails.append({"address": addr, "label": label})

        # Phones — same indexed-object pattern
        phones: list[dict[str, str]] = []
        for entry in (raw.get("phones") or {}).values():
            number = entry.get("number") or ""
            if not number:
                continue
            label = entry.get("label") or _contexts_to_label(entry.get("contexts"))
            phones.append({"number": number, "label": label})

        # Organizations — each entry has a `name` and optionally `units`,
        # and titles MAY live as a sibling top-level "titles" object
        organizations: list[str] = []
        for entry in (raw.get("organizations") or {}).values():
            org_name = entry.get("name") or ""
            if org_name:
                organizations.append(org_name)

        titles: list[str] = []
        for entry in (raw.get("titles") or {}).values():
            t = entry.get("name") or entry.get("title") or ""
            if t:
                titles.append(t)

        # Addresses — flatten components to a single line per address
        addresses: list[str] = []
        for entry in (raw.get("addresses") or {}).values():
            full = entry.get("full")
            if full:
                addresses.append(full)
                continue
            parts = [c.get("value", "") for c in (entry.get("components") or [])]
            addr_str = ", ".join(p for p in parts if p)
            if addr_str:
                addresses.append(addr_str)

        # Online services — preserved verbatim for context
        online: list[dict[str, str]] = []
        for entry in (raw.get("onlineServices") or {}).values():
            service = entry.get("service") or entry.get("label") or ""
            uri = entry.get("uri") or entry.get("user") or ""
            if uri:
                online.append({"service": service, "uri": uri})

        # Notes — concatenate; JSContact represents notes as an indexed object
        # of {note: str} entries
        note_chunks: list[str] = []
        for entry in (raw.get("notes") or {}).values():
            n = entry.get("note") or ""
            if n:
                note_chunks.append(n)
        notes = "\n\n".join(note_chunks)

        return cls(
            id=raw.get("id", ""),
            uid=raw.get("uid", ""),
            full_name=full_name.strip(),
            given=" ".join(given_parts),
            surname=" ".join(surname_parts),
            emails=emails,
            phones=phones,
            organizations=organizations,
            titles=titles,
            addresses=addresses,
            online_services=online,
            notes=notes,
            kind=raw.get("kind") or "individual",
            created=raw.get("created", ""),
            updated=raw.get("updated", ""),
        )

    def summary_dict(self) -> dict[str, Any]:
        """Context-efficient view for MCP tool output. Drops empty fields
        so the LLM isn't reading rows of empty values."""
        result: dict[str, Any] = {"id": self.id, "name": self.full_name or self.id}
        if self.organizations:
            result["organization"] = self.organizations[0]  # primary
            if len(self.organizations) > 1:
                result["organizations"] = self.organizations
        if self.titles:
            result["title"] = self.titles[0]
            if len(self.titles) > 1:
                result["titles"] = self.titles
        if self.emails:
            result["emails"] = self.emails
        if self.phones:
            result["phones"] = self.phones
        if self.addresses:
            result["addresses"] = self.addresses
        if self.online_services:
            result["online"] = self.online_services
        if self.notes:
            result["notes"] = self.notes
        if self.updated:
            result["updated"] = self.updated
        return result


def _contexts_to_label(contexts: dict[str, Any] | None) -> str:
    """JSContact contexts ({work: true, private: true}) → comma-joined label."""
    if not contexts:
        return ""
    return ", ".join(k for k, v in contexts.items() if v)


ContactEmailInput = str | dict[str, str]
_EMAIL_CONTEXTS = {"work", "private"}


def _parse_contact_email(entry: ContactEmailInput) -> tuple[str, str | None]:
    if isinstance(entry, str):
        return entry, None
    if not isinstance(entry, dict):
        raise ValueError("Contact email must be an address string or an object")
    if set(entry) - {"address", "label"}:
        raise ValueError("Contact email objects support address and label only")
    address = entry.get("address")
    if not isinstance(address, str) or not address.strip():
        raise ValueError("Contact email address must be a non-empty string")
    label = entry.get("label")
    if "label" in entry and not isinstance(label, str):
        raise ValueError("Contact email label must be a string")
    return address.strip(), (label.strip() or None) if label is not None else None


def _label_contact_email(entry: dict[str, Any], label: str) -> dict[str, Any]:
    """Set a JSContact email's context or custom label, preserving other properties."""
    updated = {key: value for key, value in entry.items() if key not in {"label", "contexts"}}
    contexts = {
        key: value for key, value in (entry.get("contexts") or {}).items()
        if key not in _EMAIL_CONTEXTS
    }
    if label.lower() in _EMAIL_CONTEXTS:
        contexts[label.lower()] = True
    else:
        updated["label"] = label
    if contexts:
        updated["contexts"] = contexts
    return updated


def _parse_address_list(raw: dict[str, Any], field: str) -> list[str]:
    """Extract email addresses from a JMAP ``EmailAddress[] | null`` property.

    RFC 8621: ``null`` means the header was absent → ``[]``. A missing key
    is different: the property was not fetched, or a cached/partial object
    never stored it. Coercing that to ``[]`` would report "nobody was
    copied" when the truth is "unknown", so this raises instead.
    """
    if field not in raw:
        raise ValueError(
            f"JMAP Email is missing {field!r}; refusing to treat a missing "
            "recipient list as empty"
        )
    value = raw[field]
    if value is None:
        return []
    return [a.get("email", "") for a in value]


# JMAP Email/get property names for RFC 8621 §4.1.3 header forms.
# ``asText`` returns the unfolded header value, or null when absent.
LIST_UNSUBSCRIBE_PROP = "header:List-Unsubscribe:asText"
LIST_UNSUBSCRIBE_POST_PROP = "header:List-Unsubscribe-Post:asText"


def _parse_optional_header(raw: dict[str, Any], key: str) -> str | None:
    """Extract a JMAP ``header:Name:asText`` value.

    RFC 8621: the property is ``null`` when the header is absent. A missing
    key means the property was not fetched (legacy fixtures, partial
    objects) — treat that as absent rather than inventing a value. A
    non-string, non-null payload is a protocol error and raises.
    """
    if key not in raw:
        return None
    value = raw[key]
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(
            f"JMAP Email {key!r} must be a string or null (got {type(value).__name__})"
        )
    text = value.strip()
    return text or None


def _first_or_str(value: Any) -> str | None:
    """Normalize a JMAP field that may be a string, a list of strings, or None.

    RFC 8621 Email.inReplyTo is defined as String[], but some clients have
    historically received/passed it as a single String. This helper returns
    the first element of a list, the string itself, or None.
    """
    if value is None:
        return None
    if isinstance(value, list):
        return value[0] if value else None
    return value


class JMAPClient:
    """Async JMAP client for email operations."""

    MAIL_PROPERTIES = [
        "id", "blobId", "threadId", "mailboxIds", "from", "to", "cc", "bcc",
        "subject", "receivedAt", "preview", "textBody", "htmlBody",
        "bodyStructure", "bodyValues", "keywords", "hasAttachment",
        "inReplyTo", "references", "size", "messageId", "replyTo",
        LIST_UNSUBSCRIBE_PROP, LIST_UNSUBSCRIBE_POST_PROP,
    ]

    # ── v0.5.2: HTML body support — stripper for plain-text fallback ─────

    @staticmethod
    def _strip_to_text(html: str) -> str:
        """Zero-dep HTML → readable plain-text fallback.

        Used to auto-generate the ``textBody`` twin of an HTML ``htmlBody``
        in ``multipart/alternative`` sends — so plain-text-only receivers
        still get a legible version.

        Rules (applied in order):
          1. Decode HTML entities via ``html.unescape``.
          2. Anchors become ``text (url)`` — link destinations are
             important enough to keep inline.
          3. ``<br>``, ``<br/>``, ``<br />`` → single newline.
          4. ``<li>`` → ``\\n- `` (dash bullet).
          5. Block-closing tags (``</p>``, ``</div>``, ``</h1>..</h6>``,
             ``</ul>``, ``</ol>``, ``</blockquote>``) → paragraph break.
          6. All remaining tags are dropped.
          7. Runs of 3+ newlines collapse to exactly 2.
          8. Leading/trailing whitespace trimmed.

        Not a full HTML → Markdown converter. Good enough for what typical
        email clients send (paragraphs, bold, lists, links). If we see
        messages in the wild that strip badly, replace with ``html2text``.
        """
        if not html:
            return ""

        # 2. Anchors first (before dropping tags) so href survives.
        s = re.sub(
            r"<a\s+[^>]*?href=['\"]([^'\"]+)['\"][^>]*>(.*?)</a>",
            r"\2 (\1)",
            html,
            flags=re.DOTALL | re.IGNORECASE,
        )
        # 3. Line breaks.
        s = re.sub(r"<br\s*/?>", "\n", s, flags=re.IGNORECASE)
        # 4. List items — one per line, dash bullet.
        s = re.sub(r"<li[^>]*>", "\n- ", s, flags=re.IGNORECASE)
        # 5. Block-closing tags → paragraph break.
        s = re.sub(
            r"</(p|div|h[1-6]|ul|ol|blockquote|tr)>",
            "\n\n",
            s,
            flags=re.IGNORECASE,
        )
        # 6. Everything else: drop the tag, keep content.
        s = re.sub(r"<[^>]+>", "", s)
        # 1. Decode entities after tag removal so raw entities in text survive.
        s = _html.unescape(s)
        # 7. Collapse runs of 3+ newlines.
        s = re.sub(r"\n{3,}", "\n\n", s)
        # 8. Trim overall.
        return s.strip()

    def __init__(self, account: AccountConfig):
        self.account = account
        self.session: JMAPSession | None = None
        # Identity cache (closes #47) — identities change rarely; one
        # Identity/get per client lifetime.
        self._identities: list[dict[str, Any]] | None = None
        self._client = httpx.AsyncClient(
            headers={
                "Authorization": f"Bearer {account.api_token}",
                "Content-Type": "application/json",
            },
            timeout=30.0,
        )

    async def connect(self) -> JMAPSession:
        """Discover JMAP session and capabilities."""
        resp = await self._client.get(self.account.jmap_url)
        resp.raise_for_status()
        self.session = JMAPSession.from_session_resource(resp.json())
        return self.session

    def event_source_stream(
        self, url: str, timeout: Any = httpx.USE_CLIENT_DEFAULT
    ) -> contextlib.AbstractAsyncContextManager["httpx.Response"]:
        """Open the JMAP push SSE stream. Network glue — no unit test."""
        return self._client.stream("GET", url, timeout=timeout)

    async def _call(
        self,
        method_calls: list[list],
        extra_using: list[str] | None = None,
    ) -> list[list]:
        """Execute JMAP method calls.

        ``extra_using`` adds capability URIs to the default mail/submission
        set — e.g. ``urn:ietf:params:jmap:contacts`` for ContactCard/* methods.
        Required by the JMAP spec (§3.3): the server only accepts method calls
        for capabilities the request declared.
        """
        if not self.session:
            await self.connect()

        using = [
            "urn:ietf:params:jmap:core",
            "urn:ietf:params:jmap:mail",
            "urn:ietf:params:jmap:submission",
        ]
        if extra_using:
            using.extend(extra_using)
        payload = {
            "using": using,
            "methodCalls": method_calls,
        }

        resp = await self._client.post(self.session.api_url, json=payload)
        resp.raise_for_status()
        return resp.json()["methodResponses"]

    @staticmethod
    def _has_calendar_part(structure: dict[str, Any] | None) -> bool:
        """Walk JMAP bodyStructure tree looking for text/calendar MIME parts."""
        if not structure:
            return False
        mime = (structure.get("type", "") + "/" + structure.get("subtype", "")).lower()
        if mime == "text/calendar":
            return True
        # JMAP also uses a flat "type" field like "text/calendar" in some implementations
        if structure.get("type", "").lower() == "text/calendar":
            return True
        for sub in structure.get("subParts", []):
            if JMAPClient._has_calendar_part(sub):
                return True
        return False

    @staticmethod
    def _extract_attachments(
        structure: dict[str, Any] | None,
        text_body_part_ids: set[str] | None = None,
    ) -> list[Attachment]:
        """Walk bodyStructure and collect attachment parts.

        A part is an attachment if it has a blobId AND either:
          - disposition=="attachment", OR
          - disposition=="inline" AND has a filename (inline images with names), OR
          - it's a leaf with blobId that isn't part of textBody/htmlBody
        """
        text_ids = text_body_part_ids or set()
        found: list[Attachment] = []

        def walk(p: dict[str, Any]) -> None:
            if not p:
                return
            sub_parts = p.get("subParts") or []
            if sub_parts:
                for sp in sub_parts:
                    walk(sp)
                return
            # Leaf part
            blob_id = p.get("blobId")
            if not blob_id:
                return
            part_id = p.get("partId", "")
            # Skip the email body itself
            if part_id and part_id in text_ids:
                return
            disposition = (p.get("disposition") or "").lower()
            name = p.get("name") or ""
            # JMAP uses type+subtype or "type" field; normalize
            mime_type = p.get("type", "")
            if p.get("subtype"):
                mime_type = f"{mime_type}/{p['subtype']}"
            # Any leaf part with a blobId that isn't part of the body is an
            # attachment (inline image without a partId, .ics calendar invite,
            # signed application/pkcs7, etc.). Skip only plain-text/html leafs
            # with no name — those are stray body representations.
            mt_lower = mime_type.lower()
            is_stray_body = (
                mt_lower in ("text/plain", "text/html") and not name
                and disposition != "attachment"
            )
            if is_stray_body:
                return
            found.append(Attachment(
                blob_id=blob_id,
                name=name or f"part-{part_id}",
                type=mime_type or "application/octet-stream",
                size=int(p.get("size", 0)),
                part_id=part_id,
                disposition=disposition or "attachment",
                cid=p.get("cid"),
            ))

        walk(structure or {})
        return found

    @staticmethod
    def _compute_path(mailbox_id: str, mailboxes: list[dict[str, Any]]) -> str:
        """Walk parentId chain to build a slash-separated path.

        Cycle-safe: bails out after 20 hops.
        """
        by_id = {mb["id"]: mb for mb in mailboxes}
        parts: list[str] = []
        seen: set[str] = set()
        cur = mailbox_id
        for _ in range(20):
            if cur in seen or cur not in by_id:
                break
            seen.add(cur)
            mb = by_id[cur]
            parts.append(mb.get("name", ""))
            parent = mb.get("parentId")
            if not parent:
                break
            cur = parent
        return "/".join(reversed(parts))

    @staticmethod
    def _resolve_mailbox(target: str, mailboxes: list[dict[str, Any]]) -> str:
        """Resolve a mailbox identifier to its JMAP ID.

        Resolution order:
          1. Exact ID match
          2. Full path (e.g. 'Clients/Acme')
          3. Unique leaf name (fails if ambiguous)

        Raises ValueError if not found or ambiguous.
        """
        by_id = {mb["id"]: mb for mb in mailboxes}
        # 1. ID
        if target in by_id:
            return target
        # 2. Path
        if "/" in target:
            for mb in mailboxes:
                if JMAPClient._compute_path(mb["id"], mailboxes) == target:
                    return mb["id"]
            raise ValueError(f"Mailbox path {target!r} not found")
        # 3. Leaf name
        matches = [mb for mb in mailboxes if mb.get("name") == target]
        if not matches:
            raise ValueError(f"Mailbox {target!r} not found")
        if len(matches) > 1:
            paths = [JMAPClient._compute_path(m["id"], mailboxes) for m in matches]
            raise ValueError(
                f"Mailbox name {target!r} is ambiguous — matches: {paths}. "
                "Use the full path."
            )
        return matches[0]["id"]

    @staticmethod
    def _build_reply_headers(
        original: "Email",
        body: str,
        cc: list[dict[str, str]] | None,
        include_quote: bool = False,
        content_type: str = "text/plain",
    ) -> dict[str, Any]:
        """Compose reply fields from the original email.

        Returns a dict with keys: subject, in_reply_to, references, to, cc, body.

        ``content_type`` (v0.5.2) determines how ``include_quote`` renders the
        quoted-original block:
          - ``"text/plain"``: ``> ``-prefixed attribution + body_text lines
          - ``"text/html"``: ``<blockquote><pre>…</pre></blockquote>`` with
            HTML-escaped body_text, since we don't retain the original's HTML
            body. Loses original formatting but is injection-safe.
        """
        # Subject: add "Re: " if not already there (case-insensitive)
        subj = original.subject or ""
        if subj.lower().startswith("re:"):
            reply_subject = subj
        else:
            reply_subject = f"Re: {subj}"

        # In-Reply-To: first Message-ID header of the original
        orig_mid = original.message_id[0] if original.message_id else ""

        # References: original.references + original Message-ID (deduped, ordered)
        refs = list(original.references or [])
        if orig_mid and orig_mid not in refs:
            refs.append(orig_mid)

        # To: Reply-To if present, else From
        if original.reply_to_addrs:
            to = [{"email": addr} for addr in original.reply_to_addrs]
        else:
            to_entry: dict[str, str] = {"email": original.from_address}
            if original.from_name:
                to_entry["name"] = original.from_name
            to = [to_entry]

        # Body: optionally prepend quoted original. Shape depends on content_type.
        if include_quote and original.body_text:
            if content_type == "text/html":
                escaped = _html.escape(original.body_text)
                attribution = (
                    f"On {_html.escape(original.date)}, "
                    f"{_html.escape(original.from_name)} "
                    f"&lt;{_html.escape(original.from_address)}&gt; wrote:"
                )
                body = (
                    f"{body}<br><br>{attribution}"
                    f"<blockquote><pre>{escaped}</pre></blockquote>"
                )
            else:
                attribution = (
                    f"On {original.date}, {original.from_name} "
                    f"<{original.from_address}> wrote:\n"
                )
                quoted = "\n".join(
                    f"> {line}" for line in original.body_text.splitlines()
                )
                body = f"{body}\n\n{attribution}{quoted}"

        return {
            "subject": reply_subject,
            "in_reply_to": orig_mid,
            "references": refs,
            "to": to,
            "cc": cc,
            "body": body,
        }

    @staticmethod
    def _build_forward_headers(
        original: "Email",
        to: list[dict[str, str]],
        cc: list[dict[str, str]] | None = None,
    ) -> dict[str, Any]:
        """Compose forward fields from the original email.

        Unlike reply, forward starts a new thread — no In-Reply-To — but
        still chains References for client-side threading heuristics.
        Returns a dict with keys: subject, references, to, cc.
        """
        subj = original.subject or ""
        fwd_subject = subj if subj.lower().startswith("fwd:") else f"Fwd: {subj}"

        orig_mid = original.message_id[0] if original.message_id else ""
        refs = list(original.references or [])
        if orig_mid and orig_mid not in refs:
            refs.append(orig_mid)

        return {
            "subject": fwd_subject,
            "references": refs,
            "to": to,
            "cc": cc,
        }

    def _parse_email(self, raw: dict[str, Any]) -> Email:
        """Parse JMAP Email object into our optimized representation."""
        from_addr = raw.get("from", [{}])
        first_from = from_addr[0] if from_addr else {}

        # Extract plain text body
        body_text = ""
        body_values = raw.get("bodyValues", {})
        for part in raw.get("textBody", []):
            part_id = part.get("partId", "")
            if part_id in body_values:
                body_text += body_values[part_id].get("value", "")

        keywords = raw.get("keywords", {})

        # Detect calendar invite via MIME structure
        structure = raw.get("bodyStructure")
        has_calendar = self._has_calendar_part(structure)

        # Extract attachments, excluding the body parts themselves
        text_body_part_ids = {p.get("partId", "") for p in raw.get("textBody", []) or []}
        html_body_part_ids = {p.get("partId", "") for p in raw.get("htmlBody", []) or []}
        body_part_ids = text_body_part_ids | html_body_part_ids
        attachments = self._extract_attachments(structure, body_part_ids)

        return Email(
            id=raw["id"],
            thread_id=raw.get("threadId", ""),
            mailbox_ids=list(raw.get("mailboxIds", {}).keys()),
            from_address=first_from.get("email", ""),
            from_name=first_from.get("name", ""),
            to=_parse_address_list(raw, "to"),
            cc=_parse_address_list(raw, "cc"),
            bcc=_parse_address_list(raw, "bcc"),
            subject=raw.get("subject", ""),
            date=raw.get("receivedAt", ""),
            preview=raw.get("preview", ""),
            body_text=body_text,
            is_unread=not keywords.get("$seen", False),
            is_flagged=keywords.get("$flagged", False),
            has_attachment=raw.get("hasAttachment", False),
            has_calendar_invite=has_calendar,
            in_reply_to=_first_or_str(raw.get("inReplyTo")),
            references=raw.get("references", []) or [],
            size=raw.get("size", 0),
            attachments=attachments,
            message_id=raw.get("messageId") or [],
            reply_to_addrs=[a.get("email", "") for a in raw.get("replyTo") or []],
            blob_id=raw.get("blobId", ""),
            list_unsubscribe=_parse_optional_header(raw, LIST_UNSUBSCRIBE_PROP),
            list_unsubscribe_post=_parse_optional_header(raw, LIST_UNSUBSCRIBE_POST_PROP),
        )

    # ── Query operations ─────────────────────────────────────────────

    async def get_mailboxes(self) -> list[dict[str, Any]]:
        """List all mailboxes (folders/labels)."""
        responses = await self._call([
            ["Mailbox/get", {"accountId": self.session.account_id}, "0"],
        ])
        return responses[0][1].get("list", [])

    async def list_mailboxes_enriched(self) -> list[dict[str, Any]]:
        """Get mailboxes with computed path + summary-shaped output."""
        mailboxes = await self.get_mailboxes()
        return [
            {
                "id": mb["id"],
                "name": mb.get("name", ""),
                "path": self._compute_path(mb["id"], mailboxes),
                "role": mb.get("role") or "",
                "parent_id": mb.get("parentId") or "",
                "total_emails": mb.get("totalEmails", 0),
                "unread_emails": mb.get("unreadEmails", 0),
                "sort_order": mb.get("sortOrder", 0),
            }
            for mb in mailboxes
        ]

    async def get_mailbox_id(self, role: str = "inbox") -> str:
        """Get mailbox ID by role (inbox, drafts, sent, trash, archive, junk)."""
        mailboxes = await self.get_mailboxes()
        for mb in mailboxes:
            if mb.get("role") == role:
                return mb["id"]
        raise ValueError(f"No mailbox with role '{role}'")

    async def create_mailbox(
        self, name: str, parent_id: str | None = None
    ) -> str:
        """Create a mailbox. Returns the new mailbox ID.

        Idempotent at the caller's level: check existence before calling.
        """
        create_obj: dict[str, Any] = {"name": name}
        if parent_id:
            create_obj["parentId"] = parent_id
        responses = await self._call([
            [
                "Mailbox/set",
                {
                    "accountId": self.session.account_id,
                    "create": {"new": create_obj},
                },
                "0",
            ],
        ])
        created = responses[0][1].get("created") or {}
        if "new" not in created:
            not_created = responses[0][1].get("notCreated") or {}
            err = not_created.get("new", not_created)
            err_type = err.get("type", "unknown") if isinstance(err, dict) else "unknown"
            err_desc = err.get("description", err) if isinstance(err, dict) else err
            raise RuntimeError(f"Mailbox create failed ({err_type}): {err_desc}")
        return created["new"]["id"]

    # ── Mailbox create / update (v0.9.6, #89) ────────────────────────

    # RFC 8621 §2 role names plus the ones Fastmail adds. A user-created
    # top-level folder may not shadow any of these.
    _RESERVED_ROLE_NAMES = frozenset({
        "all", "archive", "drafts", "flagged", "important", "inbox",
        "junk", "sent", "subscribed", "trash",
    })

    @staticmethod
    def _normalize_mailbox_name(name: str) -> str:
        """Trim and collapse internal whitespace runs to one space.

        This is the form a new name is *stored* in. Comparison also
        casefolds (see ``_mailbox_name_key``).
        """
        if not isinstance(name, str):
            raise ValueError(f"Mailbox name must be a string, got {type(name).__name__}")
        cleaned = " ".join(name.split())
        if not cleaned:
            raise ValueError("Mailbox name must not be empty")
        if "/" in cleaned:
            raise ValueError(
                f"Mailbox name {name!r} contains '/', which is the path separator. "
                "Pass the leaf name in `name` and the containing folder in `parent`."
            )
        return cleaned

    @staticmethod
    def _mailbox_name_key(name: str) -> str:
        """Duplicate-comparison key: trimmed, whitespace-collapsed, casefolded."""
        return " ".join(name.split()).casefold()

    @staticmethod
    def _mailbox_view(
        mailboxes: list[dict[str, Any]], mailbox_id: str
    ) -> dict[str, Any]:
        mb = next(m for m in mailboxes if m["id"] == mailbox_id)
        return {
            "id": mb["id"],
            "name": mb.get("name", ""),
            "path": JMAPClient._compute_path(mb["id"], mailboxes),
            "parent_id": mb.get("parentId") or "",
            "isSubscribed": bool(mb.get("isSubscribed")),
        }

    @staticmethod
    def _check_mailbox_name_free(
        key: str,
        display: str,
        parent_id: str | None,
        mailboxes: list[dict[str, Any]],
        exclude_id: str | None = None,
    ) -> dict[str, Any] | None:
        """Check ``key`` against the siblings under ``parent_id``.

        Returns the matching non-role sibling (a duplicate), or None if the
        name is free. Raises ValueError for a role-mailbox collision at top
        level — those are never duplicates to reuse, always errors.
        """
        siblings = [
            m for m in mailboxes
            if (m.get("parentId") or None) == (parent_id or None) and m["id"] != exclude_id
        ]
        if not parent_id:
            reserved = set(JMAPClient._RESERVED_ROLE_NAMES)
            for m in siblings:
                if m.get("role"):
                    reserved.add(JMAPClient._mailbox_name_key(m.get("name", "")))
                    reserved.add(str(m["role"]).casefold())
            if key in reserved:
                raise ValueError(
                    f"Refusing {display!r}: it collides with a system (role) mailbox "
                    "at top level. Pick a different name or put it under a parent folder."
                )
        for m in siblings:
            if JMAPClient._mailbox_name_key(m.get("name", "")) == key:
                return m
        return None

    @staticmethod
    def _raise_mailbox_set_error(action: str, err: Any) -> None:
        err_type = err.get("type", "unknown") if isinstance(err, dict) else "unknown"
        desc = err.get("description") if isinstance(err, dict) else None
        desc = desc or (err if not isinstance(err, dict) else "no description")
        msg = f"Mailbox {action} failed ({err_type}): {desc}"
        if err_type in ("forbidden", "accountReadOnly", "readOnly"):
            msg += (
                ". The configured Fastmail API token lacks permission to modify "
                "mailboxes (Mailbox/set). Use a token with write access to Mail, "
                "or create/rename the folder in Fastmail by hand."
            )
        raise RuntimeError(msg)

    async def _mailbox_set(self, args: dict[str, Any], action: str) -> dict[str, Any]:
        responses = await self._call([
            ["Mailbox/set", {"accountId": self.session.account_id, **args}, "0"],
        ])
        name, body = responses[0][0], responses[0][1]
        if name == "error":
            self._raise_mailbox_set_error(action, body)
        return body

    async def mailbox_create(
        self, name: str, parent: str | None = None, subscribe: bool = True
    ) -> dict[str, Any]:
        """Create a mailbox, idempotently (#89).

        ``parent`` is an id, name, or path (same resolution as ``email_move``);
        None means top level. A sibling whose name matches after trimming,
        whitespace-collapsing and casefolding is returned as-is with
        ``created: False`` — never renamed. New mailboxes are subscribed
        unless ``subscribe=False`` (an unsubscribed folder is hidden in
        Fastmail web and iOS).
        """
        clean = self._normalize_mailbox_name(name)
        mailboxes = await self.get_mailboxes()
        parent_id = self._resolve_mailbox(parent, mailboxes) if parent else None

        existing = self._check_mailbox_name_free(
            self._mailbox_name_key(clean), clean, parent_id, mailboxes
        )
        if existing is not None:
            return {**self._mailbox_view(mailboxes, existing["id"]), "created": False}

        create_obj: dict[str, Any] = {"name": clean, "isSubscribed": bool(subscribe)}
        if parent_id:
            create_obj["parentId"] = parent_id
        body = await self._mailbox_set({"create": {"new": create_obj}}, "create")
        created = body.get("created") or {}
        if "new" not in created:
            not_created = body.get("notCreated") or {}
            self._raise_mailbox_set_error("create", not_created.get("new", not_created))
        new_id = created["new"]["id"]
        fresh = {
            "id": new_id,
            "name": clean,
            "parentId": parent_id,
            "isSubscribed": created["new"].get("isSubscribed", bool(subscribe)),
        }
        return {**self._mailbox_view([*mailboxes, fresh], new_id), "created": True}

    async def mailbox_update(
        self,
        mailbox: str,
        name: str | None = None,
        parent: str | None = None,
        subscribe: bool | None = None,
    ) -> dict[str, Any]:
        """Rename, move, or (un)subscribe an existing mailbox (#89).

        ``parent=None`` leaves the parent unchanged; ``parent=""`` moves the
        mailbox to top level. Role mailboxes (inbox, sent, ...) are refused.
        A rename or move that would collide with a different sibling under
        the destination parent is refused.
        """
        if name is None and parent is None and subscribe is None:
            raise ValueError("mailbox_update needs at least one of name, parent, subscribe")
        mailboxes = await self.get_mailboxes()
        target_id = self._resolve_mailbox(mailbox, mailboxes)
        target = next(m for m in mailboxes if m["id"] == target_id)
        if target.get("role"):
            raise ValueError(
                f"Refusing to modify {target.get('name')!r}: it is a system mailbox "
                f"(role {target['role']!r})."
            )

        update: dict[str, Any] = {}
        new_name = target.get("name", "")
        new_parent = target.get("parentId") or None
        if name is not None:
            new_name = self._normalize_mailbox_name(name)
            update["name"] = new_name
        if parent is not None:
            new_parent = self._resolve_mailbox(parent, mailboxes) if parent else None
            if new_parent == target_id:
                raise ValueError("A mailbox cannot be its own parent")
            by_id = {m["id"]: m for m in mailboxes}
            cur = new_parent
            while cur:
                if cur == target_id:
                    raise ValueError("Cannot move a mailbox under one of its own subfolders")
                cur = (by_id.get(cur) or {}).get("parentId")
            update["parentId"] = new_parent
        if subscribe is not None:
            update["isSubscribed"] = bool(subscribe)

        if "name" in update or "parentId" in update:
            clash = self._check_mailbox_name_free(
                self._mailbox_name_key(new_name), new_name, new_parent, mailboxes,
                exclude_id=target_id,
            )
            if clash is not None:
                clash_path = self._compute_path(clash["id"], mailboxes)
                raise ValueError(
                    f"Refusing: {new_name!r} already exists under that parent "
                    f"({clash_path!r}, id {clash['id']})."
                )

        body = await self._mailbox_set({"update": {target_id: update}}, "update")
        if target_id not in (body.get("updated") or {}):
            not_updated = body.get("notUpdated") or {}
            self._raise_mailbox_set_error("update", not_updated.get(target_id, not_updated))
        merged = [
            {**m, **update} if m["id"] == target_id else m for m in mailboxes
        ]
        return {
            **self._mailbox_view(merged, target_id),
            "updated_fields": list(update),
        }

    async def list_emails(
        self,
        mailbox_id: str | None = None,
        limit: int = 50,
        position: int = 0,
        sort: str = "receivedAt",
        ascending: bool = False,
    ) -> list[Email]:
        """List emails from a mailbox with full body text."""
        if not mailbox_id:
            mailbox_id = await self.get_mailbox_id("inbox")

        responses = await self._call([
            [
                "Email/query",
                {
                    "accountId": self.session.account_id,
                    "filter": {"inMailbox": mailbox_id},
                    "sort": [{"property": sort, "isAscending": ascending}],
                    "position": position,
                    "limit": limit,
                },
                "0",
            ],
            [
                "Email/get",
                {
                    "accountId": self.session.account_id,
                    "#ids": {"resultOf": "0", "name": "Email/query", "path": "/ids"},
                    "properties": self.MAIL_PROPERTIES,
                    "fetchTextBodyValues": True,
                },
                "1",
            ],
        ])

        emails_data = responses[1][1].get("list", [])
        return [self._parse_email(e) for e in emails_data]

    @staticmethod
    def _normalize_utcdate(value: str) -> str:
        """Ensure a date string is full UTCDate for JMAP (RFC 8621).

        JMAP's ``after`` and ``before`` filters require strict UTCDate
        format (``YYYY-MM-DDTHH:MM:SSZ``) — Fastmail silently returns
        empty results for anything non-conforming (bare dates, microseconds,
        non-Z UTC offsets, non-UTC timezones).

        Accepts any ISO-8601 string Python can parse and coerces it:
            "2026-04-11"                    → "2026-04-11T00:00:00Z"
            "2026-04-17T18:16:23"           → "2026-04-17T18:16:23Z"
            "2026-04-17T18:16:23.454444+00:00" → "2026-04-17T18:16:23Z"
            "2026-04-17T18:16:23Z"          → "2026-04-17T18:16:23Z"

        Rejects non-UTC offsets (e.g. ``-05:00``) with ValueError — the
        caller should convert to UTC explicitly rather than have the
        normalizer silently shift the instant. Also rejects malformed
        input (e.g. ``""`` or ``"not-a-date"``) with ValueError rather
        than silently producing a bogus string.
        """
        # Let datetime.fromisoformat do all the validation. On 3.11+ it
        # accepts bare dates, naive datetimes, 'Z', '+00:00', microseconds,
        # and the space separator. Everything we want — anything it
        # rejects is malformed and becomes a useful ValueError.
        try:
            parsed = datetime.fromisoformat(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f"Invalid ISO-8601 datetime {value!r}: {exc}"
            ) from exc

        if parsed.tzinfo is None:
            # Naive → treat as UTC (matches prior behavior of appending 'Z')
            return parsed.replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")

        if parsed.utcoffset() != timezone.utc.utcoffset(parsed):
            raise ValueError(
                f"UTCDate must be UTC (got offset {parsed.utcoffset()}). "
                f"Convert to UTC before passing to JMAP filter."
            )

        return parsed.astimezone(timezone.utc).replace(microsecond=0).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )

    _ORIGINAL_MESSAGE_RE = re.compile(
        r"^-{2,}\s*Original Message\s*-{2,}\s*$", re.IGNORECASE
    )
    _ON_WROTE_RE = re.compile(r"^On .+wrote:\s*$")

    @staticmethod
    def _strip_quoted_reply(body: str) -> str:
        """Trim quoted-reply noise from the end of an email body.

        Handles three common patterns: Outlook "-----Original Message-----"
        headers, Gmail/RFC "On <date>, <sender> wrote:" attributions, and
        bare trailing ``>``-prefixed blocks. Cuts at the earliest match.
        """
        if not body:
            return ""
        lines = body.splitlines()
        cut = len(lines)
        for i, line in enumerate(lines):
            stripped = line.strip()
            if JMAPClient._ORIGINAL_MESSAGE_RE.match(stripped):
                cut = i
                break
            if JMAPClient._ON_WROTE_RE.match(stripped):
                cut = i
                break
            if line.startswith(">") and any(
                not prev.startswith(">") and prev.strip() for prev in lines[:i]
            ):
                cut = i
                break
        return "\n".join(lines[:cut]).rstrip()

    async def search_emails(
        self,
        query: str | None = None,
        from_addr: str | None = None,
        subject: str | None = None,
        after: str | None = None,
        before: str | None = None,
        has_attachment: bool | None = None,
        is_unread: bool | None = None,
        mailbox_id: str | None = None,
        limit: int = 50,
    ) -> list[Email]:
        """Search emails with flexible filters."""
        filter_obj: dict[str, Any] = {}
        if query:
            filter_obj["text"] = query
        if from_addr:
            filter_obj["from"] = from_addr
        if subject:
            filter_obj["subject"] = subject
        if after:
            filter_obj["after"] = self._normalize_utcdate(after)
        if before:
            filter_obj["before"] = self._normalize_utcdate(before)
        if has_attachment is not None:
            filter_obj["hasAttachment"] = has_attachment
        if is_unread is not None:
            filter_obj["hasKeyword" if not is_unread else "notKeyword"] = "$seen"
        if mailbox_id:
            filter_obj["inMailbox"] = mailbox_id

        responses = await self._call([
            [
                "Email/query",
                {
                    "accountId": self.session.account_id,
                    "filter": filter_obj,
                    "sort": [{"property": "receivedAt", "isAscending": False}],
                    "limit": limit,
                },
                "0",
            ],
            [
                "Email/get",
                {
                    "accountId": self.session.account_id,
                    "#ids": {"resultOf": "0", "name": "Email/query", "path": "/ids"},
                    "properties": self.MAIL_PROPERTIES,
                    "fetchTextBodyValues": True,
                },
                "1",
            ],
        ])

        emails_data = responses[1][1].get("list", [])
        return [self._parse_email(e) for e in emails_data]

    async def list_sent(self, after: str, limit: int = 20) -> list[Email]:
        """List messages from the Sent mailbox since ``after``.

        Dedicated primitive for "what did I send recently?" — promotes a
        pattern that previously required a manual ``from:me`` search chain.
        """
        sent_id = await self.get_mailbox_id("sent")
        return await self.search_emails(
            mailbox_id=sent_id,
            after=after,
            limit=limit,
        )

    async def list_drafts(self, limit: int = 50) -> list[Draft]:
        """List items currently in the Drafts role mailbox (closes #39).

        Returns the items in the ``drafts`` role mailbox at call time —
        not a cached snapshot. The drafts mailbox is resolved by ``role``
        (not by hardcoded ID) so the method works across Fastmail accounts
        and follows the mailbox if its ID ever changes.

        Empty drafts folder returns ``[]``, not an error.

        Provides the authoritative "what's actually in Drafts?" primitive
        the sweep skill needs to replace its heuristic draft-detection —
        the original gap that flagged sent emails as pending drafts.
        """
        drafts_id = await self.get_mailbox_id("drafts")
        emails = await self.search_emails(mailbox_id=drafts_id, limit=limit)
        return [Draft.from_email(e) for e in emails]

    # ── ContactCard (RFC 9610) — Phase 1 of #40 ─────────────────────────

    CONTACTS_CAPABILITY = "urn:ietf:params:jmap:contacts"

    def _require_contacts_account(self) -> str:
        """Return the contacts accountId, raising if not advertised.

        Per project policy: fail fast and loud rather than swallow into a
        silent fallback. If the user's account doesn't expose contacts,
        the right answer is a clear error, not a best-guess of accountId.
        """
        if not self.session:
            raise RuntimeError("JMAP session not connected — call connect() first")
        aid = self.session.contacts_account_id
        if not aid:
            raise RuntimeError(
                "This Fastmail account does not advertise the JMAP Contacts "
                f"capability ({self.CONTACTS_CAPABILITY}). Cannot run contact "
                "lookups."
            )
        return aid

    async def lookup_contact(self, address: str) -> Contact | None:
        """Find a single contact by email address (closes #40, Phase 1).

        Returns ``None`` (not an error) when no contact has this address —
        unknown senders are normal, and callers that look up every
        sender must degrade gracefully.

        Uses ``ContactCard/query`` with the ``email`` filter (RFC 9610 §3.2.2)
        chained into ``ContactCard/get`` for the matched card.
        """
        account_id = self._require_contacts_account()
        responses = await self._call(
            [
                [
                    "ContactCard/query",
                    {
                        "accountId": account_id,
                        "filter": {"email": address},
                        "limit": 1,
                    },
                    "0",
                ],
                [
                    "ContactCard/get",
                    {
                        "accountId": account_id,
                        "#ids": {"resultOf": "0", "name": "ContactCard/query", "path": "/ids"},
                    },
                    "1",
                ],
            ],
            extra_using=[self.CONTACTS_CAPABILITY],
        )
        # Find the ContactCard/get response by name (don't assume slot order)
        cards: list[dict[str, Any]] = []
        for r in responses:
            if r[0] == "ContactCard/get":
                cards = r[1].get("list") or []
                break
        if not cards:
            return None
        return Contact.from_jmap(cards[0])

    async def search_contacts(self, query: str, limit: int = 20) -> list[Contact]:
        """Free-text search across the address book (closes #40, Phase 1).

        Uses the ``text`` filter (RFC 9610 §3.2.2) which matches across name,
        emails, phones, organizations, and addresses. Sorted by name when
        the server supports it. Empty result returns ``[]``.
        """
        account_id = self._require_contacts_account()
        responses = await self._call(
            [
                [
                    "ContactCard/query",
                    {
                        "accountId": account_id,
                        "filter": {"text": query},
                        "sort": [{"property": "name/surname", "isAscending": True}],
                        "limit": limit,
                    },
                    "0",
                ],
                [
                    "ContactCard/get",
                    {
                        "accountId": account_id,
                        "#ids": {"resultOf": "0", "name": "ContactCard/query", "path": "/ids"},
                    },
                    "1",
                ],
            ],
            extra_using=[self.CONTACTS_CAPABILITY],
        )
        cards: list[dict[str, Any]] = []
        for r in responses:
            if r[0] == "ContactCard/get":
                cards = r[1].get("list") or []
                break
        return [Contact.from_jmap(c) for c in cards]

    # ── ContactCard WRITE (closes #51 — "Phase 1.5" of #40) ─────────────

    @staticmethod
    def _split_name(full: str) -> dict[str, Any]:
        """Build a JSContact Name object from a display string.

        Naive split: last whitespace token = surname, the rest = given.
        Single token → given only. Always carries ``full`` so nothing is
        lost to the split heuristic.
        """
        full = full.strip()
        components: list[dict[str, str]] = []
        parts = full.split()
        if len(parts) >= 2:
            components = [
                {"kind": "given", "value": " ".join(parts[:-1])},
                {"kind": "surname", "value": parts[-1]},
            ]
        elif parts:
            components = [{"kind": "given", "value": parts[0]}]
        return {"components": components, "isOrdered": True, "full": full}

    async def _default_addressbook_id(self) -> str:
        """The default AddressBook id (``isDefault`` if flagged, else first)."""
        account_id = self._require_contacts_account()
        responses = await self._call(
            [["AddressBook/get", {"accountId": account_id}, "0"]],
            extra_using=[self.CONTACTS_CAPABILITY],
        )
        books = responses[0][1].get("list", [])
        if not books:
            raise ValueError("No address books on this account")
        for b in books:
            if b.get("isDefault"):
                return b["id"]
        return books[0]["id"]

    async def _get_card_raw(self, contact_id: str) -> dict[str, Any]:
        """Fetch one raw ContactCard by id. Raises if not found."""
        account_id = self._require_contacts_account()
        responses = await self._call(
            [[
                "ContactCard/get",
                {"accountId": account_id, "ids": [contact_id]},
                "0",
            ]],
            extra_using=[self.CONTACTS_CAPABILITY],
        )
        cards = responses[0][1].get("list") or []
        if not cards:
            raise ValueError(f"Contact {contact_id!r} not found")
        return cards[0]

    async def create_contact(
        self,
        name: str,
        emails: list[ContactEmailInput] | None = None,
        phones: list[dict[str, str]] | None = None,
        organization: str | None = None,
        title: str | None = None,
        notes: str | None = None,
    ) -> Contact:
        """Create a contact card (closes #51).

        ``phones``: ``[{"number": "...", "label": "work"}]`` (label optional).
        ``emails`` accepts address strings or objects with ``address`` and optional ``label``.
        The card lands in the account's default address book.
        """
        account_id = self._require_contacts_account()
        email_entries = {}
        for i, value in enumerate(emails or []):
            address, label = _parse_contact_email(value)
            entry = {"address": address}
            email_entries[f"e{i}"] = entry if label is None else _label_contact_email(entry, label)
        card: dict[str, Any] = {
            # @type and version are REQUIRED Card properties (RFC 9553
            # §2.1.2) — Fastmail rejects the create without them (#61).
            "@type": "Card",
            "version": "1.0",
            "addressBookIds": {await self._default_addressbook_id(): True},
            "kind": "individual",
            "name": self._split_name(name),
        }
        if email_entries:
            card["emails"] = email_entries
        if phones:
            card["phones"] = {
                f"p{i}": (
                    {"number": p["number"], "label": p["label"]}
                    if p.get("label") else {"number": p["number"]}
                )
                for i, p in enumerate(phones)
            }
        if organization:
            card["organizations"] = {"o1": {"name": organization}}
        if title:
            card["titles"] = {"t1": {"name": title}}
        if notes:
            card["notes"] = {"n1": {"note": notes}}

        responses = await self._call(
            [[
                "ContactCard/set",
                {"accountId": account_id, "create": {"new": card}},
                "0",
            ]],
            extra_using=[self.CONTACTS_CAPABILITY],
        )
        # RFC 8620: a failed create returns "created": null (key present,
        # value null) — plain .get(key, default) doesn't cover that (#61).
        result = responses[0][1]
        created = (result.get("created") or {}).get("new")
        if not created:
            not_created = (result.get("notCreated") or {}).get("new") or {}
            raise ValueError(
                f"Contact creation failed: {not_created.get('type', 'unknown error')} "
                f"{not_created.get('description', '')}".strip()
            )
        new_id = created["id"]
        return Contact.from_jmap(await self._get_card_raw(new_id))

    async def update_contact(
        self,
        contact_id: str,
        name: str | None = None,
        organization: str | None = None,
        title: str | None = None,
        add_emails: list[ContactEmailInput] | None = None,
        add_phones: list[dict[str, str]] | None = None,
        notes: str | None = None,
    ) -> Contact:
        """Update fields on an existing contact card (closes #51).

        Semantics (documented per the issue — no silent merge surprises):
        ``name`` / ``organization`` / ``title`` / ``notes`` REPLACE the
        corresponding property wholesale. Phones and new email addresses
        are appended. A labeled email object updates a matching address in
        place, using case-insensitive matching. Existing email labels are
        preserved when the input has no label. Omitted fields are untouched.

        The notes round-trip preserves whatever convention the note carries
        (e.g. wiki-style ``[[links]]``) — but a ``notes=`` value
        replaces the whole note; read first if you mean to append.
        """
        account_id = self._require_contacts_account()
        patch: dict[str, Any] = {}
        if name is not None:
            patch["name"] = self._split_name(name)
        if organization is not None:
            patch["organizations"] = {"o1": {"name": organization}}
        if title is not None:
            patch["titles"] = {"t1": {"name": title}}
        if notes is not None:
            patch["notes"] = {"n1": {"note": notes}}
        emails = [_parse_contact_email(entry) for entry in add_emails or []]
        if emails or add_phones:
            raw = await self._get_card_raw(contact_id)
            if emails:
                original = raw.get("emails") or {}
                merged = dict(original)
                keys_by_address: dict[str, str] = {}
                for key, entry in original.items():
                    address = (entry or {}).get("address", "")
                    if address:
                        keys_by_address.setdefault(address.lower(), key)
                n = 0
                for address, label in emails:
                    normalized = address.lower()
                    key = keys_by_address.get(normalized)
                    if key is not None:
                        existing = merged[key]
                        current_label = existing.get("label") or _contexts_to_label(
                            existing.get("contexts")
                        )
                        if label is not None and label != current_label:
                            merged[key] = _label_contact_email(existing, label)
                        continue
                    while f"e_new{n}" in merged:
                        n += 1
                    key = f"e_new{n}"
                    entry = {"address": address}
                    merged[key] = entry if label is None else _label_contact_email(entry, label)
                    keys_by_address[normalized] = key
                if merged != original:
                    patch["emails"] = merged
            if add_phones:
                merged_p = dict(raw.get("phones") or {})

                def _digits(s: str) -> str:
                    return "".join(ch for ch in s if ch.isdigit())

                present_p = {_digits((v or {}).get("number", "")) for v in merged_p.values()}
                n = 0
                for p in add_phones:
                    if _digits(p["number"]) in present_p:
                        continue
                    while f"p_new{n}" in merged_p:
                        n += 1
                    merged_p[f"p_new{n}"] = (
                        {"number": p["number"], "label": p["label"]}
                        if p.get("label") else {"number": p["number"]}
                    )
                    present_p.add(_digits(p["number"]))
                if len(merged_p) > len(raw.get("phones") or {}):
                    patch["phones"] = merged_p
        if not patch:
            if add_emails or add_phones:
                # Everything requested was already on the card — idempotent
                # no-op, not an error. Return the current contact unchanged.
                return Contact.from_jmap(await self._get_card_raw(contact_id))
            raise ValueError("update_contact called with nothing to update")

        responses = await self._call(
            [[
                "ContactCard/set",
                {"accountId": account_id, "update": {contact_id: patch}},
                "0",
            ]],
            extra_using=[self.CONTACTS_CAPABILITY],
        )
        result = responses[0][1]
        if contact_id in (result.get("notUpdated") or {}):
            err = result["notUpdated"][contact_id]
            raise ValueError(
                f"Contact update failed: {err.get('type', 'unknown')} "
                f"{err.get('description', '')}".strip()
            )
        return Contact.from_jmap(await self._get_card_raw(contact_id))

    async def delete_contact(self, contact_id: str) -> dict[str, Any]:
        """Permanently delete a contact card (closes #59).

        ContactCard/set ``destroy`` — there is NO trash can for contacts
        (unlike mail), so a destroyed card is unrecoverable. The card is
        fetched first so a bad id fails with a clean "not found" before
        anything is destroyed, and so the result names what was removed.
        """
        account_id = self._require_contacts_account()
        contact = Contact.from_jmap(await self._get_card_raw(contact_id))
        responses = await self._call(
            [[
                "ContactCard/set",
                {"accountId": account_id, "destroy": [contact_id]},
                "0",
            ]],
            extra_using=[self.CONTACTS_CAPABILITY],
        )
        result = responses[0][1]
        if contact_id in (result.get("notDestroyed") or {}):
            err = result["notDestroyed"][contact_id]
            raise ValueError(
                f"Contact delete failed: {err.get('type', 'unknown')} "
                f"{err.get('description', '')}".strip()
            )
        if contact_id not in (result.get("destroyed") or []):
            raise ValueError(
                f"Contact delete failed: server did not confirm destroy of {contact_id!r}"
            )
        return {
            "deleted": True,
            "contact_id": contact_id,
            "name": contact.full_name,
        }

    async def get_email(self, email_id: str) -> Email:
        """Get a single email by ID."""
        responses = await self._call([
            [
                "Email/get",
                {
                    "accountId": self.session.account_id,
                    "ids": [email_id],
                    "properties": self.MAIL_PROPERTIES,
                    "fetchTextBodyValues": True,
                },
                "0",
            ],
        ])
        emails = responses[0][1].get("list", [])
        if not emails:
            raise ValueError(f"Email {email_id} not found")
        return self._parse_email(emails[0])

    async def get_thread(self, thread_id: str) -> list[Email]:
        """Get all emails in a thread, ordered chronologically."""
        responses = await self._call([
            [
                "Thread/get",
                {
                    "accountId": self.session.account_id,
                    "ids": [thread_id],
                },
                "0",
            ],
        ])
        thread = responses[0][1].get("list", [{}])[0]
        email_ids = thread.get("emailIds", [])
        if not email_ids:
            return []

        responses = await self._call([
            [
                "Email/get",
                {
                    "accountId": self.session.account_id,
                    "ids": email_ids,
                    "properties": self.MAIL_PROPERTIES,
                    "fetchTextBodyValues": True,
                },
                "0",
            ],
        ])
        emails = responses[0][1].get("list", [])
        return [self._parse_email(e) for e in emails]

    async def build_thread_digest(
        self, thread_id: str, max_tokens: int = 4000
    ) -> dict[str, Any]:
        """Compact, quote-stripped thread payload for direct agent consumption.

        Returns the chronological messages with quoted-reply noise removed and
        the running body-char total capped at roughly ``max_tokens`` tokens
        (heuristic: 4 chars ≈ 1 token). Messages beyond the budget are dropped
        and ``truncated`` is set True.
        """
        thread = await self.get_thread(thread_id)
        char_budget = max_tokens * 4
        char_total = 0
        messages: list[dict[str, Any]] = []
        for email in thread:
            stripped = self._strip_quoted_reply(email.body_text)
            if char_total + len(stripped) > char_budget and messages:
                break
            char_total += len(stripped)
            messages.append({
                "id": email.id,
                "from": (
                    f"{email.from_name} <{email.from_address}>"
                    if email.from_name
                    else email.from_address
                ),
                "to": email.to,
                "cc": email.cc,
                "bcc": email.bcc,
                "date": email.date,
                "subject": email.subject,
                "body": stripped,
                "attachments": [a.summary_dict() for a in email.attachments],
                "list_unsubscribe": email.list_unsubscribe,
                "list_unsubscribe_post": email.list_unsubscribe_post,
            })
        return {
            "thread_id": thread_id,
            "message_count": len(thread),
            "included": len(messages),
            "truncated": len(messages) < len(thread),
            "messages": messages,
        }

    # ── Mutation operations ──────────────────────────────────────────

    async def move_emails(self, email_ids: list[str], to_mailbox_id: str) -> None:
        """Move emails to a mailbox (batch)."""
        # First get current mailboxes to know what to remove
        responses = await self._call([
            [
                "Email/get",
                {
                    "accountId": self.session.account_id,
                    "ids": email_ids,
                    "properties": ["mailboxIds"],
                },
                "0",
            ],
        ])

        update = {}
        for email in responses[0][1].get("list", []):
            patch: dict[str, Any] = {f"mailboxIds/{to_mailbox_id}": True}
            for old_mb in email.get("mailboxIds", {}):
                if old_mb != to_mailbox_id:
                    patch[f"mailboxIds/{old_mb}"] = None
            update[email["id"]] = patch

        await self._call([
            [
                "Email/set",
                {"accountId": self.session.account_id, "update": update},
                "0",
            ],
        ])

    async def move_emails_by_name(
        self, email_ids: list[str], target: str
    ) -> dict[str, str]:
        """Move emails to a mailbox identified by ID, path, or name.

        Returns {'mailbox_id': <resolved id>, 'mailbox_name': <name>}.
        """
        mailboxes = await self.get_mailboxes()
        target_id = self._resolve_mailbox(target, mailboxes)
        await self.move_emails(email_ids, target_id)
        name = next(
            (mb.get("name", "") for mb in mailboxes if mb["id"] == target_id),
            "",
        )
        return {"mailbox_id": target_id, "mailbox_name": name}

    async def set_mailbox_memberships(
        self,
        email_ids: list[str],
        targets: list[str],
        add: bool = True,
    ) -> dict[str, Any]:
        """Add or remove mailbox memberships without touching other memberships.

        Uses Email/set patch form: mailboxIds/<id>: true (or null to remove).
        Non-destructive — existing memberships are preserved.
        """
        mailboxes = await self.get_mailboxes()
        target_ids = [self._resolve_mailbox(t, mailboxes) for t in targets]

        update = {}
        for eid in email_ids:
            patch = {}
            for tid in target_ids:
                patch[f"mailboxIds/{tid}"] = True if add else None
            update[eid] = patch

        await self._call([
            [
                "Email/set",
                {"accountId": self.session.account_id, "update": update},
                "0",
            ],
        ])
        name_by_id = {mb["id"]: mb.get("name", "") for mb in mailboxes}
        return {
            "updated": len(email_ids),
            "labels": [{"id": tid, "name": name_by_id.get(tid, "")} for tid in target_ids],
        }

    async def set_keywords(
        self, email_ids: list[str], keywords: dict[str, bool]
    ) -> None:
        """Set keywords on emails (batch). Use for read/unread, flagged, etc."""
        update = {}
        for eid in email_ids:
            patch = {}
            for kw, val in keywords.items():
                patch[f"keywords/{kw}"] = val if val else None
            update[eid] = patch

        await self._call([
            [
                "Email/set",
                {"accountId": self.session.account_id, "update": update},
                "0",
            ],
        ])

    async def mark_read(self, email_ids: list[str]) -> None:
        """Mark emails as read (batch)."""
        await self.set_keywords(email_ids, {"$seen": True})

    async def mark_unread(self, email_ids: list[str]) -> None:
        """Mark emails as unread (batch)."""
        await self.set_keywords(email_ids, {"$seen": False})

    async def flag(self, email_ids: list[str]) -> None:
        """Flag/star emails (batch)."""
        await self.set_keywords(email_ids, {"$flagged": True})

    async def archive(
        self,
        email_ids: list[str],
        label_names: list[str] | None = None,
    ) -> None:
        """Archive emails — move to Archive mailbox (batch).

        If ``label_names`` is given, also add those user-label mailboxes in
        the same ``Email/set`` patch. Without this, a "label then archive"
        sequence loses the label, because the archive move is destructive
        of all non-target memberships.
        """
        if not label_names:
            archive_id = await self.get_mailbox_id("archive")
            await self.move_emails(email_ids, archive_id)
            return

        mailboxes = await self.get_mailboxes()
        archive_id = next(
            (mb["id"] for mb in mailboxes if mb.get("role") == "archive"),
            None,
        )
        if archive_id is None:
            raise ValueError("No mailbox with role 'archive'")
        label_ids = [self._resolve_mailbox(n, mailboxes) for n in label_names]
        keep_ids = {archive_id, *label_ids}

        responses = await self._call([
            [
                "Email/get",
                {
                    "accountId": self.session.account_id,
                    "ids": email_ids,
                    "properties": ["mailboxIds"],
                },
                "0",
            ],
        ])

        update = {}
        for email in responses[0][1].get("list", []):
            patch: dict[str, Any] = {f"mailboxIds/{kid}": True for kid in keep_ids}
            for old_mb in email.get("mailboxIds", {}):
                if old_mb not in keep_ids:
                    patch[f"mailboxIds/{old_mb}"] = None
            update[email["id"]] = patch

        await self._call([
            [
                "Email/set",
                {"accountId": self.session.account_id, "update": update},
                "0",
            ],
        ])

    async def trash(self, email_ids: list[str]) -> None:
        """Trash emails (batch)."""
        trash_id = await self.get_mailbox_id("trash")
        await self.move_emails(email_ids, trash_id)

    async def test_cleanup(
        self,
        prefix: str = "[courier-",
        dry_run: bool = False,
        limit: int = 500,
    ) -> dict[str, int]:
        """Sweep E2E test + probe artifacts matching a subject prefix to Trash.

        Finds stray ``[courier-*]`` messages left behind by E2E fixture
        teardowns that timed out or crashed pre-yield (``[courier-e2e*]``) or
        by ad-hoc probe scripts (``[courier-probe*]``), and moves them to
        Trash. Messages already in Trash are skipped. Safe to run anytime —
        the fixture's happy-path cleanup and this sweeper are idempotent.

        Returns ``{"found": N, "to_trash": M, "trashed": M}`` (``trashed``
        is 0 when ``dry_run=True``).
        """
        trash_id = await self.get_mailbox_id("trash")
        emails = await self.search_emails(subject=prefix, limit=limit)
        to_trash = [e.id for e in emails if trash_id not in e.mailbox_ids]
        result: dict[str, int] = {
            "found": len(emails),
            "to_trash": len(to_trash),
            "trashed": 0,
        }
        if not to_trash or dry_run:
            return result
        await self.trash(to_trash)
        result["trashed"] = len(to_trash)
        return result

    async def _attachments_from_paths(
        self,
        attachment_paths: list[str] | None = None,
        existing: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        """Upload local files and merge with any pre-uploaded blob dicts.

        Shared by ``send_email``, ``create_draft``, and ``reply_to`` so
        ``attachment_paths`` has one implementation (closes #70). Missing
        files raise from ``open()`` — fail fast, no silent skip.
        ``~`` is expanded so CLI ``--attach ~/file.pdf`` works.
        """
        resolved: list[dict[str, Any]] = list(existing or [])
        if not attachment_paths:
            return resolved
        for path in attachment_paths:
            path = os.path.expanduser(path)
            with open(path, "rb") as f:
                data = f.read()
            ctype, _ = mimetypes.guess_type(path)
            ctype = ctype or "application/octet-stream"
            upload = await self.upload_blob(data, content_type=ctype)
            resolved.append({
                "blobId": upload["blobId"],
                "type": upload.get("type", ctype),
                "name": os.path.basename(path),
                "size": upload.get("size", len(data)),
                "disposition": "attachment",
            })
        return resolved

    async def create_draft(
        self,
        to: list[dict[str, str]],
        subject: str,
        body: str,
        cc: list[dict[str, str]] | None = None,
        in_reply_to: str | None = None,
        references: list[str] | None = None,
        from_addr: dict[str, str] | None = None,
        attachments: list[dict[str, Any]] | None = None,
        attachment_paths: list[str] | None = None,
        content_type: str = "text/plain",
    ) -> str:
        """Create a draft email. Returns the draft email ID.

        attachments: list of {blobId, type, name, size?} dicts. Blobs must be
        uploaded first via upload_blob(). For convenience pass
        ``attachment_paths`` (local files — uploaded then attached), same
        semantics as ``send_email``.

        content_type (v0.5.2): ``"text/plain"`` (default) sends body as plain
        text unchanged. ``"text/html"`` sends the body as HTML with an
        auto-generated plain-text fallback — proper ``multipart/alternative``
        so every receiver client renders correctly. Anything else raises
        ``ValueError``.
        """
        attachments = await self._attachments_from_paths(
            attachment_paths, attachments,
        ) or None
        drafts_id = await self.get_mailbox_id("drafts")

        text_body, html_body, body_values = _build_email_body(
            body=body, content_type=content_type,
        )
        email_obj: dict[str, Any] = {
            "mailboxIds": {drafts_id: True},
            "to": to,
            "subject": subject,
            "textBody": text_body,
            "bodyValues": body_values,
            "keywords": {"$draft": True},
        }
        if html_body is not None:
            email_obj["htmlBody"] = html_body
        if from_addr:
            email_obj["from"] = [from_addr]
        if cc:
            email_obj["cc"] = cc
        if in_reply_to:
            # JMAP Email.inReplyTo is String[] per RFC 8621 §4.1.3.1
            email_obj["inReplyTo"] = (
                [in_reply_to] if isinstance(in_reply_to, str) else list(in_reply_to)
            )
        if references:
            email_obj["references"] = references
        if attachments:
            # JMAP EmailBodyPart entries — must include disposition and blobId
            email_obj["attachments"] = [
                {
                    "blobId": a["blobId"],
                    "type": a.get("type", "application/octet-stream"),
                    "name": a.get("name", ""),
                    "disposition": a.get("disposition", "attachment"),
                    **({"size": a["size"]} if "size" in a else {}),
                }
                for a in attachments
            ]

        responses = await self._call([
            [
                "Email/set",
                {
                    "accountId": self.session.account_id,
                    "create": {"draft": email_obj},
                },
                "0",
            ],
        ])
        result = responses[0][1]
        created = (result.get("created") or {}).get("draft")
        if not created:
            # Loud, not silent: an empty-string draft id used to masquerade
            # as success when the server rejected the create (#61).
            not_created = (result.get("notCreated") or {}).get("draft") or {}
            raise ValueError(
                f"Draft creation failed: {not_created.get('type', 'unknown error')} "
                f"{not_created.get('description', '')}".strip()
            )
        return created.get("id", "")

    async def send_email(
        self,
        to: list[dict[str, str]],
        subject: str,
        body: str,
        cc: list[dict[str, str]] | None = None,
        in_reply_to: str | None = None,
        references: list[str] | None = None,
        identity_id: str | None = None,
        attachment_paths: list[str] | None = None,
        attachments: list[dict[str, Any]] | None = None,
        content_type: str = "text/plain",
        from_addr: str | None = None,
    ) -> str:
        """Create and send an email. Returns the sent email ID.

        attachment_paths: list of local file paths — uploaded and attached.
        attachments: list of pre-uploaded blob dicts (bypasses upload).
        content_type (v0.5.2): ``"text/plain"`` (default) or ``"text/html"``
        for multipart/alternative with auto-generated plain fallback.
        from_addr (#47): send as a verified identity (e.g.
        ``"assistant@example.com"``). Sets BOTH the From header and the
        EmailSubmission identityId. None → account default. Unknown
        address raises (no silent fallback). Explicit ``identity_id``
        takes precedence over ``from_addr`` resolution if both given.
        """
        resolved_attachments = await self._attachments_from_paths(
            attachment_paths, attachments,
        )

        # Resolve sender identity (#47): from_addr → Identity. The From
        # header on the Email and the identityId on the submission MUST
        # agree, or Fastmail rewrites/rejects the sender.
        sender = await self._resolve_identity(from_addr)
        if not identity_id:
            identity_id = sender["id"]
        sender_header: dict[str, str] = {"email": sender["email"]}
        if sender.get("name"):
            sender_header["name"] = sender["name"]

        # Create the email in drafts first
        draft_id = await self.create_draft(
            to=to, subject=subject, body=body,
            cc=cc, in_reply_to=in_reply_to, references=references,
            from_addr=sender_header,
            attachments=resolved_attachments or None,
            content_type=content_type,
        )

        # Resolve mailbox IDs for the atomic post-submission move. Per
        # RFC 8621 §7.3, onSuccessUpdateEmail patches the Email as part of
        # the same method call that submits it — without this, the draft
        # stays stranded in Drafts and `email_sent_since` never sees it.
        drafts_id = await self.get_mailbox_id("drafts")
        sent_id = await self.get_mailbox_id("sent")

        # Submit for delivery; on success, move draft → Sent and clear $draft.
        await self._call([
            [
                "EmailSubmission/set",
                {
                    "accountId": self.session.account_id,
                    "create": {
                        "send": {
                            "identityId": identity_id,
                            "emailId": draft_id,
                        }
                    },
                    "onSuccessUpdateEmail": {
                        "#send": {
                            f"mailboxIds/{drafts_id}": None,
                            f"mailboxIds/{sent_id}": True,
                            "keywords/$draft": None,
                        },
                    },
                },
                "0",
            ],
        ])
        return draft_id

    async def _require_draft(self, email_id: str) -> dict[str, Any]:
        """Fetch an email's full JMAP properties; raise loudly if not a draft.

        The draft-lifecycle tools (#82) act ONLY on drafts: the email must
        carry the ``$draft`` keyword or live in the Drafts role mailbox.
        This guard is what keeps ``draft_send`` from ever being pointed at
        an arbitrary stored email.
        """
        drafts_id = await self.get_mailbox_id("drafts")
        responses = await self._call([
            [
                "Email/get",
                {
                    "accountId": self.session.account_id,
                    "ids": [email_id],
                    "properties": [
                        "id", "keywords", "mailboxIds", "from", "to", "cc",
                        "bcc", "subject", "messageId", "inReplyTo",
                        "references", "textBody", "htmlBody", "attachments",
                        "bodyValues",
                    ],
                    "fetchAllBodyValues": True,
                },
                "0",
            ],
        ])
        emails = responses[0][1].get("list") or []
        if not emails:
            raise ValueError(f"Email not found: {email_id!r}")
        email = emails[0]
        keywords = email.get("keywords") or {}
        mailbox_ids = email.get("mailboxIds") or {}
        if not keywords.get("$draft") and not mailbox_ids.get(drafts_id):
            raise ValueError(
                f"{email_id!r} is not a draft (no $draft keyword, not in "
                "Drafts) — the draft tools act only on drafts"
            )
        return email

    async def send_draft(self, draft_id: str) -> str:
        """Send an existing draft exactly as stored (#82).

        The submission references the stored Email — nothing is re-typed,
        so what was reviewed is what goes out. The sending identity is
        resolved from the draft's own From header (unknown identity raises,
        per #47 — never a silent fallback). On success the same
        ``onSuccessUpdateEmail`` patch as ``send_email`` moves the message
        Drafts → Sent and clears ``$draft`` atomically. Returns the email
        id (unchanged by submission).
        """
        draft = await self._require_draft(draft_id)
        from_list = draft.get("from") or []
        from_addr = (from_list[0] or {}).get("email") if from_list else None
        sender = await self._resolve_identity(from_addr)

        drafts_id = await self.get_mailbox_id("drafts")
        sent_id = await self.get_mailbox_id("sent")
        responses = await self._call([
            [
                "EmailSubmission/set",
                {
                    "accountId": self.session.account_id,
                    "create": {
                        "send": {
                            "identityId": sender["id"],
                            "emailId": draft_id,
                        }
                    },
                    "onSuccessUpdateEmail": {
                        "#send": {
                            f"mailboxIds/{drafts_id}": None,
                            f"mailboxIds/{sent_id}": True,
                            "keywords/$draft": None,
                        },
                    },
                },
                "0",
            ],
        ])
        result = responses[0][1]
        created = (result.get("created") or {}).get("send")
        if not created:
            not_created = (result.get("notCreated") or {}).get("send") or {}
            raise ValueError(
                f"Draft send failed: {not_created.get('type', 'unknown error')} "
                f"{not_created.get('description', '')}".strip()
            )
        return draft_id

    async def update_draft(
        self,
        draft_id: str,
        *,
        to: list[dict[str, str]] | None = None,
        cc: list[dict[str, str]] | None = None,
        bcc: list[dict[str, str]] | None = None,
        subject: str | None = None,
        body: str | None = None,
        content_type: str | None = None,
        attachment_paths: list[str] | None = None,
    ) -> dict[str, str]:
        """Replace named fields on a draft; keep everything else (#82).

        JMAP cannot edit an Email in place, so this creates a replacement
        draft and then destroys the original. **Two calls, deliberately**:
        a combined create+destroy in one ``Email/set`` would destroy the
        original even when the create fails (JMAP /set has no rollback),
        and losing a reviewed draft is worse than briefly having two. The
        destroy runs only after the create is confirmed; if the destroy
        then fails, the result carries a ``warning`` naming the stale copy.

        Threading (``messageId`` / ``inReplyTo`` / ``references``), the
        From identity, and any field not named are carried over verbatim.
        When ``body`` is given without ``content_type``, the stored
        draft's format wins (an HTML draft stays HTML). The returned
        ``draft_id`` is NEW — the old id is gone.
        """
        old = await self._require_draft(draft_id)
        drafts_id = await self.get_mailbox_id("drafts")
        email_obj: dict[str, Any] = {
            "mailboxIds": {drafts_id: True},
            "keywords": {"$draft": True},
        }

        old_values = old.get("bodyValues") or {}
        if body is not None:
            if content_type is None:
                parts = (old.get("htmlBody") or []) + (old.get("textBody") or [])
                had_html = any(p.get("type") == "text/html" for p in parts)
                content_type = "text/html" if had_html else "text/plain"
            text_body, html_body, body_values = _build_email_body(
                body=body, content_type=content_type,
            )
            email_obj["textBody"] = text_body
            email_obj["bodyValues"] = body_values
            if html_body is not None:
                email_obj["htmlBody"] = html_body
        else:
            if content_type is not None:
                raise ValueError(
                    "content_type without body has no effect — pass body too"
                )
            # Carry the stored parts verbatim, by partId.
            body_values: dict[str, Any] = {}
            text_parts: list[dict[str, str]] = []
            for p in old.get("textBody") or []:
                pid = p.get("partId")
                if pid and pid in old_values:
                    text_parts.append({"partId": pid, "type": p.get("type", "text/plain")})
                    body_values[pid] = {"value": old_values[pid].get("value", "")}
            seen = {p["partId"] for p in text_parts}
            html_parts: list[dict[str, str]] = []
            for p in old.get("htmlBody") or []:
                pid = p.get("partId")
                if pid and pid not in seen and pid in old_values:
                    html_parts.append({"partId": pid, "type": p.get("type", "text/html")})
                    body_values[pid] = {"value": old_values[pid].get("value", "")}
            if not text_parts:
                text_parts = [{"partId": "body", "type": "text/plain"}]
                body_values["body"] = {"value": ""}
            email_obj["textBody"] = text_parts
            if html_parts:
                email_obj["htmlBody"] = html_parts
            email_obj["bodyValues"] = body_values

        email_obj["to"] = to if to is not None else (old.get("to") or [])
        if cc is not None:
            email_obj["cc"] = cc
        elif old.get("cc"):
            email_obj["cc"] = old["cc"]
        if bcc is not None:
            email_obj["bcc"] = bcc
        elif old.get("bcc"):
            email_obj["bcc"] = old["bcc"]
        email_obj["subject"] = (
            subject if subject is not None else (old.get("subject") or "")
        )
        if old.get("from"):
            email_obj["from"] = old["from"]
        for key in ("messageId", "inReplyTo", "references"):
            if old.get(key):
                email_obj[key] = old[key]

        if attachment_paths is not None:
            raw_atts = await self._attachments_from_paths(attachment_paths, None) or []
        else:
            raw_atts = [a for a in (old.get("attachments") or []) if a.get("blobId")]
        if raw_atts:
            email_obj["attachments"] = [
                {
                    "blobId": a["blobId"],
                    "type": a.get("type", "application/octet-stream"),
                    "name": a.get("name", ""),
                    "disposition": a.get("disposition", "attachment"),
                    **({"size": a["size"]} if "size" in a else {}),
                }
                for a in raw_atts
            ]

        responses = await self._call([
            [
                "Email/set",
                {
                    "accountId": self.session.account_id,
                    "create": {"new": email_obj},
                },
                "0",
            ],
        ])
        result = responses[0][1]
        created = (result.get("created") or {}).get("new")
        if not created:
            not_created = (result.get("notCreated") or {}).get("new") or {}
            raise ValueError(
                "Draft update failed (original draft untouched): "
                f"{not_created.get('type', 'unknown error')} "
                f"{not_created.get('description', '')}".strip()
            )
        new_id = created.get("id", "")

        out: dict[str, str] = {"draft_id": new_id, "replaced_draft_id": draft_id}
        destroy_resp = await self._call([
            [
                "Email/set",
                {
                    "accountId": self.session.account_id,
                    "destroy": [draft_id],
                },
                "0",
            ],
        ])
        destroyed = destroy_resp[0][1].get("destroyed") or []
        if draft_id not in destroyed:
            out["warning"] = (
                f"updated draft created as {new_id!r}, but the old draft "
                f"{draft_id!r} could not be destroyed — discard it manually "
                "or the sweeps will report a stale pending draft"
            )
        return out

    async def discard_drafts(self, draft_ids: list[str]) -> dict[str, Any]:
        """Move drafts to Trash (#82). Reversible — nothing is destroyed.

        Refuses the whole batch if ANY id is missing or is not a draft:
        a discard tool that silently trashes real mail is how archives
        disappear.
        """
        drafts_id = await self.get_mailbox_id("drafts")
        responses = await self._call([
            [
                "Email/get",
                {
                    "accountId": self.session.account_id,
                    "ids": draft_ids,
                    "properties": ["id", "keywords", "mailboxIds"],
                },
                "0",
            ],
        ])
        emails = {e["id"]: e for e in (responses[0][1].get("list") or [])}
        missing = [i for i in draft_ids if i not in emails]
        non_drafts = [
            i for i, e in emails.items()
            if not (e.get("keywords") or {}).get("$draft")
            and not (e.get("mailboxIds") or {}).get(drafts_id)
        ]
        if missing or non_drafts:
            raise ValueError(
                "Refusing to discard: "
                + (f"not found: {missing}; " if missing else "")
                + (f"not drafts: {non_drafts}" if non_drafts else "")
            )
        await self.trash(draft_ids)
        return {"discarded": draft_ids, "moved_to": "Trash"}

    async def reply_to(
        self,
        email_id: str,
        body: str,
        send: bool = False,
        include_quote: bool = False,
        cc: list[dict[str, str]] | None = None,
        content_type: str = "text/plain",
        from_addr: str | None = None,
        attachment_paths: list[str] | None = None,
    ) -> dict[str, str]:
        """Reply to an email (threaded). Returns {id, status}.

        Pulls the original's Message-ID, References, Reply-To, From, and
        Subject; builds In-Reply-To and References correctly; composes the
        reply body; then creates a draft (send=False) or sends (send=True).

        content_type (v0.5.2): ``"text/plain"`` or ``"text/html"``. When
        ``include_quote=True``, the quoted-original block is rendered as
        ``> ``-prefixed lines (plain) or ``<blockquote><pre>…</pre>
        </blockquote>`` with HTML-escaped body (html).

        from_addr (#47): reply as a verified identity. Explicit value wins.
        When omitted, **reply-from-alias defaulting** applies: if the
        original was addressed (to/cc) to exactly one of the account's
        identities, the reply goes out as that identity — mail sent TO
        ``assistant@example.com`` gets answered FROM ``assistant@example.com``.
        Zero or multiple identity matches → the account default.

        attachment_paths (#70): local file paths uploaded then attached,
        same semantics as ``send_email``. Threading headers are unchanged.
        """
        original = await self.get_email(email_id)

        # Reply-from-alias defaulting (#47)
        if from_addr is None:
            identities = await self.list_identities()
            by_email = {
                i["email"].lower(): i for i in identities if i.get("email")
            }
            recipient_matches = {
                by_email[a.lower()]["email"]
                for a in (original.to + original.cc)
                if a.lower() in by_email
            }
            if len(recipient_matches) == 1:
                from_addr = next(iter(recipient_matches))

        sender = await self._resolve_identity(from_addr)
        sender_header: dict[str, str] = {"email": sender["email"]}
        if sender.get("name"):
            sender_header["name"] = sender["name"]

        composed = self._build_reply_headers(
            original, body=body, cc=cc,
            include_quote=include_quote, content_type=content_type,
        )
        if send:
            new_id = await self.send_email(
                to=composed["to"],
                subject=composed["subject"],
                body=composed["body"],
                cc=composed["cc"],
                in_reply_to=composed["in_reply_to"],
                references=composed["references"],
                content_type=content_type,
                from_addr=sender["email"],
                attachment_paths=attachment_paths,
            )
            return {"id": new_id, "status": "sent", "from": sender["email"]}
        else:
            draft_id = await self.create_draft(
                to=composed["to"],
                subject=composed["subject"],
                body=composed["body"],
                cc=composed["cc"],
                in_reply_to=composed["in_reply_to"],
                references=composed["references"],
                from_addr=sender_header,
                content_type=content_type,
                attachment_paths=attachment_paths,
            )
            return {"id": draft_id, "status": "draft", "from": sender["email"]}

    async def forward(
        self,
        email_id: str,
        to: list[str],
        body: str,
        include_original: bool = True,
        send: bool = False,
        cc: list[str] | None = None,
        content_type: str = "text/plain",
        from_addr: str | None = None,
    ) -> dict[str, str]:
        """Forward an email, optionally re-attaching the original as .eml.

        Defaults to draft (``send=False``), matching ``reply_to`` semantics.
        When ``include_original`` is True, the original's raw RFC 5322 MIME
        is downloaded via ``Email.blobId`` and re-uploaded as a
        ``message/rfc822`` attachment.

        content_type (v0.5.2): ``"text/plain"`` or ``"text/html"``.

        Returns ``{"id": <email_id>, "status": "draft" | "sent"}``.
        """
        original = await self.get_email(email_id)
        to_dicts = [{"email": addr} for addr in to]
        cc_dicts = [{"email": addr} for addr in cc] if cc else None
        headers = self._build_forward_headers(
            original, to=to_dicts, cc=cc_dicts,
        )

        attachments: list[dict[str, Any]] | None = None
        if include_original:
            if not original.blob_id:
                raise ValueError(
                    f"Cannot forward {email_id}: no blobId on Email (RFC 8621 "
                    "§4.1.1 mandates it — refetch or upgrade the server)."
                )
            raw = await self.download_blob(
                original.blob_id, content_type="message/rfc822"
            )
            upload = await self.upload_blob(raw, content_type="message/rfc822")
            # Derive a safe .eml filename from the original subject.
            safe_subj = (original.subject or "forwarded").replace("/", "_")[:200]
            attachments = [{
                "blobId": upload["blobId"],
                "type": "message/rfc822",
                "name": f"{safe_subj}.eml",
                "size": upload.get("size", len(raw)),
                "disposition": "attachment",
            }]

        # Resolve sender (#47) — explicit from_addr or account default.
        sender = await self._resolve_identity(from_addr)
        sender_header: dict[str, str] = {"email": sender["email"]}
        if sender.get("name"):
            sender_header["name"] = sender["name"]

        if send:
            new_id = await self.send_email(
                to=headers["to"],
                subject=headers["subject"],
                body=body,
                cc=headers["cc"],
                references=headers["references"],
                attachments=attachments,
                content_type=content_type,
                from_addr=sender["email"],
            )
            return {"id": new_id, "status": "sent", "from": sender["email"]}
        else:
            draft_id = await self.create_draft(
                to=headers["to"],
                subject=headers["subject"],
                body=body,
                cc=headers["cc"],
                references=headers["references"],
                from_addr=sender_header,
                attachments=attachments,
                content_type=content_type,
            )
            return {"id": draft_id, "status": "draft", "from": sender["email"]}

    # ── Blob (attachment) operations ────────────────────────────────

    async def download_blob(
        self, blob_id: str, content_type: str = "application/octet-stream", name: str = ""
    ) -> bytes:
        """Download raw bytes for a blob (attachment).

        Uses the JMAP downloadUrl template — substitutes {accountId}, {blobId},
        {type}, and {name} per RFC 8620 §6.2.
        """
        if not self.session:
            await self.connect()
        url = self.session.download_url
        url = (
            url.replace("{accountId}", self.session.account_id)
            .replace("{blobId}", blob_id)
            .replace("{type}", content_type)
            .replace("{name}", name or blob_id)
        )
        resp = await self._client.get(url)
        resp.raise_for_status()
        return resp.content

    async def upload_blob(
        self, data: bytes, content_type: str = "application/octet-stream"
    ) -> dict[str, Any]:
        """Upload raw bytes as a blob. Returns the JMAP upload response with blobId, type, size.

        Uses the JMAP uploadUrl template — substitutes {accountId}.
        """
        if not self.session:
            await self.connect()
        url = self.session.upload_url.replace("{accountId}", self.session.account_id)
        resp = await self._client.post(
            url,
            content=data,
            headers={"Content-Type": content_type},
        )
        resp.raise_for_status()
        return resp.json()

    async def list_identities(self) -> list[dict[str, Any]]:
        """List the account's verified sending identities (closes #47).

        JMAP ``Identity/get`` (RFC 8621 §6.1). Cached per client lifetime —
        identities change rarely. Each entry: ``{id, name, email, mayDelete}``.
        """
        if self._identities is None:
            responses = await self._call([
                ["Identity/get", {"accountId": self.session.account_id}, "0"],
            ])
            self._identities = responses[0][1].get("list", [])
        return self._identities

    async def _resolve_identity(
        self, from_addr: str | None = None
    ) -> dict[str, Any]:
        """Resolve a sender address to its Identity object (closes #47).

        ``from_addr=None`` → the default identity (first in the account's
        list — preserves pre-#47 behavior). An address → case-insensitive
        match against identity emails. Unknown address → loud ``ValueError``
        naming the valid identities; never a silent fallback to the primary
        (sending as the wrong person is a trust failure, not a convenience).
        """
        identities = await self.list_identities()
        if not identities:
            raise ValueError("No sending identities configured")
        if not from_addr:
            return identities[0]
        wanted = from_addr.strip().lower()
        for ident in identities:
            if ident.get("email", "").lower() == wanted:
                return ident
        valid = ", ".join(i.get("email", "?") for i in identities)
        raise ValueError(
            f"No sending identity for {from_addr!r}. "
            f"Verified identities on this account: {valid}. "
            "Add the identity in Fastmail Settings → Sending identities first."
        )

    async def _get_default_identity(self) -> str:
        """Get the default sending identity's id (pre-#47 helper, kept for
        backward compatibility — new code should use ``_resolve_identity``)."""
        ident = await self._resolve_identity(None)
        return ident["id"]

    async def close(self) -> None:
        """Close the HTTP client."""
        await self._client.aclose()

    async def __aenter__(self):
        await self.connect()
        return self

    async def __aexit__(self, *args):
        await self.close()

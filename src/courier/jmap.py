"""Thin JMAP client for Fastmail.

JMAP is JSON-over-HTTP with a session discovery endpoint. This module implements
just enough of RFC 8620/8621 to be a complete email client — no more.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any

import httpx

from .config import AccountConfig


@dataclass
class JMAPSession:
    """Parsed JMAP session resource."""

    api_url: str
    download_url: str
    upload_url: str
    account_id: str
    capabilities: dict[str, Any] = field(default_factory=dict)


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

    def summary(self, max_body: int = 500) -> dict[str, Any]:
        """Token-efficient representation for context windows."""
        body = self.body_text[:max_body] + ("..." if len(self.body_text) > max_body else "")
        return {
            "id": self.id,
            "thread_id": self.thread_id,
            "from": f"{self.from_name} <{self.from_address}>" if self.from_name else self.from_address,
            "to": self.to,
            "subject": self.subject,
            "date": self.date,
            "body": body,
            "unread": self.is_unread,
            "flagged": self.is_flagged,
            "has_attachment": self.has_attachment,
        }


class JMAPClient:
    """Async JMAP client for email operations."""

    MAIL_PROPERTIES = [
        "id", "threadId", "mailboxIds", "from", "to", "cc", "subject",
        "receivedAt", "preview", "textBody", "bodyStructure", "bodyValues",
        "keywords", "hasAttachment", "inReplyTo", "references", "size",
    ]

    def __init__(self, account: AccountConfig):
        self.account = account
        self.session: JMAPSession | None = None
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
        data = resp.json()

        # Fastmail returns primaryAccounts keyed by capability URI
        primary = data.get("primaryAccounts", {})
        account_id = primary.get(
            "urn:ietf:params:jmap:mail",
            next(iter(data.get("accounts", {}).keys()), ""),
        )

        self.session = JMAPSession(
            api_url=data["apiUrl"],
            download_url=data["downloadUrl"],
            upload_url=data["uploadUrl"],
            account_id=account_id,
            capabilities=data.get("capabilities", {}),
        )
        return self.session

    async def _call(self, method_calls: list[list]) -> list[list]:
        """Execute JMAP method calls."""
        if not self.session:
            await self.connect()

        payload = {
            "using": [
                "urn:ietf:params:jmap:core",
                "urn:ietf:params:jmap:mail",
                "urn:ietf:params:jmap:submission",
            ],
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
        if (structure.get("type", "") + "/" + structure.get("subtype", "")).lower() == "text/calendar":
            return True
        # JMAP also uses a flat "type" field like "text/calendar" in some implementations
        if structure.get("type", "").lower() == "text/calendar":
            return True
        for sub in structure.get("subParts", []):
            if JMAPClient._has_calendar_part(sub):
                return True
        return False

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
        has_calendar = self._has_calendar_part(raw.get("bodyStructure"))

        return Email(
            id=raw["id"],
            thread_id=raw.get("threadId", ""),
            mailbox_ids=list(raw.get("mailboxIds", {}).keys()),
            from_address=first_from.get("email", ""),
            from_name=first_from.get("name", ""),
            to=[a.get("email", "") for a in raw.get("to", []) or []],
            cc=[a.get("email", "") for a in raw.get("cc", []) or []],
            subject=raw.get("subject", ""),
            date=raw.get("receivedAt", ""),
            preview=raw.get("preview", ""),
            body_text=body_text,
            is_unread=not keywords.get("$seen", False),
            is_flagged=keywords.get("$flagged", False),
            has_attachment=raw.get("hasAttachment", False),
            has_calendar_invite=has_calendar,
            in_reply_to=raw.get("inReplyTo"),
            references=raw.get("references", []) or [],
            size=raw.get("size", 0),
        )

    # ── Query operations ─────────────────────────────────────────────

    async def get_mailboxes(self) -> list[dict[str, Any]]:
        """List all mailboxes (folders/labels)."""
        responses = await self._call([
            ["Mailbox/get", {"accountId": self.session.account_id}, "0"],
        ])
        return responses[0][1].get("list", [])

    async def get_mailbox_id(self, role: str = "inbox") -> str:
        """Get mailbox ID by role (inbox, drafts, sent, trash, archive, junk)."""
        mailboxes = await self.get_mailboxes()
        for mb in mailboxes:
            if mb.get("role") == role:
                return mb["id"]
        raise ValueError(f"No mailbox with role '{role}'")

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

        JMAP's ``after`` and ``before`` filters require UTCDate format
        (``YYYY-MM-DDTHH:MM:SSZ``).  Bare date strings like ``2026-04-11``
        silently return no results on Fastmail.
        """
        if "T" not in value:
            # Bare date → start of day UTC
            return f"{value}T00:00:00Z"
        if not value.endswith("Z") and "+" not in value and value[-6] != "-":
            return f"{value}Z"
        return value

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

    async def archive(self, email_ids: list[str]) -> None:
        """Archive emails — move to Archive mailbox (batch)."""
        archive_id = await self.get_mailbox_id("archive")
        await self.move_emails(email_ids, archive_id)

    async def trash(self, email_ids: list[str]) -> None:
        """Trash emails (batch)."""
        trash_id = await self.get_mailbox_id("trash")
        await self.move_emails(email_ids, trash_id)

    async def create_draft(
        self,
        to: list[dict[str, str]],
        subject: str,
        body: str,
        cc: list[dict[str, str]] | None = None,
        in_reply_to: str | None = None,
        references: list[str] | None = None,
        from_addr: dict[str, str] | None = None,
    ) -> str:
        """Create a draft email. Returns the draft email ID."""
        drafts_id = await self.get_mailbox_id("drafts")

        email_obj: dict[str, Any] = {
            "mailboxIds": {drafts_id: True},
            "to": to,
            "subject": subject,
            "textBody": [{"partId": "body", "type": "text/plain"}],
            "bodyValues": {"body": {"value": body}},
            "keywords": {"$draft": True},
        }
        if from_addr:
            email_obj["from"] = [from_addr]
        if cc:
            email_obj["cc"] = cc
        if in_reply_to:
            email_obj["inReplyTo"] = in_reply_to
        if references:
            email_obj["references"] = references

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
        created = responses[0][1].get("created", {})
        return created.get("draft", {}).get("id", "")

    async def send_email(
        self,
        to: list[dict[str, str]],
        subject: str,
        body: str,
        cc: list[dict[str, str]] | None = None,
        in_reply_to: str | None = None,
        references: list[str] | None = None,
        identity_id: str | None = None,
    ) -> str:
        """Create and send an email. Returns the sent email ID."""
        # Create the email in drafts first
        draft_id = await self.create_draft(
            to=to, subject=subject, body=body,
            cc=cc, in_reply_to=in_reply_to, references=references,
        )

        # Get identity for sending
        if not identity_id:
            identity_id = await self._get_default_identity()

        # Submit for delivery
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
                },
                "0",
            ],
        ])
        return draft_id

    async def _get_default_identity(self) -> str:
        """Get the default sending identity."""
        responses = await self._call([
            ["Identity/get", {"accountId": self.session.account_id}, "0"],
        ])
        identities = responses[0][1].get("list", [])
        if not identities:
            raise ValueError("No sending identities configured")
        return identities[0]["id"]

    async def close(self) -> None:
        """Close the HTTP client."""
        await self._client.aclose()

    async def __aenter__(self):
        await self.connect()
        return self

    async def __aexit__(self, *args):
        await self.close()

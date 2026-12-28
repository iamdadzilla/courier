"""Synchronous Python library surface for Courier (v0.5.4).

Wraps the existing async :class:`~courier.jmap.JMAPClient` with a
single-threaded sync API for in-process consumers — primarily an
external triage script that runs every 15 minutes and needs to read,
tag, and archive without shelling out to the CLI or running an MCP
server.

Surface is intentionally narrow: read + label + archive + mark-read.
No CalDAV, no send/draft, no contact search (see the spec's non-goals).

Design notes
------------

* **One event loop per Client.** ``__init__`` creates a private
  ``asyncio.new_event_loop()`` and reuses it across every call via
  ``loop.run_until_complete``. The underlying httpx session is
  reused, so a script doing many sequential calls pays the TLS
  handshake once.

* **Lazy connect.** No network calls at construction time. The first
  method that needs JMAP triggers ``JMAPClient.connect()``. ``status()``
  is the exception — it deliberately attempts the connect to report
  liveness, and swallows failures into a ``False`` flag rather than
  raising (the whole point of a health check).

* **Shared watermark DB.** Consumer-scoped since #87 — pass
  ``consumer="…"``. ``email_new()`` reads/writes the same
  ``courier.db`` rows the MCP server uses, so library and MCP runs
  don't double-fetch.

* **No internal triage.** ``classification`` and ``confidence`` are
  always ``"unknown"`` / ``0.0``. The triage script has its own YAML
  rules engine; running Courier's classifier here would be wasted
  cycles for the only consumer.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import CourierConfig
from .jmap import Email as _JMAPEmail
from .jmap import JMAPClient
from .state import StateStore
from .trust import require


@dataclass
class Email:
    """Flat library-mode email shape.

    Distinct from :class:`courier.jmap.Email` — that one is the MCP
    surface representation and carries MIME-tree-adjacent fields the
    triage script doesn't need. This one is a tight, agent-shaped
    record matching the spec.
    """

    id: str
    thread_id: str
    from_address: str
    subject: str
    body_snippet: str
    received_at: str
    is_read: bool
    labels: list[str] = field(default_factory=list)
    has_ics: bool = False
    classification: str = "unknown"
    confidence: float = 0.0
    # Recipients — added 2026-05-05 so triage callers can implement
    # watch-list checks against from + to + cc, not just from. Default
    # empty lists to keep older callers backward-compatible.
    to: list[str] = field(default_factory=list)
    cc: list[str] = field(default_factory=list)
    bcc: list[str] = field(default_factory=list)
    # RFC 2369 / RFC 8058 headers. Read-only metadata for downstream
    # agents; Courier never acts on them. ``None`` when the header is absent.
    list_unsubscribe: str | None = None
    list_unsubscribe_post: str | None = None


def _to_client_email(
    email: _JMAPEmail,
    mailbox_names: dict[str, str],
) -> Email:
    """Convert internal ``jmap.Email`` to the flat library shape.

    ``mailbox_names`` is a ``{mailbox_id: name}`` lookup so labels
    surface as human-readable folder names ("Inbox", "auto-filed")
    rather than opaque JMAP IDs.
    """
    snippet = email.body_text[:500]
    labels = [mailbox_names.get(mid, mid) for mid in email.mailbox_ids]
    return Email(
        id=email.id,
        thread_id=email.thread_id,
        from_address=email.from_address,
        subject=email.subject,
        body_snippet=snippet,
        received_at=email.date,
        is_read=not email.is_unread,
        labels=labels,
        has_ics=email.has_calendar_invite,
        classification="unknown",
        confidence=0.0,
        to=list(email.to),
        cc=list(email.cc),
        bcc=list(email.bcc),
        list_unsubscribe=email.list_unsubscribe,
        list_unsubscribe_post=email.list_unsubscribe_post,
    )


class Client:
    """Synchronous Courier client for in-process Python consumers.

    Reads ``~/.config/courier/config.json`` by default and shares the
    watermark DB with the MCP server.

    Examples
    --------
    >>> from courier import Client
    >>> c = Client()
    >>> c.status()["jmap_connected"]
    True
    >>> for msg in c.email_new(limit=50):
    ...     print(msg.from_address, msg.subject)
    """

    def __init__(
        self,
        config_path: str | Path | None = None,
        account: str | None = None,
    ):
        self._config = CourierConfig.load(
            Path(config_path) if config_path else None
        )
        self._account = self._config.get_account(account)
        self._state = StateStore(self._config.db_path)
        self._loop = asyncio.new_event_loop()
        self._jmap: JMAPClient | None = None
        self._mailbox_cache: dict[str, str] | None = None
        self._closed = False

    # ── Internals ────────────────────────────────────────────────

    def _run(self, coro_factory: Any, *args: Any, **kwargs: Any) -> Any:
        # Take a coroutine *factory* rather than an already-awaited
        # coroutine so the closed check fires before the coroutine is
        # constructed — avoids "coroutine was never awaited" warnings
        # on post-close calls.
        if self._closed:
            raise RuntimeError("Client is closed")
        return self._loop.run_until_complete(coro_factory(*args, **kwargs))

    async def _ensure_jmap(self) -> JMAPClient:
        if self._jmap is None:
            jmap = JMAPClient(self._account)
            await jmap.connect()
            self._jmap = jmap
        return self._jmap

    async def _mailbox_names(self, jmap: JMAPClient) -> dict[str, str]:
        if self._mailbox_cache is None:
            mailboxes = await jmap.get_mailboxes()
            self._mailbox_cache = {
                mb["id"]: mb.get("name", "") for mb in mailboxes
            }
        return self._mailbox_cache

    # ── Public API ───────────────────────────────────────────────

    def status(self) -> dict[str, Any]:
        """Health check.

        Returns ``{"jmap_connected": bool, "caldav_connected": bool,
        "account": str, "trust_level": str}``. Never raises — failures
        collapse to ``False`` flags so the caller can introspect.

        ``caldav_connected`` is a configured-only check (does the
        account have an app_password). The library doesn't make
        CalDAV calls, so a live probe would just slow down the
        15-minute triage run.
        """
        result: dict[str, Any] = {
            "account": self._account.account_id,
            "trust_level": self._config.trust_level,
            "jmap_connected": False,
            "caldav_connected": bool(self._account.app_password),
        }
        try:
            self._run(self._ensure_jmap)
            result["jmap_connected"] = True
        except Exception:
            pass
        return result

    def email_inbox(self, limit: int = 50) -> list[Email]:
        """Current inbox contents, newest first."""
        async def _do() -> list[Email]:
            jmap = await self._ensure_jmap()
            inbox_id = await jmap.get_mailbox_id("inbox")
            emails = await jmap.list_emails(mailbox_id=inbox_id, limit=limit)
            names = await self._mailbox_names(jmap)
            return [_to_client_email(e, names) for e in emails]

        return self._run(_do)

    def email_new(
        self, limit: int = 50, consumer: str = "default", advance: bool = True,
    ) -> list[Email]:
        """Inbox emails since this CONSUMER's last call (watermark-driven).

        Watermarks are scoped per consumer (#87): pass a stable name
        (``consumer="triage"``) or you share state with every other
        process using the same ``courier.db`` — their call hides mail
        from yours. ``advance=False`` peeks without consuming, so a
        caller can advance only after it has actually processed the mail.
        """
        async def _do() -> list[Email]:
            jmap = await self._ensure_jmap()
            account_id = jmap.session.account_id
            inbox_id = await jmap.get_mailbox_id("inbox")
            watermark = self._state.get_watermark(account_id, inbox_id, consumer)
            emails = await jmap.list_emails(mailbox_id=inbox_id, limit=limit)
            if watermark:
                emails = [
                    e for e in emails if e.date > watermark.last_seen_date
                ]
            if emails and advance:
                newest = max(emails, key=lambda e: e.date)
                self._state.set_watermark(
                    account_id, inbox_id, newest.date, newest.id,
                    consumer=consumer,
                )
            names = await self._mailbox_names(jmap)
            return [_to_client_email(e, names) for e in emails]

        return self._run(_do)

    def email_sent_since(
        self, after: str, limit: int = 200,
    ) -> list[Email]:
        """Sent-folder messages after an ISO-8601 timestamp."""
        async def _do() -> list[Email]:
            jmap = await self._ensure_jmap()
            emails = await jmap.list_sent(after=after, limit=limit)
            names = await self._mailbox_names(jmap)
            return [_to_client_email(e, names) for e in emails]

        return self._run(_do)

    def email_label(
        self,
        email_ids: list[str],
        labels: list[str],
        add: bool = True,
    ) -> None:
        """Add or remove mailbox memberships (Fastmail labels).

        Mirrors the MCP ``email_label`` tool. ``labels`` are mailbox
        names/paths/IDs — Fastmail surfaces user labels as mailboxes
        via JMAP, so "auto-filed" creates/uses an "auto-filed" folder.
        Existing memberships on other mailboxes are preserved.
        """
        require(self._config.trust_level, "email_label")

        async def _do() -> None:
            jmap = await self._ensure_jmap()
            await jmap.set_mailbox_memberships(email_ids, labels, add=add)

        self._run(_do)

    def email_archive(
        self,
        email_ids: list[str],
        labels: list[str] | None = None,
    ) -> None:
        """Move emails to the Archive mailbox (batch).

        If ``labels`` is given, also add those user-label mailboxes in the
        same atomic ``Email/set`` patch. Without ``labels``, archive is
        destructive of all other memberships — so a separate
        ``email_label`` call before archive will be silently undone.
        """
        require(self._config.trust_level, "email_archive")

        async def _do() -> None:
            jmap = await self._ensure_jmap()
            await jmap.archive(email_ids, label_names=labels)

        self._run(_do)

    def email_mark_read(self, email_ids: list[str]) -> None:
        """Set ``$seen`` on emails (batch)."""
        require(self._config.trust_level, "email_mark_read")

        async def _do() -> None:
            jmap = await self._ensure_jmap()
            await jmap.mark_read(email_ids)

        self._run(_do)

    # ── Lifecycle ────────────────────────────────────────────────

    def close(self) -> None:
        """Release the JMAP HTTP client, the event loop, and the DB.

        Safe to call multiple times. After ``close()``, further method
        calls raise ``RuntimeError``.
        """
        if self._closed:
            return
        if self._jmap is not None:
            try:
                self._loop.run_until_complete(self._jmap.close())
            except Exception:
                pass
        try:
            self._loop.close()
        except Exception:
            pass
        self._state.close()
        self._closed = True

    def __enter__(self) -> Client:
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()

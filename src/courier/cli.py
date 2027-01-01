"""Courier CLI — for testing and debugging.

Usage:
    courier setup              Configure Fastmail account
    courier inbox              Show triaged inbox
    courier new                Show new emails since last check
    courier search <query>     Search emails
    courier sent               Recently sent messages (last 7 days)
    courier digest <thread>    Quote-stripped, budgeted thread digest
    courier forward <id> <to>  Forward an email (draft by default)
    courier reply <id> [body]  Reply (draft by default; --attach PATH, --send)
    courier rsvp <uid> <resp>  Respond to a calendar invite
    courier read <email_id>    Read a specific email
    courier today              Today's calendar
    courier week               This week's calendar
    courier free               Find free time slots
    courier status             Connection & watermark status
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import os
import signal
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .config import AccountConfig, CourierConfig, get_config_dir
from .jmap import JMAPClient
from .state import StateStore
from .triage import classify_batch
from .trust import DEFAULT_SETUP, TrustDeniedError, require
from .watch import build_watcher


def _print_json(data):
    print(json.dumps(data, indent=2, default=str))


_TIMEZONE_HINT = (
    "Use an IANA timezone name such as America/Chicago, America/New_York, "
    "Europe/London, or UTC. Abbreviations like CST or CT are not valid."
)


def validate_timezone(tz: str) -> str:
    """Return ``tz`` if it is a known IANA name; raise ValueError otherwise."""
    name = (tz or "").strip()
    if not name:
        raise ValueError(f"Timezone is required. {_TIMEZONE_HINT}")
    try:
        ZoneInfo(name)
    except ZoneInfoNotFoundError:
        raise ValueError(f"Unknown timezone {name!r}. {_TIMEZONE_HINT}") from None
    return name


def suggested_timezone(existing: str | None = None) -> str:
    """Best IANA timezone guess: existing account, else the host's zone.

    Never silently invent ``America/Chicago``. An empty return means
    the caller must collect an explicit value.
    """
    if existing:
        return existing
    try:
        tz = datetime.now().astimezone().tzinfo
        key = getattr(tz, "key", None)
        if isinstance(key, str) and key:
            return key
        if tz is timezone.utc:
            return "UTC"
    except Exception:
        pass
    return ""


def prompt_timezone(existing: str | None = None) -> str:
    """Ask for an IANA timezone; re-prompt until the value is valid.

    Ctrl-C / EOF still cancel: ``input()`` raises ``KeyboardInterrupt`` /
    ``EOFError`` and those propagate so setup can abort cleanly.
    """
    suggestion = suggested_timezone(existing)
    while True:
        if suggestion:
            raw = input(
                f"Timezone (IANA, e.g. America/New_York, Europe/London) [{suggestion}]: "
            ).strip()
            candidate = raw or suggestion
        else:
            candidate = input(
                "Timezone (IANA, e.g. America/New_York, Europe/London, UTC): "
            ).strip()
        try:
            return validate_timezone(candidate)
        except ValueError as e:
            print(f"  {e}")


def _check_trust(tool: str, arguments: dict | None = None) -> None:
    """CLI choke point — same map as MCP / library."""
    config = CourierConfig.load()
    try:
        require(config.trust_level, tool, arguments)
    except TrustDeniedError as e:
        print(e, file=sys.stderr)
        sys.exit(1)


async def cmd_setup(args):
    """Interactive account setup.

    Merges into an existing config so re-running setup does not wipe
    other accounts or ``delegate_accounts``. Brand-new configs get
    ``trust_level=file``; existing configs keep their current level
    (missing field already loaded as ``manage``).
    """
    print("Courier Setup — Fastmail Account")
    print("=" * 40)
    print()
    print("You'll need TWO credentials from Fastmail:")
    print()
    print("1. API token (for email/JMAP):")
    print("   Settings → Privacy & Security → API tokens")
    print("   Scope: Mail (+ Contacts if desired)")
    print()
    print("2. App password (for calendar/CalDAV):")
    print("   Settings → Privacy & Security → Third-party apps")
    print("   Create new → any name, allow CalDAV access")
    print()

    existing = CourierConfig.load()
    is_new = not existing.accounts
    prior = existing.accounts.get("fastmail")

    username = input("Fastmail username (email): ").strip()
    token = getpass.getpass("API token (for email): ").strip()
    app_pw = getpass.getpass("App password (for calendar): ").strip()
    tz = prompt_timezone(prior.timezone if prior else None)

    account = AccountConfig(
        account_id="fastmail",
        provider="fastmail",
        api_token=token,
        app_password=app_pw,
        username=username,
        timezone=tz,
    )

    # Test connection
    print("\nTesting JMAP connection...")
    client = JMAPClient(account)
    try:
        session = await client.connect()
        print(f"  Connected. Account ID: {session.account_id}")
        mailboxes = await client.get_mailboxes()
        print(f"  Found {len(mailboxes)} mailboxes")
        await client.close()
    except Exception as e:
        print(f"  Failed: {e}")
        return

    # Test CalDAV connection
    if app_pw:
        print("\nTesting CalDAV connection...")
        from .cal import CalDAVClient
        cal_client = CalDAVClient(account)
        try:
            cal_client.connect()
            calendars = cal_client.list_calendars()
            print(f"  Connected. Found {len(calendars)} calendars")
        except Exception as e:
            print(f"  Failed: {e}")
            print("  Calendar features won't work until this is fixed.")

    existing.accounts["fastmail"] = account
    if not existing.default_account:
        existing.default_account = "fastmail"
    if is_new:
        existing.trust_level = DEFAULT_SETUP
    existing.save()
    print(f"\nConfig saved to {get_config_dir() / 'config.json'}")
    print(f"  trust_level={existing.trust_level}  timezone={account.timezone}")
    if existing.trust_level == DEFAULT_SETUP:
        print(
            "  MCP write tools are gated at 'file' (archive/move/label/drafts). "
            "Raise trust_level in config.json to correspond or manage for "
            "sends and deletes — an agent cannot raise it."
        )
    print("Ready. Try: courier inbox")


async def cmd_add_delegate(args):
    """Interactive: add a read-only delegate calendar account (v0.4.1).

    Used by `calendar_free_both` to compute cross-account free/busy (e.g.
    two accounts). Only CalDAV access is required — no JMAP token.
    """
    print("Add Delegate — Read-Only Calendar Account")
    print("=" * 45)
    print()
    print("Use this to let Courier query another person's Fastmail calendar")
    print("for free/busy (e.g. two accounts). Only CalDAV access is needed.")
    print()
    print("From them, you need:")
    print("  • Their Fastmail email address")
    print("  • A Fastmail app password scoped to Calendars (CalDAV)")
    print("    (Settings → Privacy & Security → Third-party apps → Create new)")
    print()

    account_id = input("Short account ID (e.g. 'colleague'): ").strip()
    email = input("Fastmail email address: ").strip()
    app_pw = getpass.getpass("CalDAV app password: ").strip()

    delegate = AccountConfig(
        account_id=account_id,
        provider="fastmail",
        api_token="",  # calendar-only; no JMAP token needed
        app_password=app_pw,
        username=email,
    )

    config = CourierConfig.load()
    config.delegate_accounts.append(delegate)
    config.save()

    print(f"\nDelegate '{account_id}' saved to {get_config_dir() / 'config.json'}")
    print(f"Now {len(config.delegate_accounts)} delegate account(s) configured.")


async def cmd_test_setup(args):
    """Create the E2E test sandbox: Courier/Tests mailbox + Courier Tests calendar."""
    from .cal import CalDAVClient

    config = CourierConfig.load()
    account = config.get_account()

    # Mailbox sandbox
    async with JMAPClient(account) as jmap:
        mailboxes = await jmap.get_mailboxes()

        # Ensure parent "Courier"
        courier_parent = next(
            (mb for mb in mailboxes if mb.get("name") == "Courier" and not mb.get("parentId")),
            None,
        )
        if courier_parent:
            print(f"Parent mailbox 'Courier' exists (id={courier_parent['id']})")
            parent_id = courier_parent["id"]
        else:
            parent_id = await jmap.create_mailbox("Courier")
            print(f"Created parent mailbox 'Courier' (id={parent_id})")

        # Ensure child "Tests"
        tests_mb = next(
            (
                mb for mb in mailboxes
                if mb.get("name") == "Tests" and mb.get("parentId") == parent_id
            ),
            None,
        )
        if tests_mb:
            print(f"Test mailbox 'Courier/Tests' exists (id={tests_mb['id']})")
        else:
            tid = await jmap.create_mailbox("Tests", parent_id=parent_id)
            print(f"Created 'Courier/Tests' mailbox (id={tid})")

    # Calendar sandbox
    cal = CalDAVClient(account)
    cal.connect()
    cal_exit_code = 0
    if any(c.get("name") == "Courier Tests" for c in cal.list_calendars()):
        print("Calendar 'Courier Tests' exists.")
    else:
        try:
            cal.create_calendar("Courier Tests")
            print("Created calendar 'Courier Tests'.")
        except RuntimeError as e:
            print(f"Calendar create failed: {e}")
            cal_exit_code = 1

    if cal_exit_code:
        print("\nSandbox INCOMPLETE — calendar step failed. Fix before running tests.")
        import sys
        sys.exit(cal_exit_code)

    print("\nSandbox ready. Run tests with: COURIER_LIVE_TESTS=1 pytest tests/e2e/")


async def cmd_inbox(args):
    """Show triaged inbox."""
    config = CourierConfig.load()
    account = config.get_account()
    state = StateStore(config.db_path)

    async with JMAPClient(account) as jmap:
        emails = await jmap.list_emails(limit=args.limit)
        if args.unread:
            emails = [e for e in emails if e.is_unread]

        buckets = classify_batch(emails, state, jmap.session.account_id)

        for classification, items in buckets.items():
            if items:
                print(f"\n{'=' * 60}")
                print(f"  {classification.upper()} ({len(items)})")
                print(f"{'=' * 60}")
                for email, triage in items:
                    flag = "★" if email.is_flagged else " "
                    unread = "●" if email.is_unread else " "
                    print(f"  {unread}{flag} {email.from_name or email.from_address}")
                    print(f"     {email.subject}")
                    print(f"     {email.date[:16]}  [{triage.reason}]")
                    print(f"     id:{email.id}")
                    print()

    state.close()


async def cmd_new(args):
    """Show new emails since last check."""
    config = CourierConfig.load()
    account = config.get_account()
    state = StateStore(config.db_path)

    async with JMAPClient(account) as jmap:
        account_id = jmap.session.account_id
        inbox_id = await jmap.get_mailbox_id("inbox")
        watermark = state.get_watermark(account_id, inbox_id)

        emails = await jmap.list_emails(mailbox_id=inbox_id, limit=args.limit)

        if watermark:
            emails = [e for e in emails if e.date > watermark.last_seen_date]
            if not emails:
                print("No new emails since last check.")
                print(f"  Last check: {watermark.last_seen_date}")
                state.close()
                return

        if emails:
            newest = max(emails, key=lambda e: e.date)
            state.set_watermark(account_id, inbox_id, newest.date, newest.id)

        print(f"{len(emails)} new email(s)\n")
        for e in emails:
            unread = "●" if e.is_unread else " "
            print(f"  {unread} {e.from_name or e.from_address}: {e.subject}")
            print(f"     {e.date[:16]}  id:{e.id}")
            print()

    state.close()


async def cmd_search(args):
    """Search emails."""
    config = CourierConfig.load()
    account = config.get_account()

    async with JMAPClient(account) as jmap:
        emails = await jmap.search_emails(
            query=args.query,
            from_addr=args.from_addr,
            limit=args.limit,
        )
        print(f"{len(emails)} result(s)\n")
        for e in emails:
            print(f"  {e.from_name or e.from_address}: {e.subject}")
            print(f"     {e.date[:16]}  id:{e.id}")
            print()


async def cmd_sent(args):
    """List recently sent messages."""
    config = CourierConfig.load()
    account = config.get_account()

    if args.since:
        after = args.since
    else:
        after = (datetime.now(timezone.utc) - timedelta(days=7)).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )

    async with JMAPClient(account) as jmap:
        emails = await jmap.list_sent(after=after, limit=args.limit)
        print(f"{len(emails)} sent since {after}\n")
        for e in emails:
            to = ", ".join(e.to) or "(no recipient)"
            print(f"  → {to}: {e.subject}")
            print(f"     {e.date[:16]}  id:{e.id}")
            print()


async def cmd_digest(args):
    """Print a quote-stripped, token-budgeted thread digest."""
    config = CourierConfig.load()
    account = config.get_account()

    async with JMAPClient(account) as jmap:
        result = await jmap.build_thread_digest(
            thread_id=args.thread_id,
            max_tokens=args.max_tokens,
        )
        print(
            f"Thread {result['thread_id']}: "
            f"{result['included']}/{result['message_count']} messages"
            + ("  [truncated]" if result["truncated"] else "")
        )
        print("─" * 60)
        for msg in result["messages"]:
            print(f"From: {msg['from']}")
            print(f"Date: {msg['date']}")
            print(f"Subject: {msg['subject']}")
            if msg["attachments"]:
                print(f"Attachments: {len(msg['attachments'])}")
            print()
            print(msg["body"])
            print("─" * 60)


async def cmd_forward(args):
    """Forward an email, re-attaching the original as .eml by default."""
    _check_trust("email_forward", {"send": bool(args.send)})
    config = CourierConfig.load()
    account = config.get_account()

    # Body: literal, from file, or stdin ("-")
    if args.body == "-":
        body = sys.stdin.read()
    elif args.body:
        p = Path(args.body)
        body = p.read_text() if p.is_file() else args.body
    else:
        body = ""

    to = [addr.strip() for addr in args.to.split(",") if addr.strip()]
    cc = (
        [addr.strip() for addr in args.cc.split(",") if addr.strip()]
        if args.cc
        else None
    )

    async with JMAPClient(account) as jmap:
        result = await jmap.forward(
            email_id=args.email_id,
            to=to,
            body=body,
            cc=cc,
            include_original=not args.no_original,
            send=args.send,
            content_type="text/html" if args.html else "text/plain",
        )
        print(f"{result['status']}: {result['id']}")


async def cmd_read(args):
    """Read a specific email."""
    config = CourierConfig.load()
    account = config.get_account()

    async with JMAPClient(account) as jmap:
        email = await jmap.get_email(args.email_id)
        print(f"From: {email.from_name} <{email.from_address}>")
        print(f"To: {', '.join(email.to)}")
        if email.cc:
            print(f"CC: {', '.join(email.cc)}")
        if email.bcc:
            print(f"BCC: {', '.join(email.bcc)}")
        print(f"Subject: {email.subject}")
        print(f"Date: {email.date}")
        if email.list_unsubscribe:
            print(f"List-Unsubscribe: {email.list_unsubscribe}")
        if email.list_unsubscribe_post:
            print(f"List-Unsubscribe-Post: {email.list_unsubscribe_post}")
        if email.attachments:
            print(f"Attachments ({len(email.attachments)}):")
            for a in email.attachments:
                print(f"  • {a.name}  ({a.type}, {a.size} bytes)  blob:{a.blob_id}")
        print(f"{'─' * 60}")
        print(email.body_text)


async def cmd_attachments(args):
    """List attachments on an email."""
    config = CourierConfig.load()
    account = config.get_account()
    async with JMAPClient(account) as jmap:
        email = await jmap.get_email(args.email_id)
        if not email.attachments:
            print("No attachments.")
            return
        print(f"{len(email.attachments)} attachment(s) on {args.email_id}:")
        for a in email.attachments:
            print(f"  • {a.name}  ({a.type}, {a.size} bytes)")
            print(f"    blob_id: {a.blob_id}")


async def cmd_download(args):
    """Download an attachment to a local path."""
    import os
    config = CourierConfig.load()
    account = config.get_account()
    async with JMAPClient(account) as jmap:
        email = await jmap.get_email(args.email_id)
        if not email.attachments:
            print("No attachments on that email.")
            return
        # Resolve which attachment
        att = None
        if args.blob:
            att = next((a for a in email.attachments if a.blob_id == args.blob), None)
        elif args.name:
            att = next((a for a in email.attachments if a.name == args.name), None)
        elif len(email.attachments) == 1:
            att = email.attachments[0]
        if not att:
            print("Multiple attachments — specify --blob or --name:")
            for a in email.attachments:
                print(f"  • {a.name}  (blob:{a.blob_id})")
            return
        # Resolve destination
        dest = os.path.expanduser(args.dest)
        if os.path.isdir(dest):
            dest = os.path.join(dest, att.name)
        os.makedirs(os.path.dirname(dest) or ".", exist_ok=True)
        data = await jmap.download_blob(att.blob_id, content_type=att.type, name=att.name)
        with open(dest, "wb") as f:
            f.write(data)
        print(f"Saved {len(data)} bytes → {dest}")


async def cmd_today(args):
    """Show today's calendar."""
    from .cal import CalDAVClient

    config = CourierConfig.load()
    account = config.get_account()
    cal = CalDAVClient(account)
    cal.connect()

    events = cal.get_today()
    if not events:
        print("No events today.")
        return

    print(f"Today — {len(events)} event(s)\n")
    for e in events:
        if e.is_all_day:
            print(f"  ALL DAY  {e.summary}")
        else:
            start = e.start.strftime("%H:%M")
            end = e.end.strftime("%H:%M")
            print(f"  {start}–{end}  {e.summary} ({e.duration_minutes}min)")
        if e.location:
            print(f"           📍 {e.location}")
        print()


async def cmd_week(args):
    """Show this week's calendar."""
    from .cal import CalDAVClient

    config = CourierConfig.load()
    account = config.get_account()
    cal = CalDAVClient(account)
    cal.connect()

    events = cal.get_week()
    if not events:
        print("No events this week.")
        return

    current_day = None
    for e in events:
        day = e.start.strftime("%A %b %d")
        if day != current_day:
            current_day = day
            print(f"\n{'─' * 40}")
            print(f"  {day}")
            print(f"{'─' * 40}")

        if e.is_all_day:
            print(f"  ALL DAY  {e.summary}")
        else:
            start = e.start.strftime("%H:%M")
            end = e.end.strftime("%H:%M")
            print(f"  {start}–{end}  {e.summary}")


async def cmd_free(args):
    """Find free time slots."""
    from datetime import datetime

    from .cal import CalDAVClient

    config = CourierConfig.load()
    account = config.get_account()
    cal = CalDAVClient(account)
    cal.connect()

    wh = None if args.all_hours else (args.start_hour, args.end_hour)
    slots = cal.free_busy(slot_minutes=args.min_minutes, working_hours=wh)
    if not slots:
        print("No free slots found.")
        return

    print(f"Free slots (≥{args.min_minutes}min):\n")
    for s in slots:
        s_dt = datetime.fromisoformat(s["start"])
        e_dt = datetime.fromisoformat(s["end"])
        start = s_dt.strftime("%a %b %d %H:%M")
        # Show end date when slot crosses midnight
        if s_dt.date() == e_dt.date():
            end = e_dt.strftime("%H:%M")
        else:
            end = e_dt.strftime("%a %b %d %H:%M")
        print(f"  {start}–{end}  ({s['duration_min']}min)")


async def cmd_free_both(args):
    """Find slots free across multiple calendars (primary + delegates)."""
    from datetime import datetime

    from .cal import CalDAVClient

    config = CourierConfig.load()

    # Build one client per requested email. Primary is matched by username;
    # delegates are matched by username in delegate_accounts.
    def _client_for(email: str) -> CalDAVClient:
        for acct in config.accounts.values():
            if acct.username == email:
                c = CalDAVClient(acct)
                c.connect()
                return c
        for d in config.delegate_accounts:
            if d.username == email:
                c = CalDAVClient(d)
                c.connect()
                return c
        known = [a.username for a in config.accounts.values()] + [
            d.username for d in config.delegate_accounts
        ]
        raise ValueError(f"No calendar for {email!r}. Known: {known}")

    clients = [_client_for(e) for e in args.accounts]

    start = datetime.fromisoformat(args.start) if args.start else None
    end = datetime.fromisoformat(args.end) if args.end else None
    wh = None if args.all_hours else (args.start_hour, args.end_hour)

    slots = CalDAVClient.free_busy_multi(
        clients=clients,
        start=start,
        end=end,
        slot_minutes=args.slot,
        working_hours=wh,
    )
    if not slots:
        print("No free slots found across all calendars.")
        return

    print(
        f"Free slots (≥{args.slot}min) across "
        f"{len(args.accounts)} calendar(s):\n"
    )
    for s in slots:
        s_dt = datetime.fromisoformat(s["start"])
        e_dt = datetime.fromisoformat(s["end"])
        start_s = s_dt.strftime("%a %b %d %H:%M")
        if s_dt.date() == e_dt.date():
            end_s = e_dt.strftime("%H:%M")
        else:
            end_s = e_dt.strftime("%a %b %d %H:%M")
        print(f"  {start_s}–{end_s}  ({s['duration_min']}min)")


async def cmd_update(args):
    """Update fields on an existing event (v0.5)."""
    _check_trust("calendar_update")
    from datetime import date as _date
    from datetime import datetime as _datetime

    from .cal import CalDAVClient

    config = CourierConfig.load()
    account = config.get_account()
    cal = CalDAVClient(account)
    cal.connect()

    updates = {}
    if args.summary is not None:
        updates["summary"] = args.summary
    if args.location is not None:
        updates["location"] = args.location
    if args.description is not None:
        updates["description"] = args.description
    if args.show_as is not None:
        updates["show_as"] = args.show_as
    if args.start is not None:
        updates["start"] = (
            _date.fromisoformat(args.start) if "T" not in args.start
            else _datetime.fromisoformat(args.start)
        )
    if args.end is not None:
        updates["end"] = (
            _date.fromisoformat(args.end) if "T" not in args.end
            else _datetime.fromisoformat(args.end)
        )
    if args.attendees:
        updates["attendees"] = args.attendees

    if not updates:
        print("No fields to update. Pass --summary, --start, --end, etc.")
        return

    event = cal.update_event(args.event_uid, **updates)
    print(f"Updated: {event.summary} ({event.uid})")


async def cmd_move_event(args):
    """Move an event to a different calendar on the primary account (v0.5)."""
    _check_trust("calendar_move")
    from .cal import CalDAVClient

    config = CourierConfig.load()
    account = config.get_account()
    cal = CalDAVClient(account)
    cal.connect()

    event = cal.move_event(args.event_uid, target_calendar_name=args.target_calendar)
    print(f"Moved: {event.summary} → {event.calendar_name} ({event.uid})")


async def cmd_delete(args):
    """Delete an event by UID (v0.5)."""
    _check_trust("calendar_delete")
    from .cal import CalDAVClient

    config = CourierConfig.load()
    account = config.get_account()
    cal = CalDAVClient(account)
    cal.connect()

    if not args.yes:
        resp = input(f"Delete event {args.event_uid!r}? [y/N] ").strip().lower()
        if resp not in ("y", "yes"):
            print("Aborted.")
            return

    ok = cal.delete_event(args.event_uid)
    if ok:
        print(f"Deleted: {args.event_uid}")
    else:
        print(f"Event not found: {args.event_uid}")
        sys.exit(1)


async def cmd_roadmap(args):
    """Render the Courier feature roadmap from CHANGELOG + server.py + yaml (v0.5)."""
    from datetime import datetime, timezone
    from pathlib import Path

    from . import roadmap as roadmap_module

    # Walk up from this file to find the repo root (marker: pyproject.toml).
    here = Path(__file__).resolve()
    repo_root = here.parent
    while repo_root != repo_root.parent:
        if (repo_root / "pyproject.toml").exists():
            break
        repo_root = repo_root.parent
    else:
        raise RuntimeError("Could not locate repo root (no pyproject.toml found)")

    timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    out = roadmap_module.render_from_repo(repo_root, timestamp=timestamp)

    if args.output:
        Path(args.output).write_text(out)
        print(f"Wrote roadmap to {args.output}")
    else:
        print(out)


async def cmd_rsvp(args):
    """Respond to a calendar invite."""
    _check_trust("calendar_rsvp")
    from .cal import CalDAVClient

    config = CourierConfig.load()
    account = config.get_account()
    cal = CalDAVClient(account)
    cal.connect()
    cal.rsvp(event_uid=args.event_uid, response=args.response)
    print(f"RSVP {args.response.upper()}: {args.event_uid}")


async def cmd_status(args):
    """Show connection status."""
    config = CourierConfig.load()
    state = StateStore(config.db_path)

    if not config.accounts:
        print("No accounts configured. Run: courier setup")
        return

    for aid, account in config.accounts.items():
        print(f"Account: {aid}")
        print(f"  Provider: {account.provider}")
        print(f"  Username: {account.username}")
        print(f"  Trust level: {config.trust_level}")

        # Test JMAP
        try:
            client = JMAPClient(account)
            session = await client.connect()
            mailboxes = await client.get_mailboxes()
            inbox = [m for m in mailboxes if m.get("role") == "inbox"]
            inbox_count = inbox[0].get("totalEmails", "?") if inbox else "?"
            print(f"  JMAP: connected (account {session.account_id}, {inbox_count} emails)")
            await client.close()
        except Exception as e:
            print(f"  JMAP: error — {e}")

        # Watermark info
        wm = state.get_watermark(aid, "inbox")
        if wm:
            print(f"  Last email check: {wm.last_seen_date}")
        else:
            print("  Last email check: never")

    state.close()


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


async def cmd_mailboxes(args):
    """List mailboxes."""
    config = CourierConfig.load()
    account = config.get_account()
    async with JMAPClient(account) as jmap:
        for mb in await jmap.list_mailboxes_enriched():
            role = f" [{mb['role']}]" if mb["role"] else ""
            print(f"  {mb['path']:40}  {mb['id']}{role}")


async def cmd_move(args):
    """Move email(s) to a folder."""
    _check_trust("email_move")
    config = CourierConfig.load()
    account = config.get_account()
    async with JMAPClient(account) as jmap:
        result = await jmap.move_emails_by_name([args.email_id], args.folder)
        print(f"Moved {args.email_id} → {result['mailbox_name']} ({result['mailbox_id']})")


async def cmd_label(args):
    _check_trust("email_label")
    config = CourierConfig.load()
    account = config.get_account()
    async with JMAPClient(account) as jmap:
        await jmap.set_mailbox_memberships(
            [args.email_id], [args.label], add=not args.remove
        )
        verb = "Removed" if args.remove else "Added"
        print(f"{verb} label {args.label} on {args.email_id}")


async def cmd_reply(args):
    _check_trust("email_reply", {"send": bool(args.send)})
    config = CourierConfig.load()
    account = config.get_account()

    body = args.body
    if not body and not args.stdin:
        print("Enter reply body, end with Ctrl-D:")
    if args.stdin or not body:
        import sys
        body = sys.stdin.read()

    async with JMAPClient(account) as jmap:
        result = await jmap.reply_to(
            email_id=args.email_id,
            body=body,
            send=args.send,
            include_quote=args.include_quote,
            content_type="text/html" if args.html else "text/plain",
            attachment_paths=args.attachment_paths,
        )
        print(f"Reply {result['status']}: {result['id']}")


async def cmd_test_cleanup(args):
    """Sweep stray E2E + probe artifacts (default prefix: '[courier-') to Trash."""
    _check_trust("email_trash")
    config = CourierConfig.load()
    account = config.get_account()
    async with JMAPClient(account) as jmap:
        result = await jmap.test_cleanup(prefix=args.prefix, dry_run=args.dry_run)
    if args.dry_run:
        print(
            f"Would trash {result['to_trash']} of {result['found']} matching messages "
            f"(subject prefix {args.prefix!r}). Re-run without --dry-run to apply."
        )
    else:
        print(
            f"Trashed {result['trashed']} of {result['found']} matching messages "
            f"(subject prefix {args.prefix!r})."
        )


def main():
    parser = argparse.ArgumentParser(
        prog="courier",
        description="Courier — AI-native email & calendar client",
    )
    parser.add_argument(
        "--config-dir",
        type=Path,
        default=None,
        help="Override configuration directory (enables isolated personal vs business setups)",
    )
    sub = parser.add_subparsers(dest="command")

    # setup
    sub.add_parser("setup", help="Configure Fastmail account")

    sub.add_parser(
        "add-delegate",
        help="Add a read-only delegate calendar account (for cross-account free/busy)",
    )

    sub.add_parser("test-setup", help="Create E2E test sandbox (Courier/Tests + Courier Tests)")

    # inbox
    p = sub.add_parser("inbox", help="Show triaged inbox")
    p.add_argument("-n", "--limit", type=int, default=50)
    p.add_argument("-u", "--unread", action="store_true")

    # new
    p = sub.add_parser("new", help="New emails since last check")
    p.add_argument("-n", "--limit", type=int, default=50)

    # search
    p = sub.add_parser("search", help="Search emails")
    p.add_argument("query", nargs="?")
    p.add_argument("-f", "--from-addr")
    p.add_argument("-n", "--limit", type=int, default=50)

    # sent
    p = sub.add_parser("sent", help="Show recently sent messages")
    p.add_argument("--since", help="ISO-8601 UTC timestamp (default: 7 days ago)")
    p.add_argument("-n", "--limit", type=int, default=20)

    # digest
    p = sub.add_parser("digest", help="Quote-stripped thread digest")
    p.add_argument("thread_id")
    p.add_argument("--max-tokens", type=int, default=4000)

    # forward
    p = sub.add_parser("forward", help="Forward an email")
    p.add_argument("email_id")
    p.add_argument("to", help="Recipient address(es), comma-separated")
    p.add_argument(
        "--body",
        default="",
        help="Literal body, path to file, or '-' for stdin",
    )
    p.add_argument("--cc", help="CC address(es), comma-separated")
    p.add_argument("--send", action="store_true", help="Send instead of draft")
    p.add_argument(
        "--no-original",
        action="store_true",
        help="Skip re-attaching the original .eml",
    )
    p.add_argument(
        "--html",
        action="store_true",
        help="Send body as text/html with auto-generated plain-text fallback",
    )

    # read
    p = sub.add_parser("read", help="Read an email")
    p.add_argument("email_id")

    # today
    sub.add_parser("today", help="Today's calendar")

    # week
    sub.add_parser("week", help="This week's calendar")

    # rsvp
    p = sub.add_parser("rsvp", help="Respond to a calendar invite")
    p.add_argument("event_uid")
    p.add_argument("response", choices=["accepted", "tentative", "declined"])

    # update (v0.5)
    p = sub.add_parser("update", help="Update fields on an existing event")
    p.add_argument("event_uid")
    p.add_argument("--summary")
    p.add_argument("--start", help="ISO 8601 datetime or YYYY-MM-DD for all-day")
    p.add_argument("--end")
    p.add_argument("--location")
    p.add_argument("--description")
    p.add_argument("--show-as", dest="show_as", choices=["busy", "free"])
    p.add_argument("--attendees", nargs="+", help="Replaces attendee set")

    # delete (v0.5)
    p = sub.add_parser("delete", help="Delete an event by UID")
    p.add_argument("event_uid")
    p.add_argument("-y", "--yes", action="store_true",
                   help="Skip confirmation prompt")

    # roadmap (v0.5 PR D)
    p = sub.add_parser(
        "roadmap",
        help="Render feature roadmap from CHANGELOG + yaml + server.py",
    )
    p.add_argument("-o", "--output", help="Write to file instead of stdout")

    # move-event (v0.5)
    p = sub.add_parser(
        "move-event",
        help="Move an event to a different calendar on the primary account",
    )
    p.add_argument("event_uid")
    p.add_argument("target_calendar",
                   help="Exact calendar name (e.g. 'Work', 'Courier Tests')")

    # free
    p = sub.add_parser("free", help="Find free time slots")
    p.add_argument("-m", "--min-minutes", type=int, default=30)
    p.add_argument("--all-hours", action="store_true",
                   help="Include 24/7 gaps (default: Mon-Fri 9-17 local)")
    p.add_argument("--start-hour", type=int, default=9)
    p.add_argument("--end-hour", type=int, default=17)

    # free-both (v0.4.1 — cross-account free/busy)
    p = sub.add_parser(
        "free-both",
        help="Find slots free across multiple calendars (primary + delegates)",
    )
    p.add_argument(
        "accounts",
        nargs="+",
        help="Account emails (e.g. you@… colleague@…). Must be configured.",
    )
    p.add_argument("--start", help="Start datetime (ISO 8601)")
    p.add_argument("--end", help="End datetime (ISO 8601)")
    p.add_argument("--slot", type=int, default=60,
                   help="Minimum slot duration in minutes (default: 60)")
    p.add_argument("--all-hours", action="store_true",
                   help="Include 24/7 gaps (default: Mon-Fri 9-17 local)")
    p.add_argument("--start-hour", type=int, default=9)
    p.add_argument("--end-hour", type=int, default=17)

    # attachments
    p = sub.add_parser("attachments", help="List attachments on an email")
    p.add_argument("email_id")

    # download
    p = sub.add_parser("download", help="Download an attachment to a local path")
    p.add_argument("email_id")
    p.add_argument("dest", help="Destination path (dir → use attachment name; file → use path)")
    p.add_argument("--blob", help="Specific blob ID (default: prompt if >1 attachment)")
    p.add_argument("--name", help="Match by filename instead of blob ID")

    # mailboxes
    sub.add_parser("mailboxes", help="List folders/labels")

    # move
    p = sub.add_parser("move", help="Move email to folder")
    p.add_argument("email_id")
    p.add_argument("folder", help="Mailbox ID, name, or path (e.g. 'Clients/Acme')")

    # label
    p = sub.add_parser("label", help="Add/remove a label")
    p.add_argument("email_id")
    p.add_argument("label")
    p.add_argument("--remove", action="store_true")

    # reply
    p = sub.add_parser("reply", help="Reply to an email")
    p.add_argument("email_id")
    p.add_argument("body", nargs="?", help="Reply text; if omitted, reads stdin")
    p.add_argument("--send", action="store_true", help="Send immediately (default: draft)")
    p.add_argument("--include-quote", action="store_true", help="Prepend quoted original")
    p.add_argument("--stdin", action="store_true", help="Read body from stdin")
    p.add_argument(
        "--html",
        action="store_true",
        help="Send body as text/html with auto-generated plain-text fallback",
    )
    p.add_argument(
        "--attach",
        action="append",
        dest="attachment_paths",
        metavar="PATH",
        help="Local file to attach (repeatable). Same as email_send attachment_paths.",
    )

    # test-cleanup
    p = sub.add_parser(
        "test-cleanup",
        help="Sweep stray E2E + probe artifacts ([courier-*]) to Trash",
    )
    p.add_argument(
        "--prefix",
        default="[courier-",
        help="Subject prefix to match (default: '[courier-')",
    )
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="Report counts without trashing",
    )

    # status
    sub.add_parser("status", help="Connection status")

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

    args = parser.parse_args()

    # Trampoline ``--config-dir`` through ``COURIER_CONFIG_DIR`` so every
    # subcommand's ``CourierConfig.load()`` picks it up via ``get_config_dir()``
    # — no need to thread the path through 30 subcommand functions.
    if args.config_dir:
        os.environ["COURIER_CONFIG_DIR"] = str(
            Path(args.config_dir).expanduser().resolve()
        )

    if not args.command:
        parser.print_help()
        return

    cmd_map = {
        "setup": cmd_setup,
        "add-delegate": cmd_add_delegate,
        "test-setup": cmd_test_setup,
        "inbox": cmd_inbox,
        "new": cmd_new,
        "search": cmd_search,
        "sent": cmd_sent,
        "digest": cmd_digest,
        "forward": cmd_forward,
        "read": cmd_read,
        "today": cmd_today,
        "week": cmd_week,
        "free": cmd_free,
        "free-both": cmd_free_both,
        "rsvp": cmd_rsvp,
        "update": cmd_update,
        "delete": cmd_delete,
        "roadmap": cmd_roadmap,
        "move-event": cmd_move_event,
        "attachments": cmd_attachments,
        "download": cmd_download,
        "mailboxes": cmd_mailboxes,
        "move": cmd_move,
        "label": cmd_label,
        "reply": cmd_reply,
        "test-cleanup": cmd_test_cleanup,
        "status": cmd_status,
        "watch": cmd_watch,
    }

    asyncio.run(cmd_map[args.command](args))


if __name__ == "__main__":
    main()

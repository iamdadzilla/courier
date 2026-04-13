"""Courier CLI for testing and debugging.

Usage:
    courier setup              Configure Fastmail account
    courier inbox              Show triaged inbox
    courier new                Show new emails since last check
    courier search <query>     Search emails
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
import sys
from pathlib import Path

from .config import AccountConfig, CourierConfig, DEFAULT_CONFIG_DIR
from .jmap import JMAPClient
from .state import StateStore
from .triage import classify_batch


def _print_json(data):
    print(json.dumps(data, indent=2, default=str))


async def cmd_setup(args):
    print("Courier Setup - Fastmail Account")
    print("=" * 40)
    print()
    print("You'll need a Fastmail API token.")
    print("Get one at: https://www.fastmail.com/settings/security/tokens")
    print("Required scopes: Mail, Contacts (optional), Calendars")
    print()

    username = input("Fastmail username (email): ").strip()
    token = getpass.getpass("API token: ").strip()

    account = AccountConfig(
        account_id="fastmail",
        provider="fastmail",
        api_token=token,
        username=username,
    )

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

    config = CourierConfig(
        accounts={"fastmail": account},
        default_account="fastmail",
    )
    config.save()
    print(f"\nConfig saved to {DEFAULT_CONFIG_DIR / 'config.json'}")
    print("Ready. Try: courier inbox")


async def cmd_inbox(args):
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
                    flag = "*" if email.is_flagged else " "
                    unread = "o" if email.is_unread else " "
                    print(f"  {unread}{flag} {email.from_name or email.from_address}")
                    print(f"     {email.subject}")
                    print(f"     {email.date[:16]}  [{triage.reason}]")
                    print(f"     id:{email.id}")
                    print()

    state.close()


async def cmd_new(args):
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
            unread = "o" if e.is_unread else " "
            print(f"  {unread} {e.from_name or e.from_address}: {e.subject}")
            print(f"     {e.date[:16]}  id:{e.id}")
            print()

    state.close()


async def cmd_search(args):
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


async def cmd_read(args):
    config = CourierConfig.load()
    account = config.get_account()

    async with JMAPClient(account) as jmap:
        email = await jmap.get_email(args.email_id)
        print(f"From: {email.from_name} <{email.from_address}>")
        print(f"To: {', '.join(email.to)}")
        if email.cc:
            print(f"CC: {', '.join(email.cc)}")
        print(f"Subject: {email.subject}")
        print(f"Date: {email.date}")
        print("-" * 60)
        print(email.body_text)


async def cmd_today(args):
    from .cal import CalDAVClient

    config = CourierConfig.load()
    account = config.get_account()
    cal = CalDAVClient(account)
    cal.connect()

    events = cal.get_today()
    if not events:
        print("No events today.")
        return

    print(f"Today - {len(events)} event(s)\n")
    for e in events:
        if e.is_all_day:
            print(f"  ALL DAY  {e.summary}")
        else:
            start = e.start.strftime("%H:%M")
            end = e.end.strftime("%H:%M")
            print(f"  {start}-{end}  {e.summary} ({e.duration_minutes}min)")
        if e.location:
            print(f"           Location: {e.location}")
        print()


async def cmd_week(args):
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
            print(f"\n{'-' * 40}")
            print(f"  {day}")
            print(f"{'-' * 40}")

        if e.is_all_day:
            print(f"  ALL DAY  {e.summary}")
        else:
            start = e.start.strftime("%H:%M")
            end = e.end.strftime("%H:%M")
            print(f"  {start}-{end}  {e.summary}")


async def cmd_free(args):
    from .cal import CalDAVClient
    from datetime import datetime, timezone

    config = CourierConfig.load()
    account = config.get_account()
    cal = CalDAVClient(account)
    cal.connect()

    slots = cal.free_busy(slot_minutes=args.min_minutes)
    if not slots:
        print("No free slots found.")
        return

    print(f"Free slots (>={args.min_minutes}min):\n")
    for s in slots:
        start = datetime.fromisoformat(s["start"]).strftime("%a %b %d %H:%M")
        end = datetime.fromisoformat(s["end"]).strftime("%H:%M")
        print(f"  {start}-{end}  ({s['duration_min']}min)")


async def cmd_status(args):
    config = CourierConfig.load()
    state = StateStore(config.db_path)

    if not config.accounts:
        print("No accounts configured. Run: courier setup")
        return

    for aid, account in config.accounts.items():
        print(f"Account: {aid}")
        print(f"  Provider: {account.provider}")
        print(f"  Username: {account.username}")

        try:
            client = JMAPClient(account)
            session = await client.connect()
            mailboxes = await client.get_mailboxes()
            inbox = [m for m in mailboxes if m.get("role") == "inbox"]
            inbox_count = inbox[0].get("totalEmails", "?") if inbox else "?"
            print(f"  JMAP: connected (account {session.account_id}, {inbox_count} emails)")
            await client.close()
        except Exception as e:
            print(f"  JMAP: error - {e}")

        wm = state.get_watermark(aid, "inbox")
        if wm:
            print(f"  Last email check: {wm.last_seen_date}")
        else:
            print(f"  Last email check: never")

    state.close()


def main():
    parser = argparse.ArgumentParser(
        prog="courier",
        description="Courier - AI-native email & calendar client",
    )
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("setup", help="Configure Fastmail account")

    p = sub.add_parser("inbox", help="Show triaged inbox")
    p.add_argument("-n", "--limit", type=int, default=50)
    p.add_argument("-u", "--unread", action="store_true")

    p = sub.add_parser("new", help="New emails since last check")
    p.add_argument("-n", "--limit", type=int, default=50)

    p = sub.add_parser("search", help="Search emails")
    p.add_argument("query", nargs="?")
    p.add_argument("-f", "--from-addr")
    p.add_argument("-n", "--limit", type=int, default=50)

    p = sub.add_parser("read", help="Read an email")
    p.add_argument("email_id")

    sub.add_parser("today", help="Today's calendar")
    sub.add_parser("week", help="This week's calendar")

    p = sub.add_parser("free", help="Find free time slots")
    p.add_argument("-m", "--min-minutes", type=int, default=30)

    sub.add_parser("status", help="Connection status")

    args = parser.parse_args()
    if not args.command:
        parser.print_help()
        return

    cmd_map = {
        "setup": cmd_setup,
        "inbox": cmd_inbox,
        "new": cmd_new,
        "search": cmd_search,
        "read": cmd_read,
        "today": cmd_today,
        "week": cmd_week,
        "free": cmd_free,
        "status": cmd_status,
    }

    asyncio.run(cmd_map[args.command](args))


if __name__ == "__main__":
    main()

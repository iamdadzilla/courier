"""v0.5 PR C — iTIP REPLY behavior probe.

Captures an empirical finding: as of 2026-04-21, Fastmail's CalDAV
**does NOT** auto-send an iTIP REPLY email to the organizer when an
attendee's PARTSTAT is updated via a CalDAV PUT (the path used by
``calendar_rsvp``).

This test is a regression signal. It asserts the CURRENT reality
(no auto-send). If Fastmail starts auto-sending in the future, this
test fails, and we should consider removing Courier's own REPLY
generator (Phase C.2 — pending).

The test waits ~30s for Fastmail to index the calendar change. Don't
shorten below 15s without checking issue #14 (Fastmail indexing lag).
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest


@pytest.mark.asyncio
async def test_fastmail_does_not_auto_send_itip_reply(live_caldav, live_jmap, live_config):
    """Captures the empirical finding: Fastmail does not auto-send REPLY.

    Regression signal — if this flips (Fastmail starts auto-sending), the
    test fails and Phase C.2 (Courier's REPLY generator) can likely be
    removed.
    """
    account = live_config.get_account()
    primary_email = account.username  # jim@hi-team.net

    # Organizer is a distinct Fastmail alias Jim controls. Using a '+' alias
    # keeps the probe fully within Jim's account (no cross-tenant spam risk).
    organizer_email = f"{primary_email.split('@')[0]}+itip-probe@{primary_email.split('@')[1]}"

    uid = f"courier-e2e-itip-probe-{uuid4().hex[:8]}"
    start = (datetime.now(timezone.utc) + timedelta(days=2)).replace(
        hour=14, minute=0, second=0, microsecond=0,
    )
    end = start + timedelta(hours=1)

    # Hand-construct iCal with explicit ORGANIZER that is NOT Jim's CalDAV user.
    # This is the "someone else invited me" shape that should trigger
    # iTIP REPLY flow when Jim's PARTSTAT changes.
    ical = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Courier//iTIP Probe//EN\r\n"
        "BEGIN:VEVENT\r\n"
        f"UID:{uid}\r\n"
        "SUMMARY:[courier-e2e] iTIP probe\r\n"
        f"DTSTART:{start.strftime('%Y%m%dT%H%M%SZ')}\r\n"
        f"DTEND:{end.strftime('%Y%m%dT%H%M%SZ')}\r\n"
        f"ORGANIZER:mailto:{organizer_email}\r\n"
        f"ATTENDEE;RSVP=TRUE:mailto:{primary_email}\r\n"
        "STATUS:CONFIRMED\r\n"
        "TRANSP:OPAQUE\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )

    # Find the Courier Tests sandbox calendar and PUT the event.
    target_cal = None
    for c in live_caldav._calendars:
        if c.name == "Courier Tests":
            target_cal = c
            break
    assert target_cal is not None, "Sandbox 'Courier Tests' calendar missing"

    target_cal.save_event(ical)

    try:
        # Snapshot Sent state: note the timestamp we'll filter by.
        snapshot_iso = (
            datetime.now(timezone.utc) - timedelta(seconds=5)
        ).strftime("%Y-%m-%dT%H:%M:%SZ")
        before = await live_jmap.list_sent(after=snapshot_iso, limit=20)
        before_ids = {e.id for e in before}

        # RSVP ACCEPTED — this is the action being probed.
        live_caldav.rsvp(uid, "accepted")

        # Wait for Fastmail to index + potentially emit the iTIP email.
        await asyncio.sleep(30)

        # Query Sent again and diff.
        after_messages = await live_jmap.list_sent(after=snapshot_iso, limit=20)
        new_messages = [e for e in after_messages if e.id not in before_ids]

        # Current expectation: no new message addressed to the organizer.
        to_organizer = [
            m for m in new_messages
            if any(
                organizer_email.lower() == t.get("email", "").lower()
                for t in (m.to or [])
            )
        ]
        assert not to_organizer, (
            "Fastmail auto-sent an iTIP REPLY! Re-evaluate Phase C.2 "
            f"(Courier's REPLY generator) — it may be redundant now. "
            f"Found {len(to_organizer)} new message(s) to {organizer_email}: "
            f"{[m.subject for m in to_organizer]}"
        )
    finally:
        live_caldav.delete_event(uid)

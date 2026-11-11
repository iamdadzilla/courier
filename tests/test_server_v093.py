"""v0.9.3 regression suite (server layer) — iTIP update/cancel orchestration.

Closes #78/#81. Contract mirrors _send_event_invitations: the calendar
write is authoritative, notification failure never raises, notify_status
is ALWAYS present on calendar_update and calendar_delete results.
"""
from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from courier.server import (
    TOOLS,
    _send_event_cancellation,
    _send_event_update_notifications,
)

PRE_ICAL = (
    "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\n"
    "UID:evt-81\r\nSUMMARY:1:1 Rob\r\n"
    "DTSTART:20261103T180000Z\r\nDTEND:20261103T183000Z\r\n"
    "ORGANIZER:mailto:jim@example.com\r\n"
    "ATTENDEE;RSVP=TRUE;PARTSTAT=ACCEPTED:mailto:rob@example.com\r\n"
    "ATTENDEE;RSVP=TRUE:mailto:lee@example.com\r\n"
    "SEQUENCE:1\r\nEND:VEVENT\r\nEND:VCALENDAR"
)

# After the update: time moved, lee removed, SEQUENCE bumped by update_event.
POST_ICAL = (
    PRE_ICAL
    .replace("DTSTART:20261103T180000Z", "DTSTART:20261103T160000Z")
    .replace("ATTENDEE;RSVP=TRUE:mailto:lee@example.com\r\n", "")
    .replace("SEQUENCE:1", "SEQUENCE:2")
)


def _cal(post_ical=POST_ICAL, username="jim@example.com"):
    cal = MagicMock()
    cal.account.username = username
    event = MagicMock()
    event.data = post_ical
    cal._find_event_by_uid.return_value = (MagicMock(), event)
    return cal


def _jmap():
    jmap = MagicMock()
    jmap.upload_blob = AsyncMock(return_value={"blobId": "B1", "size": 10})
    jmap.send_email = AsyncMock(side_effect=["mail-1", "mail-2"])
    return jmap


@pytest.mark.asyncio
async def test_update_sends_request_to_current_and_cancel_to_removed():
    """The October incident, fixed: reschedule + roster change → Rob gets
    the updated invitation, Lee gets a cancellation."""
    cal, jmap = _cal(), _jmap()
    result = await _send_event_update_notifications(
        cal=cal, jmap=jmap, event_uid="evt-81", pre_update_ical=PRE_ICAL,
    )
    assert result["notify_status"] == "sent: update to 1, cancel to 1"
    assert result["updated_attendees"] == ["rob@example.com"]
    assert result["cancelled_attendees"] == ["lee@example.com"]

    # First send: REQUEST to the continuing attendee, update subject.
    first = jmap.send_email.await_args_list[0].kwargs
    assert first["to"] == [{"email": "rob@example.com"}]
    assert first["subject"].startswith("Updated invitation:")
    # Second send: CANCEL to the removed attendee.
    second = jmap.send_email.await_args_list[1].kwargs
    assert second["to"] == [{"email": "lee@example.com"}]
    assert second["subject"].startswith("Cancelled:")

    # Blob content types carry the iTIP methods.
    types = [c.kwargs["content_type"] for c in jmap.upload_blob.await_args_list]
    assert any("method=REQUEST" in t for t in types)
    assert any("method=CANCEL" in t for t in types)

    # The CANCEL ical is built from the PRE-update event (lee's line
    # only exists there) and supersedes its sequence.
    cancel_bytes = jmap.upload_blob.await_args_list[1].args[0]
    cancel = cancel_bytes.decode()
    assert "METHOD:CANCEL" in cancel and "mailto:lee@example.com" in cancel
    assert "SEQUENCE:2" in cancel  # pre had 1


@pytest.mark.asyncio
async def test_update_skips_when_not_organizer():
    pre = PRE_ICAL.replace("mailto:jim@example.com", "mailto:boss@example.com")
    post = POST_ICAL.replace("mailto:jim@example.com", "mailto:boss@example.com")
    cal, jmap = _cal(post), _jmap()
    result = await _send_event_update_notifications(
        cal=cal, jmap=jmap, event_uid="evt-81", pre_update_ical=pre,
    )
    assert result["notify_status"].startswith("skipped: not organizer")
    jmap.send_email.assert_not_awaited()


@pytest.mark.asyncio
async def test_update_notification_failure_never_raises():
    cal, jmap = _cal(), _jmap()
    jmap.upload_blob = AsyncMock(side_effect=RuntimeError("blob store down"))
    result = await _send_event_update_notifications(
        cal=cal, jmap=jmap, event_uid="evt-81", pre_update_ical=PRE_ICAL,
    )
    assert result["notify_status"].startswith("failed:")
    assert "blob store down" in result["notify_status"]


@pytest.mark.asyncio
async def test_delete_sends_cancel_to_all():
    cal, jmap = _cal(), _jmap()
    result = await _send_event_cancellation(
        cal=cal, jmap=jmap, pre_delete_ical=PRE_ICAL,
    )
    assert result["notify_status"] == "sent"
    assert result["cancelled_attendees"] == ["lee@example.com", "rob@example.com"]
    sent = jmap.send_email.await_args.kwargs
    assert sent["subject"].startswith("Cancelled:")
    assert {d["email"] for d in sent["to"]} == {"rob@example.com", "lee@example.com"}
    cancel = jmap.upload_blob.await_args.args[0].decode()
    assert "METHOD:CANCEL" in cancel and "STATUS:CANCELLED" in cancel


@pytest.mark.asyncio
async def test_delete_without_attendees_skips():
    solo = (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:solo\r\n"
        "SUMMARY:Focus\r\nEND:VEVENT\r\nEND:VCALENDAR"
    )
    cal, jmap = _cal(), _jmap()
    result = await _send_event_cancellation(cal=cal, jmap=jmap, pre_delete_ical=solo)
    assert result["notify_status"] == "skipped: no attendees"
    jmap.send_email.assert_not_awaited()


# ── MCP surface ──────────────────────────────────────────────────────


def test_schemas_carry_notify_attendees():
    update = next(t for t in TOOLS if t.name == "calendar_update")
    delete = next(t for t in TOOLS if t.name == "calendar_delete")
    move = next(t for t in TOOLS if t.name == "calendar_move")
    assert "notify_attendees" in update.inputSchema["properties"]
    assert "notify_attendees" in delete.inputSchema["properties"]
    assert "outward-facing send" in update.description
    assert "cancellation" in delete.description
    assert "No attendee notification" in move.description


@pytest.mark.asyncio
async def test_calendar_update_handler_notify_false_skips():
    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo

    from courier.cal import Event
    from courier.server import call_tool

    mock_cal = MagicMock()
    mock_cal.local_tz = ZoneInfo("UTC")
    pre_event = MagicMock()
    pre_event.data = PRE_ICAL
    mock_cal._find_event_by_uid.return_value = (MagicMock(), pre_event)
    mock_cal.update_event.return_value = Event(
        uid="evt-81", summary="moved",
        start=datetime(2026, 11, 3, 16, 0, tzinfo=timezone.utc),
        end=datetime(2026, 11, 3, 16, 30, tzinfo=timezone.utc),
        attendees=["rob@example.com"],
    )
    with patch("courier.server._get_caldav", return_value=mock_cal):
        out = await call_tool("calendar_update", {
            "event_uid": "evt-81", "summary": "moved",
            "notify_attendees": False,
        })
    payload = json.loads(out[0].text)
    assert payload["notify_status"] == "skipped: notify_attendees=false"


@pytest.mark.asyncio
async def test_calendar_update_handler_show_as_only_is_silent():
    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo

    from courier.cal import Event
    from courier.server import call_tool

    mock_cal = MagicMock()
    mock_cal.local_tz = ZoneInfo("UTC")
    pre_event = MagicMock()
    pre_event.data = PRE_ICAL
    mock_cal._find_event_by_uid.return_value = (MagicMock(), pre_event)
    mock_cal.update_event.return_value = Event(
        uid="evt-81", summary="1:1 Rob",
        start=datetime(2026, 11, 3, 18, 0, tzinfo=timezone.utc),
        end=datetime(2026, 11, 3, 18, 30, tzinfo=timezone.utc),
    )
    with patch("courier.server._get_caldav", return_value=mock_cal):
        out = await call_tool("calendar_update", {
            "event_uid": "evt-81", "show_as": "free",
        })
    payload = json.loads(out[0].text)
    assert payload["notify_status"] == "skipped: nothing attendee-visible changed"

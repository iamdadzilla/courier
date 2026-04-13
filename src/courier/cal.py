"""CalDAV calendar client with sane TZID handling.

Wraps python-caldav with timezone normalization, recurrence expansion,
and context-window-optimized output.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any

import caldav
from caldav.elements import dav

from .config import AccountConfig


@dataclass
class Event:
    """Context-window-optimized event representation."""

    uid: str
    summary: str
    start: datetime
    end: datetime
    location: str = ""
    description: str = ""
    attendees: list[str] = field(default_factory=list)
    organizer: str = ""
    status: str = ""
    is_recurring: bool = False
    recurrence_id: str | None = None
    calendar_name: str = ""
    raw_url: str = ""

    @property
    def duration_minutes(self) -> int:
        delta = self.end - self.start
        return int(delta.total_seconds() / 60)

    @property
    def is_all_day(self) -> bool:
        return (
            self.start.hour == 0 and self.start.minute == 0
            and self.end.hour == 0 and self.end.minute == 0
        )

    def summary_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "uid": self.uid,
            "summary": self.summary,
            "start": self.start.isoformat(),
            "end": self.end.isoformat(),
            "duration_min": self.duration_minutes,
        }
        if self.location:
            result["location"] = self.location
        if self.attendees:
            result["attendees"] = self.attendees
        if self.status and self.status != "CONFIRMED":
            result["status"] = self.status
        if self.is_all_day:
            result["all_day"] = True
        return result


class CalDAVClient:
    """CalDAV client with timezone normalization."""

    def __init__(self, account: AccountConfig):
        self.account = account
        self._client: caldav.DAVClient | None = None
        self._principal: caldav.Principal | None = None

    def connect(self) -> None:
        self._client = caldav.DAVClient(
            url=self.account.caldav_url,
            username=self.account.username or self.account.api_token,
            password=self.account.api_token,
        )
        self._principal = self._client.principal()

    def _ensure_connected(self) -> None:
        if not self._principal:
            self.connect()

    def _normalize_dt(self, dt: Any) -> datetime:
        if isinstance(dt, date) and not isinstance(dt, datetime):
            return datetime(dt.year, dt.month, dt.day, tzinfo=timezone.utc)
        if isinstance(dt, datetime):
            if dt.tzinfo is None:
                return dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc)
        return datetime.fromisoformat(str(dt)).astimezone(timezone.utc)

    def _parse_event(self, vevent: Any, calendar_name: str = "") -> Event:
        comp = vevent.vobject_instance.vevent

        start = self._normalize_dt(comp.dtstart.value)
        end = start
        if hasattr(comp, "dtend"):
            end = self._normalize_dt(comp.dtend.value)
        elif hasattr(comp, "duration"):
            end = start + comp.duration.value

        attendees = []
        if hasattr(comp, "attendee"):
            att_list = comp.attendee if isinstance(comp.attendee, list) else [comp.attendee]
            for att in att_list:
                addr = str(att.value).replace("mailto:", "").replace("MAILTO:", "")
                attendees.append(addr)

        organizer = ""
        if hasattr(comp, "organizer"):
            organizer = str(comp.organizer.value).replace("mailto:", "").replace("MAILTO:", "")

        return Event(
            uid=str(comp.uid.value) if hasattr(comp, "uid") else "",
            summary=str(comp.summary.value) if hasattr(comp, "summary") else "",
            start=start,
            end=end,
            location=str(comp.location.value) if hasattr(comp, "location") else "",
            description=str(comp.description.value) if hasattr(comp, "description") else "",
            attendees=attendees,
            organizer=organizer,
            status=str(comp.status.value) if hasattr(comp, "status") else "CONFIRMED",
            is_recurring=hasattr(comp, "rrule"),
            recurrence_id=str(comp.recurrence_id.value) if hasattr(comp, "recurrence_id") else None,
            calendar_name=calendar_name,
            raw_url=str(vevent.url) if hasattr(vevent, "url") else "",
        )

    def list_calendars(self) -> list[dict[str, str]]:
        self._ensure_connected()
        calendars = self._principal.calendars()
        return [{"name": c.name, "url": str(c.url)} for c in calendars]

    def get_events(
        self,
        start: datetime | date | None = None,
        end: datetime | date | None = None,
        calendar_name: str | None = None,
        expand_recurring: bool = True,
    ) -> list[Event]:
        self._ensure_connected()

        if start is None:
            start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        if end is None:
            end = self._normalize_dt(start) + timedelta(days=7)

        start = self._normalize_dt(start)
        end = self._normalize_dt(end)

        calendars = self._principal.calendars()
        if calendar_name:
            calendars = [c for c in calendars if c.name == calendar_name]

        events: list[Event] = []
        for cal in calendars:
            try:
                results = cal.date_search(start=start, end=end, expand=expand_recurring)
                for vevent in results:
                    try:
                        events.append(self._parse_event(vevent, cal.name))
                    except Exception:
                        continue
            except Exception:
                continue

        events.sort(key=lambda e: e.start)
        return events

    def get_today(self) -> list[Event]:
        now = datetime.now(timezone.utc)
        start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        end = start + timedelta(days=1)
        return self.get_events(start=start, end=end)

    def get_week(self) -> list[Event]:
        return self.get_events()

    def free_busy(
        self,
        start: datetime | None = None,
        end: datetime | None = None,
        slot_minutes: int = 30,
    ) -> list[dict[str, Any]]:
        if start is None:
            start = datetime.now(timezone.utc)
        if end is None:
            end = start + timedelta(days=7)

        events = self.get_events(start=start, end=end)

        busy = [(e.start, e.end) for e in events if not e.is_all_day]
        busy.sort(key=lambda x: x[0])

        merged: list[tuple[datetime, datetime]] = []
        for b_start, b_end in busy:
            if merged and b_start <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], b_end))
            else:
                merged.append((b_start, b_end))

        free: list[dict[str, Any]] = []
        current = start
        for b_start, b_end in merged:
            if current < b_start:
                gap_minutes = int((b_start - current).total_seconds() / 60)
                if gap_minutes >= slot_minutes:
                    free.append({
                        "start": current.isoformat(),
                        "end": b_start.isoformat(),
                        "duration_min": gap_minutes,
                    })
            current = max(current, b_end)

        if current < end:
            gap_minutes = int((end - current).total_seconds() / 60)
            if gap_minutes >= slot_minutes:
                free.append({
                    "start": current.isoformat(),
                    "end": end.isoformat(),
                    "duration_min": gap_minutes,
                })

        return free

    def create_event(
        self,
        summary: str,
        start: datetime,
        end: datetime,
        calendar_name: str | None = None,
        location: str = "",
        description: str = "",
        attendees: list[str] | None = None,
    ) -> Event:
        self._ensure_connected()

        calendars = self._principal.calendars()
        cal = calendars[0]
        if calendar_name:
            for c in calendars:
                if c.name == calendar_name:
                    cal = c
                    break

        attendee_lines = ""
        if attendees:
            for addr in attendees:
                attendee_lines += f"\nATTENDEE;RSVP=TRUE:mailto:{addr}"

        ical = f"""BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Courier//AI-Native Calendar//EN
BEGIN:VEVENT
SUMMARY:{summary}
DTSTART:{start.strftime('%Y%m%dT%H%M%SZ')}
DTEND:{end.strftime('%Y%m%dT%H%M%SZ')}
LOCATION:{location}
DESCRIPTION:{description}{attendee_lines}
STATUS:CONFIRMED
END:VEVENT
END:VCALENDAR"""

        vevent = cal.save_event(ical)
        return self._parse_event(vevent, cal.name)

    def delete_event(self, uid: str) -> bool:
        self._ensure_connected()
        for cal in self._principal.calendars():
            try:
                event = cal.event_by_uid(uid)
                event.delete()
                return True
            except Exception:
                continue
        return False

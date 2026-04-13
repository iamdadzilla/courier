"""Courier MCP Server.

Exposes email and calendar operations as MCP tools.
Each tool returns context-window-optimized output.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from typing import Any

from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.types import TextContent, Tool

from .cal import CalDAVClient
from .config import CourierConfig
from .jmap import JMAPClient
from .state import StateStore
from .triage import classify_batch

app = Server("courier")
_config: CourierConfig | None = None
_jmap: JMAPClient | None = None
_caldav: CalDAVClient | None = None
_state: StateStore | None = None


def _get_config() -> CourierConfig:
    global _config
    if not _config:
        _config = CourierConfig.load()
    return _config


def _get_state() -> StateStore:
    global _state
    if not _state:
        config = _get_config()
        _state = StateStore(config.db_path)
    return _state


async def _get_jmap() -> JMAPClient:
    global _jmap
    if not _jmap:
        config = _get_config()
        account = config.get_account()
        _jmap = JMAPClient(account)
        await _jmap.connect()
    return _jmap


def _get_caldav() -> CalDAVClient:
    global _caldav
    if not _caldav:
        config = _get_config()
        account = config.get_account()
        _caldav = CalDAVClient(account)
        _caldav.connect()
    return _caldav


def _text(data: Any) -> list[TextContent]:
    if isinstance(data, str):
        return [TextContent(type="text", text=data)]
    return [TextContent(type="text", text=json.dumps(data, indent=2, default=str))]


TOOLS = [
    Tool(name="email_inbox", description="Get inbox emails, triaged by priority. Returns emails grouped as: urgent, needs_reply, actionable, fyi, bulk.", inputSchema={"type": "object", "properties": {"limit": {"type": "integer", "default": 50}, "unread_only": {"type": "boolean", "default": False}}}),
    Tool(name="email_new", description="Get emails received since last check (watermark-based).", inputSchema={"type": "object", "properties": {"limit": {"type": "integer", "default": 50}}}),
    Tool(name="email_search", description="Search emails with flexible filters.", inputSchema={"type": "object", "properties": {"query": {"type": "string"}, "from": {"type": "string"}, "subject": {"type": "string"}, "after": {"type": "string"}, "before": {"type": "string"}, "limit": {"type": "integer", "default": 50}}}),
    Tool(name="email_read", description="Read a specific email by ID.", inputSchema={"type": "object", "properties": {"email_id": {"type": "string"}}, "required": ["email_id"]}),
    Tool(name="email_thread", description="Get all emails in a thread.", inputSchema={"type": "object", "properties": {"thread_id": {"type": "string"}}, "required": ["thread_id"]}),
    Tool(name="email_archive", description="Archive emails (batch).", inputSchema={"type": "object", "properties": {"email_ids": {"type": "array", "items": {"type": "string"}}}, "required": ["email_ids"]}),
    Tool(name="email_trash", description="Trash emails (batch).", inputSchema={"type": "object", "properties": {"email_ids": {"type": "array", "items": {"type": "string"}}}, "required": ["email_ids"]}),
    Tool(name="email_mark_read", description="Mark emails as read (batch).", inputSchema={"type": "object", "properties": {"email_ids": {"type": "array", "items": {"type": "string"}}}, "required": ["email_ids"]}),
    Tool(name="email_draft", description="Create a draft email.", inputSchema={"type": "object", "properties": {"to": {"type": "array", "items": {"type": "object"}}, "subject": {"type": "string"}, "body": {"type": "string"}, "cc": {"type": "array", "items": {"type": "object"}}}, "required": ["to", "subject", "body"]}),
    Tool(name="email_send", description="Send an email immediately.", inputSchema={"type": "object", "properties": {"to": {"type": "array", "items": {"type": "object"}}, "subject": {"type": "string"}, "body": {"type": "string"}, "cc": {"type": "array", "items": {"type": "object"}}}, "required": ["to", "subject", "body"]}),
    Tool(name="calendar_today", description="Get today's calendar events.", inputSchema={"type": "object", "properties": {}}),
    Tool(name="calendar_week", description="Get this week's calendar events.", inputSchema={"type": "object", "properties": {}}),
    Tool(name="calendar_events", description="Get calendar events in a date range.", inputSchema={"type": "object", "properties": {"start": {"type": "string"}, "end": {"type": "string"}, "calendar": {"type": "string"}}}),
    Tool(name="calendar_free", description="Find free time slots.", inputSchema={"type": "object", "properties": {"start": {"type": "string"}, "end": {"type": "string"}, "slot_minutes": {"type": "integer", "default": 30}}}),
    Tool(name="calendar_create", description="Create a calendar event.", inputSchema={"type": "object", "properties": {"summary": {"type": "string"}, "start": {"type": "string"}, "end": {"type": "string"}, "location": {"type": "string"}, "description": {"type": "string"}, "calendar": {"type": "string"}, "attendees": {"type": "array", "items": {"type": "string"}}}, "required": ["summary", "start", "end"]}),
    Tool(name="courier_status", description="Get Courier connection status and watermark state.", inputSchema={"type": "object", "properties": {}}),
]


@app.list_tools()
async def list_tools() -> list[Tool]:
    return TOOLS


@app.call_tool()
async def call_tool(name: str, arguments: dict[str, Any]) -> list[TextContent]:
    try:
        if name == "email_inbox":
            jmap = await _get_jmap()
            state = _get_state()
            emails = await jmap.list_emails(limit=arguments.get("limit", 50))
            if arguments.get("unread_only"):
                emails = [e for e in emails if e.is_unread]
            buckets = classify_batch(emails, state, jmap.session.account_id)
            result = {}
            for classification, items in buckets.items():
                if items:
                    result[classification] = [{**e.summary(), "triage_reason": t.reason} for e, t in items]
            return _text(result)

        elif name == "email_new":
            jmap = await _get_jmap()
            state = _get_state()
            account_id = jmap.session.account_id
            inbox_id = await jmap.get_mailbox_id("inbox")
            watermark = state.get_watermark(account_id, inbox_id)
            emails = await jmap.list_emails(mailbox_id=inbox_id, limit=arguments.get("limit", 50))
            if watermark:
                emails = [e for e in emails if e.date > watermark.last_seen_date]
            if emails:
                newest = max(emails, key=lambda e: e.date)
                state.set_watermark(account_id, inbox_id, newest.date, newest.id)
            if not emails:
                return _text({"new_emails": 0, "message": "No new emails since last check"})
            buckets = classify_batch(emails, state, account_id)
            result = {"new_emails": len(emails)}
            for classification, items in buckets.items():
                if items:
                    result[classification] = [{**e.summary(), "triage_reason": t.reason} for e, t in items]
            return _text(result)

        elif name == "email_search":
            jmap = await _get_jmap()
            emails = await jmap.search_emails(
                query=arguments.get("query"), from_addr=arguments.get("from"),
                subject=arguments.get("subject"), after=arguments.get("after"),
                before=arguments.get("before"), limit=arguments.get("limit", 50),
            )
            return _text([e.summary() for e in emails])

        elif name == "email_read":
            jmap = await _get_jmap()
            email = await jmap.get_email(arguments["email_id"])
            return _text(email.summary(max_body=10000))

        elif name == "email_thread":
            jmap = await _get_jmap()
            emails = await jmap.get_thread(arguments["thread_id"])
            return _text([e.summary(max_body=2000) for e in emails])

        elif name == "email_archive":
            jmap = await _get_jmap()
            await jmap.archive(arguments["email_ids"])
            return _text(f"Archived {len(arguments['email_ids'])} emails")

        elif name == "email_trash":
            jmap = await _get_jmap()
            await jmap.trash(arguments["email_ids"])
            return _text(f"Trashed {len(arguments['email_ids'])} emails")

        elif name == "email_mark_read":
            jmap = await _get_jmap()
            await jmap.mark_read(arguments["email_ids"])
            return _text(f"Marked {len(arguments['email_ids'])} emails as read")

        elif name == "email_draft":
            jmap = await _get_jmap()
            draft_id = await jmap.create_draft(to=arguments["to"], subject=arguments["subject"], body=arguments["body"], cc=arguments.get("cc"))
            return _text({"draft_id": draft_id, "status": "draft created"})

        elif name == "email_send":
            jmap = await _get_jmap()
            email_id = await jmap.send_email(to=arguments["to"], subject=arguments["subject"], body=arguments["body"], cc=arguments.get("cc"))
            return _text({"email_id": email_id, "status": "sent"})

        elif name == "calendar_today":
            cal = _get_caldav()
            return _text([e.summary_dict() for e in cal.get_today()])

        elif name == "calendar_week":
            cal = _get_caldav()
            return _text([e.summary_dict() for e in cal.get_week()])

        elif name == "calendar_events":
            cal = _get_caldav()
            start = datetime.fromisoformat(arguments["start"]) if "start" in arguments else None
            end = datetime.fromisoformat(arguments["end"]) if "end" in arguments else None
            events = cal.get_events(start=start, end=end, calendar_name=arguments.get("calendar"))
            return _text([e.summary_dict() for e in events])

        elif name == "calendar_free":
            cal = _get_caldav()
            start = datetime.fromisoformat(arguments["start"]) if "start" in arguments else None
            end = datetime.fromisoformat(arguments["end"]) if "end" in arguments else None
            return _text(cal.free_busy(start=start, end=end, slot_minutes=arguments.get("slot_minutes", 30)))

        elif name == "calendar_create":
            cal = _get_caldav()
            event = cal.create_event(
                summary=arguments["summary"],
                start=datetime.fromisoformat(arguments["start"]),
                end=datetime.fromisoformat(arguments["end"]),
                location=arguments.get("location", ""),
                description=arguments.get("description", ""),
                calendar_name=arguments.get("calendar"),
                attendees=arguments.get("attendees"),
            )
            return _text(event.summary_dict())

        elif name == "courier_status":
            config = _get_config()
            state = _get_state()
            account = config.get_account()
            status = {
                "account": account.account_id,
                "provider": account.provider,
                "jmap_connected": _jmap is not None and _jmap.session is not None,
                "caldav_connected": _caldav is not None and _caldav._principal is not None,
            }
            if _jmap and _jmap.session:
                try:
                    inbox_id = await _jmap.get_mailbox_id("inbox")
                    wm = state.get_watermark(_jmap.session.account_id, inbox_id)
                    if wm:
                        status["last_email_check"] = wm.last_seen_date
                except Exception:
                    pass
            return _text(status)

        else:
            return _text({"error": f"Unknown tool: {name}"})

    except Exception as e:
        return _text({"error": str(e), "tool": name})


def main():
    async def _run():
        async with stdio_server() as (read, write):
            await app.run(read, write, app.create_initialization_options())
    asyncio.run(_run())


if __name__ == "__main__":
    main()

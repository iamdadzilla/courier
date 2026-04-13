# Courier

**AI-native email & calendar client over JMAP and CalDAV.**

Your AI agent deserves its own email client — not an adapter wrapping a human one.

## The Problem

Every AI agent framework connects to email and calendar by wrapping human-facing apps. MCP servers adapt web UIs. Osascript automates native mail clients. Browser tools click through webmail. Each introduces friction because the agent is fighting an interface designed for someone else.

Courier takes a different approach: connect directly to the open protocols (JMAP for email, CalDAV for calendar) as a first-class client — a peer alongside your human apps, not a wrapper around them.

## What Makes It Different

- **Context-window-optimized output** — emails are structured for AI consumption, not HTML rendering
- **Session state & watermarks** — "what's new?" is a first-class operation that persists between sessions
- **Triage classification** — emails arrive pre-sorted: urgent, needs_reply, actionable, fyi, bulk
- **Batch-first operations** — archive 15 emails in one call, not 15 separate requests
- **Sane timezone handling** — CalDAV with proper TZID normalization and recurrence expansion
- **Composable** — higher-order operations like "find all emails from this person and summarize the thread"

## Quick Start

```bash
pip install courier-mcp

# Configure your Fastmail account
courier setup

# Check your inbox (triaged by priority)
courier inbox

# What's new since last check?
courier new

# Today's calendar
courier today

# Find free time
courier free
```

## As an MCP Server

Add to your Claude configuration:

```json
{
  "mcpServers": {
    "courier": {
      "command": "courier-mcp"
    }
  }
}
```

Available tools:

| Tool | Description |
|------|-------------|
| `email_inbox` | Triaged inbox (urgent → bulk) |
| `email_new` | New emails since last check (watermark-based) |
| `email_search` | Flexible email search |
| `email_read` | Read full email by ID |
| `email_thread` | Get full thread |
| `email_archive` | Archive emails (batch) |
| `email_trash` | Trash emails (batch) |
| `email_mark_read` | Mark read (batch) |
| `email_draft` | Create draft |
| `email_send` | Send email |
| `calendar_today` | Today's events |
| `calendar_week` | This week's events |
| `calendar_events` | Events in date range |
| `calendar_free` | Find free time slots |
| `calendar_create` | Create event |
| `courier_status` | Connection & watermark status |

## How Triage Works

Courier classifies incoming email into five priority buckets using rule-based signals from headers and metadata — no ML, no API calls, no latency.

**Priority order** (first match wins):

| Bucket | Signal | Example |
|--------|--------|---------|
| **bulk** | Sender address matches `noreply@`, `notifications@`, `marketing@`, `newsletter@`, etc. | `noreply@github.com`, `updates@linkedin.com` |
| **urgent** | Subject or preview contains urgency keywords: `urgent`, `asap`, `emergency`, `critical`, `deadline`, `by eod`, `time-sensitive`, `immediate` | "URGENT: Contract expires Friday" |
| **needs_reply** | Body (first 500 chars) contains a question mark, `can you`, `could you`, `let me know`, `thoughts?`, or `feedback?` — and email is < 50KB (filters out newsletters with question-style CTAs). Confidence boosted if sender is in your contact history. | "Can you review the deck before Thursday?" |
| **actionable** | Calendar-related keywords (`invitation`, `.ics`, `rsvp`), part of an active thread (`in_reply_to` present), or user-flagged | Meeting invite, reply chain, starred email |
| **fyi** | No strong signals detected | CC'd on a thread, informational update |

Each classification returns a confidence score (0.5–0.9) and a human-readable reason string, so the agent can explain *why* an email was prioritized.

**Design philosophy:** Start with obvious signals, observe what gets misclassified, improve. The rules are deliberately simple — a 50-line function that's easy to audit and tune, not a black box.

## Example Output

### Triaged Inbox (`email_inbox`)

```json
{
  "urgent": [
    {
      "id": "M1234",
      "from": "sarah@example.com",
      "subject": "URGENT: Client presentation tomorrow",
      "date": "2026-04-13T14:30:00Z",
      "preview": "We need to finalize the deck by EOD...",
      "triage_reason": "keyword: 'URGENT'"
    }
  ],
  "needs_reply": [
    {
      "id": "M5678",
      "from": "mike@example.com",
      "subject": "Q2 budget review",
      "date": "2026-04-13T11:15:00Z",
      "preview": "Can you take a look at the attached numbers and let me know your thoughts?",
      "triage_reason": "contains question or request"
    }
  ],
  "actionable": [
    {
      "id": "M9012",
      "from": "calendar@example.com",
      "subject": "Invitation: Team standup",
      "date": "2026-04-13T09:00:00Z",
      "preview": "You've been invited to a recurring event...",
      "triage_reason": "calendar-related"
    }
  ],
  "bulk": [
    {
      "id": "M3456",
      "from": "noreply@github.com",
      "subject": "[courier] New star on your repository",
      "date": "2026-04-13T08:22:00Z",
      "preview": "iamdadzilla/courier was starred by...",
      "triage_reason": "sender pattern: noreply@github.com"
    }
  ]
}
```

### New Since Last Check (`email_new`)

```json
{
  "new_emails": 3,
  "needs_reply": [
    {
      "id": "M7890",
      "from": "julie@example.com",
      "subject": "Workshop logistics",
      "date": "2026-04-13T16:45:00Z",
      "preview": "What time should we set up the room?",
      "triage_reason": "contains question or request"
    }
  ],
  "fyi": [
    {
      "id": "M7891",
      "from": "team@example.com",
      "subject": "Weekly update",
      "date": "2026-04-13T16:30:00Z",
      "preview": "Here's what shipped this week..."
    }
  ]
}
```

### Today's Calendar (`calendar_today`)

```json
[
  {
    "summary": "Team standup",
    "start": "2026-04-14T09:00:00-05:00",
    "end": "2026-04-14T09:30:00-05:00",
    "location": "Zoom",
    "calendar": "Work"
  },
  {
    "summary": "Client call: Acme Corp",
    "start": "2026-04-14T14:00:00-05:00",
    "end": "2026-04-14T15:00:00-05:00",
    "location": "Teams",
    "calendar": "Work"
  }
]
```

### Free Time Slots (`calendar_free`)

```json
[
  {
    "start": "2026-04-14T09:30:00-05:00",
    "end": "2026-04-14T14:00:00-05:00",
    "duration_minutes": 270
  },
  {
    "start": "2026-04-14T15:00:00-05:00",
    "end": "2026-04-14T17:00:00-05:00",
    "duration_minutes": 120
  }
]
```

## Architecture

```
AI Agent (Claude, GPT, etc.)
    │
    ▼
Courier MCP Server ← the novel layer
    ├── Email (JMAP)     ├── Calendar (CalDAV)
    │   ├── Watermarks   │   ├── TZID normalization
    │   ├── Triage       │   ├── Recurrence expansion
    │   └── Batch ops    │   └── Free/busy
    └────────────────────┘
    │
    ▼
SQLite (state, watermarks, contact signals)
    │
    ▼
JMAP API ──── CalDAV API
(Fastmail)    (Fastmail)
```

Courier talks to the same backend your human apps do. It's a parallel client, not a wrapper.

## Limitations & Roadmap

**Current limitations (v0.1):**

- **Fastmail only** — JMAP and CalDAV endpoints are Fastmail-specific. Other providers need protocol adapters (see issues [#1](https://github.com/iamdadzilla/courier/issues/1), [#2](https://github.com/iamdadzilla/courier/issues/2), [#3](https://github.com/iamdadzilla/courier/issues/3)).
- **No attachment handling** — email bodies are extracted as plain text; binary attachments are not yet downloadable or sendable.
- **No IMAP fallback** — providers without JMAP support (iCloud, Yahoo, most corporate Exchange) aren't reachable yet.
- **Triage rules are static** — classification patterns are hardcoded in Python. No user-configurable rules file yet.
- **Single-account focus** — config supports multiple accounts but the MCP server connects to one at a time.

**On the roadmap:**

- Configurable triage rules (YAML/JSON) so you can tune urgent vs. bulk without editing code
- Attachment support (download, forward, send with attachments)
- Provider adapters: Exchange/Graph API (#1), Gmail (#2), iCloud/IMAP (#3)
- Contact signal learning — track reply patterns to improve needs_reply confidence over time
- PyPI publishing (`pip install courier-mcp` from the public index)

## Requirements

- Python 3.11+
- A Fastmail account with an API token ([get one here](https://www.fastmail.com/settings/security/tokens))
- Scopes needed: Mail, Calendars (Contacts optional)

**Security note:** Your API token and app password are stored in `~/.config/courier/config.json`. Use environment variables or a secrets manager in production. Never commit credentials to version control.

## Development

```bash
git clone https://github.com/iamdadzilla/courier.git
cd courier
pip install -e ".[dev]"
pytest
```

105 unit tests cover all pure-logic modules: JMAP date normalization, email parsing, triage classification, config round-tripping, SQLite state operations, CalDAV event handling, and free/busy computation.

## Why "Courier"?

A courier delivers messages directly. No intermediary, no adapter, no wrapper. Just the message.

## License

MIT

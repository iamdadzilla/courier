# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

Courier is an AI-native email & calendar client — an MCP server (and companion CLI) that talks directly to **JMAP** (email) and **CalDAV** (calendar) as a first-class peer client, not as a wrapper around a human-facing app. It is Fastmail-only today, but `AccountConfig.provider` is intended to be extensible.

Three entry points:

- `courier` — CLI (`src/courier/cli.py:main`, `[project.scripts]`)
- `courier-mcp` — MCP server over stdio (`src/courier/server.py:main`, `[project.scripts]`)
- `courier.client.Client` — sync in-process library (`src/courier/client.py`), built for an external triage script that runs every 15 minutes and needs to read/label/archive without shelling out to the CLI or hosting an MCP server. Narrow surface: read + label + archive + mark-read. No CalDAV, no send/draft.

## Commands

```bash
# Install for development (editable + dev extras)
pip install -e ".[dev]"

# Run all tests
pytest

# Run a single test file / test
pytest tests/test_triage_rules.py
pytest tests/test_triage_rules.py::test_noreply_sender

# Lint
ruff check .

# Run CLI against the configured Fastmail account
courier setup           # first-time account config (prompts for JMAP token + CalDAV app password)
courier inbox           # triaged inbox
courier new             # delta since last check (watermark-based)
courier status

# Run MCP server (stdio)
courier-mcp
```

`pyproject.toml` sets `asyncio_mode = "auto"` for pytest-asyncio, so `async def test_*` functions run without an explicit marker. Ruff is configured for `py311`, line length 100, rules `E,F,I,W`.

## Architecture

The codebase is a flat package under `src/courier/`. The dependency graph runs one direction: `cli.py` / `server.py` / `client.py` → `triage.py` → `triage_rules.py` → `jmap.py`, with `cal.py`, `state.py`, `topics.py`, and `config.py` as leaves. `normalize.py` holds pure shared helpers (name-comparison key, user-datetime → UTC) imported by `jmap.py`, `cal.py` and `topics.py`; it imports nothing from Courier. `roadmap.py` is a standalone leaf consumed only by the launchd renderer (no runtime dependency on it). There is no circular coupling.

### Layers

1. **Protocol clients** (`jmap.py`, `cal.py`)
   - `JMAPClient` implements just enough of RFC 8620/8621 to be a complete email client: session discovery, Email/get, Email/query, Email/set, Mailbox/get, blob download/upload, Identity/get (RFC 8621 §6.1), and JMAP Contacts (RFC 9610/9553 ContactCard, read + write).
   - `Email`, `Draft`, and `Contact` (in `jmap.py`) and `Event` (in `cal.py`) are **context-window-optimized** dataclasses — flat, agent-shaped representations with a `summary()`/`summary_dict()` method for token-efficient serialization. They are **not** MIME trees or VObject graphs.
   - `CalDAVClient` bypasses python-caldav's broken Fastmail principal discovery by doing a raw PROPFIND on the calendar-home-set URL. If you touch CalDAV setup, preserve this — it's intentional.

2. **Persistence** (`state.py`)
   - `StateStore` is a thin SQLite wrapper. Four tables: `watermarks`, `triage`, `contact_signals`, `session_state`. Every table has `account_id` as part of the primary key — **the schema is multi-account from day one**, even though today only one Fastmail account is configured. Preserve this pattern when adding columns or tables.
   - `contact_signals` tracks per-address send/receive counts and is what `requires_known_contact` / `requires_unknown_contact` triage guards read.
   - `StateStore.connection` is the public way for another module to keep its own tables in `courier.db` on the same connection. Sharers set `row_factory` per cursor, never on the connection.

3. **Topic index — Meridian phase 1** (`topics.py`)
   - `TopicIndex` shares `StateStore`'s connection and owns five tables, all with `account_id` first in the primary key: `topics` (permanent `topic_id` slug, `name`, `parent_id`, `status` active|merged|archived, `merged_into`, `description`, `wiki_path`), `topic_aliases` (account-unique normalized aliases), `timeline_items` (one row per indexed item; a row with zero events means "seen, nothing worth tagging"), `timeline_events` (topic × time rows with `salience` 0.0–1.0 and `event_type`), `timeline_participants` (lowercased address + role + name per item). Server tools: `topic_list`, `topic_create`, `topic_update`, `topic_merge`, `topic_tag`, `topic_timeline`.
   - Topic rows are keyed by the **configured** account id (`AccountConfig.account_id`, via `server._topic_account()`), not the JMAP session id that watermarks/triage use — topics span email, calendar and meetings, and `topic_list`/`topic_timeline` work without a network round-trip.
   - **Resolution never creates and never guesses.** `TopicIndex.resolve()` takes an exact id → a root-anchored `Parent/Child` path → a name or alias; follows `merged_into` chains; raises on ambiguity (listing paths) and on no match (naming difflib's closest). Don't add an "auto-create on tag" path.
   - **Re-tagging replaces.** `tag_item` validates everything first, then deletes and rewrites the item row, events and participants for `(source, item_id)` in one transaction. Ingest must stay idempotent.
   - `topic_id` never changes. A derived slug that collides is an error asking for an explicit id — never auto-suffixed. Topic names use the same normalizer as mailbox names (`normalize.name_key`); caller datetimes go through `normalize.to_utc_input` with the account timezone; output datetimes are local, like the calendar tools.
   - Courier holds no LLM key: the agent judges topic membership and salience; Courier stores, validates and serves. `summary`/`title` are mail-derived text returned as plain data (no wrapping — same as every other read tool; see `docs/THREAT_MODEL.md`).

4. **Triage** (`triage.py`, `triage_rules.py`, `default_rules.yaml`)
   - `triage.py` is a **backward-compatible facade**: it re-exports `URGENT`/`NEEDS_REPLY`/`ACTIONABLE`/`FYI`/`BULK` constants and wraps `triage_rules.classify_email` / `classify_batch` with a lazy default ruleset. Don't regress this — existing callers (including tests) depend on the old signature.
   - `triage_rules.py` loads YAML rules from `src/courier/default_rules.yaml` (shipped) and merges `~/.config/courier/triage-rules.yaml` (user). Rules are evaluated top-to-bottom; first match wins; no match → `fyi`.
   - User-override merge semantics (important): `sender_overrides` are **additive**, but if the user defines `rules`, those **replace** the defaults entirely. This is documented at the top of `default_rules.yaml`.
   - The default ruleset is lazy-loaded once per process and **never invalidated** — rule file changes require a restart.

5. **Config** (`config.py`)
   - JSON config at `~/.config/courier/config.json`. `AccountConfig` holds **two** credentials per account: a JMAP API token (`api_token`) for email and a CalDAV app password (`app_password`) for calendar — Fastmail issues these separately.
   - `trust_level` (v0.9 / #66) is a single top-level value: `read` / `file` / `correspond` / `manage`. Missing field → `manage`. New `courier setup` → `file`. The choke point is `courier.trust`; no MCP tool mutates it.
   - `db_path` defaults to `~/.config/courier/courier.db`.

6. **Surfaces** (`cli.py`, `server.py`, `client.py`)
   - `server.py` defines the MCP tool surface (see README for the current tool tables) and uses module-level singletons (`_config`, `_jmap`, `_caldav`, `_state`, `_topics`) lazily initialized on first use. The MCP tool names are the public API — renaming them is a breaking change for anyone who has added Courier to their Claude/agent config.
   - `server._ensure_list()` exists because some MCP runtimes (e.g. Cowork) serialize arrays as JSON strings. Keep the coercion when adding new batch tools.
   - `client.py` runs one private `asyncio` event loop per `Client` instance, reusing the underlying httpx session across calls. Lazy connect (no network at construction); `status()` is the one method that deliberately attempts the connect and swallows failures into a `False` flag. Reads/writes the same `courier.db` watermark rows the MCP server uses — library and MCP runs don't double-fetch.

7. **Roadmap renderer** (`roadmap.py`, `docs/`)
   - Pure functions, no network. Parses `CHANGELOG.md` (shipped tools per version), `docs/roadmap-planned.yaml` (editorial planned rows), and `src/courier/server.py`'s `TOOLS` list (drift check) and emits `docs/ROADMAP.md`.
   - CI (`.github/workflows/roadmap.yml`) regenerates on push to main. Maintainer-only macOS copy examples live under `examples/macos/`. `docs/ROADMAP.md` is **regenerated output, not source** — its top-of-file banner warns against hand-editing. Planned rows go in `docs/roadmap-planned.yaml`; shipped rows come from `CHANGELOG.md`.

### A few load-bearing conventions

- `Email.summary(max_body=...)` is the token-budget knob. `email_read` uses 10 000 chars; `email_thread` uses 2 000 per message; list endpoints use the 500 default. Respect this when adding new read endpoints.
- `email_new` is watermark-driven: it reads `watermarks` for the inbox, filters, then writes the newest seen `date`+`id` back. Don't short-circuit this — the whole "what's new since last session" UX depends on it.
- All-day events use `VALUE=DATE` (RFC 5545 §3.6.1). `server.calendar_create` sniffs `"T" not in raw_start` to decide all-day vs. timed; `cal.create_event(all_day=True)` is the underlying flag. Don't route bare-date strings through `datetime.fromisoformat`.
- `Email.has_calendar_invite` is populated by walking JMAP `bodyStructure` for `text/calendar` parts and is consumed by the `requires_calendar_invite` triage guard and the `calendar-invite-mime` default rule.
- **Calendar output is local-time, not UTC.** The MCP layer passes `account.timezone` (default `America/Chicago`) into `Event.summary_dict(local_tz=...)`. Any new calendar tool that returns events must thread `local_tz` through — emitting UTC strings is a regression users will notice immediately.
- **Calendar input has two distinct normalizers — don't conflate them.** `_to_utc_input` (v0.8.1, #53) is for *user-supplied* datetimes: offset-bearing → `astimezone(utc)`, naive → interpreted in `account.timezone`. `_normalize_dt` is for *server* data, where naive means UTC. New code accepting datetimes from tool arguments must go through `_to_utc_input`.
- **An attendee event is an outward-facing send.** Since v0.8.0 (#48), `calendar_create(attendees=…)` emails real iTIP REQUEST invitations by default (Fastmail sends nothing on its own — probe-verified). Invitation failure goes in `notify_status`, never an exception — the local create is authoritative. Same pattern as `calendar_rsvp`'s iTIP REPLY (`_rsvp_with_notification` / `_send_event_invitations` in `server.py`).
- **Identity resolution is loud.** `_resolve_identity` (v0.7.0, #47) matches `from` case-insensitively against Fastmail identities and raises a ValueError naming the valid ones on a miss — never a silent fallback to the primary. The From header and `EmailSubmission.identityId` must resolve from the same lookup or Fastmail rewrites the sender.
- **iCalendar data must be unfolded before line-matching.** RFC 5545 §3.1 folds long lines; `_unfold_ical_lines` runs before any walk/regex over raw ical (#45, #46). Skipping it corrupts fields or silently misses ATTENDEE/ORGANIZER lines.
- `free_busy` respects working hours and splits multi-day gaps at day boundaries (default Mon–Fri 09:00–17:00 local; CHANGELOG 0.2.0).

## Testing notes

- Tests are pure unit tests against the dataclasses and state layer — nothing hits the network. `tests/conftest.py` provides an `account` fixture and a `make_email(**overrides)` factory; prefer these over constructing `Email` objects inline.
- **Test file convention:** `test_<module>.py` holds current behavior; `test_<module>_v0X.py` (e.g. `test_jmap_v05.py`, `test_cal_v04.py`) holds version-pinned regression suites scoped to that release. When you add behavior for a release, put new regression tests in the matching `_vXY` file so a future bisect can attribute breakage to a specific version. General behavior updates still go in the unversioned file.
- `test_triage_rules.py` is the largest suite and exercises the YAML loader, guards, and override semantics. When changing `default_rules.yaml` or adding rule guards, extend that file.
- There is no end-to-end JMAP/CalDAV test — connection behaviour is exercised manually via `courier status` / `courier setup`.
- `tests/e2e/` is the opt-in live integration suite, gated by `COURIER_LIVE_TESTS=1`. It uses a sandbox mailbox `Courier/Tests` and calendar `Courier Tests`, both created by `courier test-setup`. Every write test self-cleans via a `self_sent_email` fixture that sends a timestamped test message to the configured account, yields it, and trashes both copies on teardown. Do not add live tests outside `tests/e2e/`.
- `asyncio_default_test_loop_scope = "session"` is set in `pyproject.toml` so function-scoped tests share the same event loop as session-scoped fixtures (required for reusing the `live_jmap` httpx client). Don't change this without checking every async fixture.

## Scope discipline

- Don't introduce a provider abstraction for a second provider that doesn't exist yet. `AccountConfig.provider` is a string and `cal.py` already branches on `"fastmail"` for URL auto-build — that's the pattern to extend.
- Don't add fallback strategies (HTML-to-text scraping, IMAP fallback, etc.) on your own initiative. Fail fast and loud; the surrounding user instructions in `~/.claude/CLAUDE.md` explicitly prohibit silent fallbacks.
- Don't add triage classification inside `client.py`. The external triage script that consumes the library has its own YAML rules engine; running Courier's classifier there would be wasted cycles. `Email.classification` / `confidence` returned from the library are always `"unknown"` / `0.0` by design.
- Don't hand-edit `docs/ROADMAP.md`. It's regenerated by `roadmap.py` every 15 minutes — your edits will be overwritten. Source of truth is `docs/roadmap-planned.yaml` + `CHANGELOG.md`.

## Git workflow

- **Commits:** only when Jim asks. Never amend; always create a new commit. Never skip hooks (`--no-verify`, `--no-gpg-sign`, etc.).
- **Pushes and PRs:** Claude may run `git push` and `gh pr create` — each one still requires Jim's explicit OK for that specific action. Draft the PR title/body and show it before pushing when practical.
- **Force-push, reset --hard, branch -D, etc.:** never without a direct instruction for that specific destructive operation.

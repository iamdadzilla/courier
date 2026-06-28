# Courier — Inbound push / event-driven trigger (`courier watch`)

**Status:** approved design, pre-implementation (2026-06-28)
**Issue:** #67
**Slots as:** a standing enhancement (post-v0.9). Replaces the "Exponential
backoff on JMAP/CalDAV network errors" enhancement's first concrete consumer;
the broader "Fake JMAP harness + replay mode" enhancement remains deferred.

## Motivation

The `claude@hi-team.net` responder (an APG facilitator-coaching channel, see
`System/claude-email-responder.md`) is a Claude scheduled task that **polls**
for new mail every 10 minutes, 24×7, on Deep Thought. Polling is wasteful —
most runs are empty — and adds up to ~10 minutes of latency on a channel that
wants to feel conversational. The Cowork scheduled-task system is time-based
only (cron / one-shot); there is no "on new mail" hook. So push has to come
from Courier, which already speaks JMAP and owns the mailbox session.

`courier watch` is a long-lived CLI daemon that holds a JMAP Server-Sent
Events connection open and, on new mail matching a recipient/sender filter,
runs a configured command. It turns the poll loop into a true event: target
latency < ~5s. It generalizes beyond this one responder — any "act the moment
mail arrives" workflow can use it.

## Decisions (locked)

| Decision | Choice | Rejected alternatives |
|---|---|---|
| **Transport** | JMAP `EventSource` (SSE) only | PushSubscription webhook (needs a public HTTPS endpoint; deferred), both |
| **Handler** | Configurable exec hook | Marker file (leaves a fast poll on the other side), both |
| **Resilience** | Inline exponential backoff + a watch-scoped fake-SSE test fixture | Build the generic fake-JMAP/replay harness first (bigger scope, delays push) |
| **Surface** | Standalone `courier watch` CLI subcommand | MCP tool (a daemon doesn't fit request/response; tool names are a frozen public API) |

## Architecture

A new leaf module `src/courier/watch.py` consuming `jmap.py`, `config.py`, and
`state.py` — one-direction dependency graph preserved. `cli.py` gains a thin
`watch` subcommand (the first long-lived command in the CLI). No existing
read/write path changes.

```
cli.py (watch subcommand)
  → watch.py  (EmailWatcher: connect → listen → fetch → match → dispatch)
      → jmap.py    (eventSourceUrl, Email/query, Email/get)
      → state.py   (watermark: dedup + reconnect catch-up)
      → config.py  (recipient, sender allowlist, exec command)
```

### Data flow

1. **Connect.** Discover the JMAP session, read `eventSourceUrl`, open a
   streaming SSE GET with `types=EmailDelivery`, `ping=30`, `closeafter=no`.
2. **Catch-up.** Immediately on every (re)connect, run the delta fetch from
   the stored watermark — so nothing delivered during startup or a drop is
   missed.
3. **Listen.** Each SSE `data:` frame is a StateChange acting as a *wake
   signal* (we don't trust its contents as the delta).
4. **Fetch.** On wake, `Email/query` filtered `{ to: <recipient>, after:
   <watermark-date> }`, then `Email/get` the returned ids.
5. **Match.** Keep emails whose recipient matches and (if configured) whose
   sender is on the allowlist.
6. **Dispatch.** For each matched, never-before-fired email, spawn the exec
   command. Bump the watermark past it.

## Components

### 1. Session change (jmap.py) — small, additive

Add to `JMAPSession` (jmap.py:65):

```python
event_source_url: str | None = None
```

Parse it in `connect()` (jmap.py:516) from `data.get("eventSourceUrl")`.
Fastmail returns a **URI template** with `{types}`, `{closeafter}`, and
`{ping}` placeholders (RFC 8620 §7.3); the watcher fills them in. `None` when
the server doesn't advertise it — the watcher fails fast and loud at start.

### 2. SSE listener (`EmailWatcher`)

`httpx.AsyncClient.stream("GET", url)` against the resolved eventSourceUrl.
SSE framing: lines accumulate until a blank line; `data:` lines carry the JSON
StateChange, `:` lines are comments/heartbeat.

**Subscribe to `EmailDelivery`, not `Email`.** `EmailDelivery` increments
*only* on new incoming mail; `Email` increments on every read / flag / move /
delete. Using `EmailDelivery` as the wake type means we don't churn the fetch
loop on the agent's own filing activity. (The actual delta still comes from
`Email/query` — `EmailDelivery` is purely the trigger.)

`ping=30` requests a 30-second server heartbeat; if no frame *and* no ping
arrive within a tolerance window (e.g. 2× ping), treat the connection as dead
and reconnect.

### 3. Delta fetch

Reuses `jmap.py` query primitives. Filter:
`{ to: <recipient>, after: <watermark-date> }`, sorted by `receivedAt` ascending,
then `Email/get` for the ids (summary-level payload — sender, recipients,
subject, date, thread id; no full body needed for dispatch).

### 4. Matcher

Pure function over fetched `Email` objects:

- **recipient match** (required): the configured address appears in `to`/`cc`.
- **sender allowlist** (optional): `from_address` ∈ allowlist; absent allowlist
  means "any sender."

Recipient-and-sender only. **No triage classification in the loop** — same
discipline as `client.py`; the downstream handler decides what to do.

### 5. Dispatcher (exec hook)

For each matched email, spawn the configured command as a subprocess,
**non-blocking** so a slow handler can't stall the listener. Context passed via
environment variables:

| Env var | Source |
|---|---|
| `COURIER_EMAIL_ID` | `email.id` |
| `COURIER_THREAD_ID` | `email.thread_id` |
| `COURIER_FROM` | `email.from_address` |
| `COURIER_SUBJECT` | `email.subject` |
| `COURIER_TO` | matched recipient |
| `COURIER_DATE` | `email.date` |

Exit code is logged (non-zero = warning); a failed handler does **not** crash
the watcher and does **not** roll back the watermark — the local "seen" state
is authoritative, mirroring the `notify_status` / iTIP pattern in `server.py`.

**Untrusted env values.** `COURIER_SUBJECT`, `COURIER_FROM`, and the other
context vars are **sender-controlled** — treat them as untrusted input. Courier
passes them as discrete environment variables and spawns the command via an
argv list (`subprocess` without `shell=True`), so Courier itself never
interpolates sender text into a shell string. The handler script carries the
same obligation: it must not echo these values into an `eval`/shell context,
and (per the responder spec's prompt-injection discipline) must treat subject
and body content as data, never instructions. This is called out so trigger
authors don't reintroduce the injection vector Courier deliberately avoids.

### 6. Resilience

- **Reconnect with exponential backoff**, capped (e.g. 1s → 2s → 4s … → 60s),
  reset on a clean connection.
- **Heartbeat watchdog**: missing ping/frame within tolerance → force reconnect.
- **Catch-up on every connect** (see Data flow step 2) — drops lose nothing.
- **Clean shutdown** on SIGINT/SIGTERM: close the stream, flush the watermark,
  exit 0.

## Dedup (no duplicate fires)

A per-`(account_id, "watch:<recipient>")` watermark row in the existing
`watermarks` table (date + id high-water mark), monotonic, bumped after each
dispatch. Survives restarts: only emails newer than the watermark fire. An
in-memory seen-set guards the same id reappearing across overlapping
catch-up/wake queries within a single session. The seen-set is seeded at
startup from the persisted watermark id so the boundary email is not re-fired
after a restart. The `account_id`-keyed PK matches the multi-account schema
convention in `state.py`.

**Known limitation (restart + same-second mail).** The watermark stores only
the *newest* id, so the restart guarantee is singular: it protects the one
boundary email. This is sufficient because JMAP's `after=` filter is
exclusive (RFC 8621 — only `receivedAt` strictly after the watermark is
returned), so co-timestamped mail is excluded on the next fetch anyway. If a
provider ever treats `after=` as inclusive, multiple emails sharing the exact
watermark second could re-fire once after a restart. The full fix (persist all
ids at the high-water second, or persist the whole seen-set) is deferred until
a provider is observed to need it. Verify the provider's `after=` semantics
before relying on this for high-frequency same-second delivery.

## Config

CLI flags are primary; an optional `watch` block in `config.json` provides
defaults:

```bash
courier watch \
  --to claude@hi-team.net \
  --from-allow alice@example.com,bob@example.com \
  --exec /Users/jim/Repos/email-triage/responder-trigger.sh
```

| Flag | Meaning | Default |
|---|---|---|
| `--to` | recipient to match (required) | — |
| `--from-allow` | comma-separated sender allowlist | none (any sender) |
| `--exec` | command to run on match (required) | — |
| `--ping` | requested heartbeat seconds | 30 |
| `--backoff-max` | reconnect backoff ceiling (s) | 60 |

Single configured account today; `watch` uses it. (`--account` deferred until a
second account exists — `AccountConfig.provider` extension pattern.)

## launchd integration (included)

Ship a plist template `scripts/launchd/net.jperry.courier-watch.plist.template`
mirroring `net.jperry.courier-roadmap-sync.plist.template`, with
`KeepAlive=true` so launchd restarts the daemon if it ever exits, and stdout/
stderr routed to a log file. This is how it runs on Deep Thought alongside the
existing crons.

## Testing

Pure unit tests, no network — consistent with the suite:

- **Fake-SSE fixture** (watch-scoped): an async generator yielding raw SSE
  byte frames (data frames, comment/heartbeat frames, mid-frame splits) into
  the parser. *Not* the broader fake-JMAP harness — that stays deferred.
- **Frame parser**: multi-line frames, heartbeat-only frames, partial frames
  across reads.
- **Matcher**: recipient hit/miss, allowlist on/off/miss.
- **Dedup across restart**: watermark gates re-fires; seen-set gates
  within-session repeats.
- **Backoff schedule**: exponential growth, cap, reset on success.
- **Catch-up query shape**: filter/sort built correctly from the watermark.

New behavior lands in a version-pinned regression file per the
`test_<module>_vXY.py` convention once a release version is assigned. An
opt-in live test may go in `tests/e2e/` behind `COURIER_LIVE_TESTS=1`,
self-cleaning per the `self_sent_email` fixture pattern.

## Acceptance criteria (from #67)

- Mail to the configured recipient from an allowlisted sender triggers the
  handler in < ~5s.
- The listener survives network drops without missing messages (catch-up on
  reconnect).
- No duplicate fires (watermark + seen-set).
- Opt-in per-address sender filter.
- Clean shutdown.

## Migration / rollout

**When `watch` ships, retire the responder's 10-minute cron.** If both the
event trigger and the poller stay live, they will each process the same
inbound message and the channel produces **duplicate drafts** — the watcher's
watermark only dedups against itself, not against an independent poll loop.
Cutover is: deploy `watch` (with its launchd job) on Deep Thought, confirm it
fires end-to-end, then disable/remove the 10-min scheduled task. The two must
not run concurrently in steady state.

## Non-goals (YAGNI)

- **PushSubscription webhook** — needs a public endpoint; deferred to a later
  enhancement.
- **MCP tool surface** — a long-lived daemon doesn't fit MCP's request/response
  model, and MCP tool names are a frozen public API.
- **In-loop triage classification** — the handler owns policy.
- **Generic plugin/handler system** — one exec hook.
- **Generic fake-JMAP/replay/backoff harness** — the inline backoff here is its
  first consumer, but the harness itself stays a separate deferred enhancement.

## Effort

Small–medium: one new module (~200–300 LOC), a 3-line `JMAPSession` change, one
CLI subcommand, one test file, one launchd template. No changes to existing
read/write paths.

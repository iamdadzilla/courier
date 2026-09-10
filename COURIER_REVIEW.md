# Courier (`ai-courier`) — Project Review

**Date:** 2026-09-10
**Scope:** Investigation only. No production code was changed.
**Reviewed:** `iamdadzilla/courier` @ `420147c` (`main`), plus PyPI `ai-courier==0.8.4`.
**Audience:** Technical founder deciding what to fix before public open-source, and what to fix so the office keeps running.

---

## Verdict

Courier is a real product, not a demo MCP wrapper. It is a Fastmail-native email and calendar client shaped for agents: JMAP + CalDAV as first-class protocols, context-window-sized records, watermarked “what’s new,” YAML triage, batch filing, identity-aware send, contacts CRUD, and calendar invitations that actually leave the building.

It has already been pressure-tested in a small consulting office. The changelog reads like a production diary — inbox overflow, stranded drafts, clobbered contact keys, timezone-stamped invitations emailed to real people. That is the project’s main asset.

It is **not yet a safe public install**, and it is **one unpinned dependency away from a hard crash** in any fresh `uvx` / `pip` environment. The office “drafts unless a human approves” gate lives in agent policy, not in Courier. `email_send` and `calendar_create(attendees=…)` will send immediately if an agent asks.

**Ship a 0.8.5 pin-and-harden release before flipping the repo public.** Then open-source from a position of “this works and won’t explode on install,” not “please clone our private production mailroom.”

---

## Hypothesis check

The brief’s facts, verified against the repo, PyPI, and GitHub:

| Claim | Finding |
|---|---|
| Private GitHub `iamdadzilla/courier`, MIT, Python, PyPI `ai-courier`, MCP entry `courier-mcp` | **Confirmed.** Repo visibility is still `PRIVATE`. License MIT (Jim Perry / Harness Intelligence). Package name `ai-courier`, scripts `courier` + `courier-mcp`. |
| Production Fastmail MCP behind Grok Bot agents; send-gates: drafts only unless human approves | **Usage pattern is plausible and documented in-repo; the gate is not enforced in Courier.** `email_reply` / `email_forward` / `email_draft` default to draft. `email_send` sends immediately. `calendar_create` with attendees emails iTIP REQUEST by default. There is no trust-tier, allowlist, or confirmation tool. Office safety is prompt/policy, not code. |
| Unpinned `uvx` pulls `mcp` 2.x, which drops `Server.list_tools` and crashes 0.8.x | **Confirmed and currently unfixed.** `pyproject.toml` has `mcp>=1.0`. Published 0.8.4 has the same constraint. `server.py` uses `@app.list_tools()` / `@app.call_tool()` on the low-level `mcp.server.Server`. MCP Python SDK 2.0 removed those decorators (`AttributeError: 'Server' object has no attribute 'list_tools'`). Official guidance is `mcp>=1.28,<2`. `uv.lock` pins 1.28.1 for *this* checkout; `uvx ai-courier` / `pip install ai-courier` ignore that lock. |
| Latest PyPI 0.8.4; roadmap toward v0.10 / first-run UX; last push ~2026-07-11 | **Confirmed.** PyPI latest is 0.8.4 (uploaded 2026-06-10). `main` is 0.8.4 plus unreleased `courier watch` and a 2026-07-11 roadmap commit. Last push 2026-07-11 14:15 UTC. |
| Owner intends to open-source | **Already prepared, not executed.** Commit `8e6f70d` (2026-06-29) is a clean-slate squash titled “Courier — public MIT release.” The repo is still private two months later. |

---

## 1. Product thesis and positioning

### What Courier actually is

The README’s line is accurate and not marketing fluff:

> Your AI agent deserves its own email client — not an adapter wrapping a human one.

Courier talks to the same Fastmail backends a human client uses (JMAP RFC 8620/8621, CalDAV, JMAP Contacts RFC 9610/9553). It is a **peer client**, not AppleScript over Mail.app, not a Playwright walk through Fastmail web, and not a thin adapter over the official Fastmail MCP.

That thesis shows up in the design, not just the copy:

- Emails, events, and contacts are **flat, agent-shaped dataclasses** with `summary()` / `summary_dict()`, not MIME trees or VObject graphs.
- “What’s new since last session” is a **persisted watermark**, not a prompt that re-lists the inbox.
- Inbox is a **triage surface** (200-char snippets, saturation signal). Full body is a different tool.
- Write tools are **batch-first** (archive / trash / label / move take lists).
- Calendar writes that affect other people **send real iTIP**, because Fastmail CalDAV does not.

This is a mailroom for an agent operator (the changelog’s “Joan/Don” pattern), not a notification API and not a Gmail OAuth gadget.

### Versus wrapping Gmail / Outlook / webmail

Wrapping a human UI is the default in the agent ecosystem: official provider MCPs, `osascript`, browser tools, IMAP-to-JSON shims. Those leak human-UI constraints into the agent (pagination designed for eyes, HTML bodies, no watermark, one-email-at-a-time clicks).

Courier’s bet is: **if the protocol is open, implement the protocol.** That is the right bet for Fastmail. It is a weaker bet for Gmail/Exchange, where the open protocol is not the product and Graph/Gmail API is. The roadmap issues (#1 Exchange, #2 Gmail, #3 iCloud) are correctly sitting as standing enhancements, not the next release. Do not let open-source enthusiasm pull those forward. A half-Gmail backend would dilute the thesis and the quality bar.

### Versus Courier Inc. / trycourier

Name collision is real and already handled:

- This project: PyPI `ai-courier`, CLI `courier`, MCP command `courier-mcp`, repo `iamdadzilla/courier`.
- Them: notification platform, npm `@trycourier/courier-mcp`, remote MCP at `https://mcp.courier.com`, 100+ tools for *sending product notifications*.

v0.3.2 renamed the PyPI package from `courier-mcp` to `ai-courier` specifically to dodge `@trycourier/courier-mcp`. That was the right call. When the repo goes public, the README should put a **one-line disambiguation at the top** (“not the trycourier notification API”). Search will otherwise send the wrong people here, and HN will repeat the confusion.

### Who it is for today

Honest positioning for a public launch:

1. **Primary:** Fastmail users running an agent (Claude / Grok / Cursor) as an operator on their mail and calendar.
2. **Secondary:** People writing cron/triage scripts against Fastmail who want a sync Python client that shares state with the MCP server.
3. **Not yet:** Gmail/Outlook users, non-technical installers, multi-tenant SaaS, or anyone who needs a server-enforced send policy.

The product is Alpha (`Development Status :: 3 - Alpha`) and that classifier is still honest. The office can run Alpha. Public HN cannot, unless first-run and the mcp pin are fixed.

---

## 2. Architecture

Three entry points, one package, one-way dependency graph. The CLAUDE.md description matches the code.

```
cli.py / server.py / client.py
        ↓
   triage.py  →  triage_rules.py  →  jmap.py
        ↓
   cal.py, state.py, config.py          (leaves)
   watch.py, roadmap.py                 (standalone)
```

No circular imports. That is rare and worth protecting.

### Surfaces

| Surface | Module | Role |
|---|---|---|
| MCP server | `server.py` (`courier-mcp`) | The product. ~38 tools over stdio. Module-level lazy singletons (`_config`, `_jmap`, `_caldav`, `_state`). |
| CLI | `cli.py` (`courier`) | Setup, debug, and operator verbs. Also hosts unreleased `courier watch`. |
| Library | `client.py` (`courier.Client`) | Sync, in-process, narrow: read + label + archive + mark-read. **No send, no calendar, no contacts, no Courier triage.** Classification fields are hard-coded `"unknown"` / `0.0`. |

The library/MCP split is load-bearing. An external 15-minute triage script owns its own YAML engine; Courier must not double-classify. Anyone “helpfully” wiring `classify_batch` into `Client` would waste cycles and drift the two rulesets.

`Client` runs a private asyncio loop per instance and reuses the httpx session. It shares `~/.config/courier/courier.db` watermarks with the MCP server so the two don’t double-fetch. That is the right shared-state design — and it is also why SQLite locking matters (see §3).

### Protocol clients

**`jmap.py` (~2,200 lines)** is “just enough RFC 8620/8621 to be a complete email client”: session discovery, Email/query/get/set, Mailbox/get, blob upload/download, Identity/get, ContactCard read/write, EmailSubmission with `onSuccessUpdateEmail` (the v0.4 fix that stopped stranding sent mail in Drafts). Identity resolution is loud: unknown `from` raises and names the valid identities. From header and `EmailSubmission.identityId` are resolved together so Fastmail cannot rewrite the sender.

**`cal.py` (~1,270 lines)** wraps `python-caldav` but **bypasses its broken Fastmail principal discovery** with a raw PROPFIND on the calendar-home-set URL. That comment is not folklore — preserve it. Recurrence expansion, TZID normalization, working-hours free/busy, iTIP REPLY/REQUEST builders, RFC 5545 unfold-before-match. Calendar *output* is account-local time. Calendar *input* has two normalizers on purpose: `_to_utc_input` (user-supplied; naive = account TZ) vs `_normalize_dt` (server data; naive = UTC). Conflating them is a user-visible bug.

**Contacts** are JMAP, not CardDAV. Fastmail’s ContactCard shape was originally shipped on spec + fixtures (v0.6 warning); v0.8.3 fixed the first live `contact_create` (missing JSContact `version` / `@type`). Treat contacts as “works against Fastmail as of June 2026,” not “RFC-complete against any JMAP contacts server.”

### State

`StateStore` is a thin SQLite wrapper. Four tables, every one keyed by `account_id` except `session_state`:

| Table | Purpose | Production use |
|---|---|---|
| `watermarks` | Per-mailbox (and `watch:<recipient>`) high-water marks | Live. `email_new` + `courier watch`. |
| `triage` | Persisted classifications | Written by `classify_batch`. Rarely read back for decisions. |
| `contact_signals` | Per-address send/receive counts | **Schema and tests only. Nothing in `src/` calls `update_contact_signal`.** |
| `session_state` | Generic KV | Tested; no production writer found. |

Multi-account is in the schema and in `CourierConfig.accounts` / `delegate_accounts`. The MCP server still calls `get_account()` (the default) for every tool. Delegates are calendar-only and only used by `calendar_free_both`. “Multi-account from day one” is true for storage, false for the agent-facing API.

### Triage

YAML, top-to-bottom, first match wins, else `fyi`. Defaults ship in the wheel (`src/courier/default_rules.yaml`). User file is `~/.config/courier/triage-rules.yaml`. Merge rule: `sender_overrides` additive; if the user defines `rules` at all, they **replace** defaults. Documented, tested, easy to footgun.

Guards exist for known/unknown contact, calendar invite MIME, size, thread, flagged. **Known-contact is dead in production** because send/receive signals are never recorded. Consequence:

- `question-known-contact` (needs_reply, 0.85) never fires.
- `requires_unknown_contact` rules (`cold-outreach`, `marketing-event-blast`, `question-unknown-sender`) always see “unknown,” so they fire more than the author intended.
- The fallback `question-active-thread` / `active-thread` still work.

`USER_RULES_PATH` is hardcoded to `~/.config/courier/triage-rules.yaml` and **does not honor `COURIER_CONFIG_DIR`**. Isolated personal/business configs (v0.6) silently share one rules file.

Default ruleset is process-lifetime cached and never invalidated. Correct for a long-lived MCP server; surprising if someone edits YAML and expects the next tool call to pick it up.

### Config

JSON at `~/.config/courier/config.json` (or `$COURIER_CONFIG_DIR`). Two Fastmail credentials per account: JMAP API token + CalDAV app password. Setup is interactive `getpass`. Tokens are stored **plaintext**. `save()` does not `chmod 0o600`. `.gitignore` excludes `config.json`; `config.example.json` is safe.

---

## 3. Code quality

### Structure

`src/courier/` is a flat package of 12 modules, ~8.1k LOC. The three large files (`jmap.py`, `server.py`, `cal.py`) are the protocol and the product. Everything else is small and single-purpose. That is the right shape for this stage. Do not introduce a provider plugin framework until a second provider exists (CLAUDE.md is explicit; agree).

`server.py` is a 1,779-line `if name ==` dispatcher plus a 38-entry `TOOLS` list. Tool names are the public API. The Cowork `_ensure_list()` coercion is load-bearing and tested. The cost is that adding a tool means editing the schema list *and* the elif chain, and the ROADMAP renderer only sees CHANGELOG formatting. Drift is already visible (see §6).

### Tests

This is the strongest part of the repo after the protocol work itself.

- **~555 unit tests**, no network. Version-pinned files (`test_*_v05.py`, `test_server_v08.py`, …) exist so a bisect can blame a release. That convention is unusual and good.
- **~45 live e2e tests** under `tests/e2e/`, gated by `COURIER_LIVE_TESTS=1`, sandboxed to `Courier/Tests` + `Courier Tests`, self-cleaning via `self_sent_email`. The iTIP REPLY probe was flipped from “asserts Fastmail sends nothing” to “asserts Courier sent the REPLY” — that is how you keep a provider honest.
- CI: ruff + pytest on 3.11 and 3.12. No coverage upload, no 3.13, no typed checker.
- Ruff: `E,F,I,W` only. No bugbear, no complexity, no unused-arg. Fine for now.

What tests do *not* do: import the MCP server under `mcp` 2.x; hit JMAP without a live account; populate `contact_signals` from a send path; assert config file mode.

### Typing and errors

Modern annotations (`from __future__ import annotations`), dataclasses, no `py.typed`, no mypy/pyright. Plenty of `dict[str, Any]`. Good enough for an Alpha client; not enough if you want outside contributors to change `jmap.py` safely.

Error handling is a stated philosophy: **fail loud, no silent fallbacks.** Mostly honored:

- Unknown identity → `ValueError` listing valid addresses.
- Draft create failure → raise with server `notCreated` reason (v0.8.3; used to return `""`).
- Contact capability missing → `RuntimeError` naming the URN.
- iCal injection → reject CRLF in string fields.
- Invitation / RSVP notify failure → `notify_status: "failed: …"`, local write still succeeds. Documented. Correct.

Two swallows are intentional and labeled: `courier_status` and `Client.status()` collapse connect failures to `false`. Fine.

MCP tool errors become `{"error": str(e), "tool": name}` TextContent, not MCP `isError`. Agents usually cope. MCP 2.x changes this contract (exceptions become JSON-RPC errors). Another reason not to float onto 2.x accidentally.

### Security

Credentials:

- JMAP token as `Authorization: Bearer` on every httpx client.
- CalDAV app password via basic auth in python-caldav.
- Both persisted in world-readable-capable JSON. `setup` uses `getpass` (good) then `Path.write_text` (no mode).
- No keychain. Roadmap v0.10 has `courier secure` as opt-in; plaintext stays for launchd/cron. That split is correct.
- `SECURITY.md` exists (8 lines). Report-to `security@harnessintelligence.com`. Adequate as a stub, thin for a mail client.

Send paths (this is the office-reliability issue):

| Path | Default | Outward email? |
|---|---|---|
| `email_draft` | draft | No |
| `email_reply` | `send=false` | Only if agent sets `send=true` |
| `email_forward` | `send=false` | Only if agent sets `send=true` |
| `email_send` | **sends now** | Yes |
| `calendar_create` + attendees | `notify_attendees=true` | Yes (iTIP REQUEST) |
| `calendar_rsvp` | `notify_organizer=true` | Yes (iTIP REPLY) |
| `calendar_update` / `calendar_delete` | no iTIP follow-up | No (known gap: no CANCEL / SEQUENCE bump) |

There is **no server-side confirmation, allowlist, daily cap, or trust tier.** v0.9 is specified (`docs/superpowers/specs/2026-06-10-courier-v0.9-trust-levels.md`) but that path is **not in this repo** — likely stripped in the clean-slate squash or never published. The TOOLS list is not filtered.

If the office rule is “drafts only unless a human approves,” Courier will not save you from a model that calls `email_send`. Prompting Grok Bot is not a control. The planned tiers (`read` / `file` / `correspond` / `manage`, default `file`) match how this office actually grew autonomy. Ship a minimal version of that before public, or at least a `COURIER_TRUST_LEVEL` env that hides send tools from `list_tools`.

Other edges:

- `email_attachment_save` writes to an agent-supplied path (`expanduser`, `makedirs`). A confused or prompt-injected agent can overwrite files the MCP process can touch.
- `courier watch --exec` is argv-split, no shell (good). Handler env (`COURIER_FROM`, `COURIER_SUBJECT`, …) is **sender-controlled**. Changelog already warns. Keep that warning in the public README if watch ships.
- HTML reply quoting escapes the original (good). `_strip_to_text` is a regex stripper, not a sanitizer — fine for the plain-text twin of outbound HTML, not an inbound HTML renderer (and Courier does not render inbound HTML).

### Concurrency and ops

Four processes can open the same `courier.db`: MCP server, `Client` triage cron, `courier watch`, CLI. SQLite default locking, no WAL, no `timeout=`. Watermark races: `email_new` filters `e.date > last_seen_date` only (not id), so same-second messages can be skipped after a watermark write. Watch’s docstring already admits the inclusive-`after=` restart case.

JMAP/CalDAV have no retry/backoff except inside `watch`. Roadmap lists exponential backoff as an enhancement. Office impact: a Fastmail blip fails the tool call; the agent retries or lies.

Module-level MCP singletons mean one account per process. That matches today. It will fight a future multi-account tool parameter.

---

## 4. Tool surface

**38 MCP tools.** Complete enough that the changelog records a “disconnect Fastmail MCP, run everything through Courier” test after v0.7 identity work. For a Fastmail operator agent, the daily path is here.

### What is solid

**Read / triage:** `email_inbox` (buckets + `_meta.saturated`), `email_new` (watermark), `email_search(mailbox=)`, `email_sent_since` (Sent mailbox, not `from:me` search), `email_read` / `email_thread` / `email_thread_digest`, `email_drafts` (authoritative, exists because a sweep once flagged sent mail as pending drafts), `email_mailboxes`, attachments list/save.

**File:** batch archive (optional atomic `labels=`), trash, mark-read, move by id/name/path, label add/remove without clobbering other memberships.

**Write:** draft, reply (threading + reply-from-alias), forward (`.eml` attach), send, HTML `multipart/alternative`, `from=` identity on all four.

**Contacts:** lookup / search / create / update / delete. Update semantics (replace name/org/title/notes, append emails/phones, idempotent appends after #64) are documented on the tool.

**Calendar:** today / week / range / search, free/busy with working hours, `calendar_free_both` across delegates, CRUD, RSVP with iTIP REPLY, create-with-attendees with iTIP REQUEST, local-time output, naive-input-in-account-TZ.

**Meta:** `courier_status` live-probes and reports `__version__`.

MCP `Server(instructions=…)` teaches fresh clients the triage-first contract. That is more valuable than another tool.

### Sharp edges for agent workflows

1. **`email_send` has no draft mode.** Reply/forward are safe-by-default; compose-and-send is not. Inconsistent, and the dangerous one is the one a sloppy agent will reach for.
2. **Attendee events are sends.** Tool text says so. Agents still treat “create a hold with Alice” as local. `notify_attendees=false` exists; it is not the default.
3. **No draft update or delete.** Create and list only. Stale-draft cleanup is a human or a trash-by-id guess.
4. **No BCC.** No mark-unread, flag/star tool, snooze, junk, undo-send.
5. **No recurrence create, no per-occurrence edit** (`#50`). Master-only update with a warning. iTIP CANCEL / SEQUENCE bump on update-delete is explicitly unfinished.
6. **No account selector on tools.** One default Fastmail identity per process. Delegates are free/busy only.
7. **No server-side send policy.** See §3.
8. **Inbox / new are not cursored.** Saturation + `email_search(before=)` is the page. Fine until a 400-mail Monday.
9. **`email_new` first call dumps “recent” and sets the watermark.** A new install or a wiped DB looks like a flood. Document it; consider a `since=` override.
10. **Library surface ≠ MCP surface.** Cron authors will ask why they can’t draft. That is intentional. Keep it documented at the import site, not only in the README middle.

### Completeness judgment

For the office’s stated job — Fastmail mailroom + calendar for Grok Bot, human on the send button — the tool list is **complete enough to run the business**, provided the send button stays in the prompt. For a public MCP, the missing piece is not “more verbs.” It is **capability gating** and **first-run**. Adding Gmail tools would be a different product.

---

## 5. Packaging and open-source readiness

### What is already in good shape

- MIT `LICENSE` with a named copyright holder.
- `SECURITY.md` with a private reporting address.
- Real `README` (problem, thesis, tool table, triage override, library snippet, Fastmail dual-credential setup).
- `CHANGELOG.md` that a stranger can learn from. Keep-a-Changelog-ish, SemVer, “why this exists” notes.
- CI on PR/main: lint + test, 3.11/3.12.
- PyPI Trusted Publishing on `v*` tags (`pypi` environment). Wheel import-checked in the build job.
- `config.example.json`, `.gitignore` excludes secrets and `*.db`.
- Clean-slate history as of 2026-06-29. No leaked tokens in the public-facing git log (three commits).
- Package renamed away from trycourier (`ai-courier`).

### What will embarrass a public launch

**The repo is still private.** PyPI, changelog URLs, and issue links already point at `github.com/iamdadzilla/courier`. Those 404 for the world. Flip visibility after the mcp pin ships, not before — or the first `uvx` user files an issue you cannot receive.

**`mcp>=1.0` has no upper bound.** This is the P0. Reproduction is the same as every other low-level `Server` leftover (e.g. pal-mcp-server #17): fresh venv, `mcp` 2.0, `from courier.server import …` dies at import. `uv.lock` in the repo does not protect `uvx --from ai-courier courier-mcp`. Recommended constraint, matching upstream: `mcp>=1.12,<2` (or `>=1.28,<2`). Cut **0.8.5** the same day. Put the pin in the README install snippet:

```bash
# until Courier speaks MCP SDK 2.x
uvx --from 'ai-courier' --with 'mcp>=1.12,<2' courier-mcp
# better: just pip/uv install ai-courier>=0.8.5 after the pin ships
```

**No CONTRIBUTING, CODE_OF_CONDUCT, issue/PR templates.** Fine for a private mailroom. The README already invites Gmail/iCloud/Exchange contributions — those issues will become drive-by design debates. A short CONTRIBUTING that says “Fastmail-only until a second provider is real; fail loud; don’t add HTML scraping; test files are `test_foo.py` + `test_foo_vXY.py`” will save weeks.

**No type-checker, no `py.typed`, no coverage, no Dependabot / `uv lock` in CI.** CI `pip install -e ".[dev]"` will also pull `mcp` 2.x the next time a PR runs on a clean runner. The pin fixes CI and users together.

**First-run is a terminal interview.** `courier setup` prompts for two Fastmail secrets, tests JMAP (hard-fail) and CalDAV (soft-fail), writes JSON. There is no `COURIER_API_TOKEN` / `--non-interactive`, no `courier install` that writes `mcpServers`, no MCPB, no keychain. v0.10 is exactly this list. Public users who are not Jim will bounce.

**Unreleased code is already on `main`:** `courier watch` + launchd template, documented in CHANGELOG `[Unreleased]` with a “retire the 10-minute poll or you will double-reply” migration note. That is office-specific. Either ship it in 0.9 with the warning, or keep it out of the first public tag’s narrative.

**Classifier still says Alpha.** Keep it until first-run + pin + a cold-install test (already a v0.10 gate). Do not stamp Beta because HN likes Beta.

**Internal residue.** `docs/ROADMAP.md` banner mentions `~/Repos/courier` and an Obsidian vault Roomba. `scripts/launchd/net.jperry.*`. CLAUDE.md git rules name “Jim.” Fine for a personal repo; a bit intimate for a homepage. Either own the personal-shop aesthetic (recommended — it is part of the trust) or trim names from generated docs.

**Missing from the squash:** `docs/superpowers/specs/…` (trust-levels spec, watch design) are referenced and absent. Either restore them or stop linking.

### Install matrix (what users will actually run)

| Method | Resolves `mcp` how | Result today |
|---|---|---|
| `pip install ai-courier` / `uv tool install ai-courier` | `mcp>=1.0` → latest 2.x | **Crash on `courier-mcp`** |
| `uvx --from ai-courier courier-mcp` | same | **Crash** |
| Clone + `uv sync` | `uv.lock` → 1.28.1 | Works |
| Existing office venv installed in June | whatever was current then (1.x) | Works until someone recreates the venv |

This is why the office can be “fine” while a public launch is on fire.

---

## 6. Roadmap versus shipped

### Shipped (reality)

v0.1 (2026-04-13) → v0.8.4 (2026-06-10) is ten weeks of unusually tight product iteration. The through-line is “retire the other MCPs”:

- v0.3 filing + threaded reply → retire Fastmail MCP for mail.
- v0.4 sent-since, digest, forward, RSVP.
- v0.5 calendar CRUD (“Retire Fantastical”).
- v0.5.2 HTML; v0.5.2.1 iTIP REPLY (because Fastmail does not send it).
- v0.5.4 library mode for the 15-minute triage cron.
- v0.6 Joan/Don gaps: mailbox-scoped search, authoritative drafts, contact read.
- v0.7 identities (last Fastmail MCP specialty).
- v0.8 contact write + invitations; then four same-day patches for timezone, search, delete, JSContact, append keys.

That pace is the reason the code is good. It is also why `main` has sat still since July: the office mailroom is “done enough,” and the next work is packaging/trust/first-run, which is less fun than iTIP.

### Planned (editorial)

`docs/roadmap-planned.yaml` is the source; `docs/ROADMAP.md` is generated (last: 2026-07-11).

| Release | Theme | Judgment |
|---|---|---|
| **v0.9** Trust levels (`read` / `file` / `correspond` / `manage`), default `file`; stretch send allowlist + daily cap | **Correct next product release.** This is the office policy, encoded. Do not skip it for Gmail. |
| **v0.10** Env-var setup, guided credentials, `courier install`, MCPB, AGENT-SETUP.md, keychain, mkdocs, threat-model README, cold-install gate | **Correct next *public* release.** This is open-source readiness, not features. |
| **v1.0** HN + blog (“Your AI Agent Deserves Its Own Email Client”) | Right headline. Do not do it on 0.8.4. |
| Enhancements: fake JMAP harness, backoff, recurrence overrides, iTIP follow-ups, triage wizard, Gmail/iCloud/Exchange | Harness and backoff help reliability. Recurrence/iTIP follow-ups close calendar correctness. Providers are a different company. |

### Drift to fix in the renderer / changelog

The generated “Shipped” table lists **no new tools** for v0.7–v0.8.4. That is a parser bug: those releases added `list_identities`, `contact_create` / `update` / `delete`, `calendar_search`. The renderer looks for a CHANGELOG pattern that those entries didn’t match. Anyone using ROADMAP as a capability list will under-count.

`calendar_update`’s tool description still says per-occurrence editing is “planned for v0.6.” v0.6 shipped without it; it is enhancement #50.

`courier watch` is implemented on `main`, tested (`test_watch.py`, 20 cases), and not in any PyPI version. Changelog marks it Unreleased. Keep it that way until the poll-cutover note is impossible to miss.

---

## 7. Recommendations

Two tracks. Do not mix them: **office reliability can ship as 0.8.5 without a public launch; open-source should not happen without 0.8.5.**

### P0 — this week, office + any public install

1. **Bound the mcp dependency and release 0.8.5.**
   - `mcp>=1.12,<2` (or `>=1.28,<2` to match current SDK guidance).
   - Bump `__version__` / `pyproject.toml` together.
   - Tag `v0.8.5` so Trusted Publishing updates PyPI.
   - README: show the constraint; mention that `uvx` without it dies on mcp 2.
   - This is the entire “known operational issue.” It is still open in the published package.

2. **Pin the office runtime independently of PyPI.**
   - Whatever launches `courier-mcp` for Grok Bot (Claude/Cursor config, systemd, launchd) should use a locked 0.8.4 + `mcp<2` or jump to 0.8.5.
   - Recreating a `uvx` venv today is an outage.

3. **Treat send as a control plane, not a prompt.**
   Minimum viable, in increasing cost:
   - Env `COURIER_TRUST_LEVEL=file` (default) that **omits** `email_send`, and forces `send=false` / `notify_attendees=false` even if the model passes true — loud error naming the tier.
   - Or delete/hide `email_send` in the office config and make the agent use `email_draft` + `email_reply(send=false)` only.
   - Full v0.9 tiers can wait a week; an ungated `email_send` cannot wait for a confused model on a client thread.

4. **`chmod 0o600` on `config.json` in `CourierConfig.save()`.** Five lines. Do it in 0.8.5. Mention it in SECURITY.md.

### P1 — before flipping the repo public

5. **Restore or rewrite the missing specs** (trust levels, watch design) or drop the links. Public issues that 404 look unfinished, not mysterious.

6. **CONTRIBUTING.md + issue templates.** State: Fastmail-only; no provider abstraction; no silent fallbacks; no triage inside `Client`; ROADMAP.md is generated; security reports go to the mailbox, not GitHub.

7. **Disambiguation blurb** at the top of the README: not trycourier, Fastmail-only today, Alpha, two credentials, `mcp<2`.

8. **Threat-model paragraph** (planned for v0.10; write the short version now): plaintext creds, agent can send, attachment-save is filesystem write, watch env is untrusted, report address.

9. **Fix or drop known-contact triage.** Either record send/receive into `contact_signals` from `send_email` / inbox ingest, or remove `requires_known_contact` from default rules and the docs so the next contributor doesn’t build on a dead signal.

10. **Honor `COURIER_CONFIG_DIR` in `load_rules()`.** Isolated configs were added for a reason.

11. **SQLite `timeout=` + WAL** if watch + MCP + the 15-minute client will share one db on the office server.

### P1 — v0.9 / v0.10 as planned (don’t invent a new roadmap)

12. **v0.9 trust levels** as specified: filtered `list_tools`, loud denial, agent cannot self-escalate, setup default `file`. This is the open-source safety story *and* the office story.

13. **v0.10 first-run:** `COURIER_API_TOKEN` / `COURIER_APP_PASSWORD` / `courier setup --non-interactive`, then `courier install` for Desktop/Code/Cursor. MCPB can trail. Cold-install test as a v1.0 gate is the right discipline.

14. **Fake JMAP harness** before the second contributor tries to add a feature that only works on Jim’s account. The live e2e suite is excellent and not runnable by strangers.

### P2 — correctness leftovers, not launch blockers

15. iTIP REQUEST on attendee *update*, CANCEL on delete, SEQUENCE bump.
16. Per-occurrence recurrence (#50).
17. `email_send(send=false)` or rename it so compose isn’t an implicit send.
18. Draft update/delete.
19. BCC.
20. ROADMAP parser: pick up tools added in prose that isn’t `- **\`tool(`**.
21. Stale “v0.6” string on `calendar_update`.
22. Exponential backoff on JMAP/CalDAV.
23. Mark-unread / flag tools if the sweep actually needs them (don’t add for completeness).

### Explicitly do not do

- Do not start Gmail/Exchange/iCloud to make the public launch “bigger.” The thesis is protocol-native. Those APIs are not JMAP. A wrapper would be the thing Courier exists to avoid.
- Do not add HTML-to-text inbound scraping or IMAP fallback.
- Do not put Courier triage inside `Client`.
- Do not hand-edit `docs/ROADMAP.md`.
- Do not announce v1.0 on 0.8.4.
- Do not rely on “the model was told not to send.”

---

## Suggested sequence

```
0.8.5   mcp<2 pin, chmod 600, README uvx warning, maybe COURIER_TRUST_LEVEL=file
        → tag, PyPI, pin the office launcher
        → then flip the GitHub repo to public

0.9     trust levels for real (list_tools filter + loud deny)
        ship or explicitly hold `courier watch`

0.10    first-run + AGENT-SETUP.md + installers
        threat-model page

1.0     cold-install test passed, then the blog post
```

The code is ready to be proud of. The package, as published, is not. Close that gap and Courier is one of the few MCP servers that deserves to exist: a client, not a wrapper.

---

## Appendix — size and inventory

| Area | Notes |
|---|---|
| Package | `ai-courier` 0.8.4; wheel 85 KB; sdist 227 KB; requires Python ≥3.11 |
| Releases on PyPI | 0.3.2 … 0.8.4 (18 versions, 2026-04-17 → 2026-06-10) |
| GitHub | Private; created 2026-04-13; last push 2026-07-11; 3 commits on `main` (squash + roadmap + regen) |
| MCP tools | 38 |
| LOC (`src/courier/*.py`) | ~8,080 |
| Unit tests | ~555 |
| Live e2e | ~45, opt-in |
| Deps | httpx, caldav, vobject, mcp, pyyaml |
| Authors | Jim Perry `<jim@hi-team.net>`; security@harnessintelligence.com |

### MCP tool list (as of `server.py` `TOOLS`)

Email read: `email_inbox`, `email_new`, `email_drafts`, `email_search`, `email_sent_since`, `email_thread_digest`, `email_read`, `email_thread`, `email_attachments`, `email_attachment_save`, `email_mailboxes`

Email write/file: `email_archive`, `email_trash`, `email_mark_read`, `email_draft`, `email_send`, `email_reply`, `email_forward`, `email_move`, `email_label`, `list_identities`

Contacts: `contact_lookup`, `contact_search`, `contact_create`, `contact_update`, `contact_delete`

Calendar: `calendar_today`, `calendar_week`, `calendar_events`, `calendar_search`, `calendar_free`, `calendar_free_both`, `calendar_create`, `calendar_update`, `calendar_move`, `calendar_delete`, `calendar_rsvp`

Meta: `courier_status`

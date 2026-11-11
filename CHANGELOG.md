# Changelog

All notable changes to Courier are documented here. Format loosely based on
[Keep a Changelog](https://keepachangelog.com/); versioning follows SemVer.

## [Unreleased]

**Meridian phase 1: topic registry + timeline index.** A topic × time
index over email, calendar and meetings, kept in `courier.db`. Courier
holds no LLM key: the connected agent decides which topics an item belongs
to and how salient it is, and Courier stores, validates and serves the
result. Design: `docs/design/topical-timeline-brief.md`. Phase 1 has no
ingest loop, embeddings, UI or CLI commands.

### Added
- **`topic_list(include_inactive=false)`**: the registry. Each topic has
  its permanent id, name, `Parent/Child` path, aliases, status,
  description, `wiki_path`, event count and first/last `occurred_at` (in
  local time). Tier: `read`.
- **`topic_create(name, parent?, aliases?, description?, wiki_path?, topic_id?)`**:
  idempotent in the `mailbox_create` style. A sibling with the same name
  after normalization is returned unchanged with `created: false`. The
  `topic_id` is a slug derived from the name. If that slug is already
  taken, the call fails and asks for an explicit `topic_id`; it never adds
  a suffix. Tier: `file`.
- **`topic_update(topic, name?, parent?, add_aliases?, remove_aliases?, description?, wiki_path?, status?)`**:
  `parent: ""` moves a topic to the root, matching `mailbox_update`.
  Status can be set to `active` or `archived`. A move that would create a
  cycle is refused, and so is a name that clashes with a sibling. Tier:
  `file`.
- **`topic_merge(source, into)`**: one transaction. Events move to the
  target. When both topics tagged the same event, the row with the higher
  salience is kept, and an empty summary is filled from the other row.
  The source's name and aliases become aliases of the target, and its
  children are reparented to the target. The source then resolves to the
  target. Refuses a merge into the topic itself or into one of its
  descendants, and refuses when a child of each topic has the same name.
  Tier: `file`.
- **`topic_tag(items)`**: tags items in a batch. Re-tagging an item
  replaces everything stored for it, so re-running ingest gives the same
  result. `tags: []` records an item as seen with nothing to tag. For
  email, Courier fetches the date, subject, thread and from/to/cc itself,
  in one `Email/get` per batch. Each item succeeds or fails as a unit and
  every failure is reported with its reason. Naive datetimes are read in
  the account timezone. Tier: `file`.
- **`topic_timeline(topic?, start?, end?, min_salience?, event_types?, participant?, include_descendants=true, limit=200)`**:
  events oldest first, in local time, with `total` and `truncated`.
  Archived topics are excluded unless asked for by name. Tier: `read`.
- Topic references resolve by id, name, alias or root path, and follow
  merge chains. They never create a topic and never guess: an ambiguous
  reference lists the candidate paths, and a reference with no match
  names the closest topics.
- New tables `topics`, `topic_aliases`, `timeline_items`,
  `timeline_events` and `timeline_participants`. Each one has
  `account_id` in its primary key.
- `JMAPClient.get_emails(ids)`: fetches headers for many emails in one
  `Email/get` and reports the ids it could not find.

### Changed
- Name normalization (trim, collapse whitespace, casefold) and the rule
  for converting user-supplied datetimes to UTC now live in
  `courier/normalize.py`. Mailbox names and topic names share that one
  normalizer, and `CalDAVClient._to_utc_input` calls the shared rule.
  Behavior is unchanged.

## [0.9.6] — 2026-11-03

**Create and organize mailboxes** (closes #89, folds in #80). A new tag
used to need a hand-made folder or a raw JMAP call, and a folder made that
way came out unsubscribed — hidden in Fastmail web and iOS.

### Added
- **`mailbox_create(name, parent?, subscribe=true)`** — idempotent. A
  sibling whose name matches after trimming, collapsing whitespace, and
  Unicode casefold is returned as-is (`created: false`), never renamed.
  New names are stored trimmed. `parent` takes an ID, name, or path, like
  `email_move`. Subscribed by default. Tier: `file`.
- **`mailbox_update(mailbox, name?, parent?, subscribe?)`** — rename, move,
  or change subscription; the ID never changes. A rename or move that
  collides with a sibling is refused. Tier: `file`.
- Both refuse system (role) mailboxes; no delete tool in this release.
- `Mailbox/set` failures (`forbidden`, `accountReadOnly`, ...) raise an
  error naming the JMAP error type and, for permission errors, saying the
  configured token cannot modify mailboxes.
- Server instructions route "tag may not exist yet" to `mailbox_create`
  before `email_label`.

## [0.9.5] — 2026-11-02

**Consumer-scoped watermarks** (closes #87). `email_new` kept one
watermark per mailbox and every caller shared it — on a host where a
15-minute triage cron and an hourly sweep both call it, the cron took the
mail and the sweep saw 0 (two weeks of documented misses, all caught by
the slower `email_inbox` fallback).

### Fixed
- **Watermarks are keyed `(account_id, mailbox_id, consumer)`.** Pass
  `consumer="sweep-mid"` (MCP tool and Python `Client.email_new`) and your
  checks never race another process's. Callers that pass nothing keep
  today's shared `"default"` watermark — no behavior change. Databases
  created before 0.9.5 migrate in place; existing rows become the
  `default` consumer.

### Added
- **`advance=false` peek mode** on `email_new` — read past the watermark
  without moving it, then advance only after the mail is actually
  processed.
- **`courier_status` labels its watermarks**: a `watermarks` list
  (`consumer`, `mailbox_id`, `last_seen_date`, `updated_at`) plus
  `db_path`, so "which host and which consumer is this timestamp?" has an
  answer. `last_email_check` remains (the default consumer's inbox mark —
  what it always meant).
- `email_new` results now say which `consumer` they served and whether the
  watermark advanced.

## [0.9.4] — 2026-11-02

**Act on existing drafts** (closes #82). The review loop — the agent
drafts, the human approves — previously ended in a workaround: re-type
the body into a fresh send, then trash the original. What went out was a
copy, not the draft that was approved.

### Added
- **`draft_send(draft_id)`** — submits the stored draft byte-for-byte
  (JMAP `EmailSubmission/set` + atomic Drafts → Sent move). The sending
  identity comes from the draft's own From header; unknown identities
  raise (#47 semantics). Trust tier: `correspond`.
- **`draft_update(draft_id, …)`** — named fields replace; threading
  headers, From identity, format, and attachments carry over verbatim.
  Returns a NEW `draft_id` (JMAP cannot edit in place). Create is
  verified **before** the old draft is destroyed — a failed update can
  duplicate a draft but never lose one. Trust tier: `file`.
- **`draft_discard(draft_ids)`** — moves drafts to Trash (reversible).
  Trust tier: `file`.
- All three refuse anything that is not a draft (`$draft` keyword or
  Drafts-role membership required) — `draft_send` can never be pointed
  at an arbitrary stored email.
- Server instructions now route "send the draft that was approved" to
  `draft_send`, never a re-composed send.

## [0.9.3] — 2026-11-02

**The full event lifecycle notifies attendees** (closes #78, closes #81).

### Added
- **`calendar_update` sends iTIP updates.** When the event has attendees
  and this account is the organizer, an attendee-visible change sends the
  updated invitation (METHOD:REQUEST, SEQUENCE bumped) to continuing and
  added attendees; attendees removed from the roster get METHOD:CANCEL.
  `notify_attendees=false` for a silent edit. The result always carries
  `notify_status` — the silent half of #78 ("didn't send and didn't say
  so") is closed too.
- **`calendar_delete` sends iTIP CANCEL** to all attendees of an
  organizer-owned event (STATUS:CANCELLED, SEQUENCE superseding), so the
  event clears from their calendars instead of lingering.
  `notify_attendees=false` for a silent delete.
- **`update_event` bumps SEQUENCE + DTSTAMP** (RFC 5546 §2.1.4) on any
  attendee-visible change to an organizer-owned scheduling object, so
  receiving clients order updates correctly. `show_as`/TRANSP changes are
  local display and do not bump.
- `calendar_move` explicitly does NOT notify — which local calendar holds
  the event is not attendee-visible.

### Notes
- RSVP-side PARTSTAT changes remain `calendar_rsvp`'s job; update/delete
  notifications are organizer-side only (non-organizer events skip with
  `notify_status: "skipped: not organizer"`).

## [0.9.2] — 2026-11-02

**Dependency currency + calendar text correctness.** From the 2026-11-02
repo review.

### Fixed
- **iCal TEXT values are escaped per RFC 5545 §3.3.11** (closes #77).
  `calendar_create` interpolated raw values (a description containing a
  newline could inject arbitrary properties into the stored event — and
  from there into the iTIP REQUEST sent to attendees); `calendar_update`
  rejected every newline instead. Both paths now escape `\`, newline,
  `;`, and `,`. Multi-line descriptions work; injection cannot.
- **python-caldav ≥3 deprecations removed** (closes #15). `date_search` →
  `search(event=True, …)`; the deprecated `Calendar.name` property is no
  longer read anywhere — calendars discovered by Courier's own PROPFIND
  carry their display name on the object. Verified live against
  python-caldav 3.7.0 with zero deprecation warnings.

### Added
- **`attendee_status` on calendar events**: a `{email: PARTSTAT}` map
  (ACCEPTED / TENTATIVE / DECLINED / NEEDS-ACTION) for attendees whose
  ATTENDEE line carries one — RSVP state is readable without opening the
  reply mail. Emitted by every event-returning tool when non-empty.

### Changed
- CI now tests Python 3.11–3.14 (classifiers updated to match); GitHub
  Actions bumped (checkout v7, setup-python v7, artifact actions v7/v8).
  Test toolchain verified on pytest 9 / pytest-asyncio 1.4 / ruff 0.17;
  full suite green on httpx 0.28 and caldav 3.7.

## [0.9.1] — 2026-09-11

**Reply and draft attachments.**

### Added
- **`attachment_paths` on `email_reply` and `email_draft`** (closes #70). Same
  semantics as `email_send`: a list of local file paths, each uploaded then
  attached. Threaded replies can include files without falling back to a
  top-level send. `courier reply --attach PATH` (repeatable) matches the MCP
  surface. Trust is unchanged: drafts stay visible at `file`; `send=true` on
  reply still requires `correspond`. Attaching files does not bypass the send
  gate.

## [0.9.0] — 2026-09-11

**Fastmail-only Alpha preview. Trust levels (#66) plus public-readiness hygiene.**

Not a general JMAP/CalDAV client and not a v1.0 launch. Gmail / iCloud /
Exchange and the v0.10 first-run UX (`courier install`, mcpb, non-interactive
setup) stay out of scope. Stretch trust modifiers (outbound send allowlist,
daily send cap) stay for 0.9.x.

### Added

- **Trust levels** (closes #66). One `trust_level` config value; four
  cumulative tiers: `read` → `file` → `correspond` → `manage`. MCP
  `list_tools` is filtered (a `file`-tier agent never sees `email_send`).
  Runtime denial names the required tier and says the agent cannot
  self-escalate. The same choke point (`courier.trust`) gates MCP, CLI
  write verbs, and library writes. Spec:
  `docs/superpowers/specs/2026-06-10-courier-v0.9-trust-levels.md`.
- **`courier setup` writes `trust_level=file`** on a new config and
  **prompts for timezone** (IANA). Re-running setup **merges** into the
  existing file — other accounts and `delegate_accounts` are kept.
  Existing configs that omit `trust_level` load as **`manage`**.
- **`courier_status` / `Client.status()` / `courier status` report
  `trust_level`.**
- **`courier watch` CLI daemon** (closes #67) — long-lived JMAP push
  (SSE / EventSource) listener. Connects to Fastmail's JMAP event-source
  endpoint and fires `--exec COMMAND` within ~5 s of new mail matching
  `--to ADDRESS` (plus optional `--from-allow SENDERS` sender allowlist).
  Command is argv-split with no shell; handler context is passed as
  `COURIER_*` environment variables (treat as untrusted — values are
  sender-controlled). Two-layer dedup: a persisted `watch:<recipient>`
  watermark plus an in-session seen-set. Reconnects with exponential
  backoff; catches up via `Email/query` so no mail is missed across gaps.
- **macOS launchd examples** under `examples/macos/` (watch daemon +
  optional roadmap sync). Maintainer / example only — not part of the
  Fastmail product surface. Do not run the watcher alongside a poller
  that handles the same mail or you will double-process it.
- **SECURITY.md, docs/THREAT_MODEL.md, CONTRIBUTING.md** — credentials at
  rest, what each trust tier can do, how to report, tests / E2E opt-in,
  don't invent a second provider on speculation.
- **docs/PUBLIC_READINESS.md** — maintainer audit (from PR #74) plus a
  0.9.0 status note.

### Changed

- **README** is Fastmail-only above the fold; disambiguates vs
  trycourier.com / courier.com; documents trust-gated MCP writes.
- Setup no longer silently stamps `America/Chicago` or replaces the whole
  `CourierConfig` (which dropped delegates).
- Generated roadmap banner no longer mentions `~/Repos/courier` or a
  launchd Roomba. Tool schemas drop Fantastical / vault-wikilink wording.
- Older CHANGELOG diary voice (named operators, vault paths) relocated to
  [docs/HISTORY.md](docs/HISTORY.md); technical history stays here.

### Security

- Write tools are no longer prompt-gated only. Default new install cannot
  send, invite, or permanently delete until a human raises `trust_level`.
## [0.8.5] — 2026-09-10

Reliability and public-install safety.

### Security
- **`config.json` mode `0600`.** `CourierConfig.save()` creates the parent
  directory and writes the file owner-only (and chmods a pre-existing
  looser file), so JMAP tokens and CalDAV app passwords are not
  world-readable.

### Fixed
- **MCP SDK pin** — `mcp>=1.0` resolved to mcp 2.x on a cold `pip`/`uvx`
  install and crashed `courier-mcp` at import (`Server` has no
  `list_tools`). Dependency is now `mcp>=1.28,<2`.
- **Multi-attendee / organizer parse** (production, Sep 2026). vobject
  exposes `comp.attendee` as the *first* ContentLine only, not a list —
  calendar reads invented one-person "mystery" meetings. All `ATTENDEE`
  lines and the `ORGANIZER` are collected via `contents` or an RFC 5545
  unfolded walk of the raw iCal. `_extract_organizer_email` unfolds
  before matching so a folded ORGANIZER is not missed. `Event.summary_dict`
  now includes `organizer` when present.

## [0.8.4] — 2026-06-10

**Appends that never clobber.**

### Fixed
- **`contact_update` append-key collision** (closes #64). `add_emails`/
  `add_phones` generated keys `e_new0`/`p_new0`… afresh on every call, so a
  second append silently REPLACED whatever a previous append had stored
  under the same key. Found live when an evening email append clobbered an
  address added that morning. Keys now skip past occupied slots.
- **Appends are idempotent.** Re-adding an address (case-insensitive) or
  phone (digit-normalized) already on the card is a no-op, not a duplicate
  — and an all-duplicate append returns the contact unchanged instead of
  raising "nothing to update".

## [0.8.3] — 2026-06-10

**contact_create actually works.** Found by the first live `contact_create`
call ever made (an agent-driven contact-enrichment sweep) — the unit tests
passed while the real server rejected every create.

### Fixed
- **`contact_create` sends the required JSContact properties** (closes #61).
  RFC 9553 §2.1.2 makes `version` (and `@type`) required Card properties;
  Fastmail rejected every card without them.
- **Null-safe `/set` response parsing.** RFC 8620 returns `"created": null`
  (key present, value null) on a failed create; `.get("created", {})` does
  not default that away, so the parser crashed with `'NoneType' object has
  no attribute 'get'` before it could surface the `notCreated` reason.
  Fixed in `create_contact`, `create_draft`, and `create_mailbox`.
- **`create_draft` failures are loud now.** A rejected draft create used to
  return `""` as a success-looking draft id; it now raises with the
  server's reason.

## [0.8.2] — 2026-06-10

**Contact CRUD complete.**

### Added
- **`contact_delete`** (closes #59): permanently removes a contact via
  ContactCard/set `destroy`. The card is fetched first, so a bad id fails
  with a clean "not found" before anything is destroyed, and the response
  names the deleted contact. The tool description warns the destroy is
  PERMANENT — unlike `email_trash`, there is no trash can for contacts —
  and tells agents to confirm before deleting anything they didn't just
  create. Closes the loop that made `contact_create` awkward to test: you
  can now try the write path and clean up after yourself.

## [0.8.1] — 2026-06-10

**Calendar trustworthy end-to-end.** Input timezones are now honored — urgent
since v0.8.0, when a mis-stamped time stopped being a private inconvenience
and started being emailed to invitees.

### Fixed
- **Input datetimes land at the right instant** (closes #53). Offset-bearing
  ISO datetimes (e.g. `2026-06-10T10:30:00-05:00`) are converted to UTC via
  `astimezone()`; naive datetimes are interpreted in the account's configured
  timezone, not stamped as UTC wall-clock. Applied to `calendar_create`,
  `calendar_update`, and the range bounds of `calendar_events`.

### Added
- **`calendar_search`** (closes #49): substring search across event summary,
  location, and description. Default window is now−30d → now+365d; accepts
  `after`/`before`/`calendar`/`limit`. The last Fastmail-MCP calendar
  specialty Courier lacked — agent-side calendar work now needs nothing but
  Courier (RRULE creation aside, which Chronos covers).

## [0.8.0] — 2026-06-10

Contact write (closes #51) + real calendar invitations (closes #48).
Original notes: [docs/HISTORY.md](docs/HISTORY.md#080--contact-write--itip-request).

### Added

- **`contact_create` / `contact_update`** — closes #51, the first gap
  actually hit during the Courier-only test. JSContact cards via
  `ContactCard/set` (RFC 9610) into the default address book.
  Replace-vs-append semantics documented: name/organization/title/notes
  REPLACE wholesale; add_emails/add_phones APPEND (read-modify-write).
  Server rejections raise with the server's reason.

- **iTIP REQUEST invitations on `calendar_create`** — closes #48.
  Probe-verified (2026-06-10): Fastmail sends nothing on CalDAV
  attendee-event writes, and pre-0.8.0 events stored ATTENDEE with no
  ORGANIZER at all. Now: `create_event` writes ORGANIZER +
  PARTSTAT=NEEDS-ACTION; `calendar_create(attendees=…)` emails each
  attendee a real `METHOD:REQUEST` invitation (accept/decline buttons in
  their client) unless `notify_attendees=false` (silent hold). The
  calendar write is authoritative — invitation failures surface in
  `notify_status`, never as errors. Follow-ups tracked in #48: REQUEST
  on attendee updates (SEQUENCE bump), CANCEL on delete.


## [0.7.0] — 2026-06-10

**Identity release.** Send-from-identity (closes #47) plus the previously
unreleased reliability fixes: `courier_status` live probe + `version`
(closes #37) and `_update_partstat` RFC 5545 line unfolding (the #46
follow-up). Removes the official Fastmail MCP's last daily-path
specialty, enabling the Courier-only test.

### Added

- **Send-from-identity** — closes #47. `from` parameter (a verified
  identity address, e.g. `"assistant@example.com"`) on all four write tools:
  `email_send`, `email_reply`, `email_forward`, `email_draft`. Sets BOTH
  the From header and the `EmailSubmission` identityId (they must agree
  or Fastmail rewrites the sender). Unknown addresses error loudly,
  naming the valid identities — never a silent fallback to the primary.

- **`list_identities`** — new tool returning the account's verified
  sending identities (`{id, name, email}`), JMAP `Identity/get`
  (RFC 8621 §6.1), cached per server lifetime.

- **Reply-from-alias defaulting** — when `email_reply` is called without
  `from` and the original was addressed (to/cc) to exactly one of the
  account's identities, the reply goes out as that identity: mail TO
  `assistant@example.com` gets answered FROM `assistant@example.com`. Zero or
  multiple matches → account default. Explicit `from` always wins. Write
  responses now include the `from` actually used.

### Why this exists

Alias-aware sending so mail addressed to a Fastmail identity is answered
from that identity — without a second MCP in the daily send path. Original
production notes: [docs/HISTORY.md](docs/HISTORY.md#070--identity--letterhead).

- **`courier_status` reports `version`** — the running build's
  `courier.__version__`, so "is the new release live in my MCP runtime?"
  is answerable without guesswork after upgrades.

### Fixed

- **`courier_status` now performs a live probe.** Closes #37. The handler
  used to read the lazy connection singletons, so a cold-started server
  answered `jmap_connected: false, caldav_connected: false` until some
  other tool happened to connect. It now attempts both connections and
  reports the result; backend failures are swallowed into `false` flags
  (reporting liveness is this tool's one job — same contract as the
  library's `Client.status()`).
- **`_update_partstat` unfolds RFC 5545 §3.1 line continuations** — the
  #46 follow-up, same bug class in the RSVP path. Before the fix, a
  folded ATTENDEE line whose `mailto:` landed on the continuation never
  matched and the RSVP raised "no ATTENDEE line matches"; a fold
  mid-parameter would have orphaned its continuation on rewrite.

## [0.6.0] — 2026-05-29

Folder-scoped search, authoritative Drafts listing, contact lookup/search,
and a `calendar_update` corruption fix. `COURIER_CONFIG_DIR` support for
isolated personal/business configurations also landed.

Tools added: `email_search(mailbox=...)`, `email_drafts(limit, body_mode)`,
`contact_lookup(address)`, `contact_search(query, limit)`. Bug fixed:
`calendar_update` no longer corrupts long folded property values
(RFC 5545 §3.1 line unfolding now applied). Configuration: new
`COURIER_CONFIG_DIR` env var + `--config-dir` CLI flag.

Issues closed: #38, #39, #40 (Phase 1), #45.

⚠️ **`contact_lookup` / `contact_search` ship pure spec-based** (RFC 9610
+ RFC 9553) — mocked tests against `_RFC9553_CARD` fixture pass, but
Fastmail's actual ContactCard response shape has not been empirically
verified against a live account. Defensive `.get()` parser means worst
case is empty fields, not crashes. Report shape mismatches; the parser
is easy to patch.

### Added

- **`email_search(mailbox=...)`** — new optional parameter that restricts
  search to a specific folder. Accepts a mailbox ID, leaf name
  (e.g. `"auto-filed"`), or path (e.g. `"Inbox/auto-filed"`). Resolution
  delegates to `_resolve_mailbox` — the same logic used by `email_move`.

  ```jsonc
  {"name": "email_search",
   "arguments": {"mailbox": "auto-filed", "limit": 50}}
  ```

  Use `email_mailboxes` to discover available IDs and paths. Without
  `mailbox`, behavior is unchanged — search spans all folders.

- **`email_drafts(limit, body_mode)`** — new tool that returns exactly the
  items currently in the Drafts role mailbox. Resolves by JMAP `role`
  (not by hardcoded ID), so it works across Fastmail accounts and follows
  the mailbox if its ID changes. Empty drafts returns `[]`, not an error.

  ```jsonc
  {"name": "email_drafts",
   "arguments": {"limit": 50, "body_mode": "snippet"}}
  ```

  Each returned `Draft` extends `Email` with three fields:
  - `created_at` — JMAP `receivedAt`; for locally-composed drafts this
    is the first-saved time. Use `now - created_at` to flag stale drafts.
  - `last_modified_at` — currently equals `created_at`; JMAP does not
    surface a per-Email modification timestamp. When/if Fastmail exposes
    this, the field will be populated independently.
  - `has_been_sent` — always `false`. Explicit so downstream tooling
    doesn't need to re-check mailbox membership.

  Library-mode `JMAPClient.list_drafts(limit)` is the same primitive.

- **`contact_lookup(address)`** — look up a single contact in the Fastmail
  address book by exact email address. Returns
  `{"found": true, "name": "...", "organization": "...", ...}` on hit,
  or `{"found": false, "address": "..."}` when unknown. Unknown senders
  are NORMAL and never raise. Uses JMAP `ContactCard/query` with the
  `email` filter (RFC 9610 §3.2.2).

  ```jsonc
  {"name": "contact_lookup",
   "arguments": {"address": "sender@example.com"}}
  ```

- **`contact_search(query, limit=20)`** — free-text address-book search.
  Matches across name, emails, phones, organizations, and addresses
  via the JMAP `text` filter. Returns a list of contact summaries
  sorted by surname; empty result returns `[]`.

  ```jsonc
  {"name": "contact_search",
   "arguments": {"query": "Acme", "limit": 10}}
  ```

- **`Contact` dataclass** + **`JMAPClient.lookup_contact()` /
  `search_contacts()`** — the library-side primitives behind the two
  MCP tools. Contact is the flat, context-window-optimized counterpart
  to Email/Event; `from_jmap()` is intentionally tolerant of partial
  JSContact (RFC 9553) cards.

- **`JMAPSession.contacts_account_id`** + **`_call(extra_using=...)`** —
  session now discovers the contacts accountId from `primaryAccounts`
  at connect time, and `_call()` accepts extra capability URIs so
  individual methods can opt into `urn:ietf:params:jmap:contacts`
  (and future capabilities) without bloating the default `using` list
  on every request.

### Fixed

- **`calendar_update` no longer corrupts long property values.** Closes
  #45. The walk that rewrites VEVENT property lines now unfolds RFC 5545
  §3.1 line continuations first, so a long folded `SUMMARY` /
  `LOCATION` / `DESCRIPTION` is replaced as a single logical line. The
  previous behavior matched only the first physical line of a folded
  property and left the continuation orphaned — when the CalDAV server
  unfolded the result, you got `new_value + leftover_tail_of_old_value`,
  and a second update with the same value compounded the corruption.
  After the fix, repeated updates with the same value converge (idempotent).
  The latent partner bug in `attendees=` (folded ATTENDEE drop leaving
  an orphan continuation) is also fixed by the same unfold step.

### Why this exists

Folder-scoped search, an authoritative Drafts listing, and contact
lookup/search closed the last daily-path gaps that forced operators to
leave Courier for "what's in this folder / are these actually drafts /
who is this sender?". Phase 2 (cross-reference against an external
contacts directory) stays out of Courier. Original production notes:
[docs/HISTORY.md](docs/HISTORY.md#060--folder-search-drafts-truth-contacts).

## [0.5.5] — 2026-04-29

Atomic archive + label. Closes #35 (silent label loss on archive).

### Added

- **`email_archive(email_ids, labels=...)`** — both the library `Client`
  and the MCP `email_archive` tool now accept an optional `labels`
  argument. When set, the archive and the label memberships are applied
  in a single `Email/set` patch, so the label survives the archive's
  otherwise-destructive move semantics. Backward compatible — without
  `labels`, behavior is unchanged.

  Library:
  ```python
  client.email_archive(email_ids, labels=["auto-filed"])
  ```

  MCP:
  ```jsonc
  {"name": "email_archive",
   "arguments": {"email_ids": [...], "labels": ["auto-filed"]}}
  ```

### Why this exists

A "label, then archive" sequence was silently losing the label.
`email_archive` calls `JMAPClient.move_emails`, which patches every
non-target `mailboxIds/<old>: null` — so any user-label mailbox added
just before archive was being nulled out by the archive step.
Surfaced by an external triage script where archived messages were
expected to carry the `auto-filed` label and never did.

The atomic `labels=` parameter is the fix; existing callers can
also work around the bug by reversing the order (archive first, then
`email_label`, since `email_label` is non-destructive).

## [0.5.4] — 2026-04-28

Library mode — Courier now ships a synchronous Python API alongside the
existing CLI and MCP surfaces. Unblocks an external triage script
(every 15 minutes) so it can read, tag, and archive without shelling
out to the CLI or running an MCP server.

### Added

- **`courier.Client`** — synchronous Python client. Reads
  `~/.config/courier/config.json` automatically, shares the
  watermark DB at `~/.config/courier/courier.db` with the MCP
  server, and reuses the underlying async `JMAPClient` via a
  private event loop (single-threaded; httpx connection persists
  across calls).
- **`courier.Email`** — flat library-mode dataclass distinct from
  the internal `jmap.Email` MCP shape. Fields: `id`, `thread_id`,
  `from_address`, `subject`, `body_snippet` (first 500 chars),
  `received_at`, `is_read`, `labels` (resolved mailbox names),
  `has_ics`, `classification`, `confidence`. The two classification
  fields are always `"unknown"` / `0.0` — the triage consumer runs
  its own YAML rules engine, so spending cycles on Courier's
  classifier here would be wasted work.
- **Methods on `Client`** (sync):
  - `status()` — health check, returns
    `{"jmap_connected", "caldav_connected", "account"}`. Never
    raises; `caldav_connected` is a configured-only check (does the
    account have an `app_password` set) since the library doesn't
    make CalDAV calls.
  - `email_inbox(limit=50)` — current inbox, newest first.
  - `email_new(limit=50)` — inbox emails since last call,
    advancing the watermark on the way out (shares state with the
    MCP `email_new` tool).
  - `email_sent_since(after, limit=200)` — Sent-folder messages
    after an ISO-8601 timestamp.
  - `email_label(email_ids, labels, add=True)` — add or remove
    mailbox memberships (Fastmail's user labels are mailboxes via
    JMAP). Mirrors the MCP `email_label` tool's semantics.
  - `email_archive(email_ids)` — move to Archive (batch).
  - `email_mark_read(email_ids)` — set `$seen` (batch).
  - `close()` / context-manager support — releases the JMAP HTTP
    client, the event loop, and the SQLite connection. Idempotent;
    post-close calls raise `RuntimeError`.
- **`tests/test_client.py`** — 23 unit tests covering email
  conversion, account resolution, status surface, watermark
  advance/filter behavior, mutation pass-through, and lifecycle.

### Import paths

```python
from courier import Client, Email       # preferred
from courier.client import Client       # also fine
```

### Non-goals (deliberately out of scope)

CalDAV operations, send/draft/forward, contact search, multi-account
in a single `Client`. The library-mode surface is exactly what the
triage system uses today — extending it is straightforward when a
real consumer asks.

### Errors

All read/mutation methods raise on failure — no error dicts. Only
`status()` swallows exceptions into `False` flags (that's its job).

## [0.5.3] — 2026-04-28

Client-LLM guidance + saturation signal + release automation. Three
small wins shipped together: the MCP manifest now teaches fresh
clients how Courier is meant to be used, `email_inbox` no longer
hides truncation, and tagged releases publish to PyPI automatically.

### Added

- **`Server(instructions=...)`** — Courier's MCP server now ships its
  design principles (triage-first, `email_new` for recurring checks,
  `email_read` for deep-read, `email_sent_since` for sent cross-ref,
  HTML body support, calendar CRUD, RSVP semantics) in the MCP
  manifest. Fresh clients pick this up without per-deployment config.
  (Closes #28.)
- **`email_inbox` `_meta` block** — every `email_inbox` response now
  carries `_meta = {returned, limit, saturated, oldest_date}`.
  `_meta.saturated` is `True` when the result hit the limit; the
  caller can page back via `email_search(before=oldest_date)` or
  re-query with a higher limit. Backward-compatible — the bucket keys
  (`urgent`, `needs_reply`, `actionable`, `fyi`, `bulk`) are
  unchanged. The saturation signal is computed against the raw
  JMAP-returned list, not after `unread_only` filtering, so it
  correctly reflects JMAP-level truncation regardless of filter.
- **`email_inbox` default limit raised 50 → 100.** Snippet-mode
  bodies keep payload small; doubling the default cuts the
  saturation-hit rate without growing typical responses meaningfully.
  (Closes #31.)
- **PyPI release workflow** — pushing a `v*` tag now builds and
  publishes to PyPI via Trusted Publishing (OIDC, no long-lived
  token). Replaces the manual `python -m build && twine upload`
  flow. One-time PyPI-side configuration of the Trusted Publisher
  required to enable; see commit message for the URL.

### Changed

- `calendar_update` tool description: dropped the stale
  "per-occurrence editing is v0.5.2 scope" note — that work is now
  planned for v0.6.

### Fixed

- `tests/e2e/conftest.py` `pytest_collection_modifyitems` was
  scoping its skip marker too broadly — it received the full session
  item list (not just items under `tests/e2e/`) and indiscriminately
  skipped every collected test. A bare `pytest` from the project
  root now correctly runs the unit suite and skips only the e2e
  tree. (Backported from the v0.5.4 work-branch where it was first
  caught.)

### Deferred to v0.6

- Per-occurrence recurrence editing (RECURRENCE-ID overrides).
  Originally scoped for v0.5.3; needs its own design doc covering
  CalDAV PUT of master VCALENDAR with override VEVENTs, EXDATE for
  delete-one, and interaction with iTIP REPLY for occurrence-specific
  RSVPs.

## [0.5.2.1] — 2026-04-22

Phase C.2 — Courier now sends iTIP REPLY emails to organizers when an
attendee RSVPs, closing the half-complete-RSVP gap documented in v0.5.1.
Fast-tracked so `calendar_rsvp` calls actually reach the organizer's
calendar.

### Added

- **`_rsvp_with_notification` orchestrator** in `server.py` — combines the
  existing `CalDAVClient.rsvp` PARTSTAT update with a Courier-built iTIP
  REPLY email to the organizer. The `calendar_rsvp` MCP tool now calls
  through this orchestrator.
- **`notify_organizer: bool = True`** parameter on `calendar_rsvp`. Opt
  out per-call when you only want to update the local calendar
  (rare — useful for backfilling PARTSTAT on historical events).
- **Pure helpers on `CalDAVClient`:**
  - `_build_itip_reply(source_ical, attendee_email, partstat, now_iso?)` —
    builds a proper RFC 5546 REPLY VCALENDAR with `METHOD:REPLY`,
    exactly one ATTENDEE line (the responder's), correct SEQUENCE.
  - `_extract_organizer_email(ical)` — handles bare and param-laden
    `ORGANIZER:mailto:…` / `ORGANIZER;CN=…:mailto:…`.
  - `_extract_event_summary(ical)` — first SUMMARY line.
- **E2E regression test** (`tests/e2e/test_itip_reply_probe.py`) flipped
  from "asserts no REPLY" → "asserts REPLY received." Live-green
  against Fastmail in 84s.

### Behavior

After `calendar_rsvp(event_uid, "accepted")` now:
1. Local calendar PARTSTAT updates (unchanged from v0.4.0).
2. A new email to the organizer lands in Sent, subject prefixed
   "Accepted:" (or "Tentative:" / "Declined:"), with a
   `text/calendar; method=REPLY; charset=utf-8` attachment carrying
   the REPLY VCALENDAR.
3. Organizer's mail client / calendar auto-processes the attachment
   and updates their view of who's coming.

### Error semantics

If the PARTSTAT update succeeds but the notification email fails
(upload blob / send_email errors), the overall RSVP is still
"successful" — the local calendar is authoritative. The returned
dict carries `notify_status: "failed: <exc>"` so the caller can
decide to retry manually.

If the event has no `ORGANIZER` (self-created events), `notify_status`
is `"skipped: event has no ORGANIZER"` — silently correct, no error.

### Scope note

Bumped from v0.5.3 to a v0.5.2.1 dot-dot to expedite this fix.
Remaining v0.5.3 items (per-occurrence recurrence,
MCP `Server(instructions=...)` #28, `email_inbox` saturation signal
#31) unchanged.

## [0.5.2] — 2026-04-22

HTML email body support. Closes [#12](https://github.com/iamdadzilla/courier/issues/12).

All four write tools (`email_send`, `email_reply`, `email_forward`,
`email_draft`) now accept a `content_type` parameter. `"text/plain"` (default)
is byte-identical to v0.5.1 behavior — no breaking changes. `"text/html"`
sends `multipart/alternative` with an auto-generated plain-text fallback so
every receiver client renders correctly.

### Added

- **`content_type` parameter** on all four write MCP tools + their CLI
  siblings (`courier forward --html`, `courier reply --html`). Accepts
  `"text/plain"` (default) or `"text/html"`; anything else raises
  `ValueError`.
- **`JMAPClient._strip_to_text(html) -> str`** — pure, zero-dep HTML-to-plain
  converter used to auto-generate the plain-text twin for
  `multipart/alternative`. Handles paragraph breaks, `<br>`, lists,
  anchors (link URL preserved in parens), and HTML entities via
  `html.unescape`.
- **HTML-aware reply quoting.** When `include_quote=True` + `content_type="text/html"`,
  the quoted-original block renders as `<blockquote><pre>…</pre></blockquote>`
  with HTML-escaped body_text. Injection-safe: `<script>` tags from the
  original are escaped before inclusion.
- Unit tests: 22 new cases covering the stripper, `_build_email_body` wire
  format, content_type validation, and reply-quote HTML shape.
- E2E tests: HTML round-trip against live Fastmail (send → fetch → verify
  plain fallback contains marker + stripped anchor URL + list items);
  plain-text default regression guard.

### Non-goals for this release

- **Per-occurrence recurrence editing** (RECURRENCE-ID overrides) — deferred to v0.5.3.
- **Phase C.2 iTIP REPLY generator** — deferred to v0.5.3.
- **MCP `Server(instructions=...)` + per-tool description audit** ([#28](https://github.com/iamdadzilla/courier/issues/28)) — deferred to v0.5.3.
- **`match_sender` shorthand** for `content_type` — explicit only in v0.5.2; inferring from the original's Content-Type is future work.

### Design note

`email_inbox` is a triage surface; the HTML body support is for the
**write** path specifically. The 200-char snippet default introduced in
v0.5.1 continues to bound `email_inbox` payloads regardless of what
content_type the senders used.

## [0.5.1] — 2026-04-22

Emergency dot release. Fixes a silent-failure mode in `email_inbox` where
HTML-heavy inboxes overflowed the inline-read budget and a sweep was
reduced to visibility on the first 1–2 emails. Original notes:
[docs/HISTORY.md](docs/HISTORY.md#051--inbox-overflow).

### Changed

- **`email_inbox` default body is now a 200-char snippet**, down from the
  previous 500-char truncation. `Email.summary()`'s `max_body` default also
  drops 500 → 200. Payload for a 50-email inbox falls from ~47 KB to ~35 KB
  in the measured sample — enough headroom to handle HTML-heavy days without
  tripping Cowork's persist-to-file behavior.

### Added

- **`email_inbox(body_mode="snippet" | "none")`** — new MCP parameter.
  `snippet` (default) keeps the 200-char body; `none` omits body entirely
  for the smallest possible payload (~50% of the v0.5.0 default). Useful
  when sender + subject + triage_reason are enough to drive the next step.
- `Email.summary(include_body=False)` at the Python layer — what the new
  `body_mode="none"` MCP path calls through to.
- E2E regression probe (`tests/e2e/test_inbox_snippet_v051.py`) that
  asserts the 50-email snippet payload stays under 40 KB. Fails loudly if
  a future change regresses the size.

### Philosophy

`email_inbox` is a **triage surface**, not a full-read surface. Full bodies
are the job of `email_read(email_id)`. Default shrunk accordingly.

## [0.5.0] — 2026-04-21

Full-surface CalDAV. Courier covers day-to-day calendar work without a
second calendar MCP. Ships PRs A + B + C + D of the v0.5 plan. Original
nickname/notes: [docs/HISTORY.md](docs/HISTORY.md#050--calendar-surface).

### Added

- **`calendar_update(event_uid, summary=?, start=?, end=?, location=?, description=?, attendees=?, show_as=?)`** —
  update any subset of fields on an existing event. Bare-date strings on
  `start`/`end` switch to VALUE=DATE (all-day); datetimes emit UTC Z form.
  Recurring events emit a `UserWarning` and the master is updated (per-occurrence
  editing is v0.5.2 scope). Guards against iCal injection (rejects CRLF in string
  fields) and mixed DTSTART/DTEND timing.
- **`calendar_delete(event_uid)`** — delete by UID. MCP-level failure is loud
  (`ValueError` on unknown UID); the underlying `CalDAVClient.delete_event`
  returns `False` for callers that want graceful semantics.
- **`calendar_move(event_uid, target_calendar)`** — move an event between
  calendars on the primary account. Non-atomic under the hood (CalDAV has no
  MOVE verb); delete-then-save with rollback. Save-first would hit Fastmail's
  cross-calendar UID-uniqueness check and 403.
- **`courier roadmap [--output PATH]`** CLI verb — renders the feature roadmap
  from `CHANGELOG.md` + `docs/roadmap-planned.yaml` + `server.py` TOOLS +
  `pyproject.toml`. Pure Python, no network.
- **`docs/roadmap-planned.yaml`** — new editorial source for planned rows
  and release themes. Shipped rows still come from `CHANGELOG.md`.
- **`.github/workflows/roadmap.yml`** — auto-regenerates `docs/ROADMAP.md`
  on push-to-main whose paths touch CHANGELOG, server.py, the yaml, or
  pyproject. Writes and commits back with `[skip ci]`; bot-actor guard prevents
  recursion.
- **`scripts/launchd/` + install/uninstall scripts** — per-machine bridge that
  polls the repo every 15 minutes and copies `docs/ROADMAP.md` to a local
  path. Relocated to `examples/macos/` in 0.9.0 (maintainer/example only).
- CLI verbs for each new tool: `courier update`, `courier delete`, `courier
  move-event`, `courier roadmap`.

### Probed (no code change — captured as regression signal)

- **Fastmail CalDAV does NOT auto-send iTIP REPLY** on PARTSTAT change. Verified
  by `tests/e2e/test_itip_reply_probe.py` — `calendar_rsvp` updates the calendar
  only; the organizer is not notified. Phase C.2 (Courier-built REPLY generator)
  is deferred to v0.5.2. `rsvp()` docstring and the `calendar_rsvp` MCP tool
  description now surface this limitation to agents. If Fastmail ever starts
  auto-sending, the regression test flips and Phase C.2 becomes removable.

### Changed

- `CalDAVClient.delete_event` refactored onto a shared `_find_event_by_uid`
  helper — reused by `update_event`, `move_event`, and the existing `rsvp`.

### Scope notes

- Per-occurrence recurrence editing (`RECURRENCE-ID` overrides) is an explicit
  non-goal for v0.5 — deferred to v0.5.2. Recurring events still update the
  master only, with a warning.
- Delegate calendars remain read-only. Cross-account writes (e.g., `calendar_move`
  to a delegate calendar) are a legitimate future feature but require the
  delegate app-password scope to cover writes — out of v0.5.
- Phase C.2 (iTIP REPLY generator) and HTML email body support (v0.5.1) are the
  two known leftovers from this release arc, both tracked in `docs/roadmap-planned.yaml`.

## [0.4.1] — 2026-04-19

Closes PR C of the v0.4 plan: cross-account free/busy (two or more
configured calendars). No breaking changes; `delegate_accounts` is
optional and pre-v0.4.1 configs load unchanged.

### Added
- **`calendar_free_both(accounts, start, end, slot_minutes, working_hours, working_days)`**
  — MCP tool that unions busy intervals across two or more configured
  calendars and returns slots free on all of them. Honors RFC 5545
  TRANSP (transparent events don't block) and skips all-day events.
  Scales to N accounts; primary + any number of delegates.
- **`delegate_accounts: list[AccountConfig]`** on `CourierConfig` —
  read-only calendar accounts scoped to free/busy queries. Each delegate
  carries its own CalDAV app password; no JMAP token required.
- **`courier add-delegate`** CLI verb — interactive prompt to register
  a delegate calendar account. Appends to `delegate_accounts` in
  `~/.config/courier/config.json`.
- **`courier free-both <email1> <email2> …`** CLI verb — cross-account
  free-slot report on the command line. Supports `--start`, `--end`,
  `--slot`, `--all-hours`, `--start-hour`, `--end-hour`.
- **`CalDAVClient.free_busy_multi(clients, …)`** static method —
  programmatic entry point; takes a list of CalDAV clients and a time
  range, returns unioned free slots.
- **Pure helpers `_free_slots_from_event_lists` and `_compute_free_slots`**
  on `CalDAVClient` — the merge logic factored out for unit-testability
  without network. Also used internally by single-account `free_busy`
  (one fewer copy of the gap/constraint algorithm).

### Changed
- **`free_busy` refactored to delegate to `_free_slots_from_event_lists`.**
  Behavior preserved — same unit tests pass unchanged.

### Tests
- 8 new unit tests in `tests/test_cal_v04.py` covering the merge logic:
  unions non-overlapping and overlapping busy from multiple accounts,
  respects `slot_minutes` threshold, honors working-hours + working-days
  constraints, skips transparent + all-day events.
- 6 new unit tests in `tests/test_config.py` for delegate persistence:
  default empty, round-trip, pre-v0.4.1 backward-compat, multiple delegates.
- 2 new unit tests in `tests/test_cli.py` covering `add-delegate`
  append semantics.
- 2 new E2E tests in `tests/e2e/test_calendar_v041.py`, gated on
  `COURIER_DELEGATE_CONFIGURED=1`, that verify live multi-account
  free/busy without writing to the delegate's calendar.

## [0.4.0] — 2026-04-19

The "Agent-Shape Depth" release — four new tools that collapse the most
common multi-call patterns into first-class MCP primitives, plus one
long-standing send-path bug fix. The morning sweep drops from ~8 tool
calls to ~3. Ships PRs A + B of the v0.4 plan; `calendar_free_both`
(cross-account free/busy) remains in the v0.4.1 backlog pending delegate
credentials.

### Added
- **`email_sent_since(after, limit)`** — dedicated sent-mail primitive
  that queries the Sent mailbox directly via JMAP. Replaces the brittle
  `email_search(from=me, after=...)` chain the sweep skill used — the
  old pattern did a full-text search across indexed received mail and
  frequently missed recent sends.
- **`email_thread_digest(thread_id, max_tokens)`** — compact,
  quote-stripped thread payload trimmed to a token budget. Strips three
  quote patterns: Outlook `-----Original Message-----`, Gmail "On
  &lt;date&gt;, &lt;sender&gt; wrote:" attributions, and bare trailing
  `>`-prefixed blocks. Returns `truncated=True` when the thread exceeds
  the budget.
- **`email_forward(email_id, to, body, include_original=True, send=False)`**
  — the missing write verb. Downloads the original's raw RFC 5322 MIME
  via `Email.blobId` (RFC 8621 §4.1.1) and re-attaches it as a
  `message/rfc822` `.eml`. Draft by default, matching `email_reply`
  semantics.
- **`calendar_rsvp(event_uid, response)`** — respond to an invite with
  `accepted` / `tentative` / `declined`. Updates `PARTSTAT` on the
  `ATTENDEE` line matching this account's email. Closes the loop
  started by v0.2's `has_calendar_invite` detection.
- **`Email.blob_id`** — new field on the dataclass exposing the
  raw-MIME reference so callers don't need a second `Email/get`.
- CLI verbs for every new tool: `courier sent`, `courier digest`,
  `courier forward`, `courier rsvp`.

### Fixed
- **`send_email` was stranding every submitted draft in Drafts** with
  `$draft` keyword intact. Fastmail's webmail sets
  `onSuccessUpdateEmail` on `EmailSubmission/set` so the draft
  atomically moves into Sent and loses `$draft` — we weren't. Every
  Courier-originated email (via `email_send`, `email_reply`,
  `email_forward`) had been silently leaking into Drafts since v0.2.
  Exposed by `email_sent_since`: the new tool correctly listed the
  Sent mailbox, and expected Courier-originated messages to appear
  there. They didn't, because they weren't actually in Sent. Fix per
  RFC 8621 §7.3: atomic — if submission fails the Email is untouched.

### Changed
- **`test_cleanup` default prefix widened** from `[courier-e2e` to
  `[courier-` — now sweeps ad-hoc probe artifacts (`[courier-probe*]`)
  alongside fixture leaks. All existing E2E test subjects already
  start `[courier-e2e` which is a substring of the new default, so no
  test breakage.

### Scope notes
- Recurring-event RSVP updates the master only; per-occurrence RSVP
  and iTIP `REPLY` generation are v0.5 scope.
- `email_forward` does not unfold RFC 5545 §3.1 long-line
  continuations in attendee lines. Fails loudly if encountered — no
  silent partial unfold.

## [0.3.3] — 2026-04-17

### Added
- **`show_as` parameter on `calendar_create`** — mark events as "busy" (default)
  or "free" per RFC 5545 §3.8.2.7 (the `TRANSP` property). Use `show_as="free"`
  for events that should appear on the calendar but leave the slot available
  in free/busy queries — e.g. a colleague's session you're monitoring, an
  informational hold, or a travel day that doesn't truly block your schedule.
  Honored by Fastmail web, Apple Calendar, and every RFC-compliant CalDAV
  client.
- **`Event.show_as`** — new field on the event dataclass, populated from the
  `TRANSP` property on read. Surfaced in `summary_dict()` when non-default.

### Fixed
- `CalDAVClient.free_busy` was counting every non-all-day event as busy,
  ignoring `TRANSP:TRANSPARENT`. Transparent events now correctly leave
  their slot available in free/busy queries — matching what Fastmail web
  and Apple Calendar already show and what RFC 5545 §3.8.2.7 requires.

## [0.3.2] — 2026-04-17

### Changed
- **PyPI package renamed from `courier-mcp` to `ai-courier`** ahead of first
  public PyPI release. Avoids collision with the unrelated `@trycourier/courier-mcp`
  (Courier Inc.'s notification-API MCP server on npm) and positions the name
  for cross-provider ambition — future Gmail / Exchange / Apple bindings
  stay inside the same package rather than being stuck with a Fastmail-
  flavored name.
- Install changes from `pip install courier-mcp` → `pip install ai-courier`.
- Everything else unchanged: repo stays `iamdadzilla/courier`, CLI verb
  stays `courier`, MCP server command stays `courier-mcp`, project and
  brand stay "Courier". Only the PyPI distribution name moves.

## [0.3.1] — 2026-04-17

### Added
- **`courier test-cleanup`** — sweep stray `[courier-e2e*]` test artifacts
  from all mailboxes to Trash. Idempotent; filters out already-trashed
  matches. Addresses the fixture-teardown orphan problem surfaced after
  the first live Fastmail-MCP-free sweep.

## [0.3.0] — 2026-04-17

### Added
- **Folder filing** — `email_mailboxes` lists folders/labels with paths;
  `email_move(ids, to)` moves to a mailbox by ID, name, or path
  (`"Clients/Acme"`); `email_label(ids, labels, add)` adds/removes
  mailbox memberships without touching other memberships.
- **Threaded reply** — `email_reply(email_id, body, send, include_quote)`
  composes a proper reply (In-Reply-To, References, `Re:` prefix,
  Reply-To-or-From To: resolution); creates a draft by default.
- **E2E test suite** — `tests/e2e/`, opt-in via `COURIER_LIVE_TESTS=1`,
  self-cleaning via a `Courier/Tests` mailbox and `Courier Tests`
  calendar. New `courier test-setup` CLI command creates the sandbox.
- CLI verbs: `courier mailboxes`, `courier move`, `courier label`,
  `courier reply`, `courier test-setup`.
- `Email.message_id` and `Email.reply_to_addrs` — extracted from JMAP.

### Fixed
- `_normalize_utcdate` silently passed non-UTC offsets through, so
  `datetime.now(tz=UTC).isoformat()` output returned empty search
  results with no error. Now validates via `datetime.fromisoformat`
  and rejects non-UTC offsets with `ValueError`.
- `create_draft` sent `inReplyTo` as a string, but RFC 8621 §4.1.3.1
  types it as `String[]`. Fastmail rejected threaded draft creates.
  Now wrapped in a list; parsing normalizes list-or-string-or-None
  back to the existing `Email.in_reply_to: str | None` contract.
- `pyproject.toml` now sets `asyncio_default_test_loop_scope = "session"`
  so function-scoped tests share the session-scoped fixtures' event loop.

### Changed
- `__version__` corrected to `0.3.0` (was stale at `0.1.0` through v0.2).

### Migration
Agents using Courier can now retire Fastmail MCP entirely — all
previous filing and threaded-reply operations now have Courier
equivalents. See `docs/superpowers/specs/2026-04-17-courier-v0.3-design.md`
for the full mapping.

## [0.2.0] — 2026-04-16

### Added
- **Attachment support**
  - `Attachment` dataclass + `Email.attachments` list, populated from
    JMAP `bodyStructure` walk.
  - `JMAPClient.download_blob()` and `upload_blob()` using the session's
    `downloadUrl` / `uploadUrl` templates (RFC 8620 §6.2).
  - `create_draft()` / `send_email()` accept attachments — `send_email`
    takes `attachment_paths` and handles upload.
  - MCP tools `email_attachments` (list) and `email_attachment_save`
    (download to local path). `email_send` gains optional `attachment_paths`.
  - CLI `courier attachments <email_id>` and `courier download <email_id> <dest>`.
  - `courier read` now shows attachment list in the header.

- **Calendar invite MIME detection**
  - `Email.has_calendar_invite` populated by walking `bodyStructure` for
    `text/calendar` parts.
  - New triage guard `requires_calendar_invite`.
  - Default rule `calendar-invite-mime` (actionable, confidence 0.95).

- **Calendar event deduplication** across calendars via `(uid, recurrence_id)`.

- **All-day event support** in `create_event` + `calendar_create` MCP tool.
  All-day events emit `VALUE=DATE` per RFC 5545 §3.6.1.

### Changed
- `free_busy` gains `working_hours` and `working_days` parameters; gaps are
  split at day boundaries and trimmed to the working window when set.
- `courier free` defaults to Mon–Fri 09:00–17:00 local; flags `--all-hours`,
  `--start-hour`, `--end-hour` added.
- `courier free` CLI shows end date when a slot crosses midnight (previously
  displayed only the end time, which hid the date and looked wrong).

### Fixed
- `free_busy` previously reported multi-day 24/7 gaps (e.g. a 77-hour
  Friday-evening-through-Monday-morning slot) when there were no meetings
  over a weekend. These are now properly constrained and split by day.

## [0.1.0] — 2026-04-13

- Initial release. JMAP email client, CalDAV calendar client, rule-based
  triage, MCP server, CLI. Fastmail-only.

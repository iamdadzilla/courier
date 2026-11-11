# Courier public-readiness audit — 0.9.0 status

**0.9.0 follow-up (2026-09-11):** this file is the maintainer audit from
0.8.5 (`main` @ `9718fc9`). Courier 0.9.0 implements the Fastmail-first
Alpha **must-fixes** called out below: trust levels (#66), README honesty
(Fastmail-only + not trycourier.com), setup timezone + merge, SECURITY /
threat model / CONTRIBUTING, office-ops relocation, CHANGELOG hygiene.
v0.10 first-run UX and Gmail/iCloud/Exchange remain out of scope. The
original audit text is unchanged.

---

# Original audit (0.8.5)

**Date:** 2026-09-11
**Scope:** `iamdadzilla/courier` at 0.8.5 (`main` @ `9718fc9`). Investigation only — no product or runtime changes.
**Audience:** maintainer (Jim / Harness Intelligence), deciding whether this is ready for a general public open-source release.

---

## Verdict: **Not ready**

Courier is a real, well-engineered Fastmail peer client. The JMAP/CalDAV core, MCP tool surface, CLI, and unit-test suite are not a pile of office scripts. They are closer to an opinionated Fastmail-first OSS product than a private inbox wrapper.

It is still **not ready for a general public release**. The project's own roadmap already says so: v0.9 is trust levels (#66), v0.10 is first-run / non-technical users, and v1.0 is "public announcement." Shipping 0.8.5 as "an open JMAP/CalDAV client anyone can install" would over-promise on provider generality and under-deliver on agent-safety gates that the office currently keeps in prompts, not code.

A useful split:

| Lens | Assessment |
|------|------------|
| **Opinionated Fastmail-first OSS** | Almost. Runtime is mostly clean of private addresses. Docs, defaults, ops scripts, and the trust model still read as one office's mailroom. |
| **Generic public JMAP/CalDAV client** | Not ready. Fastmail is the product, not a default. A cold install on another provider fails at `courier setup`. |
| **Private office tool** | Still true of voice, launchd/vault glue, default timezone, and the unreleased `courier watch` cutover notes. **Not** true of triage overrides or hardcoded office mailboxes — those are already generic. |

`pyproject.toml` already classifies the package as `Development Status :: 3 - Alpha`. Treat that as accurate, not modest.

---

## What is already a real product

These are **not** one-offs, and they should survive a public cut:

- A complete-enough JMAP client (RFC 8620/8621) plus CalDAV, with agent-shaped `Email` / `Event` / `Contact` summaries.
- ~38 MCP tools covering read/triage/write for mail, calendar, and contacts (`src/courier/server.py` `TOOLS`).
- Batch archive/trash/label/move; watermarked `email_new`; identity-aware send (`from` + `Identity/get`).
- YAML triage with empty default `sender_overrides` and documented user-merge semantics (`src/courier/default_rules.yaml`).
- Config mode `0600` (0.8.5), `mcp>=1.28,<2` pin, MIT license, PyPI Trusted Publishing, CI on 3.11/3.12.
- Unit tests use `example.com` factories (`tests/conftest.py`). Live E2E is opt-in and sandboxed (`Courier/Tests`, `Courier Tests`).
- The library (`src/courier/client.py`) is intentionally narrow: read + label + archive + mark-read. No send. That is the right public default for an in-process consumer.

The remaining work is packaging, honesty, and gates — not a rewrite.

---

## 1. Internal / office-specific coupling

### Runtime: cleaner than the mythology suggests

**No hardcoded office addresses or domains in product code.** Searches for `hi-team.net`, `harnessintelligence`, `Guardian`, `Deep Thought`, `Lane`, and `Mad Men` as identifiers find author/security metadata and a Joan/Don metaphor — not triage rules, mailbox names, or send allowlists.

| Finding | Where | Severity for public |
|---------|--------|---------------------|
| Author `Jim Perry <jim@hi-team.net>` | `pyproject.toml` L12–14 | Fine as publisher metadata |
| Copyright `Jim Perry / Harness Intelligence` | `LICENSE` | Fine if HI remains the steward |
| Security contact `security@harnessintelligence.com` | `SECURITY.md` L4 | Fine; keep it if that inbox is monitored |
| Default timezone `America/Chicago` | `src/courier/config.py` L47; `src/courier/cal.py` L93–94; `config.example.json` L9 | **Must-fix.** `courier setup` never asks. Every cold install emits CT calendar times. |
| Setup always writes `account_id="fastmail"` / `provider="fastmail"` | `src/courier/cli.py` L42–103 | Fastmail-first (acceptable if advertised). Re-running setup **replaces** the whole `CourierConfig` and would drop `delegate_accounts`. |
| Vault wikilinks welcomed in contact notes | `src/courier/server.py` L1176–1178; `src/courier/jmap.py` L1360 | Office voice in the public tool schema |
| Joan/Don comments | `src/courier/jmap.py` L1147; `tests/test_server_v06.py` L400; `tests/test_server_v07.py` L1–6 | Harmless but private-mythology |
| Test fixture first names `linda`, `Jim`, `pat-lee` | `tests/test_config.py` L205–215; `tests/test_cli.py` L61–78; `tests/test_server_v07.py` L336, L382 | Low; still office-shaped |

**Not found in this repo:** Guardian, Deep Thought, Lane as agent/product names; `hi-team.net` / `harnessintelligence.com` as runtime domains; any default `sender_overrides` for office VIPs.

### Docs, changelog, and ops: still a private office repo

This is where the one-off work lives.

| Finding | Where |
|---------|--------|
| Joan/Don (Mad Men) as the capability narrative | `CHANGELOG.md` L184–190, L213–214, L320–346 |
| Vault incident path `Tech/Courier/incident-2026-04-22-inbox-overflow.md` | `CHANGELOG.md` L620 |
| Obsidian vault sync `Tech/Courier/courier-roadmap.md` | `CLAUDE.md` L74–75; `src/courier/roadmap.py` L9, L132; `scripts/launchd/net.jperry.courier-roadmap-sync.plist.template`; `scripts/install-roadmap-sync.sh`; `scripts/uninstall-roadmap-sync.sh` |
| Generated banner `~/Repos/courier` + launchd Roomba joke | `src/courier/roadmap.py` L132–139 → `docs/ROADMAP.md` L1 |
| Reverse-DNS `net.jperry.*` launchd labels | `scripts/launchd/net.jperry.courier-watch.plist.template` L40; roadmap-sync template L22 |
| Cutover notes for "the responder's 10-minute poll cron" | `CHANGELOG.md` Unreleased L28–34; watch plist template L33–35 |
| Example handler `/Users/you/Repos/responder/respond.sh` | watch plist template L21 |
| Cowork / Claude Code / Fantastical / Chronos as assumed environment | `CHANGELOG.md` L124, L629–630; `src/courier/server.py` L323, L813; `docs/roadmap-planned.yaml` L36–39 |
| `client.py` docstring: "primarily an external triage script that runs every 15 minutes" | `src/courier/client.py` L3–7, L32–34 |
| `CLAUDE.md` Knowledge-vault + launchd conventions | repo root `CLAUDE.md` |

`CHANGELOG.md` is the worst leak: it is a production diary (2026-05-14 06:46 CT sweep, "Jim asked deal with the 32 items in auto-filed," Acme cadence reply). That is gold internally and a liability on a public GitHub page.

Triage defaults (`src/courier/default_rules.yaml`) are **consulting-office-flavored but not private**: airlines/hotels/LinkedIn in `bulk-domain`; "raising capital / venture / pitch deck" in `cold-outreach`. Fine as shipped defaults if documented as opinionated. Not tuned to one inbox's senders.

---

## 2. Provider generality

**Headline vs. product.** `README.md` L1–11 sells "JMAP and CalDAV." L30 and L197–204 then require a Fastmail account with two separately issued credentials. Architecture diagram L191–193 labels both backends `(Fastmail)`.

What is actually Fastmail-shaped:

| Assumption | Code | Breaks on a cold non-Fastmail install |
|------------|------|----------------------------------------|
| `jmap_url` default `https://api.fastmail.com/jmap/session` | `src/courier/config.py` L44 | Email never discovers another session URL unless the user hand-edits config |
| `courier setup` / `add-delegate` are Fastmail-only prompts | `src/courier/cli.py` L42–141 | No path to enter a generic JMAP or CalDAV URL |
| CalDAV URL auto-built only for `provider == "fastmail"` | `src/courier/cal.py` L103–107, L127–129 | Other providers: `ValueError: No caldav_url configured and can't auto-detect` |
| Principal discovery skipped (raw PROPFIND on calendar-home-set) | `src/courier/cal.py` L96–114; `CLAUDE.md` L52 | Intentional Fastmail workaround. May be correct elsewhere, or may skip a server that needs real discovery |
| Contacts errors say "This Fastmail account…" | `src/courier/jmap.py` L1137–1139 | Cosmetic, but the capability is JMAP Contacts (RFC 9610) — not every JMAP host has it |
| `list_identities` points at "Fastmail Settings → Sending identities" | `src/courier/server.py` L712–713 | Docs, not logic |
| iTIP REQUEST/REPLY sent by Courier because Fastmail does not | `src/courier/server.py` L268+, L1581–1588; CHANGELOG 0.8.0 | On a provider that *does* auto-send, attendees could get duplicate invitations |
| Labels-as-mailboxes | `src/courier/client.py` L245–248 | Fastmail UX; other hosts use IMAP-style folders |
| Cross-calendar move is delete-then-save (Fastmail UID uniqueness 403) | CHANGELOG 0.5.0 | Different servers may support MOVE or allow duplicate UIDs |

`AccountConfig.provider` is a string with a comment "extensible later" (`src/courier/config.py` L41). There is no provider plugin, no URL prompt, no second implementation. Roadmap enhancements already name Gmail (#2), iCloud (#3), Exchange (#1) as standing intentions — not v0.9/v0.10 work.

**What would work if someone hand-edited `config.json`:** JMAP session discovery + mail methods are mostly RFC-shaped (`JMAPClient.connect` just GETs `account.jmap_url`). A standards-compliant JMAP host might do email. Calendar and contacts are the likely failures. This path is undocumented and untested.

**Honest public positioning:** "Fastmail-only today. Other JMAP/CalDAV providers are a contribution target, not a supported install." The README already says this in Requirements; the H1 and "What Makes It Different" do not.

---

## 3. Agent safety / trust model

**Gates are almost entirely prompt-level.** The office can live with that because operators extended autonomy over months and keep instructions in `~/.claude/CLAUDE.md` (outside this repo). A random agent + a stranger who pasted `courier-mcp` into Claude Desktop cannot.

### What an MCP agent can do on a default install

All of these execute immediately. No trust tier, no confirm token, no allowlist, no daily cap.

| Tool | Effect | Softener (if any) |
|------|--------|-------------------|
| `email_send` | Sends now | None. Description does not even say "this leaves the building." `src/courier/server.py` L655–705, L1441–1453 |
| `email_reply` / `email_forward` | Draft by default | `send=True` still sends with no second step. L1057–1070 |
| `email_trash` | Batch trash | Description is one sentence. L586–594, L1408–1412 |
| `email_archive` / `email_move` / `email_label` | Filing | Fine at a `file` trust tier; exposed at the same level as send |
| `calendar_create` + attendees | **Real iTIP REQUEST emails** (`notify_attendees` defaults true) | Documented as outward-facing; still one tool call. L852–860, L1577–1588 |
| `calendar_rsvp` | Local PARTSTAT + iTIP REPLY (default) | `notify_organizer=false` exists |
| `calendar_delete` / `calendar_update` / `calendar_move` | Mutate calendar | CLI `courier delete` has `-y` confirm (`cli.py` L649–653). **MCP `calendar_delete` does not.** |
| `contact_delete` | Permanent; no trash | Tool text says "Confirm with the user" (L1218–1224). That is a suggestion to the model. |
| `email_attachment_save` | Writes `dest_path` on the host | No path allowlist. L729–742, L1468–1486 |
| `contact_create` / `contact_update` | Address-book writes | Immediate |

`Server(instructions=...)` (`server.py` L29–86) tells the model to confirm contact deletes and treat attendee creates as sends. That is the office prompt pattern, compiled into the MCP server. It is not enforcement. `list_tools` is not filtered.

### Planned and missing

- Roadmap v0.9 / issue #66: tiers `read` / `file` / `correspond` / `manage`; setup defaults to `file`; agent cannot self-escalate. Cited spec: `docs/superpowers/specs/2026-06-10-courier-v0.9-trust-levels.md` — **that path is not in this repo** (`docs/` contains only `ROADMAP.md` and `roadmap-planned.yaml`). Same for the watch design spec referenced from `src/courier/watch.py` L5.
- Stretch: outbound send allowlist + daily cap (`docs/roadmap-planned.yaml` L21–23).
- v0.10: README threat-model section, mkdocs trust-levels page — also unwritten.
- `SECURITY.md` is eight lines: a mailbox and "don't paste tokens." No threat model, no scope (what Courier will / will not do), no supported versions.

### Other surprises for a public OSS install

- **`courier watch --exec`** (`src/courier/watch.py`): fire-and-forget subprocess with `COURIER_FROM` / `COURIER_SUBJECT` from the sender. Argv-split, no shell — good. Handler still sees untrusted env. Unreleased, but it will ship as a daemon that can draft/reply if the office `respond.sh` pattern is copied.
- **Plaintext credentials** in `~/.config/courier/config.json` (now `0600`). Keychain is a v0.10 idea. Fine for a headless launchd box; surprising for a Desktop user.
- **Library vs MCP asymmetry:** `Client` cannot send. `courier-mcp` can send, trash, invite, and delete contacts. Connecting the MCP server is the dangerous step; nothing in the README frames it that way.
- **Identity miss is loud** (`_resolve_identity`) — this is good public behavior. Keep it.

The office compensates with human-in-the-loop prompts. Public users will not have those prompts. **Do not announce a general release until writes are gated in code or the default install is read/file-only.**

---

## 4. Packaging and first-run

| Gap | Evidence |
|-----|----------|
| Interactive Fastmail-only setup; no `--non-interactive`, no env-var credentials | `cli.py` `cmd_setup`; planned as v0.10 |
| No timezone / JMAP URL / CalDAV URL prompts | Defaults: Fastmail URLs + `America/Chicago` |
| Re-run of `courier setup` overwrites config | `cli.py` L97–101 constructs a fresh `CourierConfig` |
| MCP install docs are one Claude JSON blob | `README.md` L55–67. No Cursor, Claude Code, Claude Desktop paths, no `uvx` recipe except the mcp 2.x pin note |
| mcp 2.x pin story is documented (0.8.5) | `README.md` L46–53; `pyproject.toml` L29–30. Good — keep it prominent |
| Config `0600` is done and tested | `config.py` L118–125; `tests/test_config.py` L62–73 |
| No `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, issue or PR templates | none under `.github/` except three workflows |
| `SECURITY.md` exists but is not a policy | no supported-versions table, no threat model |
| No contributor path except `pip install -e ".[dev]"` + `pytest` | `README.md` L206–213 |
| Roadmap renderer + GH Action assume this private repo's write token | `.github/workflows/roadmap.yml` commits back to `main` |
| `CLAUDE.md` is excellent *maintainer* guidance and ships in the tarball | Office conventions (vault, launchd, "don't add a second provider") will confuse outside contributors |
| Classifiers say Alpha; README reads like a finished client | Mismatch |

First-run success path today: Fastmail user, comfortable with API tokens + app passwords, Python 3.11+, willing to hand-edit MCP JSON, America/Chicago or willing to edit config, no expectation of write gates. That is the office. It is not "a fresh user installs from nothing" (v0.10 cold-install gate).

---

## 5. Naming and discovery

Already partially handled, incompletely advertised.

| Name | Collision | Where documented |
|------|-----------|------------------|
| PyPI `ai-courier` | Renamed from `courier-mcp` in 0.3.2 to avoid `@trycourier/courier-mcp` (Courier Inc. / trycourier.com notification API) | `CHANGELOG.md` L838–848 **only** |
| GitHub `iamdadzilla/courier` | Generic "courier"; private today | README clone URL |
| CLI `courier` | Common verb; PATH collisions possible | README |
| MCP command `courier-mcp` | Same npm collision the PyPI rename avoided | README L63 |
| Brand "Courier" | courier.com / Courier Inc. | README "Why Courier?" (L217–219) is a metaphor, **not a disambiguation** |

A newcomer who `pip install courier` will not get this package. A newcomer who searches "courier mcp" will find Courier Inc. first. **The README needs a one-paragraph "not trycourier.com / not courier.com" box** before a public GitHub flip. The PyPI name `ai-courier` is the right disambiguator; keep it.

---

## 6. Test and CI surface

**Unit tests are public-clean.** `tests/conftest.py` uses `test@example.com` / `alice@` / `bob@`. No office tokens, no `hi-team.net` fixtures. `linda@example.com` and `jim@example.com` are generic enough.

**E2E is Fastmail-office infrastructure, correctly gated:**

- `tests/e2e/conftest.py`: requires `COURIER_LIVE_TESTS=1` and `~/.config/courier/config.json` (the same account the CLI uses).
- Sandbox mailbox/calendar created by `courier test-setup`.
- `tests/e2e/test_calendar_v041.py`: additionally requires `COURIER_DELEGATE_CONFIGURED=1` and a live `add-delegate` account — that is the office colleague calendar.
- CI (`.github/workflows/ci.yml`) runs `ruff` + `pytest -q` without the live flag, so PRs stay hermetic.

This is the right split. Do **not** relax E2E into CI against a personal Fastmail account. A public project should say "E2E is maintainer-only / optional against your own Fastmail" and eventually add the planned fake JMAP harness (`docs/roadmap-planned.yaml` L67).

No private message contents were found in fixtures.

---

## 7. API / tool surface

Most tools are generic mail/calendar operations. The office-shaped ones:

| Surface | Why it exists | Public stance |
|---------|---------------|---------------|
| `calendar_free_both` + `delegate_accounts` + `courier add-delegate` | Two-human scheduling without Fantastical (`server.py` L808–814) | Keep. It is a real multi-account feature. Rename "delegate" in docs if it sounds like Exchange delegation; it is just a second CalDAV login. |
| `email_new` watermarks | Session-to-session "what's new" | Keep. Document that the watermark is global per inbox (library and MCP share `courier.db`) so two agents will steal each other's delta. |
| `courier watch` + `net.jperry.courier-watch` | Replace the office responder poller (Unreleased / #67) | Ship the CLI; move the plist to `examples/` and drop `net.jperry` / `responder` paths. |
| `client.Email.classification = "unknown"` always | External office triage script has its own YAML | Fine, but surprising if someone imports `Client` expecting MCP triage. Document in the README library section (partially done). |
| `email_inbox` 200-char snippets + `_meta.saturated` | 2026-04-22 Cowork overflow | Keep. Generic and correct. |
| `calendar_free` MCP vs CLI | CLI defaults Mon–Fri 09:00–17:00; MCP `calendar_free` does not pass `working_hours` (24/7). Only `calendar_free_both` exposes the constraint. | Inconsistent. Public users will wonder why `courier free` and `calendar_free` disagree. |
| Contact `notes` "vault wikilinks welcome" | Obsidian | Drop the vault hint from the tool schema. |
| `list_identities` Fastmail Settings copy | Office Fastmail | Rephrase to "your provider's sending identities." |

Mailbox roles (`inbox`, `sent`, `drafts`, `archive`) are resolved by JMAP `role`, not hardcoded Fastmail IDs. That is already the public-correct design (`jmap.py` L1106–1109).

---

## Fine as Fastmail-first OSS vs still a private office tool

**Keep / this is opinionated Fastmail-first, and that is OK:**

- Fastmail-only setup, two-credential model, CalDAV discovery bypass.
- Labels-as-mailboxes, Courier-sent iTIP (with a documented Fastmail probe).
- Default triage rules (noreply, bulk domains, cold outreach, calendar MIME).
- Watermarks, batch filing, identity-aware send, snippet inbox.
- Delegate calendars for intersected free/busy.
- `ai-courier` on PyPI, MIT, Alpha classifier.
- E2E opt-in against the installer's own Fastmail.

**Still a private office tool — strip or relocate before a public GitHub flip:**

- CHANGELOG diary voice (Joan/Don, Jim, 06:46 CT, vault incident paths, "retire the responder").
- `scripts/launchd/net.jperry.*`, vault install/uninstall, `~/Repos/courier` banner.
- Default `America/Chicago` without a prompt.
- Tool-schema nods to the vault and Fantastical.
- `CLAUDE.md` launchd/vault contributor rules presented as project law.
- Unreleased watch cutover paragraph that only makes sense on one server.

**Not optional for any public "install this next to your agent" claim:**

- Server-side trust levels (or a default that hides send/trash/invite/contact-delete).
- README naming disambiguation + Fastmail-only honesty above the fold.
- A threat model (even a page) and a CONTRIBUTING file.
- Setup that asks timezone (and does not clobber delegates).

---

## Prioritized punch list

### Must-fix before a public release (GitHub public + "try this" README)

1. **Enforce trust in code, not prompts.** Implement #66 or a thinner v0: default MCP profile exposes read + file; `email_send`, `send=True`, `calendar_create(attendees)`, `calendar_delete`, `contact_delete`, `email_trash` require an explicit config tier. Agent cannot escalate. Cite a spec that actually lives in `docs/`.
2. **Tell the truth in the README H1/Requirements.** Fastmail-only today; not trycourier.com; not courier.com; MCP writes are live and ungated until (1) ships.
3. **Setup: prompt timezone; do not default the planet to Chicago; do not wipe existing config/delegates.**
4. **Threat model + SECURITY.md** — credentials at rest, what an agent can do, how to report, supported versions. v0.10 already planned this; it is a public-release gate, not a nice-to-have.
5. **CONTRIBUTING.md** — how to run tests, what E2E is, "don't add a second provider on speculation" (from `CLAUDE.md`) without requiring the vault.
6. **Scrub or relocate office ops.** Move `net.jperry.*` launchd + vault sync out of the default story (`examples/macos/` or a private ops repo). Neutralize `roadmap.py` banner (`~/Repos/courier`).
7. **Edit CHANGELOG for an audience that is not in the room** — or add a `docs/HISTORY.md` for the diary and keep CHANGELOG user-facing. Joan/Don can stay as flavor if the vault paths and "Jim asked" lines go.

### Nice-to-have (Fastmail-first OSS, after the gate)

8. `courier install` for Claude Desktop / Claude Code / Cursor (v0.10).
9. Env-var / `--non-interactive` setup (v0.10).
10. README + MCP snippets for more than one client; `llms.txt` / AGENT-SETUP.md.
11. Drop vault/Fantastical wording from tool descriptions; expose `working_hours` on `calendar_free` so CLI and MCP match.
12. Fake JMAP harness so contributors are not blocked on Fastmail E2E.
13. Keychain optional store; keep plaintext for headless.
14. Provider #2 only when someone actually runs it — do not invent a plugin layer first (`CLAUDE.md` is right).
15. Naming: optional `courier-ai` MCP server alias if `courier-mcp` keeps colliding with npm search.

### Explicitly out of scope for "ready"

- Gmail / iCloud / Exchange. Those are a different product.
- Recurrence-instance editing, iTIP CANCEL/SEQUENCE follow-ups.
- mkdocs / HN launch (v1.0). Do the gates first.

---

## Bottom line

Courier 0.8.5 is **a strong private Fastmail mailroom** that has already done several public-install hygiene items (PyPI rename, mcp pin, config `0600`, empty default sender overrides, hermetic unit tests). It is **not** a general public release.

Ship a Fastmail-first public beta only after writes are gated and the README/setup stop assuming Chicago, Claude-in-the-office, and a vault. Until then, keep the repo private or label it clearly: *internal Fastmail MCP, Alpha, agent can send mail.*

This audit implements none of the punch list.

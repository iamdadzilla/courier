> Auto-generated. Do not hand-edit — CI regenerates this file when
> CHANGELOG, planned yaml, server tools, or the package version change.
> - Planned rows → edit `docs/roadmap-planned.yaml`
> - Shipped rows → update `CHANGELOG.md`
> - Bugs / enhancements → [open or close a GitHub issue](https://github.com/iamdadzilla/courier/issues)
>
> Last regenerated: 2027-01-01 13:19 UTC

# Courier MCP — Feature Roadmap (v0.9.7)

## Shipped

| Version | Date | Tools |
|---------|------|-------|
| ✅ v0.9.7 | 2026-12-22 | _(no new tools)_ |
| ✅ v0.9.6 | 2026-11-03 | `mailbox_create`, `mailbox_update` |
| ✅ v0.9.5 | 2026-11-02 | _(no new tools)_ |
| ✅ v0.9.4 | 2026-11-02 | `draft_send`, `draft_update`, `draft_discard` |
| ✅ v0.9.3 | 2026-11-02 | _(no new tools)_ |
| ✅ v0.9.2 | 2026-11-02 | _(no new tools)_ |
| ✅ v0.9.1 | 2026-09-11 | _(no new tools)_ |
| ✅ v0.9.0 | 2026-09-11 | _(no new tools)_ |
| ✅ v0.8.5 | 2026-09-10 | _(no new tools)_ |
| ✅ v0.8.4 | 2026-06-10 | _(no new tools)_ |
| ✅ v0.8.3 | 2026-06-10 | _(no new tools)_ |
| ✅ v0.8.2 | 2026-06-10 | _(no new tools)_ |
| ✅ v0.8.1 | 2026-06-10 | _(no new tools)_ |
| ✅ v0.8.0 | 2026-06-10 | _(no new tools)_ |
| ✅ v0.7.0 | 2026-06-10 | _(no new tools)_ |
| ✅ v0.6.0 | 2026-05-29 | `email_search`, `email_drafts`, `contact_lookup`, `contact_search` |
| ✅ v0.5.5 | 2026-04-29 | `email_archive` |
| ✅ v0.5.4 | 2026-04-28 | _(no new tools)_ |
| ✅ v0.5.3 | 2026-04-28 | _(no new tools)_ |
| ✅ v0.5.2.1 | 2026-04-22 | _(no new tools)_ |
| ✅ v0.5.2 | 2026-04-22 | _(no new tools)_ |
| ✅ v0.5.1 | 2026-04-22 | `email_inbox` |
| ✅ v0.5.0 | 2026-04-21 | `calendar_update`, `calendar_delete`, `calendar_move` |
| ✅ v0.4.1 | 2026-04-19 | `calendar_free_both` |
| ✅ v0.4.0 | 2026-04-19 | `email_sent_since`, `email_thread_digest`, `email_forward`, `calendar_rsvp` |
| ✅ v0.3.3 | 2026-04-17 | _(no new tools)_ |
| ✅ v0.3.2 | 2026-04-17 | _(no new tools)_ |
| ✅ v0.3.1 | 2026-04-17 | _(no new tools)_ |
| ✅ v0.3.0 | 2026-04-17 | _(no new tools)_ |
| ✅ v0.2.0 | 2026-04-16 | _(no new tools)_ |
| ✅ v0.1.0 | 2026-04-13 | _(no new tools)_ |

## Planned

### 📋 v0.9.x — Trust modifiers
_Target: TBD_

- **Tier modifiers — outbound send allowlist + daily send cap** (infra) — Stretch slipped from 0.9.0. 0.9.0 shipped the four cumulative tiers (read / file / correspond / manage) with filtered list_tools and loud denials (#66).

### 📋 v0.10 — First-run & non-technical users
_Target: TBD_

- **Env-var credentials + non-interactive setup flags** (infra) — COURIER_API_TOKEN / COURIER_APP_PASSWORD / COURIER_ACCOUNT + `courier setup --non-interactive`. Foundation for the MCPB extension, agent-assisted setup, and CI. Extends the COURIER_CONFIG_DIR pattern from PR
- **Guided credential flow (courier setup v2)** (infra) — Opens the exact Fastmail pages, validates each credential live the moment it's pasted, detects missing scopes, friendly error mapping — loud errors applied to onboarding.
- **courier install — writes the MCP entry into Claude Desktop / Claude Code / Cursor configs** (infra) — Auto-detect config paths per OS, safe merge with backup, idempotent, --dry-run. Nobody hand-edits mcpServers JSON.
- **Claude Desktop Extension (.mcpb bundle)** (infra) — One-click install, credentials via form UI stored in the OS keychain, no terminal. Research spike first — format is evolving. The headline deliverable.
- **Agent-assisted setup doc (AGENT-SETUP.md + llms.txt)** (infra) — A setup guide written for the user's agent — "paste this into Claude and say 'set this up for me'."
- **Opt-in keychain credential storage (courier secure)** (infra) — keyring-backed, optional extra; plaintext stays supported (headless/launchd constraint on cron machines).
- **mkdocs documentation site with a no-terminal quickstart** (infra) — Screenshot-driven 15-minute path, credentials guide, auto-generated tool reference, trust-levels + threat-model pages. GH Pages deploy.
- **README security / threat-model section** (infra) — Shipped a first cut in 0.9.0 (SECURITY.md + docs/THREAT_MODEL.md). mkdocs pages remain v0.10.
- **Cold-install usability test (release gate for v1.0)** (infra) — A fresh user installs from nothing while friction is logged; fixes fold back before v1.0.

### 📋 v1.0 — Public announcement
_Target: TBD_

- **HN Show + blog post ("Your AI Agent Deserves Its Own Email Client")** (infra)

## Open Enhancements

- 💡 **Fake JMAP harness + replay mode** (infra)
- 💡 **Exponential backoff on JMAP/CalDAV network errors** (infra)
- 💡 **Per-occurrence recurrence editing (RECURRENCE-ID overrides)** (calendar) — [#50](https://github.com/iamdadzilla/courier/issues/50)
- 💡 **iTIP REQUEST follow-ups — SEQUENCE bump on update, CANCEL on delete** (calendar)
- 💡 **Triage calibration wizard** (email) — [#5](https://github.com/iamdadzilla/courier/issues/5)
- 💡 **Gmail / Workspace provider** (multi-account) — [#2](https://github.com/iamdadzilla/courier/issues/2)
- 💡 **iCloud provider** (multi-account) — [#3](https://github.com/iamdadzilla/courier/issues/3)
- 💡 **Exchange / Graph provider** (multi-account) — [#1](https://github.com/iamdadzilla/courier/issues/1)

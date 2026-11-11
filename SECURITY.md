# Security Policy

Courier handles email and calendar credentials. If you discover a vulnerability,
please report it privately to **security@harnessintelligence.com** rather than
opening a public issue. We will acknowledge within a few business days.

Never include real credentials, tokens, or message contents in a public issue or
pull request.

## Supported versions

| Version | Support |
|---------|---------|
| 0.9.x | Current Alpha preview |
| < 0.9 | Best-effort; please upgrade |

This is a **Fastmail-only Alpha**. Treat it as such: tokens in a config file,
agent write tools gated by `trust_level`, no second-provider security review.

## Credentials at rest

- Default path: `~/.config/courier/config.json` (override with `COURIER_CONFIG_DIR`
  or `courier --config-dir`).
- `CourierConfig.save()` writes the file mode `0600` (owner read/write only).
- JMAP API tokens and CalDAV app passwords are stored in **plaintext** in that
  file. Optional keychain storage is planned (v0.10); headless / launchd
  machines need plaintext.
- The SQLite state DB (`courier.db`) holds watermarks and contact-signal
  counts, not tokens.

## What an agent can do

MCP write tools are gated by `trust_level` (v0.9 / #66). `list_tools` hides
tools above the configured tier; `call_tool` denies them with a message that
names the required tier. An agent **cannot** raise `trust_level` — there is no
MCP tool for it. Edit `config.json` or re-run human setup.

| Tier | Can do |
|------|--------|
| `read` | Mail / calendar / contact reads, status, identities, attachments |
| `file` (new-setup default) | + archive, move, label, mark-read, drafts, calendar move; reply/forward as **drafts** |
| `correspond` | + send, calendar create/update/RSVP (invites), contact create/update |
| `manage` (missing-field default for existing configs) | + `email_trash`, `calendar_delete`, `contact_delete` |

Full write-up: [docs/THREAT_MODEL.md](docs/THREAT_MODEL.md) and
[docs/superpowers/specs/2026-06-10-courier-v0.9-trust-levels.md](docs/superpowers/specs/2026-06-10-courier-v0.9-trust-levels.md).

## Reporting

Email **security@harnessintelligence.com**. Include Courier version
(`courier status` / `courier_status`), the trust level in use, and a
reproducer that does **not** contain live tokens or mail.

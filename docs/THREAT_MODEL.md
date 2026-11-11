# Threat model (Courier 0.9 Alpha)

Short model for operators wiring `courier-mcp` into an agent. Courier is a
**Fastmail-only** peer client: it holds the same class of credentials as a
mail app and will send, file, or delete if the configured trust tier allows.

## Assets

- **JMAP API token** and **CalDAV app password** in `config.json` (plaintext,
  mode `0600`).
- **Mailbox contents** readable at every trust tier, including `read`.
- **Outbound mail and invitations** at `correspond` and above.
- **Permanent deletes** at `manage` (`email_trash`, `calendar_delete`,
  `contact_delete` — contacts have no trash can).

## Trust boundaries

```
Human (edits config.json / runs courier setup)
    │  trust_level is file-only; no MCP tool mutates it
    ▼
Agent  ──MCP stdio──►  courier-mcp  ──JMAP/CalDAV──►  Fastmail
                          │
                          └── courier.trust.require()  (single choke point)
```

The CLI and the in-process `courier.client.Client` use the same choke point.
A wrapper script cannot bypass MCP by shelling out to `courier reply --send`
if `trust_level` is `file`.

## Tiers (cumulative)

See [the v0.9 spec](superpowers/specs/2026-06-10-courier-v0.9-trust-levels.md).

- New `courier setup` → `file`.
- Configs that omit `trust_level` → `manage` (upgrade must not break
  production offices).
- `list_tools` is filtered. Runtime denial names the required tier and says
  the agent cannot self-escalate.

Out of scope for 0.9.0: outbound send allowlist, daily send cap (planned
0.9.x).

## Threats we accept in Alpha

- **Prompt injection via email** can still drive any tool the current tier
  exposes. `file` is the mitigation for a new install: the agent can file
  mail, not send it.
- **Local process compromise** reads `config.json` and the DB. Use a dedicated
  Fastmail token with Mail (+ Contacts) scopes; revoke it if the machine is
  lost.
- **Shared watermark DB** — library and MCP share `courier.db`, so two agents
  on the same config steal each other's `email_new` delta.
- **No confirm token** inside MCP. If you need a human click before send,
  stay on `file` and review drafts in Fastmail.

## Reporting

See [SECURITY.md](../SECURITY.md).

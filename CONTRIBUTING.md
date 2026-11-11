# Contributing

Courier is a **Fastmail-only** Alpha. Patches that assume Gmail, iCloud, or
Exchange as if they already work will not be merged. `AccountConfig.provider`
is a string; `cal.py` already branches on `"fastmail"` for URL auto-build —
that is the pattern to extend **when a second provider is actually running**.
Do not invent a provider plugin layer on speculation.

## Setup

```bash
pip install -e ".[dev]"
ruff check .
pytest
```

Python 3.11+. Ruff is configured for `py311`, line length 100, rules `E,F,I,W`.
`pyproject.toml` sets `asyncio_mode = "auto"` for pytest-asyncio.

## Tests

- Unit tests are hermetic. They must not hit the network. Prefer the `account`
  fixture and `make_email(**overrides)` in `tests/conftest.py`.
- `test_<module>.py` holds current behavior. `test_<module>_v0X.py` holds
  version-pinned regression suites for that release (e.g. `test_trust_v09.py`).
- Do **not** add live tests outside `tests/e2e/`.

### Live E2E (opt-in, your Fastmail)

```bash
courier test-setup
COURIER_LIVE_TESTS=1 pytest tests/e2e/
```

E2E uses sandbox mailbox `Courier/Tests` and calendar `Courier Tests`. CI
does not run this suite. Do not relax it onto a personal inbox in GitHub
Actions.

## Scope discipline

- Fail fast and loud. No silent HTML-to-text / IMAP fallbacks.
- Do not add Courier's YAML triage classifier inside `client.py` — the
  library surface is read + label + archive + mark-read, with
  `classification="unknown"` by design.
- Do not hand-edit `docs/ROADMAP.md`. Source of truth is
  `docs/roadmap-planned.yaml` + `CHANGELOG.md`.
- MCP tool names in `server.py` `TOOLS` are a public API. Renaming them is
  a breaking change. New write tools must be classified in
  `courier.trust.TOOL_MIN_TIER`.
- `scripts/` / `examples/macos/` launchd templates are **examples /
  maintainer-only**, not part of the Fastmail product surface.

## Trust levels

Write tools are gated by `trust_level`. See
[docs/superpowers/specs/2026-06-10-courier-v0.9-trust-levels.md](docs/superpowers/specs/2026-06-10-courier-v0.9-trust-levels.md).
There must never be an MCP tool that mutates `trust_level`.

## Docs for maintainers

`CLAUDE.md` at the repo root is maintainer architecture guidance (dependency
graph, load-bearing conventions). It is not an end-user quickstart.

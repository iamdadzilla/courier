# macOS launchd examples (maintainer-only)

These templates are **not** part of the Fastmail product surface. They
exist for maintainers who want `courier watch` or a local copy of
`docs/ROADMAP.md` under launchd. Fastmail-only Alpha users should ignore
this directory.

Older private-office labels used `net.jperry.*` and lived under
`scripts/launchd/`. Equivalent examples are now:

| Example | launchd label |
|---------|----------------|
| `launchd/ai.courier.watch.plist.template` | `ai.courier.watch` |
| `launchd/ai.courier.roadmap-sync.plist.template` | `ai.courier.roadmap-sync` |

Installers: `install-roadmap-sync.sh` / `uninstall-roadmap-sync.sh`.

Do not run `courier watch` alongside another poller that handles the same
mail — you will double-process it.

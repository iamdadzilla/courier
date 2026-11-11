#!/usr/bin/env bash
# EXAMPLE: uninstall the courier-roadmap-sync launchd agent.
set -euo pipefail

TARGET="$HOME/Library/LaunchAgents/ai.courier.roadmap-sync.plist"
# Also unload the pre-0.9 private-office label if it is still installed.
LEGACY="$HOME/Library/LaunchAgents/net.jperry.courier-roadmap-sync.plist"

for path in "$TARGET" "$LEGACY"; do
  if [[ -f "$path" ]]; then
    launchctl unload "$path" 2>/dev/null || true
    rm -f "$path"
    echo "Removed $path and unloaded."
  fi
done

if [[ ! -f "$TARGET" && ! -f "$LEGACY" ]]; then
  echo "Nothing to do: no roadmap-sync launchd plist found."
fi

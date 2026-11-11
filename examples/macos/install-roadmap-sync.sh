#!/usr/bin/env bash
# EXAMPLE: install the courier-roadmap-sync launchd agent on macOS.
# Maintainer-only — not part of the Fastmail product surface.
#
# Renders the plist template with the local repo path + output target,
# writes to ~/Library/LaunchAgents/, and launchctl-loads it. Agent polls
# every 15 min: git pull + cp docs/ROADMAP.md to the output path.
#
# Usage: examples/macos/install-roadmap-sync.sh [path-to-output-roadmap.md]
# Default output target: $HOME/courier-roadmap.md
set -euo pipefail

EXAMPLE_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$EXAMPLE_ROOT/../.." && pwd)"
OUTPUT_ROADMAP="${1:-$HOME/courier-roadmap.md}"
TEMPLATE="$EXAMPLE_ROOT/launchd/ai.courier.roadmap-sync.plist.template"
TARGET="$HOME/Library/LaunchAgents/ai.courier.roadmap-sync.plist"

if [[ ! -f "$TEMPLATE" ]]; then
  echo "Template not found at $TEMPLATE" >&2
  exit 1
fi

out_dir="$(dirname "$OUTPUT_ROADMAP")"
if [[ ! -d "$out_dir" ]]; then
  echo "Output directory $out_dir does not exist. Create it first." >&2
  exit 1
fi

mkdir -p "$HOME/Library/LaunchAgents"
sed \
  -e "s|__REPO_ROOT__|$REPO_ROOT|g" \
  -e "s|__VAULT_ROADMAP__|$OUTPUT_ROADMAP|g" \
  "$TEMPLATE" > "$TARGET"

echo "Rendered plist at $TARGET"

launchctl unload "$TARGET" 2>/dev/null || true
launchctl load "$TARGET"

echo "Loaded. Logs: /tmp/courier-roadmap-sync.log"
echo "Initial run will fire at load; subsequent runs every 15 minutes."

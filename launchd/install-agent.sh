#!/bin/bash
# Install + (re)start the board server as a per-user LaunchAgent.
# Run from Terminal.app — launchctl is blocked inside some sandboxes.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON="$(command -v python3 || true)"
if [ -z "$PYTHON" ]; then
  echo "python3 not found on PATH" >&2
  exit 1
fi

LABEL="com.$(id -un).$(basename "$REPO")"
PLIST_DIR="$HOME/Library/LaunchAgents"
PLIST_DST="$PLIST_DIR/$LABEL.plist"
LOG_FILE="$HOME/Library/Logs/$(basename "$REPO").log"
PORT="${BOARD_PORT:-8787}"

mkdir -p "$PLIST_DIR" "$HOME/Library/Logs"

# Generate the plist at run time (no personal paths checked into the repo).
"$PYTHON" - "$PLIST_DST" "$LABEL" "$PYTHON" "$REPO" "$LOG_FILE" <<'PY'
import plistlib
import sys

dst, label, python, repo, log = sys.argv[1:6]
plist = {
    "Label": label,
    "ProgramArguments": [python, f"{repo}/server.py"],
    "WorkingDirectory": repo,
    "RunAtLoad": True,
    "KeepAlive": True,
    "ThrottleInterval": 10,
    "StandardOutPath": log,
    "StandardErrorPath": log,
}
with open(dst, "wb") as fh:
    plistlib.dump(plist, fh)
PY

echo "Wrote $PLIST_DST"

launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
pkill -f "$REPO/server.py" 2>/dev/null || true
sleep 1
launchctl bootstrap "gui/$(id -u)" "$PLIST_DST"
launchctl print "gui/$(id -u)/$LABEL" | grep -E "state =|pid =" || true
sleep 1

if curl -fsS -m 5 "http://127.0.0.1:${PORT}/api/health"; then
  echo
else
  echo "Health check failed — see $LOG_FILE" >&2
  exit 1
fi

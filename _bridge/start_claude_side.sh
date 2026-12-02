#!/usr/bin/env bash
# Always-on Claude-side listener (optional). It syncs and verifies results as they arrive.
# Note: results it processes do NOT wake a Claude Code session; /muse starts its own listener.
cd "$(dirname "$0")/.." && exec python3 -u -I _bridge/claude_side.py listen

# Always-on Claude-side listener (optional). It syncs and verifies results as they arrive.
# Note: results it processes do NOT wake a Claude Code session; /muse starts its own listener.
Set-Location (Split-Path -Parent $PSScriptRoot)
python -u -I _bridge\claude_side.py listen

#!/usr/bin/env bash
# Muse-side wake gate (runs inside Muse's hook system; no model, no tokens).
# Other workers: use _bridge/worker_tasks.py instead (no hook system needed).
# Deliver every result with _bridge/finish_task.py (push first, then the signed ping).
#
# Event-driven first: it reads the local queue written by listen_ntfy.py,
# which accepts HMAC-verified pings only, and pulls once per new event.
# Safety net: if no pull happened for BRIDGE_FALLBACK_PULL_SECONDS
# (default 1200 = 20 min), it pulls anyway, so a lost ping only delays a
# task. A pull is a script, not a model call: it costs no tokens. Muse is
# woken ONLY when a task without a result exists.
# Ping content is never used: only git is.
set -euo pipefail
source "$HATCH_HOOK_RUNTIME"

# Paths are configurable; the defaults match WORKER_SETUP.md.
MAILBOX="${BRIDGE_MAILBOX:-$HOME/workspace/claude-muse-bridge/mailbox}"
QUEUE="${BRIDGE_QUEUE:-$HOME/workspace/claude-muse-bridge/.bridge_queue.jsonl}"
STATE_DIR="${BRIDGE_HOOK_STATE:-$HOME/hooks/state}"
SEEN="$STATE_DIR/claude_bridge_seen.txt"
OFFSET="$STATE_DIR/claude_bridge_queue_offset"
LAST_PULL="$STATE_DIR/claude_bridge_last_pull"
FALLBACK="${BRIDGE_FALLBACK_PULL_SECONDS:-1200}"
mkdir -p "$STATE_DIR"
touch "$SEEN" "$QUEUE"

lines=$(wc -l < "$QUEUE" | tr -d ' ')
seen_lines=$(cat "$OFFSET" 2>/dev/null || echo 0)
now=$(date +%s)
last_pull=$(cat "$LAST_PULL" 2>/dev/null || echo 0)
if [ "$lines" -gt "$seen_lines" ] || [ $((now - last_pull)) -ge "$FALLBACK" ]; then
  # verified ping(s), or the fallback interval passed: sync once
  # (fast-forward only — never merge or rewrite)
  git -C "$MAILBOX" pull --quiet --ff-only 2>/dev/null || log "sync" '{"pull":"failed"}'
  if [ "${HATCH_HOOK_DRY_RUN:-0}" != "1" ]; then
    echo "$lines" > "$OFFSET"
    echo "$now" > "$LAST_PULL"
  fi
fi

for proj in "$MAILBOX/projects"/*/; do
  [ -d "$proj" ] || continue
  pname="$(basename "$proj")"
  [[ "$pname" =~ ^[a-z0-9][a-z0-9-]*$ ]] || continue
  for d in "$proj/inbox"/*/; do
    [ -f "$d/task.json" ] || continue
    tid="$(basename "$d")"
    [[ "$tid" =~ ^[0-9a-f]{12}$ ]] || continue
    key="$pname/$tid"
    [ -d "$proj/outbox/$tid" ] && continue
    grep -qx "$key" "$SEEN" && continue
    wake "new_bridge_task" "{\"project\":\"$pname\",\"task_id\":\"$tid\"}"
    [ "${HATCH_HOOK_DRY_RUN:-0}" = "1" ] || echo "$key" >> "$SEEN"
    exit 0
  done
done

silent "no_new_bridge_tasks" '{}'

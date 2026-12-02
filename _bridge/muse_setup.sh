#!/usr/bin/env bash
# Muse's one-command setup for the Claude <-> Muse bridge (run INSIDE the cloned mailbox).
#
#   bash _bridge/muse_setup.sh --pairing ~/bridge-pairing.env
#
# What it does, in order (stops at the first problem):
#   1. checks git and python3
#   2. sets a git identity for this repo (if none is set)
#   3. imports the pairing file (server, topic, secret) and deletes it
#   4. writes and starts a supervised doorbell listener (restarts it if it exits)
#   5. self-test: sends one signed ping and checks its own listener received it
#   6. prints the fingerprint to send to the owner and the hook to register
#
# Safe to run again: it keeps existing settings unless a new pairing file is given,
# and never starts a second listener.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
BASE="${BRIDGE_HOME:-$HOME/workspace/claude-muse-bridge}"
QUEUE="${BRIDGE_QUEUE:-$BASE/.bridge_queue.jsonl}"
RUNNER="$BASE/run_listener.sh"
LOG="$BASE/listener.log"
PAIRING=""

while [ $# -gt 0 ]; do
  case "$1" in
    --pairing) PAIRING="${2:-}"; shift 2 ;;
    -h|--help) sed -n '2,16p' "$0"; exit 0 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
done

say()  { printf '\n== %s\n' "$*"; }
fail() { printf '\nSETUP FAILED: %s\n' "$*" >&2; exit 1; }

say "1/6 tools"
command -v git >/dev/null || fail "git is not installed"
command -v python3 >/dev/null || fail "python3 is not installed"
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' || fail "python3 must be 3.9 or newer"
git -C "$ROOT" rev-parse --is-inside-work-tree >/dev/null 2>&1 || fail "run this inside the cloned bridge repo"
git -C "$ROOT" pull -q --ff-only || fail "git pull failed: is the deploy key added with write access?"
echo "ok   git, python3, repo reachable"

say "2/6 git identity"
if [ -z "$(git -C "$ROOT" config user.name || true)" ]; then
  git -C "$ROOT" config user.name "Muse"
  git -C "$ROOT" config user.email "muse@users.noreply.github.com"
fi
echo "ok   commits as: $(git -C "$ROOT" config user.name)"

say "3/6 doorbell settings"
if [ -n "$PAIRING" ]; then
  [ -f "$PAIRING" ] || fail "pairing file not found: $PAIRING"
  python3 -I "$ROOT/_bridge/bridge_setup.py" worker --pairing "$PAIRING" --yes >/dev/null
  echo "ok   imported and deleted $PAIRING"
fi
python3 -I -c "import sys; sys.path.insert(0, '$ROOT/_bridge'); import bridge_ping as P; P.load_settings()" \
  || fail "no doorbell settings yet: run again with --pairing <file from the owner>"
for v in BRIDGE_NTFY_SERVER BRIDGE_NTFY_TOPIC BRIDGE_HMAC_SECRET; do
  if [ -n "${!v:-}" ]; then
    echo "WARN $v is set in this shell and wins over the settings file. Remove it unless it is identical."
  fi
done
echo "ok   settings in ~/.config/claude-muse-bridge/bridge.env"

say "4/6 listener"
mkdir -p "$BASE"
cat > "$RUNNER" <<EOF
#!/usr/bin/env bash
# Supervisor: keeps the bridge doorbell listener running (written by muse_setup.sh).
while true; do
  python3 -u -I "$ROOT/_bridge/listen_ntfy.py" --queue "$QUEUE"
  echo "[\$(date +%H:%M:%S)] listener exited; restarting in 5 s" >&2
  sleep 5
done
EOF
chmod 700 "$RUNNER"
if pgrep -f "listen_ntfy.py --queue $QUEUE" >/dev/null 2>&1; then
  echo "ok   listener already running"
else
  nohup "$RUNNER" >>"$LOG" 2>&1 &
  sleep 3
  pgrep -f "listen_ntfy.py --queue $QUEUE" >/dev/null 2>&1 || fail "listener did not start; see $LOG"
  echo "ok   listener started (log: $LOG)"
fi

say "5/6 doorbell self-test"
touch "$QUEUE"
before=$(wc -l < "$QUEUE" | tr -d ' ')
python3 -I "$ROOT/_bridge/notify.py" result_ready >/dev/null || fail "could not send a ping: is the server reachable?"
ok=0
for _ in $(seq 1 15); do
  sleep 1
  now=$(wc -l < "$QUEUE" | tr -d ' ')
  if [ "$now" -gt "$before" ]; then ok=1; break; fi
done
[ "$ok" = 1 ] || fail "my own signed ping did not reach my listener within 15 s; check the server URL and $LOG"
echo "ok   DOORBELL_VERIFIED (signed ping sent and received)"

say "6/6 done"
python3 -I "$ROOT/_bridge/bridge_setup.py" fingerprint | grep -E '^ +(server|topic|secret) '
cat <<EOF

Send the owner the three fingerprint lines above (safe to share).

Register this hook in your hook system (it wakes you only when a task is open):
    $ROOT/_bridge/muse_side_hook.sh
  with BRIDGE_MAILBOX=$ROOT and BRIDGE_QUEUE=$QUEUE

Deliver every result with:
    python3 _bridge/finish_task.py --project <slug> <task_id> --file <result file>
EOF

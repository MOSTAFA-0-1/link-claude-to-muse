#!/usr/bin/env python3
"""
Doorbell listener for the Claude <-> Muse bridge. One copy per side.

Holds one streaming connection to ntfy (server push, no polling). For
each message it checks the HMAC signature, age and nonce (bridge_ping.py);
anything else is dropped and logged. Valid pings are coalesced: however
many arrive, the handler runs at most once per --cooldown seconds.

The ping never carries data that reaches a shell or a file path.

Muse side:    python listen_ntfy.py --queue ~/workspace/claude-muse-bridge/.bridge_queue.jsonl
Claude side:  started by `claude_side.py listen` (imports listen()).
"""
import argparse
import json
import os
import shlex
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bridge_ping  # noqa: E402


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", file=sys.stderr, flush=True)


def listen(handler, settings=None, cooldown=5.0, on_valid=None):
    """Blocks forever. handler() runs in a worker thread after valid pings."""
    server, topic, secret = settings or bridge_ping.load_settings()
    verifier = bridge_ping.Verifier(secret, topic)
    wake = threading.Event()

    def worker():
        while True:
            wake.wait()
            wake.clear()
            try:
                handler()
            except Exception as e:  # keep listening whatever the handler does
                log(f"handler failed: {e!r}")
            time.sleep(cooldown)

    threading.Thread(target=worker, daemon=True).start()
    backoff, rejected = 5, 0
    while True:
        try:
            req = urllib.request.Request(f"{server}/{topic}/json", headers={"User-Agent": "bridge-listener"})
            with urllib.request.urlopen(req, timeout=120) as resp:  # ntfy keepalive is every ~45 s
                log("connected")
                backoff = 5
                for raw in resp:
                    try:
                        msg = json.loads(raw.decode("utf-8", "replace"))
                    except ValueError:
                        continue
                    if msg.get("event") != "message":
                        continue
                    kind, reason = verifier.verify(msg.get("message", ""))
                    if not kind:
                        rejected += 1
                        if rejected <= 20 or rejected % 100 == 0:
                            log(f"dropped ping ({reason}); total dropped: {rejected}")
                        continue
                    if on_valid:
                        on_valid(kind)
                    wake.set()
            log("stream closed")
        except Exception as e:
            log(f"disconnected: {e.__class__.__name__}")
        time.sleep(backoff)
        backoff = min(backoff * 2, 300)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--queue", required=True, help="jsonl file: one line per valid ping")
    ap.add_argument("--on-event", default="", help="command run (no shell) after valid pings; gets no ping data")
    ap.add_argument("--cooldown", type=float, default=5.0)
    args = ap.parse_args()
    queue = Path(args.queue).expanduser()
    queue.parent.mkdir(parents=True, exist_ok=True)

    def on_valid(kind):
        with queue.open("a", encoding="utf-8") as q:
            q.write(json.dumps({"kind": kind, "at": int(time.time())}) + "\n")

    def handler():
        if args.on_event:
            cmd = args.on_event if os.name == "nt" else shlex.split(args.on_event)
            subprocess.run(cmd, shell=False)

    listen(handler, cooldown=args.cooldown, on_valid=on_valid)


if __name__ == "__main__":
    main()

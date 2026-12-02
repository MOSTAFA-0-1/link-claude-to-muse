#!/usr/bin/env python3
"""
Worker side, generic: find tasks that have no result yet. Works for Muse
and for any other agent, cron job or person acting as the worker.

  python3 _bridge/worker_tasks.py pending [--sync]
      One JSON line per open task: {"project", "task_id", "prompt"}.
  python3 _bridge/worker_tasks.py watch [--fallback-seconds 300]
      Runs forever: syncs on every verified ping (and every N seconds as a
      safety net; 0 = pings only) and prints one JSON line per NEW open task. Pipe it into
      your agent, or run `pending` from cron instead.

Only git decides what is open: a ping never carries a task, it only says
"sync now". Deliver results with finish_task.py.
"""
import argparse
import json
import subprocess
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import bridge_guard as G  # noqa: E402


def sync(root):
    r = subprocess.run(["git", "pull", "-q", "--ff-only"], cwd=str(root), capture_output=True, text=True)
    if r.returncode != 0:
        print(json.dumps({"event": "sync_failed", "error": r.stderr.strip()[:300]}), file=sys.stderr, flush=True)
    return r.returncode == 0


def pending(root):
    out = []
    projects = Path(root) / "projects"
    for pdir in sorted(projects.iterdir()) if projects.is_dir() else []:
        if not G.slug_ok(pdir.name):
            continue
        inbox = pdir / "inbox"
        for tdir in sorted(inbox.iterdir()) if inbox.is_dir() else []:
            if not G.task_id_ok(tdir.name) or not (tdir / "task.json").is_file():
                continue
            if (pdir / "outbox" / tdir.name / "result.json").is_file():
                continue
            out.append({"project": pdir.name, "task_id": tdir.name,
                        "prompt": str((tdir / "prompt.md").resolve())})
    return out


def watch(root, fallback_seconds):
    seen = set()
    wake = threading.Event()

    def report():
        for t in pending(root):
            key = (t["project"], t["task_id"])
            if key not in seen:
                seen.add(key)
                print(json.dumps(t), flush=True)

    def on_ping():
        wake.set()

    import bridge_ping as P
    import listen_ntfy
    settings = P.load_settings()
    threading.Thread(target=listen_ntfy.listen, args=(on_ping, settings), daemon=True).start()
    sync(root)
    report()
    while True:
        wake.wait(timeout=fallback_seconds or None)
        wake.clear()
        sync(root)
        report()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", default=str(HERE.parent), help="the mailbox clone (default: this repo)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("pending")
    p.add_argument("--sync", action="store_true", help="git pull --ff-only first")
    w = sub.add_parser("watch")
    w.add_argument("--fallback-seconds", type=float, default=300.0,
                   help="also sync this often, in case a ping was missed (default 300; 0 = never)")
    args = ap.parse_args()
    if args.cmd == "pending":
        if args.sync:
            sync(args.root)
        for t in pending(args.root):
            print(json.dumps(t))
        return 0
    watch(args.root, 0 if args.fallback_seconds <= 0 else max(30.0, args.fallback_seconds))
    return 0


if __name__ == "__main__":
    sys.exit(main())

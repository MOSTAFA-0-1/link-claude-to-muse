#!/usr/bin/env python3
"""
Worker side: deliver one result in ONE step, in the only safe order.

  1. git pull --ff-only            (start from the current main)
  2. write the result               (bridge.py complete: outbox/<task_id>/ + result.json)
  3. commit ONLY that outbox folder (refuses if anything else is staged)
  4. git push                       (one rebase retry if main moved meanwhile)
  5. signed result_ready ping       (AFTER the push, so Claude's sync finds the result)

It prints RESULT_PUSHED <sha> and NOTIFY_SENT, and exits non-zero at the
first failure, so a worker can never report "done" for a result Claude
cannot see. Writing anywhere else in the repo gets the whole push
quarantined on Claude's side, so do not.

Usage (from the mailbox clone):
  python3 _bridge/finish_task.py --project <slug> <task_id> --file result.md [--file more.png]
Code results: ONE git-format patch (`git diff`), e.g. --file fix.patch
"""
import argparse
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import bridge  # noqa: E402
import bridge_guard as G  # noqa: E402
import bridge_ping as P  # noqa: E402


def git(root, *args, check=True):
    r = subprocess.run(["git", *args], cwd=str(root), capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    if check and r.returncode != 0:
        raise SystemExit(f"finish_task: git {' '.join(args[:2])} failed: {r.stderr.strip()[:400]}")
    return r


def finish(root, project, task_id, files, notify=True, push=True):
    root = Path(root).resolve()
    if not G.slug_ok(project) or not G.task_id_ok(task_id):
        raise SystemExit("finish_task: bad project slug or task id")
    settings = P.load_settings() if notify else None          # fail before writing anything
    if push:
        git(root, "pull", "-q", "--ff-only")
    out_dir = root / "projects" / project / "outbox" / task_id
    if (out_dir / "result.json").exists():
        raise SystemExit(f"finish_task: {project}/{task_id} already has a result")
    bridge.complete_task(root, project, task_id, [Path(f) for f in files])
    rel = f"projects/{project}/outbox/{task_id}"
    git(root, "add", "--", rel)
    staged = [p for p in git(root, "diff", "--cached", "--name-only").stdout.splitlines() if p]
    outside = [p for p in staged if not p.startswith(rel + "/")]
    if outside:
        raise SystemExit("finish_task: other files are staged; unstage them first: " + ", ".join(outside[:5]))
    git(root, "commit", "-q", "-m", f"bridge: result for {project}/{task_id}")
    sha = git(root, "rev-parse", "--short", "HEAD").stdout.strip()
    if push:
        if git(root, "push", "-q", "origin", "HEAD:main", check=False).returncode != 0:
            git(root, "pull", "-q", "--rebase", "origin", "main")
            git(root, "push", "-q", "origin", "HEAD:main")
        sha = git(root, "rev-parse", "--short", "HEAD").stdout.strip()
    print(f"RESULT_PUSHED {sha}" if push else f"RESULT_COMMITTED {sha}", flush=True)
    if notify:
        P.publish("result_ready", settings)
        print("NOTIFY_SENT", flush=True)
    return sha


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", default=str(HERE.parent), help="the mailbox clone (default: this repo)")
    ap.add_argument("--project", required=True)
    ap.add_argument("task_id")
    ap.add_argument("--file", action="append", required=True)
    args = ap.parse_args()
    try:
        finish(args.root, args.project, args.task_id, args.file)
    except OSError as e:
        raise SystemExit(f"finish_task: notify failed after the push: {e.__class__.__name__}: "
                         f"{getattr(e, 'reason', e)}. The result IS pushed; run `python3 _bridge/notify.py "
                         f"result_ready` once the network works.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

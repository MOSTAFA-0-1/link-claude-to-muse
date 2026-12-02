#!/usr/bin/env python3
"""
Producer-push doorbell for the Claude <-> Muse bridge. Run ONCE when you
finish a piece of work, AFTER `git push`:

  Claude, task pushed   ->  python notify.py new_task
  Muse, result pushed   ->  python notify.py result_ready

Sends one HMAC-signed ping (see bridge_ping.py). The ping carries no
project name and no task id; the receiver syncs and verifies git itself.
A legacy second argument (<project>:<task_id>) is accepted and ignored.
Needs BRIDGE_NTFY_TOPIC and BRIDGE_HMAC_SECRET. Never prints either.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bridge_ping  # noqa: E402


def main():
    if len(sys.argv) not in (2, 3) or sys.argv[1] not in bridge_ping.KINDS:
        raise SystemExit("usage: notify.py new_task|result_ready")
    try:
        bridge_ping.publish(sys.argv[1])
    except OSError as e:
        raise SystemExit(f"notify failed: {e.__class__.__name__}: {getattr(e, 'reason', e)}")
    print("sent")


if __name__ == "__main__":
    main()

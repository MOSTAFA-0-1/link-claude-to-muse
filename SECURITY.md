# SECURITY

## Trust model

- **The trust anchor is the bridge checkout on Claude's machine.** It changes
  only through `claude_side.py`, which fetches, verifies, and only then
  fast-forwards. Code under `_bridge/` can only change through the owner's own
  local commits; a pushed change to it quarantines the sync.
- **The worker is untrusted.** Its results are data. Patches are checked,
  applied only on a review branch in a separate worktree, scanned for risky
  lines, and never executed by the bridge. Tests run in the project's own CI,
  without secrets, after the owner approves a push.
- **The doorbell is untrusted.** A ping says only "sync now". It is
  HMAC-SHA256 signed over the topic and message, expires after 5 minutes, and
  cannot be replayed. Even a valid ping triggers nothing but a verified sync.

## What each secret protects

| Secret | Where it lives | If it leaks |
|---|---|---|
| Worker's deploy key | Worker's `~/.ssh/` | Read/write to the bridge repo: the attacker can read every task of every opted-in project, and push junk (quarantined, alerts). Revoke it at once. |
| `BRIDGE_HMAC_SECRET` | Settings file on both machines | Valid-looking pings: at most extra syncs. Rotate. |
| `BRIDGE_NTFY_TOPIC` | Settings file on both machines | Someone sees when pings happen and can send unsigned junk (dropped). Rotate. |
| Pairing file | Briefly, in transit | Both of the above. Delete every copy after import. |

Your own GitHub login is never given to the worker.

## Rules that are enforced in code

- Only `projects/<slug>/outbox/<task_id>/` (for tasks Claude sent) and
  `projects/<slug>/artifacts/<kind>/` may change in a worker's push. Plain
  files only. Anything else quarantines the push.
- Outgoing files are checked for secret-like names and content (private keys,
  cloud and AI provider keys, tokens) before they enter the repo.
- Patches: Git format only, UTF-8, no binaries, no mode changes, no `.git*`,
  CI, build, editor or agent-instruction files, only the project's allowed
  folders; dependency files are held for the owner.
- Projects are sent only when their `CLAUDE.md` opts in.

## What is NOT protected

- Anyone with the worker's deploy key can read all opted-in projects in the
  repo. Opt in only projects you are willing to share with the worker.
- The GitHub Actions `bridge-guard` workflow is an alarm, not a lock: a pushed
  workflow edit can disable it. The authoritative check is on Claude's machine.
- On a public ntfy server, the server operator sees when pings happen (not
  what they are about). Self-host for full privacy.
- The risk scan reduces review effort; it is not a guarantee. Review flagged
  lines, and keep the project's tests and CI meaningful.

## Incident response

1. `claude_side.py status` shows an `ALERT`, or listeners log many
   `dropped ping (bad signature)` lines.
2. Do not delegate. Inspect read-only: `git fetch origin && git log --stat HEAD..origin/main`.
3. If you cannot explain the change: delete the worker's deploy key on GitHub,
   rotate the doorbell secrets (`bridge_setup.py claude --rotate`), and re-pair.
4. If it was a known harmless mistake, follow TROUBLESHOOTING.md ("ALERT").

## Reporting a vulnerability

Please open a private security advisory on the kit's GitHub repository
(*Security -> Report a vulnerability*) instead of a public issue.

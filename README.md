# Claude <-> Muse Bridge

Let **Claude Code** hand self-contained tasks to **Muse** (or any other AI agent
on another computer) and get the results back safely: code patches, research,
writing, translations, data and media.

The two agents never talk directly. They share a **private Git repository**
(the "mailbox") and a tiny **signed doorbell** (an ntfy topic) that only says
"something changed, sync now". Everything that matters travels through Git and
is verified on Claude's machine before it is used.

```
 Claude Code (your computer)                          Muse / worker (its computer)
 ───────────────────────────                          ────────────────────────────
 /muse "write the README intro"
   │ claude_side.py delegate
   │   commit task -> push ───────► private bridge repo ◄─── git pull
   │   ring doorbell "new_task" ──► ntfy topic ──────────► listener wakes the worker
   │                                                        worker does the task
   │                                                        finish_task.py:
   │                               private bridge repo ◄─── commit result -> push
   │ listener wakes Claude ◄─────── ntfy topic ◄─────────── ring "result_ready"
   │ claude_side.py process:
   │   verify every incoming file, scan code patches,
   │   stage patches on a review branch, report the state
   ▼
 Claude reviews, the owner approves pushes
```

## Why it is safe

- **Nothing Muse sends is executed or merged blindly.** Claude's machine accepts
  only new files inside `projects/<slug>/outbox/<task_id>/` (for tasks it really
  sent) or `projects/<slug>/artifacts/`. Anything else quarantines the whole push.
- **Code patches never touch your working tree.** They are checked (allowed
  folders, no CI/build/secret files, no binaries) and applied, staged and
  uncommitted, on a `muse/<task_id>` branch in a separate worktree. A risk scan
  flags network, process, environment, file, decoding and new-package use.
- **Dependency changes are held** (pubspec, package.json, pyproject, ...) until
  the owner says yes.
- **The doorbell carries no data.** Pings are HMAC-signed, time-limited and
  replay-proof. A forged or leaked ping can at most trigger a harmless sync.
- **Projects opt in.** A project is only ever sent when its `CLAUDE.md` says
  `Muse: allowed` (or `Data policy: PUBLIC`).

Read [SECURITY.md](SECURITY.md) for the full threat model.

## What you need

- Claude Code on your computer (Windows, macOS or Linux), Python 3.9+, Git.
- A GitHub account (any plan) for one **private** repository.
- Muse, or another agent that can run Git and Python 3 on its own machine.
- An ntfy server for the doorbell: your own (most private) or a public one such as `https://ntfy.sh`.

## Quick start

1. **Create your private bridge repo from this template.** On GitHub: *Use this
   template* -> *Create a new repository* -> **Private**. Never put your tasks in
   a public repo.
2. **Clone it next to your projects** (not inside one), then set up Claude's side:
   ```
   python _bridge/bridge_setup.py claude          # Windows
   python3 _bridge/bridge_setup.py claude         # macOS / Linux
   ```
3. **Bring Muse in:** send Muse [MUSE_SETUP.md](MUSE_SETUP.md). Muse sends back
   its deploy key; you add it on GitHub and send the repo name and the one-time
   pairing file; Muse runs `_bridge/muse_setup.sh`, which ends with `DOORBELL_VERIFIED`.
4. **Compare fingerprints** on both sides. All three values must match.
5. **Opt a project in** (`Muse: allowed` in its `CLAUDE.md`) and run a pairing test:
   `/muse Pairing test: return ONE file pong.md that contains PONG.`

Step by step, with every command: **[SETUP.md](SETUP.md)** (Claude's side) and
**[MUSE_SETUP.md](MUSE_SETUP.md)** (Muse's side).

## Documents

| File | What it is for |
|---|---|
| [SETUP.md](SETUP.md) | Owner + Claude's machine: install, pair, test. |
| [MUSE_SETUP.md](MUSE_SETUP.md) | Written to Muse: the workflow, its hook, its rules; runs `muse_setup.sh`. Send it to Muse. |
| [WORKER_SETUP.md](WORKER_SETUP.md) | Any other worker, and the full worker reference. |
| [USAGE.md](USAGE.md) | Task types, prompt templates, results, review, commands. |
| [TROUBLESHOOTING.md](TROUBLESHOOTING.md) | Every failure seen in real use, and its fix. |
| [SECURITY.md](SECURITY.md) | Threat model, what each secret protects, incident response. |

## Repository layout

```
_bridge/                      the bridge tools (Python 3, no dependencies)
  bridge_setup.py             interactive setup wizard (both sides)
  claude_side.py              Claude: delegate, listen, process, status, review helpers
  bridge_guard.py             verification rules, language presets, risk scan
  bridge_ping.py              signed doorbell, settings, fingerprint
  bridge.py                   low-level mailbox operations
  listen_ntfy.py, notify.py   doorbell listener / sender
  finish_task.py              worker: deliver a result in one safe step
  worker_tasks.py             worker: list / watch open tasks (any agent, cron)
  muse_setup.sh               Muse: one-command setup + doorbell self-test
  muse_side_hook.sh           worker: Muse's hook (wake only when a task is open)
  start_claude_side.ps1/.sh   optional always-on listener
  tests/                      offline test suite
claude/                       /muse command, muse-bridge skill, CLAUDE.md snippet
projects/                     one folder per project (created automatically)
.github/workflows/            bridge-guard: an alarm on every push (no secrets)
```

## Tests

```
python -I -m unittest discover -s _bridge/tests -v
```

The suite builds throwaway repos and runs the whole flow offline (no network,
no GitHub, no ntfy).

## License

MIT, see [LICENSE](LICENSE).

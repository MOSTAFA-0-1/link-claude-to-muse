# TROUBLESHOOTING

Every problem below happened in real use. Start with the two quick checks:

```
python -I _bridge/claude_side.py check          # Claude's machine
python3 _bridge/bridge_setup.py fingerprint     # both machines: all three lines must match
```

## Pings never arrive (one direction or both)

Symptoms: the worker only starts a task after someone tells it to; Claude is
never woken although the result is pushed; the ntfy web page shows one side's
pings but not the other's.

1. **Compare fingerprints.** If `topic` differs, the two sides are on
   different topics. If `secret` differs, every ping fails its signature. If
   `server` differs, they publish to different servers.
2. **Look at where each value comes from** (`fingerprint` and `check` print
   `from process|file|registry`). A stale environment variable (shell profile,
   Windows user variable, a supervisor's env file) wins over the settings file.
   Remove the stale one, or re-run the wizard so both match.
3. **Re-pair instead of copy/pasting.** Pasting secrets into settings forms
   adds invisible characters or picks up an old value. Use the pairing file
   (`bridge_setup.py claude` -> `bridge_setup.py worker --pairing ...`).
4. **Watch the topic live** while the other side sends a test ping:
   `curl -sN https://<server>/<topic>/json` (keep the URL private). A message
   should appear within a second. Pings are sent with `Cache: no`, so the
   server keeps no history: you only see pings sent while you watch.

## Several bridges on one machine

Each bridge clone has its own name (`.bridge-local.json`, set by the wizard).
`claude_side.py check` and `bridge_setup.py fingerprint` print the name in use.
If a tool uses the wrong values, run it from inside the right clone, and make sure
no terminal has a `BRIDGE_PREFIX` variable left over. To rename a bridge, run the
wizard again with `--name NEW` and re-pair the worker.

## The result is pushed but Claude is not woken

- **The listener's output is buffered.** Under a pipe, Python buffers stdout,
  so result lines never reach Claude's monitor. The listener must run with
  `python -u` (the `/muse` command does). Fixed in this kit: the listener also
  line-buffers its own output.
- **No listener is running.** `claude_side.py listening`. Claude Code's
  Monitor tool stops after at most 30 minutes; `/muse` re-arms it when a task is
  open. A result that arrived while no listener ran is picked up by the next
  listener start (it syncs first) or by `claude_side.py process`.
- **The worker's ping was not signed.** Old or hand-written scripts send plain
  text such as `result_ready:<project>:<task>`. It reaches the topic but every
  listener drops it (`dropped ping (bad format)`). Workers must deliver with
  `finish_task.py`, which pushes first and then sends the signed ping.
- **The worker pinged before pushing.** Claude syncs, finds nothing, and waits.
  `finish_task.py` always pushes first.

## The worker never notices tasks

- Its listener stream dropped (common behind proxies) and the ping was sent
  during the gap. The listener reconnects by itself; the hook's safety-net pull
  (`BRIDGE_FALLBACK_PULL_SECONDS`, or `worker_tasks.py watch --fallback-seconds`)
  picks the task up later. Lower it if tasks wait too long.
- The worker's settings differ (see "Pings never arrive").

## `ALERT ... outside the paths Muse may write`

The worker pushed a file outside `projects/<slug>/outbox/<task_id>/` or
`artifacts/`. A real case: an image tool saved its output and a JSON receipt at
the project root. **Nothing was merged**, and every later sync stays blocked
because the bad commit is still in `main`'s history.

1. Inspect, read-only: `git fetch origin && git log --stat HEAD..origin/main`.
2. If the files are harmless (you know who pushed them and why), accept the
   history and remove the stray files in your own commit:
   ```
   git rebase origin/main            # only your unpushed bridge commits move
   git rm <stray files>
   git commit -m "bridge: remove stray files outside outbox/"
   ```
   then delete `.local/alerts/<id>.json` and run `claude_side.py process`.
3. If you do NOT know who pushed them: treat it as a leaked deploy key (SECURITY.md).

## `sync: tracked files in the bridge checkout have uncommitted changes`

Someone edited the bridge checkout by hand. Commit or revert that change first.

## `Muse not allowed for this project`

The project's `CLAUDE.md` has no `Muse: allowed` (or `Data policy: PUBLIC`)
line, or says `Muse: not allowed`. Only the owner changes that.

## `apply_failed`

The patch was made against older code. Ask Muse for a fresh patch against the
project's current state (send the current files with `--file ... --base ...`).

## `listener already running`

Only one listener runs per machine. If you are sure none runs, delete
`.local/listener.pid` and start again.

## Windows: `python` opens the Microsoft Store

Install Python from python.org (tick "Add python.exe to PATH") and disable the
Store alias in *Settings -> Apps -> Advanced app settings -> App execution aliases*.

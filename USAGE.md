# USAGE — sending tasks and handling results

Everything starts in Claude Code, inside an opted-in project:
```
/muse <what Muse should do>
```
Claude writes a self-contained `prompt.md`, sends it, makes sure the result
listener runs, and is woken when the result arrives. You only approve pushes
and dependency changes.

## What to delegate

| Good for Muse | Keep with Claude |
|---|---|
| Research with sources, comparisons, summaries | Architecture and design decisions |
| Long-form writing, docs, translations, copy | State management, dependency choices |
| Media: images, icons, audio, video | Anything needing the live repo state |
| Data cleanup, CSV/JSON transforms | Integration, commits, pushes |
| Precisely described code changes in allowed folders | Security-sensitive code |
| An independent second opinion or review | Tasks needing your private data |

Tasks must be **self-contained**: Muse sees only the prompt and the files sent with it.

## Prompt templates

Claude writes the prompt, but these show what a good one contains. Every prompt
ends with the delivery line.

**Research / writing**
```
# Task: compare three ways to cache API responses in <stack>
## Goal
A one-page comparison for a developer audience.
## Constraints
Cite sources with links. No code longer than 10 lines.
## Required output
ONE file: caching-comparison.md
Deliver with: python3 _bridge/finish_task.py --project <slug> <task_id> --file caching-comparison.md
Write nothing else in the bridge repo.
```

**Media**
```
# Task: app icon
## Goal
A flat, minimal icon of a paper plane, brand color #2F6FED on white.
## Required output
icon.png (1024x1024 PNG, no text) and icon.svg.
Deliver with: python3 _bridge/finish_task.py --project <slug> <task_id> --file icon.png --file icon.svg
```

**Data**
```
# Task: clean the attached contacts.csv
## Goal
Trim spaces, normalise phone numbers to E.164, drop exact duplicates.
## Required output
ONE file contacts_clean.csv with the same columns, plus notes.md listing what changed.
```
Send input files with `--file` (Claude adds them to the task).

**Code**
```
# Task: add a retry helper
## Context
src/net/client.js is attached (sent with --base, so the path is kept).
## Goal
Add retry(fn, {tries, delayMs}) in src/net/retry.js and a test in tests/retry.test.js.
## Constraints
No new dependencies. Change only src/ and tests/.
## Required output
ONE git-format patch (git diff, a/ b/ prefixes) named retry.patch.
```

## Results and their states

`python -I _bridge/claude_side.py status` (Claude runs it when woken):

| State | Meaning | What happens |
|---|---|---|
| `files_ready` | Non-code files arrived | Claude reads them in `projects/<slug>/outbox/<task_id>/` (as data) and copies what you want into the project. |
| `ready_for_review` + `review=summary` | Patch applied on branch `muse/<task_id>`, scan clean | Claude reviews the summary and commits on that branch; pushes only after your yes. |
| `ready_for_review` + `review=flagged` | Patch applied, some lines flagged | Claude reads only the flagged lines (`claude_side.py risk <slug> <task_id>`) and judges each. |
| `held_dependency_change` | Patch changes a dependency file | Claude asks you; only after your yes: `claude_side.py approve-deps <slug> <task_id>`. |
| `rejected` | Patch or files broke a rule | Reasons are listed. Nothing was applied. |
| `apply_failed` | Patch does not fit the project's current code | Ask Muse for a fresh patch. |
| `ALERT` | Something outside Muse's paths was pushed | Nothing was merged. See SECURITY.md, incident response. |

Patches are applied in a separate git worktree under `.local/worktrees/`, never
in your working tree. Your project's CI runs on the `muse/<task_id>` branch
once you approve a push (without secrets, SETUP.md step 10).

## Language presets

Each project gets a preset that sets which folders a patch may change and
which dependency files are held:

| Preset | Detected by | Allowed folders | Held files |
|---|---|---|---|
| `flutter` | `pubspec.yaml` | `lib/ test/` | `pubspec.yaml pubspec.lock` |
| `node` | `package.json` | `src/ lib/ test/ tests/ __tests__/` | `package.json` and lock files |
| `python` | `pyproject.toml`, `requirements.txt`, `setup.py`, ... | `src/ tests/ test/` | `pyproject.toml requirements*.txt setup.py setup.cfg Pipfile* poetry.lock uv.lock` |
| `generic` | anything else | `src/ lib/ test/ tests/ docs/` | none |

```
python -I _bridge/claude_side.py preset <slug>             # show
python -I _bridge/claude_side.py preset <slug> python      # change
```
For other folders, edit `allowed_paths` / `hold` for the project in
`.local/config.json` (local to your machine, never committed).

## Command reference (Claude's machine)

| Command | What it does |
|---|---|
| `claude_side.py delegate --project-path P --prompt F [--file X] [--base P] [--preset N]` | Send a task. |
| `claude_side.py listening` | Is a listener running? (exit 0 = yes) |
| `claude_side.py listen` | Run the listener (one per machine). |
| `claude_side.py process` | Sync and handle new results now. |
| `claude_side.py status` | Alerts and the state of every result. |
| `claude_side.py risk <slug> <task_id>` | Only the flagged lines of a patch, with context. |
| `claude_side.py approve-deps <slug> <task_id>` | Apply a held dependency change (after your yes). |
| `claude_side.py preset <slug> [name]` | Show or set a project's preset. |
| `claude_side.py fingerprint` | Values to compare with the worker. |
| `claude_side.py check` | Setup self-check. |
| `bridge_setup.py claude / worker / fingerprint` | Setup wizard (`--name` per bridge, `--store env\|file`, `--command`). |
| `bridge_ping.py where` | Which bridge name and settings this clone uses. |

All are in `_bridge/`, run with `python -I` (Windows) or `python3 -I` (macOS/Linux).

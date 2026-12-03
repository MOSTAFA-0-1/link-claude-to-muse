# Claude <-> Muse Bridge

Let **Claude Code** hand self-contained tasks to **Muse** (or any other AI agent
on another computer) and get the results back safely: code patches, research,
writing, translations, data and media.

The two agents never talk directly. They share a **private Git repository**
(the "mailbox") and a tiny **signed doorbell** (an ntfy topic) that only says
"something changed, sync now". Everything that matters travels through Git and
is verified on Claude's machine before it is used.

## How it works

### The big picture

```mermaid
flowchart LR
    subgraph PC["Your computer"]
        CC["Claude Code<br/>/muse command"]:::claude
        CS["claude_side.py<br/>sends, syncs, verifies"]:::auto
    end
    subgraph GH["GitHub (private repo)"]
        REPO[("Bridge repo<br/>the mailbox")]:::auto
        CI["bridge-guard CI<br/>alarm only"]:::auto
    end
    NT{{"ntfy topic<br/>signed doorbell"}}:::auto
    subgraph W["Worker's computer"]
        L["Listener + hook"]:::auto
        M["Muse"]:::muse
    end

    CC --> CS
    CS -->|"task (git push)"| REPO
    CS -.->|"ping: new_task"| NT
    NT -.->|ping| L
    REPO -->|git pull| L
    L -->|wakes| M
    M -->|"result (git push)"| REPO
    M -.->|"ping: result_ready"| NT
    NT -.->|ping| CS
    REPO -->|verified sync| CS
    REPO --> CI

    classDef you fill:#FAEEDA,stroke:#854F0B,color:#412402
    classDef claude fill:#EEEDFE,stroke:#534AB7,color:#26215C
    classDef muse fill:#FAECE7,stroke:#993C1D,color:#4A1B0C
    classDef auto fill:#F1EFE8,stroke:#5F5E5A,color:#2C2C2A
```

Solid arrows carry data through Git. Dotted arrows are doorbell pings: they
carry no data and only mean "sync now".

Colors used in every diagram below:
amber = **you decide**, purple = **Claude**, coral = **Muse**,
gray = **a script or CI** (automatic), red = **stopped**.

### 1. Sending a task

```mermaid
flowchart TB
    subgraph PC["Your computer"]
        A["You run /muse<br/>the task in plain words"]:::you
        B["Claude writes the prompt<br/>and picks the files to send"]:::claude
        C["claude_side.py delegate<br/>checks the opt-in line,<br/>scans files for secrets"]:::auto
        C2{"Allowed<br/>and clean?"}:::auto
        X["Stopped<br/>nothing is sent"]:::stop
        F["Signed ping<br/>new_task via ntfy"]:::auto
    end
    subgraph GH["GitHub"]
        D["Task commit<br/>projects/slug/inbox/task_id"]:::auto
        E["bridge-guard CI<br/>alarm only, read-only"]:::auto
    end
    subgraph W["Worker's computer"]
        G["Listener<br/>verifies the ping"]:::auto
        H["git pull + hook<br/>wakes Muse only if a task is open"]:::auto
        I["Muse does the task<br/>writes the result file(s)"]:::muse
    end

    A --> B --> C --> C2
    C2 -->|no| X
    C2 -->|"yes: commit + push"| D --> E
    C2 -->|after the push| F --> G --> H --> I

    classDef you fill:#FAEEDA,stroke:#854F0B,color:#412402
    classDef claude fill:#EEEDFE,stroke:#534AB7,color:#26215C
    classDef muse fill:#FAECE7,stroke:#993C1D,color:#4A1B0C
    classDef auto fill:#F1EFE8,stroke:#5F5E5A,color:#2C2C2A
    classDef stop fill:#FCEBEB,stroke:#A32D2D,color:#501313
```

### 2. The result comes back

```mermaid
flowchart TB
    subgraph W["Worker's computer"]
        R1["finish_task.py<br/>pull, write outbox/task_id,<br/>commit only that folder"]:::auto
        R4["Signed ping<br/>result_ready"]:::auto
    end
    subgraph GH["GitHub"]
        R2["Result commit on main"]:::auto
        R3["bridge-guard CI<br/>flags secrets and bad patches<br/>warns, never blocks"]:::auto
    end
    subgraph PC["Your computer"]
        S0["Verified sync<br/>inspects every incoming file"]:::auto
        S1{"Only outbox or<br/>artifacts files?"}:::auto
        Q["Quarantine<br/>nothing merged, alert written"]:::stop
        S2["Merged into the local checkout<br/>then checked (next diagram)"]:::auto
    end

    R1 -->|push| R2 --> R3
    R1 -->|after the push| R4
    R4 -.->|wakes the listener| S0
    R2 -.->|fetched by| S0
    S0 --> S1
    S1 -->|no| Q
    S1 -->|yes| S2

    classDef auto fill:#F1EFE8,stroke:#5F5E5A,color:#2C2C2A
    classDef stop fill:#FCEBEB,stroke:#A32D2D,color:#501313
```

Your local checkout is the trust anchor: it is only updated by this verified
sync, never by a plain `git pull`. A push can not change the bridge's own
scripts on your machine.

### 3. How a result is checked

```mermaid
flowchart TB
    S["Result merged locally"]:::auto --> H{"Hashes match<br/>result.json?"}:::auto
    H -->|no| RJ["Rejected<br/>nothing applied"]:::stop
    H -->|yes| P{"Code<br/>patch?"}:::auto
    P -->|"no: research, text, media"| FR["files_ready<br/>Claude reads them as untrusted input"]:::claude
    P -->|yes| PC["Patch checks<br/>allowed folders only, no .git, CI,<br/>build or secret files, no symlinks,<br/>no binaries, under 1 MB"]:::auto
    PC --> V{"Verdict"}:::auto
    V -->|fails| RJ
    V -->|"touches a dependency file<br/>(pubspec, package.json, ...)"| HD["Held<br/>waits for your yes"]:::you
    HD -->|"you say yes: approve-deps"| AP
    V -->|passes| AP["Applied on branch muse/task_id<br/>in a separate worktree<br/>staged, never merged"]:::auto
    AP --> RS["Risk scan<br/>network, processes, env,<br/>file writes, eval, encoded data,<br/>new packages, removed tests"]:::auto
    RS --> RF{"Anything<br/>flagged?"}:::auto
    RF -->|no| SUM["Claude reads the summary"]:::claude
    RF -->|yes| FL["Claude reads only<br/>the flagged lines"]:::claude
    SUM --> OK["You approve<br/>commit + push"]:::you
    FL --> OK
    OK --> PCI["Your project's CI<br/>runs the tests (no secrets)"]:::auto

    classDef you fill:#FAEEDA,stroke:#854F0B,color:#412402
    classDef claude fill:#EEEDFE,stroke:#534AB7,color:#26215C
    classDef auto fill:#F1EFE8,stroke:#5F5E5A,color:#2C2C2A
    classDef stop fill:#FCEBEB,stroke:#A32D2D,color:#501313
```

Muse's code never runs on your computer: it is only applied as text on a
review branch. Tests run in your project's own CI after you approve the push.

### 4. The doorbell

Every ping goes through the same checks before it can trigger anything:

```mermaid
flowchart LR
    P["Ping arrives<br/>from ntfy"]:::auto --> V1{"Known format<br/>and kind?"}:::auto
    V1 -->|yes| V2{"HMAC signature<br/>valid?"}:::auto
    V2 -->|yes| V3{"Less than<br/>5 minutes old?"}:::auto
    V3 -->|yes| V4{"Nonce never<br/>seen before?"}:::auto
    V4 -->|yes| S["Run one sync<br/>git decides the rest"]:::auto
    V1 -->|no| D["Dropped<br/>and logged"]:::stop
    V2 -->|no| D
    V3 -->|no| D
    V4 -->|no| D

    classDef auto fill:#F1EFE8,stroke:#5F5E5A,color:#2C2C2A
    classDef stop fill:#FCEBEB,stroke:#A32D2D,color:#501313
```

A forged or replayed ping is dropped. Even a valid one only starts a sync,
and the sync checks everything again.

### Who checks what

| Check | Who / where | Can it block? |
|---|---|---|
| Project opted in (`Muse: allowed`) | `claude_side.py`, your computer | Yes: nothing is sent |
| No secrets in the files sent | `bridge_guard.py`, your computer | Yes: nothing is sent |
| Ping signature, age, replay | listeners, both computers | Yes: ping dropped |
| Muse writes only its outbox / artifacts | verified sync, your computer | Yes: push quarantined |
| Hashes, patch paths, modes, binaries, size | `bridge_guard.py`, your computer | Yes: result rejected |
| Secrets and bad patches in every push | bridge-guard CI, GitHub | No: an alarm only |
| Dependency changes | **you** | Yes: held until you say yes |
| Risk scan (what Claude must read) | `bridge_guard.py`, your computer | No: decides the review depth |
| Code review of flagged lines | **Claude** | Yes: Claude reports problems |
| Commit and push to your project | **you** | Yes: nothing ships without you |
| Tests | your project's CI | Yes: a red build |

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

The whole setup at a glance (about 15 minutes):

```mermaid
sequenceDiagram
    actor You
    participant PC as Your computer
    participant GH as GitHub
    participant Muse

    You->>GH: Create a PRIVATE repo from this template
    You->>PC: Clone it, run bridge_setup.py claude
    PC-->>You: Pairing file + fingerprint
    You->>Muse: Send MUSE_SETUP.md
    Muse-->>You: Deploy key (public half only)
    You->>GH: Add the deploy key with write access
    You->>Muse: Repo name, bridge name, pairing file (as a file)
    Muse->>Muse: muse_setup.sh imports and deletes the pairing file
    Muse->>GH: git pull works
    Muse-->>You: DOORBELL_VERIFIED + fingerprint
    You->>PC: Compare fingerprints (all three must match)
    You->>PC: Opt a project in, run the pairing test
    PC-->>You: files_ready, pong.md contains PONG
```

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

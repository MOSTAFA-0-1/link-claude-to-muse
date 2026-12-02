# SETUP — the owner and Claude's machine

Follow the steps in order. Each one ends with a check. The worker's half is in
[WORKER_SETUP.md](WORKER_SETUP.md); steps marked **(worker)** happen there.

Commands are shown for **Windows (PowerShell)** and **macOS / Linux (bash)**.
On Windows the Python command is `python`; on macOS/Linux it is `python3`.

---

## 1. Check the prerequisites

```powershell
python --version        # Windows: 3.9 or newer
git --version
```
```bash
python3 --version       # macOS / Linux: 3.9 or newer
git --version
```
You also need Claude Code installed and a GitHub account.

## 2. Create your private bridge repo

The public kit is a template. Your tasks must live in a **private** copy:

1. On the kit's GitHub page: **Use this template -> Create a new repository**.
2. Owner: you. Name: for example `my-muse-bridge`. Visibility: **Private**.

No template button? Create an empty **private** repo on GitHub, then:
```bash
git clone https://github.com/<kit-owner>/<kit-repo>.git my-muse-bridge
cd my-muse-bridge
git remote set-url origin https://github.com/<you>/my-muse-bridge.git
git push -u origin main
```

## 3. Clone it next to your projects

Put it beside your project folders, never inside one:
```powershell
cd C:\Projects
git clone https://github.com/<you>/my-muse-bridge.git
cd my-muse-bridge
```
```bash
cd ~/projects
git clone https://github.com/<you>/my-muse-bridge.git
cd my-muse-bridge
```
Check: `git push --dry-run` works (your own GitHub login must be able to push).

From now on, **never run `git pull` in this folder by hand.** `claude_side.py`
syncs it and verifies everything that comes in.

## 4. Choose the doorbell server

The doorbell is an [ntfy](https://ntfy.sh) topic. Pings are signed and carry no
data, but the topic name is still kept secret.

| Option | When |
|---|---|
| **Your own ntfy server** (recommended) | Most private: nobody else sees even the timing of pings. See https://docs.ntfy.sh/install/. Must be reachable over **https** from both machines. |
| **A public server**, e.g. `https://ntfy.sh` | Easiest. Fine because pings are signed and contain nothing. |

If the worker sits behind a proxy that blocks one server, pick one both sides
can reach. **Both sides must use exactly the same server.** There is no
default: the setup asks for it.

## 5. Run the setup wizard

```powershell
python _bridge\bridge_setup.py claude
```
```bash
python3 _bridge/bridge_setup.py claude
```
It asks these things:

1. **Bridge name** (default `BRIDGE`). Your values are stored under this name:
   `<NAME>_NTFY_SERVER`, `<NAME>_NTFY_TOPIC`, `<NAME>_HMAC_SECRET`. Pick a name per
   bridge, for example `MUSE_WORK` for one and `MUSE_HOME` for another, so several
   bridges (several workflows, several Muses) live on one machine without
   overwriting each other. Allowed: `A-Z`, `0-9`, `_`, starting with a letter.
2. **Where to store them** (Windows): `env` = your Windows **user environment
   variables** (visible in *System Properties -> Environment Variables*), or
   `file` = a private settings file. macOS/Linux always use the private file.
3. **Server URL**: the https:// URL from step 4.
4. **Keep or create the topic and secret.** On a first run it creates both. They are never printed.
5. **Where to write the pairing file** (default: your home folder, never inside the repo).
6. **Slash command name** (default `muse`) and whether to **install it** with its skill
   into `~/.claude` (answer yes). With two bridges, give each its own command,
   e.g. `/muse-work` and `/muse-home`.

| Storage | Where the values are |
|---|---|
| Windows, `env` | User environment variables `<NAME>_NTFY_SERVER`, `<NAME>_NTFY_TOPIC`, `<NAME>_HMAC_SECRET` |
| Windows, `file` | `%APPDATA%\claude-muse-bridge\<name>.env` |
| macOS / Linux | `~/.config/claude-muse-bridge/<name>.env` (mode 600) |

The name, storage and command are remembered **per clone** in
`.bridge-local.json` (gitignored), so every bridge clone knows its own name and
every tool in it (`/muse`, the listener, `finish_task`, ...) uses the right values.

It ends by printing a **fingerprint** (server + two short hashes). Keep it for step 8.

One value per name: do not also set the same `<NAME>_*` variables somewhere
else with different values (shell profile, a second terminal's environment).
A variable already present in a terminal wins until you open a new terminal,
and two different values are the most common reason pings get lost.

## 6. Self-check and tests

```powershell
python -I _bridge\claude_side.py check
python -I -m unittest discover -s _bridge\tests
```
```bash
python3 -I _bridge/claude_side.py check
python3 -I -m unittest discover -s _bridge/tests
```
Every `check` line must start with `ok` (the last `info` line is just information).
All tests must pass.

## 7. Bring Muse in (Muse has its own guide and setup script)

Muse follows **[MUSE_SETUP.md](MUSE_SETUP.md)**, a guide written to Muse that
explains the workflow, its hook and its rules, and runs
`_bridge/muse_setup.sh`, which does Muse's whole setup in one command.
(Another agent instead of Muse? Use [WORKER_SETUP.md](WORKER_SETUP.md).)

The exchange takes four messages:

**7a. You -> Muse:** upload `MUSE_SETUP.md` (from this repo) and write:
```
Please connect to my Claude Code through the Claude <-> Muse bridge.
Read the attached MUSE_SETUP.md fully, then do Phase 1 and send me your
deploy key (the ssh-ed25519 line).
```

**7b. Muse -> you:** one line starting with `ssh-ed25519 ...` (the public key, safe in chat).

**7c. You, on GitHub:** in your private bridge repo, **Settings -> Deploy keys ->
Add deploy key**. Title `muse`, paste the line, tick **Allow write access**,
**Add key**. A deploy key opens only this repo; never give Muse your own GitHub
login or a token.

**7d. You -> Muse:** upload the pairing file from step 5 (`<name>-pairing.env`, e.g. `bridge-pairing.env`) as a
**file**, never pasted as text, and write:
```
Key added. The repo is <your-user>/<your-bridge-repo>.
The bridge name is <NAME> (the name you chose in step 5).
The pairing file is attached. Do Phase 3 of MUSE_SETUP.md and send me
the result line and your three fingerprint lines.
```
Then delete your copy of the pairing file:
```powershell
Remove-Item "$HOME\<name>-pairing.env"
```
```bash
rm ~/<name>-pairing.env
```

**7e. Muse -> you:** `DOORBELL_VERIFIED` and three fingerprint lines. Muse also
registers its hook and keeps its listener running.

## 8. Compare fingerprints

On your machine:
```powershell
python _bridge\bridge_setup.py fingerprint
```
```bash
python3 _bridge/bridge_setup.py fingerprint
```
All three lines (`server`, `topic`, `secret`) must equal what Muse sent. If any
differs, see TROUBLESHOOTING.md ("Pings never arrive") before going further.

## 9. Opt a project in

In the project's own `CLAUDE.md` (project root), add one line:
```
Muse: allowed
```
(`Data policy: PUBLIC` also opts in; `Muse: not allowed` always wins.)
Nothing else: the first `/muse` registers the project and detects its language
preset (Flutter, Node, Python, or generic). See USAGE.md to change it.

## 10. Protect your project's CI secrets

If the project has GitHub Actions jobs that use `secrets.*`, make them skip
Muse's review branches, e.g.:
```yaml
if: ${{ !startsWith(github.ref_name, 'muse/') }}
```
Test and lint jobs without secrets can run on those branches normally.

## 11. Pairing test

Open Claude Code **in the opted-in project** and type:
```
/muse Pairing test: return ONE file pong.md that contains the word PONG.
```
Claude sends the task, starts the result listener, and replies with one line
(project, task id, pushed/notified, listener started).

**Pass:** within about a minute (depending on the worker), Claude is woken by
itself and reports `files_ready`, and `pong.md` contains `PONG`. You did not
have to tell either side anything.

**Fail:** see TROUBLESHOOTING.md. Do not delegate real work until this passes.

## 12. Optional: an always-on listener

`/muse` starts a listener inside the Claude Code session (it lasts while the
session's monitor runs). To keep results syncing even with no session open:
```powershell
.\_bridge\start_claude_side.ps1          # e.g. in Task Scheduler, "At log on"
```
```bash
./_bridge/start_claude_side.sh           # e.g. a systemd user service or launchd agent
```
Only one listener runs per machine: while this one runs, `/muse` uses it, and
Claude learns results from `claude_side.py status` instead of being woken.

---

## Rotating the secrets

If the pairing file or a machine may have leaked:
```bash
python3 _bridge/bridge_setup.py claude --rotate
```
Then repeat step 7d (send Muse the new pairing file; Muse runs `muse_setup.sh --pairing` again) and step 8. Old pings stop working at once.

## Removing the bridge

Delete the deploy key on GitHub, the settings file (table in step 5),
`~/.claude/commands/muse.md`, `~/.claude/skills/muse-bridge/`, and the clone.

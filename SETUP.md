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
It asks four things:

1. **Server URL**: the https:// URL from step 4.
2. **Keep or create the topic and secret.** On a first run it creates both. They are never printed.
3. **Where to write the pairing file** (default: your home folder, never inside the repo).
4. **Install `/muse` and the `muse-bridge` skill** into `~/.claude` (answer yes).

It saves the settings in a private file:

| OS | Settings file |
|---|---|
| Windows | `%APPDATA%\claude-muse-bridge\bridge.env` |
| macOS / Linux | `~/.config/claude-muse-bridge/bridge.env` (mode 600) |

It ends by printing a **fingerprint** (server + two short hashes). Keep it for step 9.

Do **not** also set `BRIDGE_*` environment variables in your shell profile or
Windows user variables: an environment variable wins over the file, and two
different values are the most common reason pings get lost.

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

## 7. Give the worker access to the repo (deploy key)

**(worker)** creates an SSH key on its machine and gives you the **public** half
(`.pub`). Then on GitHub, in your private bridge repo:

**Settings -> Deploy keys -> Add deploy key**: paste the public key, title
`muse`, tick **Allow write access**, **Add key**.

A deploy key opens only this one repository. Never give the worker your own
GitHub login or a personal access token.

## 8. Hand over the pairing file

Move the pairing file from step 5 to the worker over a **private** channel
(a USB stick, an encrypted file share, the worker's secure upload). Never chat,
email, an issue, or any git repo.

**(worker)** imports it with `bridge_setup.py worker --pairing <file>` and deletes it.
Then delete your own copy:
```powershell
Remove-Item "$HOME\bridge-pairing.env"
```
```bash
rm ~/bridge-pairing.env
```

## 9. Compare fingerprints

On your machine:
```powershell
python _bridge\bridge_setup.py fingerprint
```
```bash
python3 _bridge/bridge_setup.py fingerprint
```
**(worker)** runs the same command. All three lines (`server`, `topic`,
`secret`) must be identical. If any differs, see TROUBLESHOOTING.md ("Pings
never arrive") before going further.

## 10. Opt a project in

In the project's own `CLAUDE.md` (project root), add one line:
```
Muse: allowed
```
(`Data policy: PUBLIC` also opts in; `Muse: not allowed` always wins.)
Nothing else: the first `/muse` registers the project and detects its language
preset (Flutter, Node, Python, or generic). See USAGE.md to change it.

## 11. Protect your project's CI secrets

If the project has GitHub Actions jobs that use `secrets.*`, make them skip
Muse's review branches, e.g.:
```yaml
if: ${{ !startsWith(github.ref_name, 'muse/') }}
```
Test and lint jobs without secrets can run on those branches normally.

## 12. Pairing test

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

## 13. Optional: an always-on listener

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
Then repeat steps 8 and 9 with the new pairing file. Old pings stop working at once.

## Removing the bridge

Delete the deploy key on GitHub, the settings file (table in step 5),
`~/.claude/commands/muse.md`, `~/.claude/skills/muse-bridge/`, and the clone.

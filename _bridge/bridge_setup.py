#!/usr/bin/env python3
"""
Interactive setup for the Claude <-> Muse bridge. Never prints a secret.

  Claude's machine (the owner's computer):
      python _bridge/bridge_setup.py claude
    - asks for this bridge's NAME (e.g. MUSE_WORK; default BRIDGE). Its values are
      stored as <NAME>_NTFY_SERVER, <NAME>_NTFY_TOPIC, <NAME>_HMAC_SECRET, so several
      bridges can live on one machine without overwriting each other
    - asks where to store them: Windows user environment variables, or a private file
    - asks for the ntfy server (no silent default)
    - creates the doorbell topic and HMAC secret (or keeps / rotates them)
    - writes a one-time PAIRING FILE for the worker (instead of copy/paste)
    - installs the /<command> and its skill for Claude Code (default /muse)
    - prints the fingerprint the worker must match

  The worker's machine (Muse or another agent):
      python3 _bridge/bridge_setup.py worker --pairing /path/to/bridge-pairing.env
    - same NAME and storage questions, imports the pairing file, offers to delete it,
      prints the fingerprint (it must equal Claude's)

  Either side, any time:
      python _bridge/bridge_setup.py fingerprint

The NAME, storage and command are remembered per clone in .bridge-local.json
(gitignored). Every question also has a flag, so the wizard can run unattended
(--name, --store, --server, --pairing-out, --rotate/--keep, --command,
--install/--no-install, --yes).
"""
import argparse
import json
import os
import re
import secrets
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(HERE))
import bridge_ping as P  # noqa: E402

PAIRING_KEYS = ("BRIDGE_NTFY_SERVER", "BRIDGE_NTFY_TOPIC", "BRIDGE_HMAC_SECRET")   # canonical names
COMMAND_RE = re.compile(r"[a-z][a-z0-9-]{0,30}")


# ---------------------------------------------------------------- small helpers
def ask(question, default=None, yes=False):
    if yes and default is not None:
        return default
    suffix = f" [{default}]" if default else ""
    while True:
        try:
            ans = input(f"{question}{suffix}: ").strip()
        except EOFError:
            ans = ""
        if ans:
            return ans
        if default is not None:
            return default
        print("  (an answer is needed)")


def confirm(question, default=True, yes=False):
    if yes:
        return default
    hint = "Y/n" if default else "y/N"
    ans = ask(f"{question} ({hint})", default="y" if default else "n").lower()
    return ans.startswith("y")


def valid_server(url):
    return bool(re.fullmatch(r"https://[A-Za-z0-9.-]+(?::\d+)?(?:/[A-Za-z0-9._~/-]*)?", url or ""))


def new_topic():
    return "cmb_" + secrets.token_hex(12)                     # 28 chars of [a-z0-9_]


def new_secret():
    return secrets.token_urlsafe(48)                          # 64 chars of [A-Za-z0-9_-]


def write_private(path: Path, values: dict, header: str):
    """Write KEY=VALUE lines readable only by the current user (0600 on macOS/Linux)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        os.chmod(path.parent, 0o700)
    body = header + "".join(f"{k}={v}\n" for k, v in values.items() if v)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
        f.write(body)
    os.replace(tmp, path)
    if os.name != "nt":
        os.chmod(path, 0o600)


# ---------------------------------------------------------------- name, storage, profile
def choose_name(args, profile):
    default = profile.get("prefix") or P.DEFAULT_PREFIX
    print("Bridge name. Your values are stored as <NAME>_NTFY_SERVER, <NAME>_NTFY_TOPIC and\n"
          "<NAME>_HMAC_SECRET. Use a different name for every bridge on this machine.")
    name = (args.name or ask("   Name (A-Z, 0-9, _)", default=default, yes=args.yes)).strip().upper()
    if not P.PREFIX_RE.fullmatch(name):
        raise SystemExit(f"bad name {name!r}: use 2-32 of A-Z, 0-9 and _, starting with a letter")
    os.environ["BRIDGE_PREFIX"] = name                        # this process now uses the chosen name
    return name


def choose_store(args, profile):
    if os.name != "nt":
        if args.store == "env":
            print("   Note: on macOS/Linux the values go to a private file (mode 600), not to\n"
                  "   environment variables, which would need a readable shell profile.")
        return "file"
    default = profile.get("store") or "env"
    store = args.store or ask("   Store the values in Windows user environment variables (env) or a "
                              "private file (file)", default=default, yes=args.yes).strip().lower()
    if store not in ("env", "file"):
        raise SystemExit("answer env or file")
    return store


def write_profile(data):
    path = P.profile_path()
    merged = P.read_profile()
    merged.update(data)
    path.write_text(json.dumps(merged, indent=2) + "\n", encoding="utf-8")
    return path


def set_user_env(values):
    """Windows: store values as user environment variables (HKCU\\Environment) and tell Windows."""
    if os.name != "nt" or os.environ.get("BRIDGE_NO_REGISTRY"):
        raise SystemExit("environment-variable storage is only available on Windows")
    import ctypes
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_SET_VALUE) as k:
        for name, value in values.items():
            winreg.SetValueEx(k, name, 0, winreg.REG_SZ, value)
    result = ctypes.c_ulong()
    ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x001A, 0, "Environment", 0x0002, 5000,
                                             ctypes.byref(result))


def save_settings(values, store):
    """values use canonical BRIDGE_* names; they are stored under this bridge's real names."""
    real = {P.real_name(k): v for k, v in values.items() if v}
    if store == "env":
        set_user_env(real)
        return "Windows user environment variables: " + ", ".join(real)
    path = P.settings_file()
    merged = P.read_settings_file(path)
    merged.update(real)
    write_private(path, merged, "# Claude <-> Muse bridge settings. Private: never commit, paste or share.\n")
    return str(path)


def warn_stale(values):
    """A process environment variable wins over everything else: warn if one differs."""
    stale = [P.real_name(n) for n in PAIRING_KEYS
             if os.environ.get(P.real_name(n)) and os.environ.get(P.real_name(n)) != values[n]]
    if stale:
        print("   WARNING: this terminal has different values for " + ", ".join(stale) + ".\n"
              "   They win over what was just saved. Open a new terminal; if they persist, remove them\n"
              "   from your shell profile, Windows variables or supervisor config.")


def show_fingerprint():
    fp = P.fingerprint()
    print(f"\nFingerprint of bridge {P.prefix()} (safe to share; both sides must print the same three values):")
    print(f"  server  {fp['server']}")
    print(f"  topic   {fp['topic']}")
    print(f"  secret  {fp['secret']}")
    return fp


def install_claude_files(repo: Path, command: str, yes=False):
    home = Path.home() / ".claude"
    skill = "muse-bridge" if command == "muse" else f"{command}-bridge"
    pairs = ((repo / "claude" / "commands" / "muse.md", home / "commands" / f"{command}.md"),
             (repo / "claude" / "skills" / "muse-bridge" / "SKILL.md", home / "skills" / skill / "SKILL.md"))
    for src, dst in pairs:
        if not src.is_file():
            print(f"  skipped: {src} is missing")
            continue
        if dst.exists() and not confirm(f"  {dst} exists. Replace it?", default=False, yes=yes):
            print(f"  kept {dst}")
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        text = src.read_text(encoding="utf-8").replace("<bridge-repo>", str(repo))
        text = text.replace("name: muse-bridge", f"name: {skill}").replace("`/muse`", f"`/{command}`")
        dst.write_text(text, encoding="utf-8", newline="\n")
        print(f"  installed {dst}")
    print(f"  In Claude Code, type /{command} <task>.")


# ---------------------------------------------------------------- roles
def setup_claude(args):
    print("Claude <-> Muse bridge: setup for Claude's machine\n")
    profile = P.read_profile()
    name = choose_name(args, profile)
    store = choose_store(args, profile)
    current = {k: P.get_env(k) for k in PAIRING_KEYS}

    print("\nDoorbell server. Pings only say 'sync now' and are signed, so any ntfy server works.\n"
          "   Most private: your own ntfy server (https://docs.ntfy.sh/install/).\n"
          "   Simplest: a public one such as https://ntfy.sh (if the worker's network allows it).")
    server = args.server or ask("   ntfy server URL (https://...)", default=current["BRIDGE_NTFY_SERVER"] or None,
                                yes=args.yes)
    server = server.rstrip("/")
    if not valid_server(server):
        raise SystemExit(f"not a valid https:// server URL: {server!r}")

    have = current["BRIDGE_NTFY_TOPIC"] and current["BRIDGE_HMAC_SECRET"]
    rotate = args.rotate
    if have and not rotate and not args.keep:
        rotate = not confirm(f"\nBridge {name} already has a topic and secret. Keep them?", default=True,
                             yes=args.yes)
    if have and not rotate:
        topic, secret = current["BRIDGE_NTFY_TOPIC"], current["BRIDGE_HMAC_SECRET"]
        print("   Keeping the existing topic and secret.")
    else:
        topic, secret = new_topic(), new_secret()
        print("   Created a new topic and secret (not shown). The worker needs the new pairing file.")
    values = {"BRIDGE_NTFY_SERVER": server, "BRIDGE_NTFY_TOPIC": topic, "BRIDGE_HMAC_SECRET": secret}

    command = (args.command or profile.get("command") or "muse").strip().lower()
    if not COMMAND_RE.fullmatch(command):
        raise SystemExit(f"bad command name {command!r}: lowercase letters, digits and '-'")
    write_profile({"prefix": name, "store": store, "command": command})
    where = save_settings(values, store)
    print(f"\nSaved bridge {name} to {where}")
    warn_stale(values)

    default_out = str(Path.home() / f"{name.lower()}-pairing.env")
    out = Path(args.pairing_out or ask("\nWhere to write the one-time pairing file for the worker",
                                       default=default_out, yes=args.yes)).expanduser()
    try:
        out.resolve().relative_to(REPO.resolve())
        raise SystemExit("refusing to write the pairing file inside the bridge repo; choose another folder")
    except ValueError:
        pass
    write_private(out, values,
                  "# One-time pairing file for the bridge worker. Contains secrets.\n"
                  "# Move it to the worker privately, import it there, then delete every copy.\n")
    print(f"   Wrote {out}\n   Give it to the worker over a private channel (a file upload, never pasted text),\n"
          "   then the worker runs: python3 _bridge/bridge_setup.py worker --pairing <that file>")

    install = args.install
    if install is None:
        if not args.command and not args.yes:
            command = ask("\nSlash command name for this bridge in Claude Code", default=command).strip().lower()
            if not COMMAND_RE.fullmatch(command):
                raise SystemExit(f"bad command name {command!r}: lowercase letters, digits and '-'")
            write_profile({"command": command})
        install = confirm(f"Install /{command} and its skill into ~/.claude?", default=True, yes=args.yes)
    if install:
        install_claude_files(REPO, command, yes=args.yes)
    show_fingerprint()
    print("\nNext: python _bridge/claude_side.py check   (see SETUP.md for the remaining steps)")
    return 0


def setup_worker(args):
    print("Claude <-> Muse bridge: setup for the worker's machine\n")
    profile = P.read_profile()
    name = choose_name(args, profile)
    store = choose_store(args, profile)
    src = Path(args.pairing or ask("Path to the pairing file from Claude's machine", yes=False)).expanduser()
    values = P.read_settings_file(src)
    missing = [k for k in PAIRING_KEYS if not values.get(k)]
    if missing:
        raise SystemExit(f"{src} is not a pairing file (missing {', '.join(missing)})")
    if not valid_server(values["BRIDGE_NTFY_SERVER"]):
        raise SystemExit("the pairing file has an invalid server URL")
    if not P.TOPIC_RE.fullmatch(values["BRIDGE_NTFY_TOPIC"]) or len(values["BRIDGE_HMAC_SECRET"]) < 32:
        raise SystemExit("the pairing file has an invalid topic or secret")
    values = {k: values[k] for k in PAIRING_KEYS}
    write_profile({"prefix": name, "store": store})
    print(f"Saved bridge {name} to {save_settings(values, store)}")
    warn_stale(values)
    if confirm(f"Delete the pairing file {src} now?", default=True, yes=args.yes):
        src.unlink()
        print("Deleted. Delete any other copy too (downloads, chat uploads, the owner's machine).")
    show_fingerprint()
    print("\nCompare it with Claude's fingerprint, then start the listener (MUSE_SETUP.md / WORKER_SETUP.md).")
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="role", required=True)
    c = sub.add_parser("claude", help="set up Claude's machine")
    c.add_argument("--name", help="this bridge's settings name (prefix), e.g. MUSE_WORK")
    c.add_argument("--store", choices=("env", "file"), help="Windows: env vars or a private file")
    c.add_argument("--server")
    c.add_argument("--pairing-out")
    c.add_argument("--command", help="slash command name in Claude Code (default muse)")
    g = c.add_mutually_exclusive_group()
    g.add_argument("--rotate", action="store_true", help="always create a new topic and secret")
    g.add_argument("--keep", action="store_true", help="keep an existing topic and secret")
    i = c.add_mutually_exclusive_group()
    i.add_argument("--install", dest="install", action="store_true", default=None)
    i.add_argument("--no-install", dest="install", action="store_false")
    c.add_argument("--yes", action="store_true", help="accept the defaults without asking")
    w = sub.add_parser("worker", help="set up the worker's machine from a pairing file")
    w.add_argument("--name")
    w.add_argument("--store", choices=("env", "file"))
    w.add_argument("--pairing")
    w.add_argument("--yes", action="store_true")
    sub.add_parser("fingerprint", help="print the values both sides compare")
    args = ap.parse_args()
    if args.role == "claude":
        return setup_claude(args)
    if args.role == "worker":
        return setup_worker(args)
    show_fingerprint()
    return 0


if __name__ == "__main__":
    sys.exit(main())

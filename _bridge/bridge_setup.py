#!/usr/bin/env python3
"""
Interactive setup for the Claude <-> Muse bridge. Never prints a secret.

  Claude's machine (the owner's computer):
      python _bridge/bridge_setup.py claude
    - asks for the ntfy server (no silent default)
    - creates the doorbell topic and HMAC secret (or keeps / rotates them)
    - writes them to the private settings file (see bridge_ping.py)
    - writes a one-time PAIRING FILE for the worker (instead of copy/paste)
    - installs the /muse command and the muse-bridge skill for Claude Code
    - prints the fingerprint the worker must match

  The worker's machine (Muse or another agent):
      python3 _bridge/bridge_setup.py worker --pairing /path/to/bridge-pairing.env
    - imports the pairing file into the worker's settings file
    - offers to delete the pairing file
    - prints the fingerprint; it must equal Claude's

  Either side, any time:
      python _bridge/bridge_setup.py fingerprint

Every question also has a flag, so the wizard can run unattended
(--server, --pairing-out, --rotate/--keep, --install/--no-install, --yes).
"""
import argparse
import os
import re
import secrets
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(HERE))
import bridge_ping as P  # noqa: E402

PAIRING_KEYS = ("BRIDGE_NTFY_SERVER", "BRIDGE_NTFY_TOPIC", "BRIDGE_HMAC_SECRET")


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


def save_settings(values):
    path = P.settings_file()
    merged = P.read_settings_file(path)
    merged.update({k: v for k, v in values.items() if v})
    write_private(path, merged, "# Claude <-> Muse bridge settings. Private: never commit, paste or share.\n")
    return path


def show_fingerprint():
    fp = P.fingerprint()
    print("\nFingerprint (safe to share; both sides must print the same three values):")
    print(f"  server  {fp['server']}")
    print(f"  topic   {fp['topic']}")
    print(f"  secret  {fp['secret']}")
    return fp


def install_claude_files(repo: Path, yes=False):
    home = Path.home() / ".claude"
    pairs = ((repo / "claude" / "commands" / "muse.md", home / "commands" / "muse.md"),
             (repo / "claude" / "skills" / "muse-bridge" / "SKILL.md", home / "skills" / "muse-bridge" / "SKILL.md"))
    for src, dst in pairs:
        if not src.is_file():
            print(f"  skipped: {src} is missing")
            continue
        if dst.exists() and not confirm(f"  {dst} exists. Replace it?", default=False, yes=yes):
            print(f"  kept {dst}")
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        text = src.read_text(encoding="utf-8").replace("<bridge-repo>", str(repo))
        dst.write_text(text, encoding="utf-8", newline="\n")
        print(f"  installed {dst}")


# ---------------------------------------------------------------- roles
def setup_claude(args):
    print("Claude <-> Muse bridge: setup for Claude's machine\n")
    current = P.read_settings_file()

    print("1) Doorbell server. Pings only say 'sync now' and are signed, so any ntfy server works.\n"
          "   Most private: your own ntfy server (https://docs.ntfy.sh/install/).\n"
          "   Simplest: a public one such as https://ntfy.sh (if the worker's network allows it).")
    server = args.server or ask("   ntfy server URL (https://...)", default=current.get("BRIDGE_NTFY_SERVER"),
                                yes=args.yes)
    server = server.rstrip("/")
    if not valid_server(server):
        raise SystemExit(f"not a valid https:// server URL: {server!r}")

    have = current.get("BRIDGE_NTFY_TOPIC") and current.get("BRIDGE_HMAC_SECRET")
    rotate = args.rotate
    if have and not rotate and not args.keep:
        rotate = not confirm("2) A topic and secret already exist. Keep them?", default=True, yes=args.yes)
    if have and not rotate:
        topic, secret = current["BRIDGE_NTFY_TOPIC"], current["BRIDGE_HMAC_SECRET"]
        print("2) Keeping the existing topic and secret.")
    else:
        topic, secret = new_topic(), new_secret()
        print("2) Created a new topic and secret (not shown). The worker needs the new pairing file.")

    path = save_settings({"BRIDGE_NTFY_SERVER": server, "BRIDGE_NTFY_TOPIC": topic, "BRIDGE_HMAC_SECRET": secret})
    print(f"3) Saved to {path}")
    stale = [n for n in PAIRING_KEYS if os.environ.get(n) and os.environ.get(n) != {
        "BRIDGE_NTFY_SERVER": server, "BRIDGE_NTFY_TOPIC": topic, "BRIDGE_HMAC_SECRET": secret}[n]]
    if stale:
        print("   WARNING: this terminal has different values in its environment, and they win over the file:\n"
              f"   {', '.join(stale)}. Remove them (and from your shell profile / Windows user variables).")

    default_out = str(Path.home() / "bridge-pairing.env")
    out = Path(args.pairing_out or ask("4) Where to write the one-time pairing file for the worker",
                                       default=default_out, yes=args.yes)).expanduser()
    try:
        out.resolve().relative_to(REPO.resolve())
        raise SystemExit("refusing to write the pairing file inside the bridge repo; choose another folder")
    except ValueError:
        pass
    write_private(out, {"BRIDGE_NTFY_SERVER": server, "BRIDGE_NTFY_TOPIC": topic, "BRIDGE_HMAC_SECRET": secret},
                  "# One-time pairing file for the bridge worker. Contains secrets.\n"
                  "# Move it to the worker privately, import it there, then delete every copy.\n")
    print(f"   Wrote {out}\n   Give it to the worker over a private channel (never chat, email or git),\n"
          "   then run on the worker: python3 _bridge/bridge_setup.py worker --pairing <that file>")

    install = args.install if args.install is not None else confirm(
        "5) Install the /muse command and muse-bridge skill into ~/.claude?", default=True, yes=args.yes)
    if install:
        install_claude_files(REPO, yes=args.yes)
    show_fingerprint()
    print("\nNext: python _bridge/claude_side.py check   (see SETUP.md for the remaining steps)")
    return 0


def setup_worker(args):
    print("Claude <-> Muse bridge: setup for the worker's machine\n")
    src = Path(args.pairing or ask("Path to the pairing file from Claude's machine", yes=False)).expanduser()
    values = P.read_settings_file(src)
    missing = [k for k in PAIRING_KEYS if not values.get(k)]
    if missing:
        raise SystemExit(f"{src} is not a pairing file (missing {', '.join(missing)})")
    if not valid_server(values["BRIDGE_NTFY_SERVER"]):
        raise SystemExit("the pairing file has an invalid server URL")
    if not P.TOPIC_RE.fullmatch(values["BRIDGE_NTFY_TOPIC"]) or len(values["BRIDGE_HMAC_SECRET"]) < 32:
        raise SystemExit("the pairing file has an invalid topic or secret")
    path = save_settings({k: values[k] for k in PAIRING_KEYS})
    print(f"Saved to {path}")
    stale = [n for n in PAIRING_KEYS if os.environ.get(n) and os.environ.get(n) != values[n]]
    if stale:
        print("WARNING: this environment has different values that win over the file: " + ", ".join(stale))
    if confirm(f"Delete the pairing file {src} now?", default=True, yes=args.yes):
        src.unlink()
        print("Deleted. Delete any other copy too (downloads, chat uploads, the owner's machine).")
    show_fingerprint()
    print("\nCompare it with Claude's fingerprint, then start the listener (WORKER_SETUP.md).")
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="role", required=True)
    c = sub.add_parser("claude", help="set up Claude's machine")
    c.add_argument("--server")
    c.add_argument("--pairing-out")
    g = c.add_mutually_exclusive_group()
    g.add_argument("--rotate", action="store_true", help="always create a new topic and secret")
    g.add_argument("--keep", action="store_true", help="keep an existing topic and secret")
    i = c.add_mutually_exclusive_group()
    i.add_argument("--install", dest="install", action="store_true", default=None)
    i.add_argument("--no-install", dest="install", action="store_false")
    c.add_argument("--yes", action="store_true", help="accept the defaults without asking")
    w = sub.add_parser("worker", help="set up the worker's machine from a pairing file")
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

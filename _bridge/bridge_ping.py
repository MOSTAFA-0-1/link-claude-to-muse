#!/usr/bin/env python3
"""
Signed doorbell pings for the Claude <-> Muse bridge (shared, dependency-free).

A ping is ONE line:   v1:<kind>:<unix-time>:<nonce>:<hmac-sha256>
  - kind is new_task or result_ready. No project name, no task id: the
    ping says only "something changed, go and sync".
  - The HMAC covers the topic and the message, keyed with
    BRIDGE_HMAC_SECRET (separate from the topic). Knowing the topic alone
    is not enough to send a ping that is accepted.
  - Pings older than MAX_SKEW seconds, or seen before (same nonce), are
    rejected — a captured ping cannot be replayed.
Even an accepted ping is NOT trusted: it only triggers a sync whose
content is verified separately (see claude_side.py / bridge_guard.py).

Each bridge clone has a NAME (default BRIDGE, see prefix()); the settings
below are named <NAME>_NTFY_SERVER etc. Shown here with the default name.
Settings, looked up in this order (the first one found wins):
  1. the process environment
  2. the settings file written by `bridge_setup.py`:
       Windows       %APPDATA%/claude-muse-bridge/<name>.env
       macOS/Linux   ~/.config/claude-muse-bridge/<name>.env   (mode 0600)
     or the file named by BRIDGE_SETTINGS_FILE
  3. Windows only: the User, then Machine, environment in the registry
     (skipped when BRIDGE_NO_REGISTRY is set)
`python bridge_ping.py fingerprint` shows where each value came from.

  BRIDGE_NTFY_SERVER   REQUIRED, https:// URL of the ntfy server (no silent default)
  BRIDGE_NTFY_TOPIC    the ntfy topic, 16-64 chars of [A-Za-z0-9_-] (treat as a secret)
  BRIDGE_HMAC_SECRET   at least 32 characters, shared by both sides
  BRIDGE_NTFY_TIMEOUT  optional, seconds for one publish, default 30 (slow proxies)
"""
import hashlib
import hmac
import os
import re
import secrets
import sys
import time
import urllib.request
from pathlib import Path

VERSION = "v1"
KINDS = ("new_task", "result_ready")
MAX_SKEW = 300
TOPIC_RE = re.compile(r"[A-Za-z0-9_-]{16,64}")
NONCE_RE = re.compile(r"[0-9a-f]{24}")


SETTING_NAMES = ("BRIDGE_NTFY_SERVER", "BRIDGE_NTFY_TOPIC", "BRIDGE_HMAC_SECRET", "BRIDGE_NTFY_TIMEOUT")

# ---------------------------------------------------------------- one name per bridge
# Several bridges can live on one machine. Each clone has its own NAME (a prefix,
# default BRIDGE), kept in <repo>/.bridge-local.json (gitignored, per machine).
# Its settings are then <NAME>_NTFY_SERVER, <NAME>_NTFY_TOPIC, <NAME>_HMAC_SECRET,
# <NAME>_NTFY_TIMEOUT, and its settings file is claude-muse-bridge/<name>.env.
# Code always asks for the canonical BRIDGE_* name; real_name() maps it.
DEFAULT_PREFIX = "BRIDGE"
PREFIX_RE = re.compile(r"[A-Z][A-Z0-9_]{0,30}[A-Z0-9]")
REPO_ROOT = Path(__file__).resolve().parent.parent
PROFILE_NAME = ".bridge-local.json"


def profile_path(root=None):
    explicit = os.environ.get("BRIDGE_PROFILE_FILE", "")
    if explicit and root is None:
        return Path(explicit)
    return Path(root or REPO_ROOT) / PROFILE_NAME


def read_profile(root=None):
    import json
    try:
        data = json.loads(profile_path(root).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def prefix():
    """This clone's settings name: BRIDGE_PREFIX env > .bridge-local.json > BRIDGE."""
    name = os.environ.get("BRIDGE_PREFIX") or read_profile().get("prefix") or DEFAULT_PREFIX
    if not PREFIX_RE.fullmatch(name):
        raise SystemExit(f"bad bridge name {name!r}: use 2-32 of A-Z, 0-9 and _, starting with a letter")
    return name


def real_name(name):
    """BRIDGE_NTFY_TOPIC -> <NAME>_NTFY_TOPIC for this clone (other names unchanged)."""
    if name in SETTING_NAMES:
        return prefix() + name[len("BRIDGE"):]
    return name


def settings_file():
    explicit = os.environ.get("BRIDGE_SETTINGS_FILE", "")
    if explicit:
        return Path(explicit)
    if os.name == "nt":
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "claude-muse-bridge" / f"{prefix().lower()}.env"


def read_settings_file(path=None):
    """KEY=VALUE lines; '#' comments and blank lines ignored. Missing file -> {}."""
    path = Path(path) if path else settings_file()
    out = {}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return out
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
            v = v[1:-1]
        out[k] = v
    return out


def _registry(name):
    if os.name != "nt" or os.environ.get("BRIDGE_NO_REGISTRY"):
        return ""
    try:
        import winreg
        for hive, key in ((winreg.HKEY_CURRENT_USER, r"Environment"),
                          (winreg.HKEY_LOCAL_MACHINE,
                           r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment")):
            try:
                with winreg.OpenKey(hive, key) as k:
                    return str(winreg.QueryValueEx(k, name)[0])
            except OSError:
                continue
    except ImportError:
        pass
    return ""


def get_env_with_source(name):
    """(value, source) where source is 'process', 'file', 'registry' or 'missing'.
    `name` is the canonical BRIDGE_* name; this clone's real name is looked up."""
    name = real_name(name)
    val = os.environ.get(name, "")
    if val:
        return val, "process"
    val = read_settings_file().get(name, "")
    if val:
        return val, "file"
    val = _registry(name)
    if val:
        return val, "registry"
    return "", "missing"


def get_env(name):
    return get_env_with_source(name)[0]


def load_settings():
    """Returns (server, topic, secret) or raises SystemExit naming what is missing (never the values)."""
    topic = get_env("BRIDGE_NTFY_TOPIC")
    secret = get_env("BRIDGE_HMAC_SECRET")
    server = get_env("BRIDGE_NTFY_SERVER").rstrip("/")
    if not TOPIC_RE.fullmatch(topic or ""):
        raise SystemExit(f"{real_name('BRIDGE_NTFY_TOPIC')} is missing or not 16-64 chars of [A-Za-z0-9_-]")
    if len(secret) < 32:
        raise SystemExit(f"{real_name('BRIDGE_HMAC_SECRET')} is missing or shorter than 32 characters")
    if not server:
        raise SystemExit(f"{real_name('BRIDGE_NTFY_SERVER')} is missing: set the ntfy server both sides use "
                         "(run bridge_setup.py, or see SETUP.md)")
    if not server.startswith("https://"):
        raise SystemExit(f"{real_name('BRIDGE_NTFY_SERVER')} must be an https:// URL")
    return server, topic, secret


def _mac(secret, topic, msg):
    return hmac.new(secret.encode(), f"{topic}\n{msg}".encode(), hashlib.sha256).hexdigest()


def sign(kind, secret, topic, now=None, nonce=None):
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {KINDS}")
    ts = int(now if now is not None else time.time())
    msg = f"{VERSION}:{kind}:{ts}:{nonce or secrets.token_hex(12)}"
    return f"{msg}:{_mac(secret, topic, msg)}"


class Verifier:
    def __init__(self, secret, topic, max_skew=MAX_SKEW):
        self.secret, self.topic, self.max_skew = secret, topic, max_skew
        self.seen = {}

    def verify(self, body, now=None):
        """Returns (kind, None) for a valid ping, else (None, reason)."""
        now = time.time() if now is None else now
        parts = (body or "").strip().split(":")
        if len(parts) != 5 or parts[0] != VERSION:
            return None, "bad format"
        _v, kind, ts, nonce, mac = parts
        if kind not in KINDS or not ts.isdigit() or not NONCE_RE.fullmatch(nonce):
            return None, "bad fields"
        if not hmac.compare_digest(mac, _mac(self.secret, self.topic, ":".join(parts[:4]))):
            return None, "bad signature"
        if abs(now - int(ts)) > self.max_skew:
            return None, "stale"
        for n, t in list(self.seen.items()):
            if now - t > 2 * self.max_skew:
                del self.seen[n]
        if nonce in self.seen:
            return None, "replay"
        self.seen[nonce] = now
        return kind, None


def publish(kind, settings=None):
    """Send one signed ping. Asks ntfy not to cache it and not to forward it to Firebase."""
    server, topic, secret = settings or load_settings()
    try:
        timeout = max(5.0, min(float(get_env("BRIDGE_NTFY_TIMEOUT") or 30), 300.0))
    except ValueError:
        timeout = 30.0
    req = urllib.request.Request(
        f"{server}/{topic}", data=sign(kind, secret, topic).encode(), method="POST",
        headers={"Cache": "no", "Firebase": "no", "User-Agent": "bridge-notify"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        if resp.status >= 300:
            raise SystemExit(f"notify failed: HTTP {resp.status}")


# ---------------------------------------------------------------- pairing check
FINGERPRINT_MESSAGE = "claude-muse-bridge fingerprint v1"


def fingerprint(settings=None):
    """Values both sides can compare in chat without revealing anything:
    the server, a hash of the topic and an HMAC made with the secret."""
    server, topic, secret = settings or load_settings()
    return {
        "server": server,
        "topic": hashlib.sha256(topic.encode()).hexdigest()[:12],
        "secret": hmac.new(secret.encode(), FINGERPRINT_MESSAGE.encode(), hashlib.sha256).hexdigest()[:12],
    }


def main(argv):
    if argv[1:] == ["fingerprint"]:
        fp = fingerprint()
        print(f"bridge name {prefix()}")
        for name in ("BRIDGE_NTFY_SERVER", "BRIDGE_NTFY_TOPIC", "BRIDGE_HMAC_SECRET"):
            print(f"{real_name(name):28} from {get_env_with_source(name)[1]}")
        print(f"server      {fp['server']}")
        print(f"topic       {fp['topic']}")
        print(f"secret      {fp['secret']}")
        print("Both sides must print the same three values.")
        return 0
    if argv[1:] == ["where"]:
        load_settings()                          # exits with a clear message if anything is missing
        print(f"ok   bridge {prefix()}: settings valid ({settings_file()})")
        return 0
    raise SystemExit("usage: bridge_ping.py fingerprint | where")


if __name__ == "__main__":
    sys.exit(main(sys.argv))

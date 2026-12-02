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

Settings, looked up in this order (the first one found wins):
  1. the process environment
  2. the settings file written by `bridge_setup.py`:
       Windows       %APPDATA%/claude-muse-bridge/bridge.env
       macOS/Linux   ~/.config/claude-muse-bridge/bridge.env   (mode 0600)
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


def settings_file():
    explicit = os.environ.get("BRIDGE_SETTINGS_FILE", "")
    if explicit:
        return Path(explicit)
    if os.name == "nt":
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "claude-muse-bridge" / "bridge.env"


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
    """(value, source) where source is 'process', 'file', 'registry' or 'missing'."""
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
        raise SystemExit("BRIDGE_NTFY_TOPIC is missing or not 16-64 chars of [A-Za-z0-9_-]")
    if len(secret) < 32:
        raise SystemExit("BRIDGE_HMAC_SECRET is missing or shorter than 32 characters")
    if not server:
        raise SystemExit("BRIDGE_NTFY_SERVER is missing: set the ntfy server both sides use "
                         "(run bridge_setup.py, or see SETUP.md)")
    if not server.startswith("https://"):
        raise SystemExit("BRIDGE_NTFY_SERVER must be an https:// URL")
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
        for name in ("BRIDGE_NTFY_SERVER", "BRIDGE_NTFY_TOPIC", "BRIDGE_HMAC_SECRET"):
            print(f"{name:20} from {get_env_with_source(name)[1]}")
        print(f"server      {fp['server']}")
        print(f"topic       {fp['topic']}")
        print(f"secret      {fp['secret']}")
        print("Both sides must print the same three values.")
        return 0
    raise SystemExit("usage: bridge_ping.py fingerprint")


if __name__ == "__main__":
    sys.exit(main(sys.argv))

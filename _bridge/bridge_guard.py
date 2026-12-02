#!/usr/bin/env python3
"""
Safety rules for the Claude <-> Muse bridge (shared, dependency-free).

Language support comes from PRESETS (flutter, node, python, generic). A
preset says which folders a code patch may change, which dependency files
are HELD for the owner's approval, where tests live, and how to read the
project's known packages. Each project gets one preset (auto-detected,
changeable with `claude_side.py preset <slug> <name>`).

Used by:
  - bridge.py       : checks files before they are sent or returned
  - claude_side.py  : verifies every incoming commit and every result patch
                      on Claude's machine (the authoritative check)
  - bridge-guard.yml: GitHub Actions alarm (advisory only — a pushed
                      workflow edit can switch it off; the local check cannot)

CI usage:  python bridge_guard.py ci <before-sha> <after-sha>
"""
import fnmatch
import re
import subprocess
import sys
from pathlib import Path

ARTIFACT_KINDS = ("code", "pages", "media", "misc")
TASK_ID_RE = re.compile(r"[0-9a-f]{12}")
SLUG_RE = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?")
SAFE_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
WIN_RESERVED = {"con", "prn", "aux", "nul"} | {f"com{i}" for i in range(1, 10)} | {f"lpt{i}" for i in range(1, 10)}

MAX_SEND_FILE = 5 * 1024 * 1024        # one file Claude sends to Muse
MAX_SEND_TOTAL = 20 * 1024 * 1024      # one task
MAX_RESULT_FILE = 50 * 1024 * 1024     # one file Muse returns (GitHub hard limit is 100 MB)
MAX_PATCH_BYTES = 1024 * 1024

EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"

BLOCKED_NAMES = (
    ".env", ".env.*", "*.env", "*.jks", "*.keystore", "*.p12", "*.pfx", "*.pem", "*.key", "*.ppk",
    "*.mobileprovision", "*.p8", "key.properties", "local.properties", "google-services.json",
    "googleservice-info.plist", "firebase_options.dart", "id_rsa*", "id_dsa*", "id_ecdsa*",
    "id_ed25519*", "credentials*.json", "*service-account*.json", "*service_account*.json",
    ".npmrc", ".pypirc", ".netrc", "secrets.*", "*.secret", "bridge_config.json",
)

SECRET_PATTERNS = [
    ("private key block", rb"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    ("AWS access key id", rb"\bAKIA[0-9A-Z]{16}\b"),
    ("Google API key", rb"\bAIza[0-9A-Za-z_\-]{35}\b"),
    ("GitHub token", rb"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{60,})\b"),
    ("Slack token", rb"\bxox[abprs]-[A-Za-z0-9-]{10,}"),
    ("Stripe live key", rb"\b[rs]k_live_[A-Za-z0-9]{20,}"),
    ("AI provider key", rb"\bsk-(?:ant-|proj-)?[A-Za-z0-9_\-]{32,}"),
    ("bridge secret assignment", rb"BRIDGE_(?:HMAC_SECRET|NTFY_TOPIC)\s*[=:]\s*['\"]?[A-Za-z0-9_\-]{8,}"),
]
_SECRET_RES = [(label, re.compile(p)) for label, p in SECRET_PATTERNS]

# ---------------------------------------------------------------- presets
PRESETS = {
    "flutter": {
        "detect": ("pubspec.yaml",),
        "allowed": ("lib/", "test/"),
        "hold": ("pubspec.yaml", "pubspec.lock"),
        "tests": ("test/",),
    },
    "node": {
        "detect": ("package.json",),
        "allowed": ("src/", "lib/", "test/", "tests/", "__tests__/"),
        "hold": ("package.json", "package-lock.json", "npm-shrinkwrap.json", "yarn.lock",
                 "pnpm-lock.yaml", "bun.lock", "bun.lockb"),
        "tests": ("test/", "tests/", "__tests__/"),
    },
    "python": {
        "detect": ("pyproject.toml", "requirements.txt", "setup.py", "setup.cfg", "Pipfile"),
        "allowed": ("src/", "tests/", "test/"),
        "hold": ("pyproject.toml", "requirements.txt", "requirements-dev.txt", "setup.py", "setup.cfg",
                 "Pipfile", "Pipfile.lock", "poetry.lock", "uv.lock"),
        "tests": ("tests/", "test/"),
    },
    "generic": {
        "detect": (),
        "allowed": ("src/", "lib/", "test/", "tests/", "docs/"),
        "hold": (),
        "tests": ("test/", "tests/"),
    },
}
DEFAULT_PRESET = "generic"
PATCH_DEFAULT_ALLOWED = PRESETS["flutter"]["allowed"]     # kept for older configs
PATCH_HOLD = PRESETS["flutter"]["hold"]

# A patch may never touch these, whatever a project's allowed paths say.
ALWAYS_BLOCKED_PREFIXES = (".github/", ".gitlab/", ".circleci/", ".buildkite/", ".husky/", ".devcontainer/",
                           ".vscode/", ".idea/")
ALWAYS_BLOCKED_FILES = (".gitlab-ci.yml", "jenkinsfile", "azure-pipelines.yml", "bitbucket-pipelines.yml",
                        "dockerfile", "makefile", "claude.md", "agents.md")


def get_preset(name):
    if name not in PRESETS:
        raise ValueError(f"unknown preset {name!r}; choose one of {', '.join(PRESETS)}")
    return PRESETS[name]


def detect_preset(project_dir):
    """Pick a preset from the files at the project root. Falls back to 'generic'."""
    root = Path(project_dir)
    for name, p in PRESETS.items():
        if any((root / f).is_file() for f in p["detect"]):
            return name
    return DEFAULT_PRESET


# ---------------------------------------------------------------- names / ids
def task_id_ok(s):
    return bool(TASK_ID_RE.fullmatch(s or ""))


def slug_ok(s):
    return bool(SLUG_RE.fullmatch(s or ""))


def slugify(name):
    """Local folder name -> bridge slug. 'Shop_App' -> 'shop-app', 'A.B.C' -> 'a-b-c'."""
    s = re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")[:64].strip("-")
    if not slug_ok(s):
        raise ValueError(f"cannot derive a slug from {name!r}; use ASCII letters or digits in the folder name")
    return s


def safe_name(n):
    """One flat file name that is safe on Windows, macOS and Linux."""
    if not SAFE_NAME_RE.fullmatch(n or "") or n.endswith("."):
        return False
    return n.split(".")[0].lower() not in WIN_RESERVED


def blocked_name(name):
    low = name.lower()
    for pat in BLOCKED_NAMES:
        if fnmatch.fnmatchcase(low, pat):
            return f"file name matches the secret block list ({pat})"
    return None


def scan_secrets(data: bytes):
    head = data[: 8 * 1024 * 1024]
    return [label for label, rx in _SECRET_RES if rx.search(head)]


def outgoing_file_problems(path: Path, max_size=MAX_SEND_FILE):
    """Everything that must stop a local file from entering the bridge repo."""
    if path.is_symlink():
        return ["is a symlink"]
    if not path.is_file():
        return ["is not a regular file"]
    probs = []
    reason = blocked_name(path.name)
    if reason:
        probs.append(reason)
    size = path.stat().st_size
    if size > max_size:
        probs.append(f"too large ({size} bytes > {max_size})")
    else:
        found = scan_secrets(path.read_bytes())
        if found:
            probs.append("contains what looks like a secret: " + ", ".join(found))
    return probs


# ---------------------------------------------------------------- paths in a project patch
def project_path_problem(p):
    """A repo-relative path inside a project, as written in a patch."""
    if not p or p.startswith("/") or "\\" in p or ":" in p or "\x00" in p:
        return "absolute or unusual path"
    for part in p.split("/"):
        low = part.lower()
        if part in ("", ".", ".."):
            return "path traversal"
        if low.startswith(".git"):
            return "touches git metadata (.git*)"
        if part.endswith((".", " ")) or "~" in part:
            return "Windows-ambiguous path component"
        if low.split(".")[0] in WIN_RESERVED:
            return "Windows reserved name"
    low_path = p.lower()
    if low_path.startswith(ALWAYS_BLOCKED_PREFIXES) or low_path.rsplit("/", 1)[-1] in ALWAYS_BLOCKED_FILES:
        return "CI, build, editor or agent-instruction file (never changed by a patch)"
    if blocked_name(p.rsplit("/", 1)[-1]):
        return "secret-like file name"
    return None


_HUNK_RE = re.compile(r"@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@")


def analyze_patch(data: bytes, allowed=PATCH_DEFAULT_ALLOWED, hold=PATCH_HOLD, allow_hold=False):
    """Decide what may happen with a patch BEFORE git sees it.
    verdict: ok | hold (dependency change, needs the user's yes) | reject."""
    reject, held, files = [], [], set()
    if len(data) > MAX_PATCH_BYTES:
        return {"verdict": "reject", "reasons": [f"patch larger than {MAX_PATCH_BYTES} bytes"], "files": []}
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return {"verdict": "reject", "reasons": ["patch is not UTF-8 text"], "files": []}
    lines = text.splitlines()
    if not any(ln.startswith("diff --git ") for ln in lines):
        return {"verdict": "reject", "reasons": ["not a git-format patch (produce it with `git diff`)"], "files": []}

    def add_path(raw, prefix):
        if raw.startswith('"'):
            reject.append("quoted path with special characters")
            return
        if raw == "/dev/null":
            return
        if prefix and raw.startswith(prefix):
            raw = raw[len(prefix):]
        elif prefix:
            reject.append(f"unexpected path prefix: {raw[:80]}")
            return
        files.add(raw)

    old_left = new_left = 0
    for ln in lines:
        if old_left > 0 or new_left > 0:          # inside a hunk: content, not headers
            tag = ln[:1]
            if tag == " ":
                old_left -= 1; new_left -= 1
            elif tag == "-":
                old_left -= 1
            elif tag == "+":
                new_left -= 1
            elif tag == "\\":
                pass
            else:
                reject.append("malformed hunk")
                old_left = new_left = 0
            continue
        if ln.startswith("@@"):
            m = _HUNK_RE.match(ln)
            if not m:
                reject.append("malformed hunk header")
                continue
            old_left = int(m.group(1)) if m.group(1) is not None else 1
            new_left = int(m.group(2)) if m.group(2) is not None else 1
        elif ln.startswith("diff --git "):
            rest = ln[len("diff --git "):]
            if rest.startswith('"'):
                reject.append("quoted path with special characters")
            else:
                half = (len(rest) - 1) // 2      # 'a/P b/P' for an unrenamed file
                a, b = rest[:half], rest[half + 1:]
                if a.startswith("a/") and b.startswith("b/") and a[2:] == b[2:]:
                    files.add(a[2:])
        elif ln.startswith("--- "):
            add_path(ln[4:].split("\t")[0], "a/")
        elif ln.startswith("+++ "):
            add_path(ln[4:].split("\t")[0], "b/")
        elif ln.startswith(("rename from ", "rename to ", "copy from ", "copy to ")):
            add_path(ln.split(" ", 2)[2], "")
        elif ln.startswith(("new file mode ", "deleted file mode ", "old mode ", "new mode ")):
            mode = ln.rsplit(" ", 1)[1]
            if mode != "100644":
                reject.append(f"file mode {mode} not allowed (only plain 100644 files)")
        elif ln.startswith("GIT binary patch") or ln.startswith("Binary files "):
            reject.append("binary patch")

    for f in sorted(files):
        prob = project_path_problem(f)
        if prob:
            reject.append(f"{f}: {prob}")
        elif f in hold:
            if not allow_hold:
                held.append(f"{f}: dependency change needs the user's approval")
        elif not any(f.startswith(a) for a in allowed):
            reject.append(f"{f}: outside allowed paths {list(allowed)}")
    if not files and not reject:
        reject.append("patch changes no files")
    verdict = "reject" if reject else ("hold" if held else "ok")
    return {"verdict": verdict, "reasons": reject + held, "files": sorted(files)}


# ---------------------------------------------------------------- risk scan (decides how much Claude reads)
COMMON_RISK_RULES = [
    ("process execution", r"\bsubprocess\.|\bos\.(?:system|popen|exec\w*|spawn\w*)\b|\bchild_process\b|"
                          r"\b(?:execSync|spawnSync|execFile)\b|\bRuntime\.getRuntime\(\)\.exec\b|"
                          r"\bProcess\s*\.\s*(?:run|start|runSync|killPid)\b"),
    ("dynamic code", r"\beval\s*\(|\bexec\s*\(|\bnew\s+Function\s*\(|\b__import__\s*\(|\bimportlib\b|"
                     r"\bpickle\.loads?\b|\bmarshal\.loads?\b"),
    ("raw network", r"\b(?:Socket|RawSocket|ServerSocket|HttpServer|HttpClient|WebSocket|RawDatagramSocket|"
                    r"XMLHttpRequest)\b|\bsocket\.socket\b|\bhttp\.client\b|\burllib\.request\b|"
                    r"\bfetch\s*\(|\b(?:requests|httpx|aiohttp|axios)\s*\.\s*\w+\s*\("),
    ("hard-coded URL", r"\b(?:https?|wss?|ftp)://[^\s'\"<>)]+"),
    ("hard-coded IP address", r"\b(?:\d{1,3}\.){3}\d{1,3}\b"),
    ("environment access", r"\bos\.environ\b|\bos\.getenv\b|\bprocess\.env\b|\bgetenv\s*\(|"
                           r"\bPlatform\s*\.\s*(?:environment|executable|resolvedExecutable|script|localHostname)\b"),
    ("file system write / delete", r"\bshutil\.rmtree\b|\bos\.(?:remove|unlink|rmdir)\b|\.unlink\s*\(|"
                                   r"\bfs\.(?:writeFile|appendFile|rm|rmSync|unlink|unlinkSync|writeFileSync)\b|"
                                   r"\.(?:write_text|write_bytes|writeAsString|writeAsBytes|openWrite|deleteSync)\s*\(|"
                                   r"\brm\s+-rf\b"),
    ("credential-like assignment", r"\b(?:password|passwd|token|api_?key|apiKey|secret)\b\s*[:=]"),
    ("decoding / obfuscation", r"\bbase64(?:Url)?\s*\.\s*(?:decode|b64decode)\b|\bbase64Decode\b|\batob\s*\(|"
                               r"\b(?:String\s*\.\s*)?fromCharCodes?\b|\bbytes\.fromhex\b|\bcodecs\.decode\b|"
                               r"\bBuffer\.from\s*\([^)]*['\"](?:base64|hex)['\"]"),
    ("long encoded literal", r"""['"][A-Za-z0-9+/=_-]{100,}['"]"""),
    ("date-conditioned logic", r"DateTime\s*\.\s*now\s*\(\s*\)\s*\.\s*(?:year|month|day|weekday|hour)\b|"
                               r"\bnew\s+Date\s*\(\s*\)\s*\.\s*get(?:FullYear|Month|Date|Day|Hours)\b|"
                               r"\b(?:datetime|date)\.(?:now|today)\s*\(\s*\)\s*\.\s*(?:year|month|day|hour)\b"),
]
PRESET_RISK_RULES = {
    "flutter": [
        ("native / reflective code", r"""['"]dart:(?:ffi|mirrors|developer|js|js_interop|js_util)['"]|\bIsolate\s*\.\s*spawnUri\b|\bDynamicLibrary\b"""),
        ("dart:io import", r"""import\s+['"]dart:io['"]"""),
        ("network package", r"package:(?:http|dio|web_socket_channel|socket_io_client|grpc|chopper|retrofit)/"),
        ("platform channel", r"\b(?:MethodChannel|EventChannel|BasicMessageChannel)\b"),
        ("clipboard / external launch", r"\bClipboard\s*\.|package:url_launcher/|\blaunchUrl(?:String)?\b"),
        ("credential storage", r"package:(?:flutter_secure_storage|shared_preferences)/"),
    ],
    "node": [
        ("native addon / VM", r"""\brequire\s*\(\s*['"](?:vm|worker_threads|node:vm|node:child_process)['"]|\bprocess\.dlopen\b"""),
        ("install script", r"""['"](?:pre|post)?install['"]\s*:"""),
    ],
    "python": [
        ("native / unsafe load", r"\bctypes\b|\bcffi\b|\byaml\.load\s*\((?![^)]*SafeLoader)"),
    ],
    "generic": [],
}
TEST_LINE_RE = re.compile(r"\b(?:expect|test|testWidgets|it|describe|assert\w*|self\.assert\w*)\s*\(|^\s*assert\s|"
                          r"^\s*def\s+test_\w*")
_COMMON_RES = [(label, re.compile(p)) for label, p in COMMON_RISK_RULES]
_PRESET_RES = {k: [(label, re.compile(p)) for label, p in v] for k, v in PRESET_RISK_RULES.items()}
_IMPORT_RES = {
    "flutter": re.compile(r"""(?:import|export)\s+['"]package:([a-z0-9_]+)/"""),
    "node": re.compile(r"""(?:\bfrom\s+|\brequire\s*\(\s*|\bimport\s*\(\s*|^\s*import\s+)['"]((?:@[\w.-]+/)?[\w.-]+)"""),
    "python": re.compile(r"""^\s*(?:from\s+([A-Za-z_]\w*)[\w.]*\s+import\b|import\s+([A-Za-z_]\w*))"""),
}
NODE_BUILTINS = {"fs", "path", "os", "url", "util", "events", "stream", "crypto", "assert", "buffer", "http", "https",
                 "net", "tls", "zlib", "querystring", "readline", "string_decoder", "timers", "dns", "dgram",
                 "child_process", "cluster", "vm", "worker_threads", "perf_hooks", "module", "process", "test"}
LARGE_DIFF_LINES, LARGE_DIFF_FILES = 400, 15


def patch_lines(data: bytes):
    """Yield (path, new_line_no, '+'|'-', text) for every added/removed line of a git patch."""
    text = data.decode("utf-8", "replace")
    path, old_left, new_left, new_no = None, 0, 0, 0
    for ln in text.splitlines():
        if old_left > 0 or new_left > 0:
            tag = ln[:1]
            if tag == " ":
                old_left -= 1; new_left -= 1; new_no += 1
            elif tag == "-":
                old_left -= 1
                yield path, new_no, "-", ln[1:]
            elif tag == "+":
                new_left -= 1; new_no += 1
                yield path, new_no - 1, "+", ln[1:]
            continue
        if ln.startswith("+++ "):
            p = ln[4:].split("\t")[0]
            path = p[2:] if p.startswith("b/") else path
        elif ln.startswith("--- "):
            p = ln[4:].split("\t")[0]
            if p.startswith("a/"):
                path = p[2:]
        elif ln.startswith("@@"):
            m = _HUNK_RE.match(ln)
            if m:
                old_left = int(m.group(1)) if m.group(1) is not None else 1
                new_left = int(m.group(2)) if m.group(2) is not None else 1
                new_no = int(re.search(r"\+(\d+)", ln).group(1))


def known_packages(pubspec_text):
    """Flutter: package names a project already uses (its own name and every dependency key)."""
    names = set(re.findall(r"(?m)^name:\s*([a-z0-9_]+)", pubspec_text))
    names |= set(re.findall(r"(?m)^  ([a-z0-9_]+):", pubspec_text))
    return names | {"flutter", "flutter_test", "meta", "collection"}


def project_known_packages(project_dir, preset):
    """Package names the project already depends on, or None when unknown (no new-package check)."""
    root = Path(project_dir)
    try:
        if preset == "flutter" and (root / "pubspec.yaml").is_file():
            return known_packages((root / "pubspec.yaml").read_text(encoding="utf-8", errors="replace"))
        if preset == "node" and (root / "package.json").is_file():
            import json
            data = json.loads((root / "package.json").read_text(encoding="utf-8", errors="replace"))
            names = {data.get("name", "")}
            for key in ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies"):
                names |= set((data.get(key) or {}).keys())
            return names | NODE_BUILTINS
        if preset == "python":
            names = set(getattr(sys, "stdlib_module_names", ()))
            if not names:
                return None
            for f in ("requirements.txt", "requirements-dev.txt", "pyproject.toml", "setup.cfg", "Pipfile"):
                fp = root / f
                if fp.is_file():
                    for m in re.finditer(r"(?m)^\s*['\"]?([A-Za-z0-9][A-Za-z0-9._-]*)",
                                         fp.read_text(encoding="utf-8", errors="replace")):
                        names.add(m.group(1).lower().replace("-", "_"))
            for child in list(root.iterdir()) + list((root / "src").iterdir() if (root / "src").is_dir() else []):
                names.add(child.stem.lower())
            return names
    except (OSError, ValueError):
        return None
    return None


def _import_name(preset, txt):
    rx = _IMPORT_RES.get(preset)
    m = rx.search(txt) if rx else None
    if not m:
        return None
    name = next(g for g in m.groups() if g)
    if preset == "node":
        if name.startswith(".") or name.startswith("node:"):
            return None
        return name if name.startswith("@") else name.split("/")[0]
    if preset == "python":
        return name.lower()
    return name


def risk_scan(data: bytes, known=None, max_flags=50, preset="flutter"):
    """Flags lines a normal change rarely needs. Clean = Claude reads only the summary.
    Returns {"tier": "summary"|"flagged", "flags": [...], "added": n, "removed": n, "files": n}."""
    flags, added, removed, files = [], 0, 0, set()
    removed_tests = 0
    rules = _COMMON_RES + _PRESET_RES.get(preset, [])
    test_dirs = PRESETS.get(preset, PRESETS[DEFAULT_PRESET])["tests"]
    for path, line_no, tag, txt in patch_lines(data):
        files.add(path)
        if tag == "-":
            removed += 1
            if path and path.startswith(test_dirs) and TEST_LINE_RE.search(txt):
                removed_tests += 1
            continue
        added += 1
        hits = [label for label, rx in rules if rx.search(txt)]
        name = _import_name(preset, txt)
        if name and known is not None and name not in known:
            hits.append(f"new package: {name}")
        for label in dict.fromkeys(hits):
            if len(flags) < max_flags:
                flags.append({"rule": label, "file": path, "line": line_no, "text": txt.strip()[:160]})
    if removed_tests:
        flags.append({"rule": "tests or assertions removed", "file": ",".join(test_dirs), "line": 0,
                      "text": f"{removed_tests} test/assert lines removed"})
    if added + removed > LARGE_DIFF_LINES or len(files) > LARGE_DIFF_FILES:
        flags.append({"rule": "large diff", "file": "", "line": 0,
                      "text": f"{added}+ {removed}- lines in {len(files)} files"})
    return {"tier": "flagged" if flags else "summary", "flags": flags,
            "added": added, "removed": removed, "files": len(files)}


# ---------------------------------------------------------------- incoming commits (Muse -> Claude)
def parse_raw_z(out: str):
    """Parse `git diff --raw -z --no-renames` into (status, old_mode, new_mode, new_sha, path)."""
    entries, parts, i = [], out.split("\x00"), 0
    while i < len(parts) - 1:
        meta = parts[i]
        if not meta.startswith(":"):
            i += 1
            continue
        old_mode, new_mode, _old_sha, new_sha, status = meta[1:].split(" ")
        entries.append((status[0], old_mode, new_mode, new_sha, parts[i + 1]))
        i += 2
    return entries


def incoming_problems(entries, has_task, has_project):
    """The ONLY changes Muse (or anyone holding its deploy key) may bring in:
       projects/<slug>/outbox/<task_id>/<file>   for a task Claude created
       projects/<slug>/artifacts/<kind>/<file>   for an existing project
    Additions and edits of plain files only. Anything else = quarantine."""
    probs = []
    for status, _om, new_mode, _sha, path in entries:
        if status not in ("A", "M"):
            probs.append(f"{path}: change type {status} not allowed (only add/modify)")
            continue
        if new_mode != "100644":
            probs.append(f"{path}: mode {new_mode} not allowed")
            continue
        parts = path.split("/")
        if len(parts) != 5 or parts[0] != "projects" or not slug_ok(parts[1]) or not safe_name(parts[4]):
            probs.append(f"{path}: outside the paths Muse may write")
            continue
        slug, box, sub, name = parts[1], parts[2], parts[3], parts[4]
        if box == "outbox":
            if not task_id_ok(sub):
                probs.append(f"{path}: bad task id")
            elif not has_task(slug, sub):
                probs.append(f"{path}: no task {slug}/{sub} was ever sent")
            elif blocked_name(name) and name != "result.json":
                probs.append(f"{path}: blocked file name")
        elif box == "artifacts":
            if sub not in ARTIFACT_KINDS:
                probs.append(f"{path}: unknown artifact kind")
            elif not has_project(slug):
                probs.append(f"{path}: unknown project {slug}")
        else:
            probs.append(f"{path}: outside the paths Muse may write")
    return probs


# ---------------------------------------------------------------- CI alarm
def _git(*args):
    return subprocess.run(["git", *args], capture_output=True, text=True, encoding="utf-8", errors="replace")


def ci(before, after):
    errors, warnings = [], []
    if not before or set(before) == {"0"} or _git("cat-file", "-e", f"{before}^{{commit}}").returncode != 0:
        parent = _git("rev-parse", f"{after}~1")
        before = parent.stdout.strip() if parent.returncode == 0 else EMPTY_TREE
        warnings.append(f"previous commit unknown; comparing against {before[:12]}")
    diff = _git("diff", "--raw", "-z", "--no-renames", "--no-abbrev", before, after)
    if diff.returncode != 0:
        print(f"::error::git diff failed: {diff.stderr.strip()}")
        return 1
    for status, _om, new_mode, sha, path in parse_raw_z(diff.stdout):
        top = path.split("/")[0]
        if top != "projects":
            warnings.append(f"{path}: control file changed — must be the owner's own local commit")
        if status == "D":
            continue
        if new_mode in ("120000", "160000"):
            errors.append(f"{path}: symlink or submodule")
            continue
        name = path.rsplit("/", 1)[-1]
        reason = blocked_name(name)
        if reason and top == "projects":
            errors.append(f"{path}: {reason}")
        blob = subprocess.run(["git", "cat-file", "blob", sha], capture_output=True).stdout
        found = scan_secrets(blob)
        if found:
            errors.append(f"{path}: looks like a secret ({', '.join(found)})")
        parts = path.split("/")
        if len(parts) == 5 and parts[2] == "outbox" and name.endswith((".patch", ".diff")):
            res = analyze_patch(blob, allowed=("",), hold=())
            if res["verdict"] == "reject":
                errors.append(f"{path}: patch would be rejected: {'; '.join(res['reasons'])}")
            elif res["verdict"] == "hold":
                warnings.append(f"{path}: dependency change — will be held for the owner's approval")
    for w in warnings:
        print(f"::warning::{w}")
    for e in errors:
        print(f"::error::{e}")
    print(f"bridge-guard: {len(errors)} error(s), {len(warnings)} warning(s)")
    return 1 if errors else 0


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "ci":
        sys.exit(ci(sys.argv[2], sys.argv[3]))
    raise SystemExit("usage: bridge_guard.py ci <before-sha> <after-sha>")

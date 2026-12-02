#!/usr/bin/env python3
"""
Claude-side bridge tool. Replaces daemon_claude_side.py.

Trust model
  The local checkout of the bridge repo is the trust anchor. It is ONLY
  updated by `sync` (inside every command below), never by a plain
  `git pull`. sync fetches origin/main and accepts incoming changes only if
  they stay inside the paths Muse may write (bridge_guard.incoming_problems).
  Anything else is quarantined: nothing is merged, an alert is written,
  and processing stops until the owner looks. So code under _bridge/ can only
  change through the owner's own local commits.

  Result patches are never applied to a project's working tree and never
  executed here. A patch that passes bridge_guard.analyze_patch is applied
  (staged, uncommitted) in a git worktree on branch muse/<task_id> under
  .local/worktrees/. Claude reviews it; tests run in the project's own CI
  after the owner approves a push. dependency-file changes (per preset) are HELD until the owner
  says yes in chat (approve-deps).

Commands (all accept --root <bridge repo>, default: this file's repo):
  delegate --project-path <dir> --prompt prompt.md [--file F]... [--base <dir>] [--note ..]
           opt-in check -> register -> send -> commit -> push -> signed ping
  process  verified sync + handle every new result (run by `listen`)
  approve-deps <slug> <task_id>   only after the owner's yes in chat
  preset <slug> [name]            show or set a project's language preset (flutter|node|python|generic)
  fingerprint                     server + topic/secret fingerprints to compare with the worker
  status                          alerts + result states + review tier
  risk <slug> <task_id>           only the flagged lines (the token-cheap review)
  listen                          doorbell listener; runs `process` on start and per valid ping
                                  (one per machine: a second one exits at once)
  listening                       exit 0 + "listener running (pid N)" if a listener is alive
  check                           setup self-check (never prints secrets)

Local state (gitignored): .local/config.json, status/, alerts/, worktrees/, seen.json
"""
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import bridge  # noqa: E402
import bridge_guard as G  # noqa: E402
import bridge_ping as P  # noqa: E402

TERMINAL = {"ready_for_review", "rejected", "apply_failed", "held_dependency_change", "files_ready"}


class BridgeError(SystemExit):
    pass


def git(*args, cwd, check=True):
    r = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    if check and r.returncode != 0:
        raise BridgeError(f"git {' '.join(args[:2])} failed: {r.stderr.strip()[:400]}")
    return r


def now_iso():
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


class Bridge:
    def __init__(self, root=None):
        self.root = Path(root).resolve() if root else HERE.parent
        self.local = self.root / ".local"
        self.cfg_path = self.local / "config.json"

    # ------------------------------------------------------------ state
    def load_cfg(self):
        if self.cfg_path.exists():
            return json.loads(self.cfg_path.read_text(encoding="utf-8"))
        return {"projects": {}}

    def save_json(self, path: Path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        os.replace(tmp, path)

    def alert(self, key, problems):
        data = {"at": now_iso(), "origin": key, "problems": problems,
                "action": "Nothing was merged. Inspect `git log HEAD..origin/main --stat`; "
                          "if it was not you, revoke Muse's deploy key and rotate the secrets."}
        self.save_json(self.local / "alerts" / f"{key[:12]}.json", data)
        print(f"ALERT {key[:12]}: " + "; ".join(problems[:5]), file=sys.stderr)

    @contextmanager
    def lock(self, wait=120):
        self.local.mkdir(parents=True, exist_ok=True)
        lk = self.local / "lock"
        start = time.time()
        while True:
            try:
                fd = os.open(lk, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(fd, f"{os.getpid()} {time.time()}".encode())
                os.close(fd)
                break
            except FileExistsError:
                try:
                    age = time.time() - lk.stat().st_mtime
                except FileNotFoundError:                      # released between our two checks
                    continue
                if age > 900:                                  # stale lock from a crashed run
                    lk.unlink(missing_ok=True)
                    continue
                if time.time() - start > wait:
                    raise BridgeError("another bridge run holds .local/lock")
                time.sleep(1)
        try:
            yield
        finally:
            lk.unlink(missing_ok=True)

    # ------------------------------------------------------------ verified sync
    def sync(self, fetch=True):
        """True = local checkout is current and verified (or offline). False = quarantined/blocked."""
        R = self.root
        if fetch and git("fetch", "-q", "origin", "main", cwd=R, check=False).returncode != 0:
            print("sync: offline, using the local checkout", file=sys.stderr)
            return True
        if git("rev-parse", "-q", "--verify", "origin/main", cwd=R, check=False).returncode != 0:
            return True
        head = git("rev-parse", "HEAD", cwd=R).stdout.strip()
        target = git("rev-parse", "origin/main", cwd=R).stdout.strip()
        if head == target:
            return True
        base = git("merge-base", "HEAD", "origin/main", cwd=R).stdout.strip()
        if base == target:
            return True                                  # only local commits, nothing incoming
        diff = git("diff", "--raw", "-z", "--no-renames", "--no-abbrev", base, target, cwd=R).stdout
        entries = G.parse_raw_z(diff)

        def has_task(slug, tid):
            return git("cat-file", "-e", f"{base}:projects/{slug}/inbox/{tid}/task.json",
                       cwd=R, check=False).returncode == 0

        def has_project(slug):
            return git("cat-file", "-e", f"{base}:projects/{slug}", cwd=R, check=False).returncode == 0

        problems = G.incoming_problems(entries, has_task, has_project)
        for status, _om, _nm, sha, path in entries:
            if status in ("A", "M"):
                size = int(git("cat-file", "-s", sha, cwd=R).stdout.strip() or 0)
                if size > G.MAX_RESULT_FILE:
                    problems.append(f"{path}: {size} bytes is too large")
        if problems:
            self.alert(target, problems)
            return False
        if git("status", "--porcelain", "--untracked-files=no", cwd=R).stdout.strip():
            print("sync: tracked files in the bridge checkout have uncommitted changes; not merging",
                  file=sys.stderr)
            return False
        if base == head:
            r = git("merge", "--ff-only", "-q", "origin/main", cwd=R, check=False)
        else:
            r = git("rebase", "-q", "origin/main", cwd=R, check=False)
            if r.returncode != 0:
                git("rebase", "--abort", cwd=R, check=False)
        if r.returncode != 0:
            print(f"sync: could not update: {r.stderr.strip()[:300]}", file=sys.stderr)
            return False
        return True

    # ------------------------------------------------------------ opt-in policy
    @staticmethod
    def muse_policy(project: Path):
        md = project / "CLAUDE.md"
        text = md.read_text(encoding="utf-8", errors="replace") if md.is_file() else ""
        m = re.search(r"(?im)^[\s*>-]*muse\s*:\s*(allowed|not allowed|disallowed|no|never)\b", text)
        if m:
            ok = m.group(1).lower() == "allowed"
            return ok, ("project CLAUDE.md says Muse: allowed" if ok else "project CLAUDE.md forbids Muse")
        m = re.search(r"(?im)data\s+policy\s*:\s*\**\s*(public|client)\b", text)
        if m and m.group(1).lower() == "public":
            return True, "Data policy: PUBLIC"
        if m:
            return False, "CLIENT project without a 'Muse: allowed' line in its CLAUDE.md"
        return False, "no data policy line in the project's CLAUDE.md (ask the owner)"

    # ------------------------------------------------------------ delegate
    def delegate(self, project_path, prompt, files=(), base=None, note="", push=True, notify=True, preset=None):
        project = Path(project_path).resolve()
        if not project.is_dir():
            raise BridgeError(f"{project} is not a folder")
        ok, why = self.muse_policy(project)
        if not ok:
            raise BridgeError(f"Muse not allowed for this project: {why}")
        try:
            slug = G.slugify(project.name)
        except ValueError as e:
            raise BridgeError(str(e))
        settings = P.load_settings() if notify else None
        R = self.root
        with self.lock():
            cfg = self.load_cfg()
            known = cfg["projects"].get(slug)
            if known and Path(known["local_path"]).resolve() != project:
                raise BridgeError(f"slug {slug} already belongs to {known['local_path']}; rename one folder")
            if preset:
                G.get_preset(preset)                                 # validates the name
            entry = cfg["projects"].setdefault(slug, {"local_path": str(project),
                                                      "preset": preset or G.detect_preset(project)})
            if preset:
                entry["preset"] = preset
            if git("status", "--porcelain", "--untracked-files=no", cwd=R).stdout.strip():
                raise BridgeError("the bridge checkout has uncommitted changes to tracked files; commit or "
                                  "review them first")
            if not self.sync(fetch=push):
                raise BridgeError("sync blocked (see `claude_side.py status`); task not sent")
            new = not (R / "projects" / slug).exists()
            tid = bridge.send_task(R, slug, files, note, base, flat=[prompt])   # validates before writing
            bridge.ensure_project_full(R, slug, project.name)
            self.save_json(self.cfg_path, cfg)
            git("add", "--", f"projects/{slug}", "projects/README.md", cwd=R)
            git("commit", "-q", "-m", f"bridge: task {slug}/{tid}" + (" (new project)" if new else ""), cwd=R)
            pushed = False
            if push:
                for attempt in range(3):
                    if git("push", "-q", "origin", "HEAD:main", cwd=R, check=False).returncode == 0:
                        pushed = True
                        break
                    if not self.sync():
                        break
            notified = False
            if pushed and notify:
                P.publish("new_task", settings)
                notified = True
        out = {"project": slug, "task_id": tid, "pushed": pushed, "notified": notified}
        print(json.dumps(out))
        if push and not pushed:
            raise BridgeError("task committed locally but NOT pushed; run `claude_side.py status`")
        return out

    # ------------------------------------------------------------ results
    def status_path(self, slug, tid):
        return self.local / "status" / slug / f"{tid}.json"

    def handle_result(self, cfg, slug, tid, allow_hold=False):
        st = {"project": slug, "task_id": tid, "at": now_iso(), "reasons": []}

        def done(state, **kw):
            st.update(state=state, **kw)
            self.save_json(self.status_path(slug, tid), st)
            return st

        pdir = self.root / "projects" / slug
        rdir = pdir / "outbox" / tid
        if not (G.slug_ok(slug) and G.task_id_ok(tid)):
            return done("rejected", reasons=["bad slug or task id"])
        if not (pdir / "inbox" / tid / "task.json").is_file():
            return done("rejected", reasons=["no matching task in the inbox"])
        pc = cfg["projects"].get(slug)
        if not pc:
            return done("unmapped", reasons=["project not registered on this machine"])
        ok, why = self.muse_policy(Path(pc["local_path"]))
        if not ok:
            return done("blocked_policy", reasons=[why])
        try:
            meta = json.loads((rdir / "result.json").read_text(encoding="utf-8"))
            names = [e["name"] for e in meta["files"]]
            for e in meta["files"]:
                f = rdir / e["name"]
                if not G.safe_name(e["name"]) or f.is_symlink() or not f.is_file():
                    return done("rejected", reasons=[f"bad result file {e['name']!r}"])
                if hashlib.sha256(f.read_bytes()).hexdigest() != e["sha256"]:
                    return done("rejected", reasons=[f"hash mismatch: {e['name']}"])
        except (OSError, ValueError, KeyError, TypeError) as e:
            return done("rejected", reasons=[f"unreadable result.json: {e.__class__.__name__}"])
        patches = [n for n in names if n.endswith((".patch", ".diff"))]
        others = [f"projects/{slug}/outbox/{tid}/{n}" for n in names if n not in patches]
        if not patches:
            return done("files_ready", files=others)
        preset = self.project_preset(pc)
        allowed = tuple(pc.get("allowed_paths") or G.get_preset(preset)["allowed"])
        hold = tuple(pc.get("hold") or G.get_preset(preset)["hold"])
        verdicts = [G.analyze_patch((rdir / n).read_bytes(), allowed=allowed, hold=hold, allow_hold=allow_hold)
                    for n in patches]
        reasons = [r for v in verdicts for r in v["reasons"]]
        changed = sorted({f for v in verdicts for f in v["files"]})
        if any(v["verdict"] == "reject" for v in verdicts):
            return done("rejected", reasons=reasons, changed=changed, files=others)
        st["risk"] = self._risk(pc, [rdir / n for n in patches])
        if any(v["verdict"] == "hold" for v in verdicts):
            return done("held_dependency_change", reasons=reasons, changed=changed, files=others,
                        next="Ask the owner. Only after a yes in chat: "
                             f"claude_side.py approve-deps {slug} {tid}")
        return self._apply(pc, slug, tid, [rdir / n for n in patches], changed, others, done,
                           deps_approved=allow_hold)

    @staticmethod
    def project_preset(pc):
        """The project's preset; configs written before presets existed are auto-detected."""
        name = pc.get("preset")
        if name in G.PRESETS:
            return name
        return G.detect_preset(pc["local_path"]) if Path(pc["local_path"]).is_dir() else G.DEFAULT_PRESET

    def _risk(self, pc, patch_paths):
        preset = self.project_preset(pc)
        known = G.project_known_packages(pc["local_path"], preset)
        total = {"tier": "summary", "flags": [], "added": 0, "removed": 0, "files": 0}
        for p in patch_paths:
            r = G.risk_scan(p.read_bytes(), known, preset=preset)
            total["flags"] += r["flags"]
            for k in ("added", "removed", "files"):
                total[k] += r[k]
        total["tier"] = "flagged" if total["flags"] else "summary"
        return total

    def _apply(self, pc, slug, tid, patches, changed, others, done, deps_approved):
        repo = Path(pc["local_path"]).resolve()
        top = git("rev-parse", "--show-toplevel", cwd=repo, check=False)
        if top.returncode != 0 or Path(top.stdout.strip()).resolve() != repo:
            return done("apply_failed", reasons=[f"{repo} is not the root of a git repo"])
        branch, wt = f"muse/{tid}", self.local / "worktrees" / slug / tid
        if wt.exists() or git("show-ref", "--verify", "-q", f"refs/heads/{branch}", cwd=repo,
                              check=False).returncode == 0:
            return done("apply_failed", reasons=[f"{branch} or its worktree already exists"])
        base = git("rev-parse", "HEAD", cwd=repo).stdout.strip()
        add = git("worktree", "add", "-q", "-b", branch, str(wt), base, cwd=repo, check=False)
        if add.returncode != 0:
            return done("apply_failed", reasons=[f"worktree add failed: {add.stderr.strip()[:300]}"])
        for p in patches:
            chk = git("apply", "--check", "--whitespace=nowarn", str(p), cwd=wt, check=False)
            if chk.returncode == 0:
                chk = git("apply", "--index", "--whitespace=nowarn", str(p), cwd=wt, check=False)
            if chk.returncode != 0:
                if p == patches[0]:     # nothing applied yet: remove the empty worktree and branch we made
                    git("worktree", "remove", str(wt), cwd=repo, check=False)
                    git("branch", "-D", branch, cwd=repo, check=False)
                    return done("apply_failed", reasons=[chk.stderr.strip()[:500]], changed=changed)
                return done("apply_failed", reasons=[chk.stderr.strip()[:500]], changed=changed,
                            branch=branch, worktree=str(wt), base=base)
        stat = git("diff", "--cached", "--stat", cwd=wt).stdout.strip()
        return done("ready_for_review", branch=branch, worktree=str(wt), base=base, changed=changed,
                    files=others, diffstat=stat, deps_approved=deps_approved,
                    next="summary tier: no full read needed; commit on the branch when the owner approves "
                         "the push and CI (no secrets) is green. flagged tier: read only "
                         f"`claude_side.py risk {slug} {tid}` and judge those lines.")

    def process(self):
        with self.lock():
            if not self.sync():
                return 2
            cfg = self.load_cfg()
            seen_path = self.local / "seen.json"
            seen = set(json.loads(seen_path.read_text(encoding="utf-8"))) if seen_path.exists() else set()
            projects = self.root / "projects"
            for pdir in sorted(projects.iterdir()) if projects.is_dir() else []:
                outbox = pdir / "outbox"
                for rdir in sorted(outbox.iterdir()) if outbox.is_dir() else []:
                    key = f"{pdir.name}/{rdir.name}"
                    if key in seen or not (rdir / "result.json").is_file():
                        continue
                    st = self.handle_result(cfg, pdir.name, rdir.name)
                    print(f"{key}: {st['state']}")
                    if st["state"] in TERMINAL:
                        seen.add(key)
            self.save_json(seen_path, sorted(seen))
        return 0

    def preset(self, slug, name=None):
        with self.lock():
            cfg = self.load_cfg()
            pc = cfg["projects"].get(slug)
            if not pc:
                raise BridgeError(f"unknown project {slug}; it is registered by its first delegation")
            if name:
                try:
                    G.get_preset(name)
                except ValueError as e:
                    raise BridgeError(str(e))
                pc["preset"] = name
                self.save_json(self.cfg_path, cfg)
            preset = self.project_preset(pc)
            p = G.get_preset(preset)
            print(f"{slug}: preset={preset} allowed={list(pc.get('allowed_paths') or p['allowed'])} "
                  f"held={list(pc.get('hold') or p['hold'])}")
        return 0

    @staticmethod
    def fingerprint():
        return P.main(["bridge_ping.py", "fingerprint"])

    def approve_deps(self, slug, tid):
        sp = self.status_path(slug, tid)
        st = json.loads(sp.read_text(encoding="utf-8")) if sp.exists() else {}
        if st.get("state") != "held_dependency_change":
            raise BridgeError(f"{slug}/{tid} is not held (state: {st.get('state')})")
        with self.lock():
            st = self.handle_result(self.load_cfg(), slug, tid, allow_hold=True)
        print(json.dumps(st, indent=2))
        return 0

    def status(self):
        alerts = sorted((self.local / "alerts").glob("*.json"))
        for a in alerts:
            d = json.loads(a.read_text(encoding="utf-8"))
            print(f"ALERT {a.stem} {d['at']}: " + "; ".join(d["problems"][:3]))
        for sp in sorted((self.local / "status").glob("*/*.json")):
            d = json.loads(sp.read_text(encoding="utf-8"))
            extra = d.get("branch") or "; ".join(d.get("reasons", [])[:2])
            risk = d.get("risk")
            if risk:
                extra += (f" review={risk['tier']} flags={len(risk['flags'])}"
                          f" (+{risk['added']}/-{risk['removed']} in {risk['files']} files)")
            print(f"{d['project']}/{d['task_id']} {d['state']} {extra}".rstrip())
        return 1 if alerts else 0

    def risk(self, slug, tid, context=3):
        """Print only the flagged lines with a little context: the token-cheap review."""
        sp = self.status_path(slug, tid)
        if not sp.exists():
            raise BridgeError(f"no status for {slug}/{tid}")
        d = json.loads(sp.read_text(encoding="utf-8"))
        risk = d.get("risk") or {}
        print(f"{slug}/{tid} state={d['state']} review={risk.get('tier', 'n/a')}")
        if d.get("diffstat"):
            print(d["diffstat"])
        wt = Path(d["worktree"]) if d.get("worktree") else None
        for f in risk.get("flags", []):
            print(f"\n[{f['rule']}] {f['file']}:{f['line']}")
            src = wt / f["file"] if wt and f.get("file") and f["line"] else None
            if src and src.is_file():
                lines = src.read_text(encoding="utf-8", errors="replace").splitlines()
                lo, hi = max(0, f["line"] - 1 - context), min(len(lines), f["line"] + context)
                for i in range(lo, hi):
                    print(f"{'>' if i == f['line'] - 1 else ' '}{i + 1:5} {lines[i]}")
            else:
                print(f"       {f['text']}")
        return 0

    def check(self):
        ok = True

        def line(good, msg):
            nonlocal ok
            ok &= bool(good)
            print(("ok   " if good else "FAIL ") + msg)

        print(f"info bridge name {P.prefix()} (settings {P.settings_file()})")
        for name in ("BRIDGE_NTFY_SERVER", "BRIDGE_NTFY_TOPIC", "BRIDGE_HMAC_SECRET"):
            v, source = P.get_env_with_source(name)
            line(bool(v), f"{P.real_name(name)} set ({len(v)} chars, from {source})")
        sf = P.settings_file()
        if os.name != "nt" and sf.is_file():
            line(not (sf.stat().st_mode & 0o077), f"{sf} is private (mode 600)")
        try:
            fp = P.fingerprint()
            line(True, f"doorbell settings valid (server {fp['server']}, topic {fp['topic']}, "
                       f"secret {fp['secret']}): compare with the worker's `fingerprint`")
        except SystemExit as e:
            line(False, str(e))
        line(sys.version_info >= (3, 9), f"python {sys.version.split()[0]}")
        remote = git("remote", "get-url", "origin", cwd=self.root, check=False).stdout.strip()
        line(bool(remote), f"origin = {remote or 'missing'}")
        line((self.root / ".gitattributes").is_file(), ".gitattributes present")
        gi = self.root / ".gitignore"
        line(gi.is_file() and ".local/" in gi.read_text(encoding="utf-8"), ".local/ is gitignored")
        line(not list((self.local / "alerts").glob("*.json")), "no open alerts")
        pid = self.running_listener()
        print(f"info listener {'running (pid %d)' % pid if pid else 'not running (/muse starts one)'}")
        print(f"projects registered: {', '.join(self.load_cfg()['projects']) or 'none'}")
        return 0 if ok else 1

    # ------------------------------------------------------------ listener (one per machine)
    @property
    def pid_path(self):
        return self.local / "listener.pid"

    @staticmethod
    def pid_alive(pid):
        if pid <= 0:
            return False
        if os.name == "nt":
            import ctypes
            k32 = ctypes.windll.kernel32
            h = k32.OpenProcess(0x1000, False, pid)            # PROCESS_QUERY_LIMITED_INFORMATION
            if not h:
                return False
            code = ctypes.c_ulong()
            ok = k32.GetExitCodeProcess(h, ctypes.byref(code))
            k32.CloseHandle(h)
            return bool(ok) and code.value == 259              # STILL_ACTIVE
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True

    def running_listener(self):
        try:
            pid = int(self.pid_path.read_text(encoding="utf-8").split()[0])
        except (OSError, ValueError, IndexError):
            return None
        return pid if self.pid_alive(pid) else None

    def listening(self):
        pid = self.running_listener()
        print(f"listener running (pid {pid})" if pid else "listener not running")
        return 0 if pid else 1

    def listen(self):
        import listen_ntfy
        pid = self.running_listener()
        if pid:
            print(f"listener already running (pid {pid}); not starting a second one")
            return 0
        settings = P.load_settings()
        self.local.mkdir(parents=True, exist_ok=True)
        self.pid_path.write_text(f"{os.getpid()} {now_iso()}\n", encoding="utf-8")
        print(f"listener started (pid {os.getpid()})")
        try:
            self.process()                  # catch up on anything missed while offline
            listen_ntfy.listen(self.process, settings)
        finally:
            try:
                if self.pid_path.read_text(encoding="utf-8").split()[0] == str(os.getpid()):
                    self.pid_path.unlink()
            except (OSError, IndexError):
                pass


def main():
    # One line per event, even when stdout is a pipe (a listener under Claude Code's Monitor).
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(line_buffering=True)
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", default=None)
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("delegate")
    d.add_argument("--project-path", required=True); d.add_argument("--prompt", required=True)
    d.add_argument("--file", action="append", default=[]); d.add_argument("--base", default=None)
    d.add_argument("--note", default=""); d.add_argument("--no-push", action="store_true")
    d.add_argument("--no-notify", action="store_true")
    d.add_argument("--preset", default=None, choices=sorted(G.PRESETS),
                   help="language preset for a new project (default: auto-detect)")
    sub.add_parser("process")
    a = sub.add_parser("approve-deps"); a.add_argument("slug"); a.add_argument("task_id")
    sub.add_parser("status")
    rk = sub.add_parser("risk"); rk.add_argument("slug"); rk.add_argument("task_id")
    pr = sub.add_parser("preset"); pr.add_argument("slug"); pr.add_argument("name", nargs="?")
    sub.add_parser("fingerprint")
    sub.add_parser("listen")
    sub.add_parser("listening")
    sub.add_parser("check")
    args = ap.parse_args()
    b = Bridge(args.root)
    if args.cmd == "delegate":
        b.delegate(args.project_path, args.prompt, args.file, args.base, args.note,
                   push=not args.no_push, notify=not (args.no_notify or args.no_push), preset=args.preset)
        return 0
    if args.cmd == "process":
        return b.process()
    if args.cmd == "approve-deps":
        return b.approve_deps(args.slug, args.task_id)
    if args.cmd == "status":
        return b.status()
    if args.cmd == "risk":
        return b.risk(args.slug, args.task_id)
    if args.cmd == "preset":
        return b.preset(args.slug, args.name)
    if args.cmd == "fingerprint":
        return b.fingerprint()
    if args.cmd == "check":
        return b.check()
    if args.cmd == "listening":
        return b.listening()
    if args.cmd == "listen":
        return b.listen()
    return 0


if __name__ == "__main__":
    sys.exit(main())

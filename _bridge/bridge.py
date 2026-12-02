#!/usr/bin/env python3
"""
Claude <-> Muse mailbox tool — multi-project, ZERO model calls.

Copies bytes, hashes them (SHA-256) and writes small JSON manifests.
Every name, id and file is checked by bridge_guard.py first.

Repo layout (main branch):
  projects/<slug>/inbox/<task_id>/     Claude -> Muse  task.json + files (Claude only)
  projects/<slug>/outbox/<task_id>/    Muse -> Claude  result.json + flat files (Muse only)
  projects/<slug>/artifacts/<kind>/    generated output, kind = code|pages|media|misc
  projects/<slug>/PROJECT.md
  projects/README.md                   index of registered projects (Claude only)

Usage (--root = bridge repo root):
  bridge.py slug "Shop_App"                              -> shop-app
  bridge.py --root . ensure-project my-app
  bridge.py --root . send --project my-app --file prompt.md [--file x.dart] [--base <project-dir>]
  bridge.py --root . complete --project my-app <task_id> --file fix.patch          (Muse)
  bridge.py --root . add-artifact --project my-app --kind media --file intro.mp4   (Muse)
  bridge.py --root . fetch --project my-app <task_id> --dest ./received
  bridge.py --root . list
Claude never applies a result with this tool: claude_side.py verifies and
applies patches into a review worktree.
"""
import argparse
import hashlib
import json
import shutil
import sys
import uuid
from pathlib import Path, PurePosixPath

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bridge_guard as G  # noqa: E402


def die(msg):
    raise SystemExit(f"bridge: {msg}")


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def copy_verbatim(src: Path, dst: Path):
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dst)
    if sha256(src) != sha256(dst):
        die(f"hash mismatch copying {src.name}")


def proj_dir(root: Path, project: str) -> Path:
    if not G.slug_ok(project):
        die(f"bad project slug {project!r} (lowercase letters, digits and '-')")
    return root / "projects" / project


def ensure_project(root: Path, project: str) -> Path:
    d = proj_dir(root, project)
    for sub in ("inbox", "outbox") + tuple(f"artifacts/{k}" for k in G.ARTIFACT_KINDS):
        (d / sub).mkdir(parents=True, exist_ok=True)
    return d


INDEX_HEADER = ("# Projects\n\nRegistered automatically by `claude_side.py delegate`.\n\n"
                "| Project | Description |\n|---|---|\n")


def ensure_project_full(root: Path, project: str, name: str = "") -> bool:
    """Idempotent registration. Returns True if the project was new."""
    existed = proj_dir(root, project).exists()
    d = ensure_project(root, project)
    pm = d / "PROJECT.md"
    if not pm.exists():
        pm.write_text(f"# {name or project}\n\nProject slug: `{project}`\n", encoding="utf-8")
    readme = root / "projects" / "README.md"          # the project index (never the kit's README)
    if not readme.exists():
        readme.parent.mkdir(parents=True, exist_ok=True)
        readme.write_text(INDEX_HEADER, encoding="utf-8", newline="\n")
    if readme.exists():
        raw = readme.read_bytes().decode("utf-8")
        eol = "\r\n" if "\r\n" in raw else "\n"          # keep the file's own line endings
        text = raw.replace("\r\n", "\n")
        if f"| {project} |" not in text:
            lines = text.rstrip().splitlines()
            row = f"| {project} | |"
            for i, ln in enumerate(lines):
                if ln.strip().startswith("|") and "---" in ln:
                    lines.insert(i + 1, row)
                    break
            else:
                lines += ["", row]
            readme.write_bytes((eol.join(lines) + eol).encode("utf-8"))
    return not existed


def _checked_sources(files, max_file, max_total, scan=True):
    srcs, total = [], 0
    for name in files:
        src = Path(name)
        probs = G.outgoing_file_problems(src, max_file) if scan else (
            ["is a symlink"] if src.is_symlink() else ["is not a regular file"] if not src.is_file()
            else [f"too large (> {max_file} bytes)"] if src.stat().st_size > max_file else [])
        if probs:
            die(f"refusing {src.name}: " + "; ".join(probs))
        total += src.stat().st_size
        srcs.append(src)
    if total > max_total:
        die(f"files total {total} bytes > {max_total}")
    return srcs


def send_task(root: Path, project: str, files, note="", base=None, flat=()) -> str:
    """Claude -> Muse. With base=<project dir>, `files` keep their path relative to it (under src/).
    `flat` files (e.g. prompt.md from a temp folder) always go to the task root by name."""
    flat = list(flat)
    srcs = _checked_sources(flat + list(files), G.MAX_SEND_FILE, G.MAX_SEND_TOTAL)
    rels = []
    for i, src in enumerate(srcs):
        if base and i >= len(flat):
            try:
                rel = src.resolve().relative_to(Path(base).resolve()).as_posix()
            except ValueError:
                die(f"{src} is not inside --base")
            if any(not G.safe_name(part) for part in PurePosixPath(rel).parts):
                die(f"unsafe path {rel!r}; rename it or send it without --base")
            rel = "src/" + rel
        else:
            rel = src.name
            if not G.safe_name(rel):
                die(f"unsafe file name {rel!r}; use letters, digits, '.', '_' or '-'")
        if rel == "task.json" or rel in rels:
            die(f"duplicate or reserved file name {rel!r}")
        rels.append(rel)
    d = ensure_project(root, project) / "inbox"
    tid = uuid.uuid4().hex[:12]
    td = d / tid
    td.mkdir(parents=True)
    manifest = []
    for src, rel in zip(srcs, rels):
        dst = td / rel
        copy_verbatim(src, dst)
        manifest.append({"name": rel, "bytes": dst.stat().st_size, "sha256": sha256(dst)})
    (td / "task.json").write_text(json.dumps(
        {"task_id": tid, "project": project, "note": note, "files": manifest}, indent=2), encoding="utf-8")
    return tid


def complete_task(root: Path, project: str, task_id: str, files) -> Path:
    """Muse -> Claude. Flat result files for a task that exists."""
    if not G.task_id_ok(task_id):
        die(f"bad task id {task_id!r}")
    pd = proj_dir(root, project)
    if not (pd / "inbox" / task_id / "task.json").is_file():
        die(f"no task {project}/{task_id} in the inbox")
    srcs = _checked_sources(files, G.MAX_RESULT_FILE, 4 * G.MAX_RESULT_FILE, scan=False)
    names = [s.name for s in srcs]
    for n in names:
        if not G.safe_name(n) or n == "result.json" or G.blocked_name(n):
            die(f"unsafe, reserved or blocked result file name {n!r}")
    if len(set(names)) != len(names):
        die("two result files with the same name")
    d = pd / "outbox" / task_id
    d.mkdir(parents=True, exist_ok=True)
    manifest = []
    for src in srcs:
        copy_verbatim(src, d / src.name)
        manifest.append({"name": src.name, "bytes": src.stat().st_size, "sha256": sha256(src)})
    (d / "result.json").write_text(json.dumps(
        {"task_id": task_id, "project": project, "files": manifest}, indent=2), encoding="utf-8")
    return d


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=".")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sl = sub.add_parser("slug"); sl.add_argument("name")
    ip = sub.add_parser("init-project"); ip.add_argument("project")
    ep = sub.add_parser("ensure-project"); ep.add_argument("project"); ep.add_argument("--name", default="")
    s = sub.add_parser("send"); s.add_argument("--project", required=True)
    s.add_argument("--file", action="append", required=True); s.add_argument("--note", default="")
    s.add_argument("--base", default=None)
    sub.add_parser("list")
    c = sub.add_parser("complete"); c.add_argument("--project", required=True); c.add_argument("task_id")
    c.add_argument("--file", action="append", required=True)
    aa = sub.add_parser("add-artifact"); aa.add_argument("--project", required=True)
    aa.add_argument("--kind", choices=G.ARTIFACT_KINDS, default="misc")
    aa.add_argument("--file", action="append", required=True); aa.add_argument("--replace", action="store_true")
    f = sub.add_parser("fetch"); f.add_argument("--project", required=True); f.add_argument("task_id")
    f.add_argument("--dest", required=True)
    args = ap.parse_args()
    root = Path(args.root)

    if args.cmd == "slug":
        try:
            print(G.slugify(args.name))
        except ValueError as e:
            die(str(e))
    elif args.cmd == "init-project":
        ensure_project(root, args.project); print("ok")
    elif args.cmd == "ensure-project":
        print("created" if ensure_project_full(root, args.project, args.name) else "existing")
    elif args.cmd == "send":
        print(send_task(root, args.project, args.file, args.note, args.base))
    elif args.cmd == "list":
        projects = root / "projects"
        for p in sorted(projects.iterdir()) if projects.exists() else []:
            for box, label in (("inbox", "task"), ("outbox", "done")):
                bd = p / box
                for d in sorted(bd.iterdir()) if bd.is_dir() else []:
                    if d.is_dir():
                        print(p.name, label, d.name)
    elif args.cmd == "complete":
        complete_task(root, args.project, args.task_id, args.file); print("ok")
    elif args.cmd == "add-artifact":
        d = proj_dir(root, args.project)
        if not d.is_dir():
            die(f"unknown project {args.project}")
        d = d / "artifacts" / args.kind
        for src in _checked_sources(args.file, G.MAX_RESULT_FILE, 4 * G.MAX_RESULT_FILE, scan=False):
            if not G.safe_name(src.name) or G.blocked_name(src.name):
                die(f"unsafe or blocked artifact name {src.name!r}")
            if (d / src.name).exists() and not args.replace:
                die(f"{src.name} already exists (use --replace)")
            copy_verbatim(src, d / src.name)
        print("ok")
    elif args.cmd == "fetch":
        if not G.task_id_ok(args.task_id):
            die(f"bad task id {args.task_id!r}")
        src_dir = proj_dir(root, args.project) / "outbox" / args.task_id
        meta = json.loads((src_dir / "result.json").read_text(encoding="utf-8"))
        dest = Path(args.dest)
        dest.mkdir(parents=True, exist_ok=True)
        for entry in meta.get("files", []):
            name = entry.get("name", "")
            if not G.safe_name(name):
                die(f"unsafe name in result.json: {name!r}")
            src = src_dir / name
            if src.is_symlink() or not src.is_file() or sha256(src) != entry.get("sha256"):
                die(f"{name}: missing, symlink, or hash mismatch")
            copy_verbatim(src, dest / name)
        print("ok")


if __name__ == "__main__":
    main()

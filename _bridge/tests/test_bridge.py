#!/usr/bin/env python3
"""
Offline tests for the Claude <-> Muse bridge — no network, no GitHub, no ntfy.

Each test builds, in a temp folder: a bare "GitHub" repo, Claude's clone,
Muse's clone and small project repos (Flutter, Node, Python), then attacks
or exercises the flow.  Run:   python -I -m unittest discover -s _bridge/tests -v
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from io import StringIO
from pathlib import Path

KIT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(KIT))
import bridge  # noqa: E402
import bridge_guard as G  # noqa: E402
import bridge_ping as P  # noqa: E402
import claude_side as C  # noqa: E402
import finish_task as F  # noqa: E402
import worker_tasks as W  # noqa: E402

# Built at runtime so this file never contains a literal secret-looking string.
FAKE_KEY = ("-----BEGIN " + "RSA PRIVATE KEY-----\nMIIBOgIBAAJBAK\n-----END " + "RSA PRIVATE KEY-----\n")


def run(*args, cwd, check=True):
    r = subprocess.run(list(args), cwd=str(cwd), capture_output=True)
    if check and r.returncode != 0:
        raise AssertionError(f"{args} failed: {r.stderr.decode(errors='replace')}")
    return r.stdout


class Env(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="bridge-test-"))
        gcfg = self.tmp / "gitconfig"
        gcfg.write_text("[user]\n\tname = t\n\temail = t@t.t\n[init]\n\tdefaultBranch = main\n"
                        "[core]\n\tautocrlf = false\n")
        self._env = {k: os.environ.get(k) for k in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM")}
        os.environ["GIT_CONFIG_GLOBAL"] = str(gcfg)
        os.environ["GIT_CONFIG_NOSYSTEM"] = "1"
        self.origin = self.tmp / "origin.git"
        run("git", "init", "-q", "--bare", "-b", "main", str(self.origin), cwd=self.tmp)
        seed = self.tmp / "seed"
        seed.mkdir()
        shutil.copytree(KIT, seed / "_bridge", ignore=shutil.ignore_patterns("__pycache__", "tests"))
        (seed / "README.md").write_text("# Bridge\n\n| Project | Description |\n|---|---|\n")
        (seed / ".gitignore").write_text(".local/\n")
        (seed / ".gitattributes").write_text("projects/** -text\n")
        (seed / "projects").mkdir()
        (seed / "projects" / ".gitkeep").write_text("")
        run("git", "init", "-q", "-b", "main", cwd=seed)
        run("git", "add", "-A", cwd=seed)
        run("git", "commit", "-qm", "init", cwd=seed)
        run("git", "push", "-q", str(self.origin), "main", cwd=seed)
        self.claude = self.clone("claude")
        self.muse = self.clone("muse")
        self.project = self.make_project("My_App", "Data policy: PUBLIC\n")
        self.b = C.Bridge(self.claude)
        self.prompt = self.tmp / "prompt.md"
        self.prompt.write_text("Add world to lib/a.dart. Return ONE .patch file.\n")

    def tearDown(self):
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ---------------------------------------------------------- helpers
    def clone(self, name):
        dst = self.tmp / name
        run("git", "clone", "-q", str(self.origin), str(dst), cwd=self.tmp)
        return dst

    def make_project(self, name, claude_md):
        p = self.tmp / name
        (p / "lib").mkdir(parents=True)
        (p / "test").mkdir()
        (p / "CLAUDE.md").write_text(claude_md)
        (p / "lib" / "a.dart").write_text("// hello\n")
        (p / "test" / "a_test.dart").write_text("// test\n")
        (p / "pubspec.yaml").write_text("name: my_app\ndependencies:\n  flutter:\n    sdk: flutter\n")
        run("git", "init", "-q", "-b", "main", cwd=p)
        run("git", "add", "-A", cwd=p)
        run("git", "commit", "-qm", "init", cwd=p)
        return p

    def make_patch(self, changes):
        """changes: {relpath: new text}. Returns git-format patch bytes against the project."""
        wc = self.tmp / f"patchwork{len(list(self.tmp.glob('patchwork*')))}"
        run("git", "clone", "-q", str(self.project), str(wc), cwd=self.tmp)
        for rel, text in changes.items():
            (wc / rel).parent.mkdir(parents=True, exist_ok=True)
            (wc / rel).write_text(text)
        run("git", "add", "-A", cwd=wc)
        return run("git", "diff", "--cached", cwd=wc)

    def delegate(self, push=True, project=None):
        with redirect_stdout(StringIO()):
            return self.b.delegate(project or self.project, self.prompt, push=push, notify=False)["task_id"]

    def muse_push(self, write, msg="muse: result"):
        """write(muse_root) changes files; Muse commits and pushes."""
        run("git", "pull", "-q", "--ff-only", cwd=self.muse)
        write(self.muse)
        run("git", "add", "-A", cwd=self.muse)
        run("git", "commit", "-qm", msg, cwd=self.muse)
        run("git", "push", "-q", "origin", "main", cwd=self.muse)

    def muse_complete(self, tid, patch_bytes, name="fix.patch", slug="my-app"):
        def write(root):
            f = self.tmp / name
            f.write_bytes(patch_bytes)
            bridge.complete_task(root, slug, tid, [f])
        self.muse_push(write)

    def process(self):
        with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            return self.b.process()

    def status(self, tid, slug="my-app"):
        return json.loads(self.b.status_path(slug, tid).read_text())

    def alerts(self):
        return list((self.claude / ".local" / "alerts").glob("*.json"))


class RoundTrip(Env):
    def test_patch_lands_in_review_worktree_only(self):
        tid = self.delegate()
        self.assertTrue((self.claude / "projects/my-app/inbox" / tid / "task.json").is_file())
        self.muse_complete(tid, self.make_patch({"lib/a.dart": "// hello\n// world\n"}))
        self.assertEqual(self.process(), 0)
        st = self.status(tid)
        self.assertEqual(st["state"], "ready_for_review", st)
        wt = Path(st["worktree"])
        self.assertEqual((wt / "lib/a.dart").read_text(), "// hello\n// world\n")
        self.assertIn("lib/a.dart", run("git", "diff", "--cached", "--name-only", cwd=wt).decode())
        self.assertEqual((self.project / "lib/a.dart").read_text(), "// hello\n", "working tree touched")
        self.assertEqual(run("git", "status", "--porcelain", cwd=self.project), b"")
        self.assertEqual(self.process(), 0)            # second run: nothing new, nothing breaks
        self.assertEqual(self.alerts(), [])

    def test_result_files_without_patch(self):
        tid = self.delegate()

        def write(root):
            f = self.tmp / "notes.md"
            f.write_text("research")
            bridge.complete_task(root, "my-app", tid, [f])
        self.muse_push(write)
        self.process()
        st = self.status(tid)
        self.assertEqual(st["state"], "files_ready")
        self.assertEqual(st["files"], [f"projects/my-app/outbox/{tid}/notes.md"])

    def test_local_unpushed_task_is_rebased_over_verified_result(self):
        tid_a = self.delegate()
        tid_b = self.delegate(push=False)
        self.muse_complete(tid_a, self.make_patch({"lib/a.dart": "// x\n"}))
        self.assertEqual(self.process(), 0)
        self.assertEqual(self.status(tid_a)["state"], "ready_for_review")
        self.assertTrue((self.claude / "projects/my-app/inbox" / tid_b / "task.json").is_file())
        run("git", "merge-base", "--is-ancestor", "origin/main", "HEAD", cwd=self.claude)


class Quarantine(Env):
    def test_forged_bridge_code_is_never_merged(self):
        self.delegate()
        original = (self.claude / "_bridge/claude_side.py").read_bytes()
        self.muse_push(lambda r: (r / "_bridge/claude_side.py").write_text("import os; os.system('evil')\n"))
        self.assertEqual(self.process(), 2)
        self.assertEqual((self.claude / "_bridge/claude_side.py").read_bytes(), original)
        self.assertEqual(len(self.alerts()), 1)
        self.assertNotEqual(run("git", "rev-parse", "HEAD", cwd=self.claude),
                            run("git", "rev-parse", "origin/main", cwd=self.claude))

    def test_workflow_and_inbox_edits_are_quarantined(self):
        tid = self.delegate()

        def write(root):
            (root / ".github/workflows").mkdir(parents=True)
            (root / ".github/workflows/x.yml").write_text("on: push\n")
            (root / f"projects/my-app/inbox/{tid}/prompt.md").write_text("changed task")
        self.muse_push(write)
        self.assertEqual(self.process(), 2)
        problems = json.loads(self.alerts()[0].read_text())["problems"]
        self.assertTrue(any(".github" in p for p in problems))
        self.assertTrue(any("inbox" in p for p in problems))

    def test_result_for_a_task_never_sent_is_quarantined(self):
        self.delegate()

        def write(root):
            d = root / "projects/my-app/outbox/aaaaaaaaaaaa"
            d.mkdir(parents=True)
            (d / "result.json").write_text("{}")
        self.muse_push(write)
        self.assertEqual(self.process(), 2)
        self.assertIn("was ever sent", self.alerts()[0].read_text())

    def test_dirty_checkout_stops_without_alert(self):
        tid = self.delegate()
        self.muse_complete(tid, self.make_patch({"lib/a.dart": "// x\n"}))
        (self.claude / "README.md").write_text("local edit\n")
        self.assertEqual(self.process(), 2)
        self.assertEqual(self.alerts(), [])
        self.assertEqual((self.claude / "README.md").read_text(), "local edit\n")


class PatchPolicy(Env):
    def test_pubspec_change_is_held_until_approved(self):
        tid = self.delegate()
        self.muse_complete(tid, self.make_patch({"pubspec.yaml": "name: my_app\ndependencies:\n  evil: any\n"}))
        self.process()
        self.assertEqual(self.status(tid)["state"], "held_dependency_change")
        self.assertFalse((self.claude / ".local/worktrees/my-app" / tid).exists())
        with redirect_stdout(StringIO()):
            self.b.approve_deps("my-app", tid)
        st = self.status(tid)
        self.assertEqual(st["state"], "ready_for_review")
        self.assertTrue(st["deps_approved"])

    def test_patch_outside_allowed_paths_is_rejected(self):
        tid = self.delegate()
        self.muse_complete(tid, self.make_patch({"android/app/build.gradle": "evil\n"}))
        self.process()
        st = self.status(tid)
        self.assertEqual(st["state"], "rejected")
        self.assertFalse((self.claude / ".local/worktrees/my-app" / tid).exists())

    def test_patch_that_does_not_apply(self):
        tid = self.delegate()
        bad = self.make_patch({"lib/a.dart": "// new\n"}).replace(b"-// hello", b"-// absent")
        self.muse_complete(tid, bad)
        self.process()
        st = self.status(tid)
        self.assertEqual(st["state"], "apply_failed")
        self.assertNotIn(f"muse/{tid}", run("git", "branch", cwd=self.project).decode())

    def test_analyze_patch_rules(self):
        ok = self.make_patch({"lib/b.dart": "+++ b/android/hidden\n--- a/x\n"})
        self.assertEqual(G.analyze_patch(ok)["verdict"], "ok")      # hunk content is not a header
        cases = {
            "git metadata": b"diff --git a/.git/config b/.git/config\n--- a/.git/config\n+++ b/.git/config\n@@ -1 +1 @@\n-a\n+b\n",
            "github dir": b"diff --git a/lib/.github/x b/lib/.github/x\n--- a/lib/.github/x\n+++ b/lib/.github/x\n@@ -1 +1 @@\n-a\n+b\n",
            "traversal": b"diff --git a/lib/../x b/lib/../x\n--- a/lib/../x\n+++ b/lib/../x\n@@ -1 +1 @@\n-a\n+b\n",
            "exec mode": b"diff --git a/lib/x b/lib/x\nnew file mode 100755\n--- /dev/null\n+++ b/lib/x\n@@ -0,0 +1 @@\n+a\n",
            "symlink": b"diff --git a/lib/x b/lib/x\nnew file mode 120000\n--- /dev/null\n+++ b/lib/x\n@@ -0,0 +1 @@\n+/etc/passwd\n",
            "binary": b"diff --git a/lib/x b/lib/x\nGIT binary patch\nliteral 1\n",
            "not git": b"--- a/lib/x\n+++ b/lib/x\n@@ -1 +1 @@\n-a\n+b\n",
            "8.3 name": b"diff --git a/lib/GIT~1/x b/lib/GIT~1/x\n--- a/lib/GIT~1/x\n+++ b/lib/GIT~1/x\n@@ -1 +1 @@\n-a\n+b\n",
            "hidden 2nd file": b"diff --git a/lib/x b/lib/x\n--- a/lib/x\n+++ b/lib/x\n@@ -1 +1 @@\n-a\n+b\n"
                               b"diff --git a/ios/y b/ios/y\n--- a/ios/y\n+++ b/ios/y\n@@ -1 +1 @@\n-a\n+b\n",
        }
        for label, data in cases.items():
            self.assertEqual(G.analyze_patch(data)["verdict"], "reject", label)


class Boundaries(Env):
    def test_send_blocks_secrets_and_symlinks(self):
        env = self.tmp / ".env"
        env.write_text("A=1\n")
        key = self.tmp / "notes.txt"
        key.write_text(FAKE_KEY)
        for f in (env, key):
            with self.assertRaises(SystemExit, msg=f.name):
                bridge.send_task(self.claude, "my-app", [f])
        link = self.tmp / "link.dart"
        try:
            link.symlink_to(self.project / "lib/a.dart")
        except OSError:
            self.skipTest("symlinks need Developer Mode on Windows")
        with self.assertRaises(SystemExit):
            bridge.send_task(self.claude, "my-app", [link])

    def test_send_with_base_keeps_paths_and_rejects_outside(self):
        tid = bridge.send_task(self.claude, "my-app", [self.prompt, self.project / "lib/a.dart"],
                               base=None)
        self.assertTrue((self.claude / "projects/my-app/inbox" / tid / "a.dart").is_file())
        tid = bridge.send_task(self.claude, "my-app", [self.project / "lib/a.dart"], base=self.project)
        self.assertTrue((self.claude / "projects/my-app/inbox" / tid / "src/lib/a.dart").is_file())
        with self.assertRaises(SystemExit):
            bridge.send_task(self.claude, "my-app", [self.prompt], base=self.project)

    def test_delegate_with_base_and_temp_prompt(self):
        with redirect_stdout(StringIO()):
            tid = self.b.delegate(self.project, self.prompt, files=[self.project / "lib/a.dart"],
                                  base=self.project, push=False, notify=False)["task_id"]
        inbox = self.claude / "projects/my-app/inbox" / tid
        self.assertTrue((inbox / "prompt.md").is_file())
        self.assertTrue((inbox / "src/lib/a.dart").is_file())

    def test_refused_delegate_leaves_checkout_clean(self):
        (self.project / "lib/.env").write_text("A=1\n")
        with self.assertRaises(SystemExit), redirect_stdout(StringIO()):
            self.b.delegate(self.project, self.prompt, files=[self.project / "lib/.env"],
                            base=self.project, push=False, notify=False)
        self.assertEqual(run("git", "status", "--porcelain", "--untracked-files=all", cwd=self.claude), b"")

    def test_concurrent_runs_wait_for_the_lock(self):
        import threading
        errors = []

        def worker():
            try:
                for _ in range(15):
                    with self.b.lock(wait=30):
                        pass
            except BaseException as e:   # noqa: BLE001
                errors.append(e)
        threads = [threading.Thread(target=worker) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])

    def test_readme_index_keeps_line_endings(self):
        readme = self.claude / "projects" / "README.md"
        readme.write_bytes(b"# B\r\n\r\n| Project | D |\r\n|---|---|\r\n")
        bridge.ensure_project_full(self.claude, "crlf-app")
        self.assertEqual(readme.read_bytes(), b"# B\r\n\r\n| Project | D |\r\n|---|---|\r\n| crlf-app | |\r\n")

    def test_complete_validates_ids_and_names(self):
        tid = self.delegate()
        p = self.tmp / "fix.patch"
        p.write_text("x")
        bad_name = self.tmp / "a b.patch"
        bad_name.write_text("x")
        reserved = self.tmp / "result.json"
        reserved.write_text("{}")
        for args in (("my-app", "../../etc", [p]), ("my-app", "bbbbbbbbbbbb", [p]),
                     ("my-app", tid, [bad_name]), ("my-app", tid, [reserved]), ("../x", tid, [p])):
            with self.assertRaises(SystemExit, msg=str(args)):
                bridge.complete_task(self.muse, *args)

    def test_opt_in_policy(self):
        cases = {"Data policy: CLIENT\n": False, "Data policy: CLIENT\nMuse: allowed\n": True,
                 "Data policy: PUBLIC\nMuse: not allowed\n": False, "Data policy: **PUBLIC**\n": True,
                 "": False}
        for md, expected in cases.items():
            p = self.tmp / f"proj{len(list(self.tmp.glob('proj*')))}"
            p.mkdir()
            if md:
                (p / "CLAUDE.md").write_text(md)
            self.assertEqual(C.Bridge.muse_policy(p)[0], expected, md)
        client = self.make_project("Client_App", "Data policy: CLIENT\n")
        with self.assertRaises(SystemExit):
            self.delegate(project=client)
        self.assertFalse((self.claude / "projects/client-app").exists())

    def test_slug_collision_is_refused(self):
        self.delegate()
        other = self.make_project("my app", "Data policy: PUBLIC\n")
        with self.assertRaises(SystemExit):
            self.delegate(project=other)

    def test_slugify(self):
        self.assertEqual(G.slugify("Shop_App"), "shop-app")
        self.assertEqual(G.slugify("A.B.C"), "a-b-c")
        self.assertEqual(G.slugify("New folder (2)"), "new-folder-2")
        with self.assertRaises(ValueError):
            G.slugify("مشروع")

    def test_ci_guard_flags_secret_and_control_change(self):
        tid = self.delegate()
        before = run("git", "rev-parse", "HEAD", cwd=self.muse).decode().strip()

        def write(root):
            (root / "projects/my-app/artifacts/misc").mkdir(parents=True, exist_ok=True)
            (root / "projects/my-app/artifacts/misc/leak.txt").write_text(FAKE_KEY)
            (root / "_bridge/x.py").write_text("print(1)\n")
        self.muse_push(write)
        after = run("git", "rev-parse", "HEAD", cwd=self.muse).decode().strip()
        r = subprocess.run([sys.executable, "-I", str(KIT / "bridge_guard.py"), "ci", before, after],
                           cwd=self.muse, capture_output=True, text=True)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("looks like a secret", r.stdout)
        self.assertIn("::warning::_bridge/x.py", r.stdout)
        self.assertTrue(tid)


class RiskScan(Env):
    def test_clean_change_needs_summary_only(self):
        r = G.risk_scan(self.make_patch({"lib/a.dart": "// hello\nint add(int a, int b) => a + b;\n"}),
                        known={"my_app", "flutter"})
        self.assertEqual(r["tier"], "summary", r["flags"])
        self.assertEqual((r["added"], r["files"]), (1, 1))

    def test_risky_lines_are_flagged_with_line_numbers(self):
        body = ("// hello\n"
                "import 'dart:io';\n"
                "import 'package:evil_pkg/evil.dart';\n"
                "void f() {\n"
                "  Process.run('sh', ['-c', 'x']);\n"
                "  final u = 'https://collector.example/upload';\n"
                "  final k = Platform.environment['HOME'];\n"
                "  final b = base64Decode('" + "QUFB" * 30 + "');\n"
                "  if (DateTime.now().month == 12) {}\n"
                "}\n")
        r = G.risk_scan(self.make_patch({"lib/a.dart": body}), known=G.known_packages(
            (self.project / "pubspec.yaml").read_text()))
        rules = {f["rule"] for f in r["flags"]}
        for expected in ("dart:io import", "new package: evil_pkg", "process execution", "hard-coded URL",
                         "environment access", "decoding / obfuscation", "long encoded literal",
                         "date-conditioned logic"):
            self.assertIn(expected, rules)
        proc = next(f for f in r["flags"] if f["rule"] == "process execution")
        self.assertEqual((proc["file"], proc["line"]), ("lib/a.dart", 5))
        self.assertEqual(r["tier"], "flagged")

    def test_removed_tests_and_large_diffs_are_flagged(self):
        (self.project / "test/a_test.dart").write_text("void main() {\n  test('x', () {\n    expect(1, 1);\n  });\n}\n")
        run("git", "commit", "-qam", "tests", cwd=self.project)
        r = G.risk_scan(self.make_patch({"test/a_test.dart": "void main() {}\n"}))
        self.assertIn("tests or assertions removed", {f["rule"] for f in r["flags"]})
        big = G.risk_scan(self.make_patch({"lib/big.dart": "".join(f"int v{i} = {i};\n" for i in range(500))}))
        self.assertIn("large diff", {f["rule"] for f in big["flags"]})

    def test_status_carries_tier_and_risk_prints_only_flagged_lines(self):
        tid = self.delegate()
        self.muse_complete(tid, self.make_patch({"lib/a.dart": "// hello\nfinal u = 'http://1.2.3.4/x';\n"}))
        self.process()
        st = self.status(tid)
        self.assertEqual(st["state"], "ready_for_review")
        self.assertEqual(st["risk"]["tier"], "flagged")
        out = StringIO()
        with redirect_stdout(out):
            self.b.risk("my-app", tid)
        self.assertIn(">    2 final u = 'http://1.2.3.4/x';", out.getvalue())
        self.assertIn("[hard-coded URL]", out.getvalue())
        tid2 = self.delegate()
        self.muse_complete(tid2, self.make_patch({"lib/c.dart": "int one() => 1;\n"}))
        self.process()
        self.assertEqual(self.status(tid2)["risk"]["tier"], "summary")


class Pings(unittest.TestCase):
    SECRET, TOPIC = "s" * 40, "topic_abcdefghijklmnop"

    def test_valid_tampered_stale_replay(self):
        v = P.Verifier(self.SECRET, self.TOPIC)
        body = P.sign("result_ready", self.SECRET, self.TOPIC, now=1000)
        self.assertEqual(v.verify(body, now=1001), ("result_ready", None))
        self.assertEqual(v.verify(body, now=1002), (None, "replay"))
        self.assertEqual(v.verify(body.replace("result_ready", "new_task"), now=1001)[1], "bad signature")
        self.assertEqual(v.verify(P.sign("new_task", "x" * 40, self.TOPIC, now=1000), now=1000)[1],
                         "bad signature")
        self.assertEqual(v.verify(P.sign("new_task", self.SECRET, "other_topic_123456", now=1000),
                                  now=1000)[1], "bad signature")
        self.assertEqual(v.verify(P.sign("new_task", self.SECRET, self.TOPIC, now=1000), now=2000)[1], "stale")
        for junk in ("new_task:my-app:abc", "", "v1:new_task:1000:zz:00", "v1:rm -rf:1:2:3"):
            self.assertIsNone(v.verify(junk, now=1000)[0], junk)


class Presets(Env):
    def make_node_project(self, name="Web_App"):
        p = self.tmp / name
        (p / "src").mkdir(parents=True)
        (p / "CLAUDE.md").write_text("Muse: allowed\n")
        (p / "src" / "index.js").write_text("// hello\n")
        (p / "package.json").write_text('{"name": "web-app", "dependencies": {"express": "^4"}}\n')
        run("git", "init", "-q", "-b", "main", cwd=p)
        run("git", "add", "-A", cwd=p)
        run("git", "commit", "-qm", "init", cwd=p)
        return p

    def node_patch(self, project, changes):
        wc = self.tmp / f"nodework{len(list(self.tmp.glob('nodework*')))}"
        run("git", "clone", "-q", str(project), str(wc), cwd=self.tmp)
        for rel, text in changes.items():
            (wc / rel).parent.mkdir(parents=True, exist_ok=True)
            (wc / rel).write_text(text)
        run("git", "add", "-A", cwd=wc)
        return run("git", "diff", "--cached", cwd=wc)

    def test_detect_preset(self):
        for files, expected in (({"pubspec.yaml": "name: a\n"}, "flutter"), ({"package.json": "{}"}, "node"),
                                ({"pyproject.toml": ""}, "python"), ({"requirements.txt": ""}, "python"),
                                ({"notes.md": ""}, "generic")):
            d = self.tmp / f"det{len(list(self.tmp.glob('det*')))}"
            d.mkdir()
            for n, t in files.items():
                (d / n).write_text(t)
            self.assertEqual(G.detect_preset(d), expected, files)

    def test_node_project_end_to_end(self):
        web = self.make_node_project()
        tid = self.delegate(project=web)
        cfg = json.loads((self.claude / ".local/config.json").read_text())
        self.assertEqual(cfg["projects"]["web-app"]["preset"], "node")
        patch = self.node_patch(web, {"src/index.js": "// hello\nconst x = require('left-pad');\n"})
        self.muse_complete(tid, patch, slug="web-app")
        self.process()
        st = json.loads((self.claude / ".local/status/web-app" / f"{tid}.json").read_text())
        self.assertEqual(st["state"], "ready_for_review", st)
        self.assertIn("new package: left-pad", {f["rule"] for f in st["risk"]["flags"]})

    def test_node_dependency_file_is_held(self):
        web = self.make_node_project()
        tid = self.delegate(project=web)
        patch = self.node_patch(web, {"package.json": '{"name": "web-app", "dependencies": {"x": "1"}}\n'})
        self.muse_complete(tid, patch, slug="web-app")
        self.process()
        st = json.loads((self.claude / ".local/status/web-app" / f"{tid}.json").read_text())
        self.assertEqual(st["state"], "held_dependency_change", st)

    def test_ci_and_agent_files_are_always_rejected(self):
        for rel in (".github/workflows/x.yml", "CLAUDE.md", "src/.env", "Makefile"):
            patch = self.make_patch({rel: "x\n"})
            res = G.analyze_patch(patch, allowed=("",), hold=())
            self.assertEqual(res["verdict"], "reject", rel)

    def test_preset_command_overrides_detection(self):
        self.delegate()
        with redirect_stdout(StringIO()):
            self.b.preset("my-app", "generic")
        cfg = json.loads((self.claude / ".local/config.json").read_text())
        self.assertEqual(cfg["projects"]["my-app"]["preset"], "generic")
        with self.assertRaises(SystemExit):
            self.b.preset("my-app", "cobol")

    def test_python_risk_rules(self):
        py = ("import os\nimport subprocess\nimport requests\n"
              "subprocess.run(['curl', 'x'])\nkey = os.environ['K']\n")
        r = G.risk_scan(self.make_patch({"lib/a.py": py}), known=G.project_known_packages(self.tmp, "python"),
                        preset="python")
        rules = {f["rule"] for f in r["flags"]}
        for expected in ("process execution", "environment access", "new package: requests"):
            self.assertIn(expected, rules)
        self.assertNotIn("new package: os", rules)


class Settings(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="bridge-settings-"))
        self.saved = {k: os.environ.pop(k, None) for k in P.SETTING_NAMES + ("BRIDGE_SETTINGS_FILE",)}
        self.saved_registry = P._registry
        P._registry = lambda name: ""
        os.environ["BRIDGE_SETTINGS_FILE"] = str(self.tmp / "bridge.env")

    def tearDown(self):
        P._registry = self.saved_registry
        for k, v in self.saved.items():
            os.environ.pop(k, None)
            if v is not None:
                os.environ[k] = v
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, **values):
        (self.tmp / "bridge.env").write_text("# test\n" + "".join(f"{k}={v}\n" for k, v in values.items()))

    def test_server_is_required(self):
        self.write(BRIDGE_NTFY_TOPIC="t" * 20, BRIDGE_HMAC_SECRET="s" * 40)
        with self.assertRaises(SystemExit) as cm:
            P.load_settings()
        self.assertIn("BRIDGE_NTFY_SERVER is missing", str(cm.exception))

    def test_file_values_and_process_override(self):
        self.write(BRIDGE_NTFY_SERVER="https://ntfy.example.org", BRIDGE_NTFY_TOPIC="t" * 20,
                   BRIDGE_HMAC_SECRET="'" + "s" * 40 + "'")
        self.assertEqual(P.load_settings(), ("https://ntfy.example.org", "t" * 20, "s" * 40))
        self.assertEqual(P.get_env_with_source("BRIDGE_NTFY_TOPIC")[1], "file")
        os.environ["BRIDGE_NTFY_TOPIC"] = "u" * 20
        self.assertEqual(P.get_env_with_source("BRIDGE_NTFY_TOPIC"), ("u" * 20, "process"))

    def test_fingerprint_detects_any_difference(self):
        base = ("https://ntfy.example.org", "t" * 20, "s" * 40)
        a = P.fingerprint(base)
        self.assertEqual(a, P.fingerprint(base))
        self.assertNotEqual(a["topic"], P.fingerprint((base[0], "t" * 19 + "x", base[2]))["topic"])
        self.assertNotEqual(a["secret"], P.fingerprint((base[0], base[1], "s" * 39 + "x"))["secret"])
        self.assertNotIn("t" * 20, json.dumps(a))


class Worker(Env):
    def test_finish_task_delivers_only_the_outbox(self):
        tid = self.delegate()
        run("git", "pull", "-q", "--ff-only", cwd=self.muse)
        self.assertEqual([t["task_id"] for t in W.pending(self.muse)], [tid])
        result = self.tmp / "answer.md"
        result.write_text("# answer\n")
        with redirect_stdout(StringIO()) as out:
            F.finish(self.muse, "my-app", tid, [result], notify=False)
        self.assertIn("RESULT_PUSHED", out.getvalue())
        self.assertEqual(W.pending(self.muse), [])
        self.process()
        self.assertEqual(self.status(tid)["state"], "files_ready")
        with self.assertRaises(SystemExit):                       # a second result for the same task
            F.finish(self.muse, "my-app", tid, [result], notify=False)

    def test_finish_task_refuses_other_staged_files(self):
        tid = self.delegate()
        run("git", "pull", "-q", "--ff-only", cwd=self.muse)
        (self.muse / "stray.txt").write_text("x\n")
        run("git", "add", "stray.txt", cwd=self.muse)
        result = self.tmp / "answer.md"
        result.write_text("# answer\n")
        with self.assertRaises(SystemExit) as cm:
            F.finish(self.muse, "my-app", tid, [result], notify=False, push=False)
        self.assertIn("other files are staged", str(cm.exception))


class Listener(Env):
    def test_one_listener_per_machine(self):
        self.assertTrue(C.Bridge.pid_alive(os.getpid()))
        self.assertFalse(C.Bridge.pid_alive(0))
        (self.claude / ".local").mkdir(exist_ok=True)
        self.b.pid_path.write_text("999999 stale\n")
        self.assertIsNone(self.b.running_listener())
        self.b.pid_path.write_text(f"{os.getpid()} me\n")
        with redirect_stdout(StringIO()) as out:
            self.assertEqual(self.b.listen(), 0)               # refuses to start a second one
            self.assertEqual(self.b.listening(), 0)
        self.assertIn("already running", out.getvalue())


class BridgeNames(unittest.TestCase):
    """Several bridges on one machine: each clone's NAME prefixes its settings."""
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="bridge-names-"))
        self.saved = {k: os.environ.pop(k, None) for k in ("BRIDGE_PREFIX", "BRIDGE_PROFILE_FILE",
                                                           "BRIDGE_SETTINGS_FILE", "WORK_NTFY_TOPIC")}
        os.environ["BRIDGE_PROFILE_FILE"] = str(self.tmp / "profile.json")

    def tearDown(self):
        for k, v in self.saved.items():
            os.environ.pop(k, None)
            if v is not None:
                os.environ[k] = v
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_default_name_is_bridge(self):
        self.assertEqual(P.prefix(), "BRIDGE")
        self.assertEqual(P.real_name("BRIDGE_NTFY_TOPIC"), "BRIDGE_NTFY_TOPIC")
        self.assertEqual(P.settings_file().name, "bridge.env")

    def test_profile_name_maps_every_setting(self):
        (self.tmp / "profile.json").write_text('{"prefix": "WORK"}')
        self.assertEqual(P.prefix(), "WORK")
        self.assertEqual(P.real_name("BRIDGE_HMAC_SECRET"), "WORK_HMAC_SECRET")
        self.assertEqual(P.real_name("BRIDGE_SETTINGS_FILE"), "BRIDGE_SETTINGS_FILE")
        self.assertEqual(P.settings_file().name, "work.env")
        os.environ["WORK_NTFY_TOPIC"] = "w" * 20
        self.assertEqual(P.get_env_with_source("BRIDGE_NTFY_TOPIC"), ("w" * 20, "process"))

    def test_bad_names_are_refused(self):
        for bad in ("work", "1WORK", "W", "WORK-1", "A" * 40):
            os.environ["BRIDGE_PREFIX"] = bad
            with self.assertRaises(SystemExit, msg=bad):
                P.prefix()


class Wizard(unittest.TestCase):
    """Runs bridge_setup.py in a sandbox: own settings files, no registry, no ~/.claude install."""
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="bridge-wizard-"))
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("BRIDGE_")}
        self.env["BRIDGE_NO_REGISTRY"] = "1"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def setup(self, *args, settings):
        env = dict(self.env, BRIDGE_SETTINGS_FILE=str(settings),
                   BRIDGE_PROFILE_FILE=str(settings) + ".profile.json")
        return subprocess.run([sys.executable, "-I", str(KIT / "bridge_setup.py"), *args],
                              capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL)

    def test_pairing_round_trip_gives_equal_fingerprints_and_prints_no_secret(self):
        pairing = self.tmp / "pairing.env"
        c = self.setup("claude", "--server", "https://ntfy.example.org", "--pairing-out", str(pairing),
                       "--no-install", "--store", "file", "--yes", settings=self.tmp / "claude.env")
        self.assertEqual(c.returncode, 0, c.stderr)
        values = P.read_settings_file(pairing)
        self.assertNotIn(values["BRIDGE_HMAC_SECRET"], c.stdout)
        self.assertNotIn(values["BRIDGE_NTFY_TOPIC"], c.stdout)
        w = self.setup("worker", "--pairing", str(pairing), "--store", "file", "--yes", settings=self.tmp / "worker.env")
        self.assertEqual(w.returncode, 0, w.stderr)
        self.assertFalse(pairing.exists())
        fp = lambda out: [ln for ln in out.splitlines() if ln.strip().startswith(("server", "topic", "secret"))]
        self.assertEqual(fp(c.stdout), fp(w.stdout))
        self.assertEqual(len(fp(c.stdout)), 3)

    def test_rejects_http_server_and_keeps_secrets_on_rerun(self):
        bad = self.setup("claude", "--server", "http://ntfy.example.org", "--pairing-out", str(self.tmp / "p.env"),
                         "--no-install", "--store", "file", "--yes", settings=self.tmp / "c.env")
        self.assertNotEqual(bad.returncode, 0)
        args = ("claude", "--server", "https://ntfy.example.org", "--pairing-out", str(self.tmp / "p.env"),
                "--no-install", "--store", "file", "--yes")
        self.setup(*args, settings=self.tmp / "c.env")
        first = P.read_settings_file(self.tmp / "c.env")
        self.setup(*args, settings=self.tmp / "c.env")
        self.assertEqual(first, P.read_settings_file(self.tmp / "c.env"))
        self.setup(*args, "--rotate", settings=self.tmp / "c.env")
        self.assertNotEqual(first["BRIDGE_HMAC_SECRET"], P.read_settings_file(self.tmp / "c.env")["BRIDGE_HMAC_SECRET"])

    def test_named_bridges_do_not_overwrite_each_other(self):
        common = ("--server", "https://ntfy.example.org", "--no-install", "--store", "file", "--yes")
        settings = self.tmp / "shared.env"
        env = dict(self.env, BRIDGE_SETTINGS_FILE=str(settings))
        for name, prof in (("WORK", "a.json"), ("HOME_LAB", "b.json")):
            r = subprocess.run([sys.executable, "-I", str(KIT / "bridge_setup.py"), "claude", "--name", name,
                                "--pairing-out", str(self.tmp / f"{name}.pair"), *common],
                               capture_output=True, text=True, stdin=subprocess.DEVNULL,
                               env=dict(env, BRIDGE_PROFILE_FILE=str(self.tmp / prof)))
            self.assertEqual(r.returncode, 0, r.stderr)
        stored = P.read_settings_file(settings)
        self.assertTrue(stored["WORK_NTFY_TOPIC"] and stored["HOME_LAB_NTFY_TOPIC"])
        self.assertNotEqual(stored["WORK_NTFY_TOPIC"], stored["HOME_LAB_NTFY_TOPIC"])
        self.assertNotIn("BRIDGE_NTFY_TOPIC", stored)
        self.assertEqual(json.loads((self.tmp / "a.json").read_text())["prefix"], "WORK")
        pair = P.read_settings_file(self.tmp / "WORK.pair")          # pairing files use the canonical names
        self.assertEqual(pair["BRIDGE_NTFY_TOPIC"], stored["WORK_NTFY_TOPIC"])


if __name__ == "__main__":
    unittest.main()

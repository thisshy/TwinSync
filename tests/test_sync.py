import os
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import core as c
import sync
from link import Local


class Sandbox(Local):
    def __init__(self, home):
        super().__init__()
        self.home = home
        (home / "state").mkdir()

    def __getattribute__(self, name):
        try:
            attr = super().__getattribute__(name)
        except AttributeError:
            attr = super().__getattr__(name)
        if name.startswith("_") or not callable(attr):
            return attr

        def fn(*args):
            with patch.object(c, "ROOT", self.home), patch.object(c, "STATE", self.home / "state"):
                return attr(*args)

        return fn


class Compare(unittest.TestCase):
    def test_directions(self):
        a = {"a": ["x"], "b": ["y"], "e": ["1"], "new": ["3"], "same": ["q"], "d": ["m"]}
        b = {"a": ["y"], "b": ["x"], "e": ["2"], "same": ["q"], "new2": ["y"]}
        self.assertEqual(
            c.diff_files(a, b, {"a": "y", "b": "y", "d": "m"}),
            (
                [("a", "desktop"), ("b", "laptop"), ("new", "desktop"), ("new2", "laptop")],
                ["e"],
                {"same": "q"},
                ["d"],
            ),
        )

    def test_paths(self):
        for p in ("../x", "C:/x", "/ab", "a\\b", "a/../b", "a/./b"):
            with self.assertRaises(ValueError):
                c.path(c.ROOT, p)

    def test_types(self):
        self.assertTrue(all(c.textpath(n) for n in ["a.tex", ".gitignore", "a/b.py", "x.md"]))
        self.assertFalse(any(c.textpath(n) for n in ["a.pdf", "b.png", "a.csv", "a.pptx", "a.key"]))


class Integration(unittest.TestCase):
    def run_git(self, where, *args):
        cp = subprocess.run(["git", *args], cwd=where, capture_output=True)
        if cp.returncode:
            raise RuntimeError(cp.stderr.decode("utf8", "replace"))
        return cp.stdout.decode().strip()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        t = Path(tmp.name)
        self.t = t
        self.r = "scratch"
        self.bare = t / "test.git"
        self.run_git(t, "init", "--bare", "-b", "main", str(self.bare))
        self.d = t / "D"
        self.l = t / "L"
        self.d.mkdir()
        self.l.mkdir()
        a = self.d / self.r
        self.a = a
        self.b = self.l / self.r
        self.run_git(self.d, "init", "-b", "main", self.r)
        self.run_git(a, "remote", "add", "origin", str(self.bare))
        self.run_git(a, "config", "user.name", "test")
        self.run_git(a, "config", "user.email", "test@example.org")
        (a / "base.md").write_text("hello")
        (a / "x.pdf").write_bytes(b"original")
        self.run_git(a, "add", ".")
        self.run_git(a, "commit", "-m", "base")
        self.run_git(a, "push", "-u", "origin", "main")
        self.run_git(self.l, "clone", str(self.bare), self.r)
        self.run_git(self.b, "config", "user.name", "test")
        self.run_git(self.b, "config", "user.email", "test@example.org")
        self.s = sync.Session(print)
        self.s.nodes = {"desktop": Sandbox(self.d), "laptop": Sandbox(self.l)}
        self.s.hub = "desktop"
        self.enterContext(patch.object(c, "REPOS", {self.r: "github.com/test/test"}))
        self.enterContext(patch.object(c, "STATE", t))
        self.enterContext(patch.object(c, "ROOT", t))
        self.enterContext(
            patch.object(sync, "ThreadPoolExecutor", lambda count: ThreadPoolExecutor(1))
        )
        self.enterContext(
            patch.dict(
                __import__("worker").OPS,
                {
                    "ensure_repo": lambda r: (_ for _ in ()).throw(
                        RuntimeError("no external clones")
                    )
                },
            )
        )
        old = c.git

        def fake(r, *args, **kw):
            if args[:2] == ("remote", "get-url"):
                return "git@github.com:test/test.git"
            return old(r, *args, **kw)

        self.enterContext(patch.object(c, "git", fake))

    def pair(self):
        return {s: n.repo_info(self.r, True) for s, n in self.s.nodes.items()}

    def test_branches(self):
        (self.a / "笔记.md").write_text("A")
        (self.b / "notes.py").write_text("B")
        (self.a / "x.pdf").write_bytes(b"new")
        (self.b / "test.png").write_bytes(b"picture")
        self.s.git_sync(self.r, self.pair())
        self.assertTrue((self.b / "笔记.md").is_file())
        self.assertTrue((self.a / "notes.py").is_file())
        self.assertEqual((self.a / "x.pdf").read_bytes(), b"new")
        self.assertEqual((self.b / "x.pdf").read_bytes(), b"original")
        self.assertFalse((self.a / "test.png").exists())
        self.assertFalse(self.pair()["desktop"]["rules"])
        for f in (self.b, self.a):
            (f / "base.md").write_text(f.parent.name)
            self.s.git_sync(self.r, self.pair())
            self.assertEqual((self.b / "base.md").read_bytes(), (self.a / "base.md").read_bytes())
        self.assertEqual(
            self.run_git(self.a, "rev-parse", "HEAD"), self.run_git(self.bare, "rev-parse", "main")
        )

    def test_git_conflict(self):
        (self.a / "base.md").write_text("A")
        (self.b / "base.md").write_text("B")
        with self.assertRaisesRegex(ValueError, "冲突"):
            self.s.git_sync(self.r, self.pair())
        self.assertEqual((self.a / "base.md").read_text(), "A")
        self.assertEqual((self.b / "base.md").read_text(), "B")

    def test_incoming_binary(self):
        (self.a / "x.pdf").write_bytes(b"new")
        self.run_git(self.a, "commit", "-am", "existing binary")
        self.run_git(self.a, "push")
        self.s.git_sync(self.r, self.pair())
        self.assertEqual((self.b / "x.pdf").read_bytes(), b"original")

    def test_file_sync(self):
        (self.d / "文件.txt").write_text("new")
        (self.l / "123.jpg").write_bytes(b"xyz")
        plan = self.s.scan("files", ["."])
        self.s.apply(plan, False)
        self.assertEqual((self.l / "文件.txt").read_text(), "new")
        (self.l / "文件.txt").write_text("newer")
        (self.d / "123.jpg").unlink()
        plan = self.s.scan("files", ["."])
        self.s.apply(plan, False)
        self.assertFalse((self.d / "123.jpg").exists())
        self.assertEqual((self.d / "文件.txt").read_text(), "newer")
        self.assertTrue(list((self.d / "state" / "backups").rglob("文件.txt")))
        (self.l / "文件.txt").write_text("third")
        plan = self.s.scan("files", ["."])
        (self.d / "文件.txt").write_text("fourth")
        self.assertTrue(self.s.apply(plan, False)[1])
        self.assertEqual((self.d / "文件.txt").read_text(), "fourth")

    def test_eol_only_and_binary(self):
        data = b"1 2 3\n4 5 6\n"
        for name in ("test.dat", "test.bbl", "mark.svg", "latexmkrc", "binary.dat", "photo.png"):
            a = b"\x00" + data if name == "binary.dat" else data
            (self.a / name).write_bytes(a)
            (self.b / name).write_bytes(a.replace(b"\n", b"\r\n"))
        p = self.s.scan("files", [self.r])
        self.assertEqual(len(p["line_only"]), 4)
        self.assertEqual({Path(k).name for k in p["conf"]}, {"binary.dat", "photo.png"})
        self.s.apply(p, False)
        self.assertIn(b"\r\n", (self.b / "test.dat").read_bytes())
        (self.b / "test.dat").write_bytes(b"new\r\n")
        p = self.s.scan("files", [self.r])
        self.assertEqual(p["ops"], [(self.r + "/test.dat", "laptop")])
        self.s.apply(p, False)
        self.assertEqual((self.a / "test.dat").read_bytes(), b"new\r\n")
        self.assertEqual(self.s.scan("files", [self.r])["ops"], [])

    def test_empty_git_and_blocked(self):
        for root in (self.a, self.b):
            (root / "资料").mkdir()
            (root / "资料" / "图.png").write_bytes(b"data")
        (self.b / "资料" / ".git").mkdir()
        p = self.s.scan("files", [self.r])
        self.assertIn(self.r + "/资料/图.png", p["equal"])
        (self.b / "资料" / ".git" / "HEAD").write_bytes(b"ref: refs/heads/main")
        p = self.s.scan("files", [self.r])
        self.assertIn(self.r + "/资料", p["blocked"])
        self.assertFalse(p["ops"] or p["conf"] or p["dirs"])

    def test_pinned_links(self):
        target = self.t / "images"
        target.mkdir()
        (target / "one.png").write_bytes(b"two")
        (self.a / "images").mkdir()
        (self.a / "images" / "one.png").write_bytes(b"one")
        link = self.b / "images"
        subprocess.run(
            ["cmd.exe", "/c", "mklink", "/J", str(link), str(target)],
            check=True,
            capture_output=True,
        )
        try:
            key = self.r + "/images"
            p = self.s.scan("files", [self.r])
            self.assertIn(key, p["blocked"])
            self.assertFalse(p["ops"] or p["dirs"])
            with patch.dict(c.CONFIG, {"junctions": {c.SIDE: {key: str(target)}}}):
                p = self.s.scan("files", [self.r])
                self.assertEqual(p["linked"], [key])
                self.assertEqual(p["conf"], [key + "/one.png"])
                self.assertFalse(self.s.resolve(p, {p["conf"][0]: "desktop"})[1])
                self.assertEqual((target / "one.png").read_bytes(), b"one")
            with patch.dict(c.CONFIG, {"junctions": {c.SIDE: {key: str(self.t)}}}):
                self.assertIn(key, self.s.scan("files", [self.r])["blocked"])
        finally:
            link.rmdir()

    def test_resolve_and_keep_both(self):
        for root, data in ((self.a, b"D"), (self.b, b"L")):
            for name in ("one.png", "two.png", "three.pdf", "four.pdf"):
                (root / name).write_bytes(data)
        p = self.s.scan("files", [self.r])
        choices = {
            self.r + "/" + k: v
            for k, v in [("one.png", "desktop"), ("two.png", "laptop"), ("three.pdf", "both")]
        }
        res, errors = self.s.resolve(p, choices)
        self.assertEqual(errors, [])
        for root in (self.a, self.b):
            self.assertEqual((root / "one.png").read_bytes(), b"D")
            self.assertEqual((root / "two.png").read_bytes(), b"L")
            self.assertEqual((root / "three.pdf").read_bytes(), b"D")
            self.assertEqual(next(root.glob("three*副本*.pdf")).read_bytes(), b"L")
        next_plan = self.s.scan("files", [self.r])
        self.assertEqual(next_plan["conf"], [self.r + "/four.pdf"])
        self.assertFalse(next_plan["ops"])
        (self.b / "four.pdf").write_bytes(b"newer")
        self.assertTrue(self.s.resolve(next_plan, {self.r + "/four.pdf": "desktop"})[1])
        self.assertEqual((self.b / "four.pdf").read_bytes(), b"newer")

    def test_latest_per_file_and_tie(self):
        choices = {}
        for name, delta in [("desktop.png", 100), ("laptop.png", -100), ("tie.png", 0)]:
            for root, data, mtime in (
                (self.a, b"A", 1700000000000000000 + delta),
                (self.b, b"B", 1700000000000000000),
            ):
                (root / name).write_bytes(data)
                os.utime(root / name, ns=(mtime, mtime))
            choices[self.r + "/" + name] = "latest"
        p = self.s.scan("files", [self.r])
        result, errors = self.s.resolve(p, choices)
        self.assertFalse(errors)
        for root in (self.a, self.b):
            self.assertEqual((root / "desktop.png").read_bytes(), b"A")
            self.assertEqual((root / "laptop.png").read_bytes(), b"B")
        self.assertEqual((self.a / "tie.png").read_bytes(), b"A")
        self.assertEqual((self.b / "tie.png").read_bytes(), b"B")
        self.assertEqual(self.s.scan("files", [self.r])["conf"], [self.r + "/tie.png"])
        for root in (self.d, self.l):
            self.assertEqual(len(list((root / "state" / "backups").rglob("*.png"))), 1)

    def test_latest_stale_timestamp(self):
        for name in ("source.png", "target.png"):
            for root, data, t in ((self.a, b"A", 1700000000), (self.b, b"B", 1600000000)):
                (root / name).write_bytes(data)
                os.utime(root / name, (t, t))
        p = self.s.scan("files", [self.r])
        os.utime(self.a / "source.png", (1500000000, 1500000000))
        os.utime(self.b / "target.png", (1800000000, 1800000000))
        result, errors = self.s.resolve(p, {k: "latest" for k in p["conf"]})
        self.assertEqual(len(errors), 2)
        for name in ("source.png", "target.png"):
            self.assertEqual((self.a / name).read_bytes(), b"A")
            self.assertEqual((self.b / name).read_bytes(), b"B")


class BackupRetention(unittest.TestCase):
    def setUp(self):
        import time

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name).resolve() / "state"
        self.enterContext(patch.object(c, "STATE", self.state))
        self.root = self.state / "backups"
        self.root.mkdir(parents=True)
        self.now = int(time.time()) * 10**9

    def snapshot(self, age, precise=False):
        import time

        stamp = self.now - age * 10**9
        name = time.strftime("%Y%m%d-%H%M%S", time.localtime(stamp / 10**9))
        if precise:
            name += "-" + str(stamp)
        p = self.root / name / "latex" / "paper.pdf"
        p.parent.mkdir(parents=True)
        p.write_bytes(b"old file")
        os.utime(p, (980000000, 980000000))
        return p

    def test_fifteen_day_limit(self):
        recent = self.snapshot(3600, True)
        exact = self.snapshot(15 * 86400)
        past = self.snapshot(15 * 86400 + 1, True)
        older = self.snapshot(30 * 86400)
        future = self.snapshot(-10, True)
        unknown = self.root / "manual"
        unknown.mkdir()
        unrelated = self.state / "pairs.sqlite"
        unrelated.write_bytes(b"state")
        self.assertEqual(c.prune_backups(self.now), 2)
        self.assertFalse(past.exists() or older.exists())
        for keep in (recent, exact, future, unknown, unrelated):
            self.assertTrue(keep.exists())
        self.assertEqual(c.prune_backups(self.now), 0)
        self.assertIn("已清理 2 个", c.history())

    def test_skip_junctions_and_malformed_names(self):
        outside = self.state.parent / "not-a-backup"
        outside.mkdir()
        sentinel = outside / "paper.pdf"
        sentinel.write_bytes(b"keep")
        p = self.snapshot(31 * 86400)
        for link in (self.root / "20190101-000000", p.parent / "external"):
            subprocess.run(
                ["cmd.exe", "/c", "mklink", "/J", str(link), str(outside)],
                check=True,
                capture_output=True,
            )
            self.addCleanup(link.rmdir)
        (self.root / "20191133-235959").mkdir()
        with c.lock():
            pass
        self.assertTrue(p.exists())
        self.assertTrue((self.root / "20191133-235959").is_dir())
        self.assertEqual(sentinel.read_bytes(), b"keep")

    def test_session_cleanup(self):
        old = self.snapshot(17 * 86400)
        current = self.snapshot(120)
        with c.lock():
            pass
        self.assertFalse(old.exists())
        self.assertTrue(current.exists())

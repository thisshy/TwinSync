"""Only isolated Codex fixtures, no peer connections or real account files."""

import json
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from test_codex import fixture, seed, sql

import core as c
import cx_backup as b
import cx_chats as ch
import cx_store as cs


@contextmanager
def legacy_batch(store, job):
    """Model a pre-2.3 batch without relying on the application to create backups."""
    root = store.state / c.CODEX_BACKUP_DIR / time.strftime("%Y%m%d-%H%M%S")
    root.parent.mkdir(exist_ok=True)
    root = next(root.parent.iterdir(), root)
    root.mkdir(exist_ok=True)
    idx = root / b.INDEX
    data = b.index(root) if idx.exists() else dict(version=1, chats={}, files={}, memory=None)
    home = store.home
    if job["kind"] == "chat":
        uid = job["dest_id"]
        for db in b.DATABASES:
            cs.save_sqlite(home, db, root / db)
        before, current, _, _ = b.chat_snapshot(home, uid)
        saved = root / current.relative_to(home)
        saved.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(current, saved)
        (root / "threads.jsonl").write_text(json.dumps(dict(id=uid, had_original=True)))
    elif job["kind"] == "files":
        for key, (new, old) in job["items"].items():
            if old:
                saved = root / "preferences" / key
                saved.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(home / key, saved)
                data["files"][key] = [old, new]
    else:
        memory = root / "memory-before"
        for key in cs.MEM:
            shutil.copytree(home / key, memory / key)
        for db in cs.DBS:
            cs.save_sqlite(home, db, memory / db)
        data["memory"] = [b.digest(job[k]) for k in ("dst", "src")]
    yield root
    if job["kind"] == "chat":
        data["chats"][uid] = [before, b.chat_snapshot(home, uid)[0]]
    idx.write_text(json.dumps(data), encoding="utf8")


class BackupTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.a = fixture(root / "src")
        self.b = fixture(root / "dst")
        self.home = self.b.home
        self.state = self.b.state
        self.enterContext(patch.object(c, "STATE", self.state))
        self.enterContext(patch.object(ch, "running", return_value=False))

    def send(self, job):
        try:
            meta = self.a.cx_export(job)
            self.b.cx_receive()
            while chunk := self.a.cx_pull():
                self.b.cx_push(chunk)
            with legacy_batch(self.b, job) as self.batch:
                self.b.cx_commit(job, meta)
        finally:
            self.a.cx_clear()
            self.b.cx_clear()

    def preview(self, folder=None):
        return b.prepare(self.b, c.CODEX_BACKUP_DIR, folder or self.batch.name)

    def prefs(self):
        files = {}
        for key in (
            "AGENTS.md",
            "skills/算法/SKILL.md",
            "memories_v2/extensions/ad_hoc/notes/test.md",
        ):
            for store in (self.a, self.b):
                p = store.home / key
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(store.home.name, encoding="utf8")
            files[key] = [c.hashfile(s.home / key) for s in (self.a, self.b)]
        self.send(dict(kind="files", items=files))
        return files

    def chat(self):
        uid = seed(self.home, project=True, compressed=True)
        seed(self.a.home, uid, project=True, lines=("hello", "there"))
        a, d = [ch.catalog(s.home, time.time())["rows"][uid] for s in (self.a, self.b)]
        n, sha = ch.probe(self.home, uid, d, uid)
        self.send(dict(kind="chat", src_id=uid, dest_id=uid, src=a, dst=d, offset=n, prefix=sha))
        return uid

    def test_old_chat_restores_without_creating_another_batch(self):
        uid = self.chat()
        other = seed(self.home, lines=("unrelated",))
        prev = b.chat_snapshot(self.home, other)[0]
        plan = self.preview()
        self.assertIn(uid, plan["chats"])
        b.restore(self.b, plan)

        def rows():
            return sql(
                self.home, ch.HISTORY, "SELECT item FROM thread_items WHERE thread_id=?", uid
            )

        self.assertEqual(rows(), [("hello",)])
        self.assertEqual(b.chat_snapshot(self.home, other)[0], prev)
        self.assertEqual(list(self.batch.parent.iterdir()), [self.batch])

    def test_later_progress(self):
        uid = self.chat()
        plan = self.preview()
        sql(self.home, ch.HISTORY, "INSERT INTO thread_items VALUES(?,'new')", uid)
        with self.assertRaisesRegex(ValueError, "有变化"):
            b.restore(self.b, plan)
        self.assertFalse(self.preview()["chats"])
        self.assertTrue(self.preview()["skip"])

    def test_database_failure(self):
        uid = self.chat()
        stamp = b.chat_snapshot(self.home, uid)[0]
        sql(
            self.home,
            ch.HISTORY,
            "CREATE TRIGGER fail BEFORE INSERT ON thread_items BEGIN SELECT RAISE(ABORT,'fail'); END",
        )
        with self.assertRaisesRegex(RuntimeError, "fail"):
            b.restore(self.b, self.preview())
        self.assertEqual(b.chat_snapshot(self.home, uid)[0], stamp)

    def test_rules_skills_notes_skip_edited(self):
        keys = self.prefs()
        rule = self.home / "AGENTS.md"
        rule.write_text("later")
        plan = self.preview()
        self.assertEqual(len(plan["files"]), 2)
        b.restore(self.b, plan)
        self.assertEqual(rule.read_text(), "later")
        for k in list(keys)[1:]:
            self.assertEqual((self.home / k).read_text(), "dst")
        self.assertEqual(list(self.batch.parent.iterdir()), [self.batch])

    def test_legacy(self):
        uid = self.chat()
        self.prefs()
        (self.batch / b.INDEX).unlink()
        plan = self.preview()
        self.assertTrue(plan["legacy"])
        b.restore(self.b, plan)
        self.assertEqual((self.home / "AGENTS.md").read_text(), "dst")
        self.assertEqual(len(ch.data_rows(self.home, uid)["thread_items"]), 1)

    def test_memory(self):
        for s in (self.a, self.b):
            for sub, db in zip(cs.MEM, cs.DBS):
                (s.home / sub).mkdir()
                (s.home / sub / "memo.md").write_text(s.home.name)
                sql(s.home, db, "CREATE TABLE stage1_outputs(id text)")
                sql(s.home, db, "INSERT INTO stage1_outputs VALUES(?)", s.home.name)
        expected = cs.memory_manifest(self.home)
        self.send(dict(kind="memory", src=cs.memory_manifest(self.a.home), dst=expected))
        b.restore(self.b, self.preview())
        self.assertEqual(cs.memory_manifest(self.home), expected)
        self.assertEqual(list(self.batch.parent.iterdir()), [self.batch])

    def test_offline_tamper_lock(self):
        self.prefs()
        plan = self.preview()
        with (
            patch.object(ch, "running", return_value=True),
            self.assertRaisesRegex(ValueError, "退出"),
        ):
            b.restore(self.b, plan)
        with b.guard(self.state), self.assertRaisesRegex(RuntimeError, "同步任务"):
            b.restore(self.b, plan)
        (self.batch / "preferences" / "AGENTS.md").write_text("damaged")
        with self.assertRaisesRegex(ValueError, "校验"):
            b.restore(self.b, plan)
        with self.assertRaises(ValueError):
            self.preview("../other")
        self.assertEqual((self.home / "AGENTS.md").read_text(), "src")

    def test_expiration(self):
        self.prefs()
        old = self.batch.with_name("20240101-000000")
        self.batch.rename(old)
        old_setting = self.state / "codex-retention.json"
        old_setting.write_text('{"days": 6}', encoding="utf8")
        boundary = c.backup_created_ns(old.name) + 14 * 86400 * 10**9
        with patch.object(b.time, "time_ns", return_value=boundary):
            data, warnings = b.inventory(self.state)
        self.assertEqual(data[0][0], c.CODEX_BACKUP_DIR)
        self.assertGreater(data[0][2], 0)
        old_setting.write_text('{"days": 0}', encoding="utf8")
        with patch.object(b.time, "time_ns", return_value=boundary + 1):
            data, warnings = b.inventory(self.state)
        self.assertFalse(data)
        self.assertFalse(warnings)
        self.assertFalse(old.exists())
        self.assertFalse((self.state / "codex-expired").exists())
        self.assertEqual((self.home / "AGENTS.md").read_text(), "src")

    def test_ui(self):
        from PySide6.QtWidgets import QApplication, QComboBox, QLabel, QPushButton, QSpinBox

        from cx_backup_ui import CodexBackups

        app = QApplication.instance() or QApplication([])
        self.prefs()
        win = CodexBackups(None, self.b)
        self.addCleanup(win.close)
        win.work.wait()
        app.processEvents()
        self.assertEqual(win.table.rowCount(), 1)
        win.table.selectRow(0)
        self.assertTrue(win.go.isEnabled())
        self.assertIn("保留 14 天（两周）", [w.text() for w in win.findChildren(QLabel)])
        self.assertFalse(win.findChildren(QSpinBox))
        self.assertFalse(win.findChildren(QComboBox))
        self.assertTrue(any("永久删除" in w.text() for w in win.findChildren(QLabel)))
        self.assertNotIn("保存", [w.text() for w in win.findChildren(QPushButton)])

    def test_cleanup_retries_busy_batch(self):
        self.prefs()
        old = self.batch.with_name("20240101-000000")
        self.batch.rename(old)
        with patch.object(c.shutil, "rmtree", side_effect=PermissionError("busy")):
            data, issues = b.inventory(self.state)
        self.assertTrue(issues)
        self.assertFalse(data)
        self.assertTrue(old.exists())
        with self.assertRaisesRegex(ValueError, "已过期"):
            self.preview(old.name)
        self.assertEqual(b.inventory(self.state), ([], []))
        self.assertFalse(old.exists())

    def test_startup_cleans_both_roots_and_keeps_lock(self):
        self.prefs()
        old = self.batch.with_name("20240101-000000")
        self.batch.rename(old)
        (old / b.INDEX).chmod(stat.S_IREAD)
        prior = self.state / "codex-expired" / old.name
        prior.mkdir(parents=True)
        (prior / "data").write_text("old")
        unrecognized = old.parent / "manual"
        unrecognized.mkdir()
        partial = self.state / "partial"
        partial.mkdir(exist_ok=True)
        (partial / ("a" * 64 + ".part")).write_bytes(b"x")
        with c.lock():
            with self.assertRaises(RuntimeError):
                b.inventory(self.state)
        self.assertFalse(old.exists())
        self.assertFalse(prior.exists())
        self.assertTrue(unrecognized.exists())
        self.assertEqual((self.home / "AGENTS.md").read_text(), "src")

    def test_cleanup_skips_junctions_and_ordinary_backups(self):
        self.prefs()
        old = self.batch.with_name("20240101-000000")
        old.mkdir()
        ordinary = self.state / "backups" / old.name
        ordinary.mkdir(parents=True)
        link = old / "external"
        subprocess.run(
            ["cmd.exe", "/c", "mklink", "/J", str(link), str(self.home)],
            check=True,
            capture_output=True,
        )
        self.addCleanup(link.rmdir)
        data, issues = b.inventory(self.state)
        self.assertTrue(issues)
        self.assertTrue(link.is_dir())
        self.assertTrue(ordinary.is_dir())
        self.assertEqual([entry[1] for entry in data], [self.batch.name])
        self.assertEqual((self.home / "AGENTS.md").read_text(), "src")

    def test_shorter_legacy_setting_does_not_delete_recent_batch(self):
        self.prefs()
        folder = self.state / "codex-expired" / self.batch.name
        folder.parent.mkdir()
        self.batch.rename(folder)
        data, issues = b.inventory(self.state)
        self.assertFalse(issues)
        self.assertEqual(data[0][1], folder.name)
        self.assertTrue(b.preview(self.b, "codex-expired", folder.name)["files"])

    def test_skip_new_and_archived(self):
        uid = self.chat()
        sql(self.home, ch.STATE, "UPDATE threads SET archived=1 WHERE id=?", uid)
        self.assertFalse(self.preview()["chats"])
        self.assertTrue(self.preview()["skip"])
        new_key = "skills/new/SKILL.md"
        p = self.a.home / new_key
        p.parent.mkdir(parents=True)
        p.write_text("new")
        self.send(dict(kind="files", items={new_key: [c.hashfile(p), None]}))
        self.assertFalse(self.preview()["files"])
        self.assertEqual((self.home / new_key).read_text(), "new")

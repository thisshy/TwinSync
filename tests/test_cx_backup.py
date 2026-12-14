"""Only isolated Codex fixtures, no peer connections or real account files."""

import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from test_codex import fixture, seed, sql

import core as c
import cx_backup as b
import cx_chats as ch
import cx_store as cs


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
            self.b.cx_commit(job, meta)
        finally:
            self.a.cx_clear()
            self.b.cx_clear()

    def preview(self, folder=None):
        return b.prepare(self.b, b.ACTIVE, folder or self.b.backup.name)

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

    def test_chat_selective_and_undo(self):
        uid = self.chat()
        other = seed(self.home, lines=("unrelated",))
        prev = b.chat_snapshot(self.home, other)[0]
        plan = self.preview()
        self.assertIn(uid, plan["chats"])
        undo = b.restore(self.b, plan)

        def rows():
            return sql(
                self.home, ch.HISTORY, "SELECT item FROM thread_items WHERE thread_id=?", uid
            )

        self.assertEqual(rows(), [("hello",)])
        self.assertEqual(b.chat_snapshot(self.home, other)[0], prev)
        b.restore(self.b, self.preview(undo))
        self.assertEqual(rows(), [("hello",), ("there",)])
        self.assertEqual(b.chat_snapshot(self.home, other)[0], prev)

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
        undo = b.restore(self.b, plan)
        self.assertEqual(rule.read_text(), "later")
        for k in list(keys)[1:]:
            self.assertEqual((self.home / k).read_text(), "dst")
        b.restore(self.b, self.preview(undo))
        for k in list(keys)[1:]:
            self.assertEqual((self.home / k).read_text(), "src")

    def test_legacy(self):
        uid = self.chat()
        self.prefs()
        (self.b.backup / b.INDEX).unlink()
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
        undo = b.restore(self.b, self.preview())
        self.assertEqual(cs.memory_manifest(self.home), expected)
        b.restore(self.b, self.preview(undo))
        self.assertEqual(cs.memory_manifest(self.home), cs.memory_manifest(self.a.home))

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
        (self.b.backup / "preferences" / "AGENTS.md").write_text("damaged")
        with self.assertRaisesRegex(ValueError, "校验"):
            b.restore(self.b, plan)
        with self.assertRaises(ValueError):
            self.preview("../other")
        self.assertEqual((self.home / "AGENTS.md").read_text(), "src")

    def test_expiration(self):
        self.prefs()
        old = self.b.backup.with_name("20240101-000000")
        self.b.backup.rename(old)
        data, keep, warnings = b.inventory(self.state)
        self.assertEqual((data[0][0], keep), (b.ACTIVE, 0))
        self.assertGreater(data[0][2], 0)
        data, keep, warnings = b.inventory(self.state, 5)
        self.assertEqual((data[0][0], keep), (b.EXPIRED, 5))
        self.assertFalse(old.exists())
        plan = b.prepare(self.b, b.EXPIRED, old.name)
        b.restore(self.b, plan)
        self.assertEqual((self.home / "AGENTS.md").read_text(), "dst")

    def test_ui(self):
        from PySide6.QtWidgets import QApplication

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
        self.assertEqual(win.days.value(), 0)

    def test_retention_failure_preserves_snapshot(self):
        self.prefs()
        old = self.b.backup.with_name("20240101-000000")
        self.b.backup.rename(old)
        with patch.object(b, "compress", side_effect=OSError("not supported")):
            data, keep, warnings = b.inventory(self.state, 1)
        self.assertTrue(warnings)
        self.assertEqual(data[0][0], b.EXPIRED)
        self.assertTrue(b.preview(self.b, b.EXPIRED, old.name)["files"])
        with self.assertRaises(ValueError):
            b.inventory(self.state, -1)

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

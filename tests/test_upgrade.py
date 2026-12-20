"""Network and chat tests run against fake peers and temporary databases only."""

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication
from test_codex import fixture, jobs, seed, sql

import core as c
import cx_chats as chat
import cx_plan as plan
import cx_transfer as transfer
import manual_sync as manual
import network_info as net
import sync
from cx_store import Store
from manual_dialog import ManualDialog, SkippedChats


class ChatUpgrade(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.d, self.l = root / "desktop", root / "laptop"
        self.a, self.b = fixture(self.d), fixture(self.l)
        self.session = SimpleNamespace(
            nodes={"desktop": self.a, "laptop": self.b}, errors=[], note=lambda _: None
        )
        self.enterContext(patch.object(chat, "running", return_value=False))
        self.enterContext(patch.object(c, "history"))
        self.addCleanup(self.a.cx_clear)
        self.addCleanup(self.b.cx_clear)

    def scan(self):
        return plan.scan(self.session, ["chats"])

    def test_unrelated_migration_and_schema_drift(self):
        db = chat.ro(self.d, chat.STATE)
        expected = chat.shape(
            db, ("threads", "thread_dynamic_tools", "thread_spawn_edges", "projects")
        )
        db.close()
        with patch.dict(chat.KNOWN_SHAPES, {64: expected}):
            sql(self.d, chat.STATE, "UPDATE _sqlx_migrations SET version=65")
            sql(self.d, chat.STATE, "CREATE TABLE unrelated(data TEXT)")
            seed(self.d)
            self.assertEqual(len(jobs(self.scan())), 1)
            sql(self.d, chat.STATE, "ALTER TABLE threads ADD COLUMN new_column TEXT")
            with self.assertRaisesRegex(ValueError, "版本 65"):
                self.scan()

    def test_history_version_and_new_dependency(self):
        for home in (self.d, self.l):
            sql(home, chat.HISTORY, "UPDATE _sqlx_migrations SET version=11")
            sql(
                home,
                chat.HISTORY,
                "ALTER TABLE thread_history_projection_state ADD items_revision TEXT",
            )
            sql(
                home,
                chat.HISTORY,
                "ALTER TABLE thread_history_projection_state ADD items_revision_byte_offset INTEGER",
            )
        db = chat.ro(self.d, chat.HISTORY)
        expected = chat.shape(db, chat.H_TABLES)
        db.close()
        with patch.dict(chat.KNOWN_SHAPES, {11: expected}):
            sql(self.d, chat.HISTORY, "UPDATE _sqlx_migrations SET version=12")
            seed(self.d)
            self.assertEqual(len(jobs(self.scan())), 1)
            sql(
                self.d,
                chat.HISTORY,
                "CREATE TABLE dependent(id TEXT REFERENCES thread_items(thread_id))",
            )
            with self.assertRaisesRegex(ValueError, "版本 12"):
                self.scan()

    def test_failed_migration(self):
        sql(self.l, chat.STATE, "INSERT INTO _sqlx_migrations VALUES(65,0)")
        with self.assertRaisesRegex(ValueError, "升级未完成"):
            self.scan()

    def test_skip_details(self):
        uid = seed(self.d, project=True)
        seed(self.l, uid)
        sql(self.l, chat.STATE, "UPDATE threads SET archived=1")
        seed(self.d, age=5)
        view = manual.scan(self.session, "chats", [])
        self.assertEqual(view["skipped"], 2)
        self.assertEqual(view["rows"], {})
        reasons = [r["reason"] for r in view["skip_details"]]
        self.assertTrue(any("笔记本" in r and "归档" in r for r in reasons))
        self.assertTrue(any("台式机" in r and "两分钟" in r for r in reasons))
        app = QApplication.instance() or QApplication([])
        with patch.object(ManualDialog, "preview"):
            d = ManualDialog(None, [], chat=True)
            d.setAttribute(Qt.WA_DontShowOnScreen)
            d.show()
            app.processEvents()
            d.show_plan(view)
            self.assertTrue(d.skipped_btn.isVisible())
            w = SkippedChats(d, view["skip_details"])
            self.assertEqual(w.tree.topLevelItemCount(), 2)
            w.search.setText("归档")
            self.assertEqual(sum(not w.tree.topLevelItem(i).isHidden() for i in range(2)), 1)
            self.assertFalse(d.choices())
            d.close()

    def test_read_failure_is_explained(self):
        seed(self.d)
        with patch.object(self.a, "cx_probe", side_effect=ValueError("已修改")):
            row = manual.scan(self.session, "chats", [])["skip_details"][0]
            self.assertIn("台式机", row["reason"])
            self.assertIn("已修改", row["reason"])
        with patch.object(self.a, "cx_probe", side_effect=ConnectionError("offline")):
            with self.assertRaises(ConnectionError):
                manual.scan(self.session, "chats", [])

    def interrupt(self):
        uid = seed(self.d, project=True)
        job = jobs(self.scan())[0]
        meta = self.a.cx_export(job)
        self.assertEqual(transfer.begin(self.a, self.b, job, meta), 0)
        self.b.cx_push(self.a.cx_pull()[:110])
        part = Path(self.b.io.name)
        self.a.cx_clear()
        self.b.cx_clear()
        self.assertEqual(part.stat().st_size, 110)
        self.assertFalse(sql(self.l, chat.STATE, "SELECT id FROM threads"))
        return uid, job, meta, part

    def test_new_process_resumes_and_cleans(self):
        uid, job, meta, part = self.interrupt()
        b = self.session.nodes["laptop"] = Store(self.l, self.b.state)
        self.addCleanup(b.cx_clear)
        p = self.scan()
        sizes = []
        with patch.object(
            b, "cx_push", side_effect=lambda data: (sizes.append(len(data)), Store.cx_push(b, data))
        ):
            with patch("zipfile.time.time", return_value=time.time() + 12):
                self.assertEqual(plan.apply(self.session, p, jobs(p)), 1)
        self.assertEqual(sum(sizes), meta[0] - 110)
        self.assertFalse(part.exists())
        self.assertEqual(sql(self.l, chat.STATE, "SELECT id FROM threads"), [(uid,)])

    def test_interrupted_multiblock_transfer(self):
        import hashlib

        seed(self.d, lines=(hashlib.shake_256(b"fixture").hexdigest(2 * 1024 * 1024),))
        first = self.scan()
        real_push = self.b.cx_push

        def drop(block):
            real_push(block)
            raise BrokenPipeError("test disconnect")

        with patch.object(self.b, "cx_push", side_effect=drop):
            with self.assertRaisesRegex(RuntimeError, "续传"):
                plan.apply(self.session, first, jobs(first))
        parts = list((self.b.state / "partial").glob("chat-*.part"))
        self.assertEqual(len(parts), 1)
        self.assertEqual(parts[0].stat().st_size, 2 * 1024 * 1024)
        self.assertFalse(sql(self.l, chat.STATE, "SELECT id FROM threads"))
        retry = self.scan()
        with patch.object(self.a, "cx_seek", wraps=self.a.cx_seek) as seek:
            self.assertEqual(plan.apply(self.session, retry, jobs(retry)), 1)
            self.assertEqual(seek.call_args.args[0], 2 * 1024 * 1024)
        self.assertFalse(parts[0].exists())
        self.assertFalse(jobs(self.scan()))

    def test_damaged_prefix_restarts(self):
        _, job, meta, part = self.interrupt()
        part.write_bytes(b"!" * 110)
        self.assertEqual(self.a.cx_export(job), meta)
        self.assertEqual(transfer.begin(self.a, self.b, job, meta), 0)
        self.assertEqual(self.a.io.tell(), 0)
        self.assertEqual(self.b.io.tell(), 0)
        self.b.cx_push(self.a.cx_pull())
        self.assertTrue(self.b.cx_commit(job, meta))
        self.assertFalse(part.exists())

    def test_package_changed(self):
        uid, _, meta, part = self.interrupt()
        sql(self.d, chat.STATE, "UPDATE threads SET title='changed' WHERE id=?", uid)
        job = jobs(self.scan())[0]
        other = self.a.cx_export(job)
        self.assertNotEqual(meta, other)
        self.assertEqual(transfer.begin(self.a, self.b, job, other), 0)
        self.assertFalse(part.exists())

    def test_expired_part_only(self):
        *_, part = self.interrupt()
        other = part.with_name("unrelated.part")
        other.write_bytes(b"keep")
        for path in (part, other):
            os.utime(path, (1, 1))
        transfer.prune(part.parent)
        self.assertFalse(part.exists())
        self.assertTrue(other.exists())


class ConnectionTests(unittest.TestCase):
    def test_latency_limits(self):
        a = net.ssh_timeout("直连  6 ms")
        b = net.ssh_timeout("中继  70 ms")
        self.assertLess(a, b)
        self.assertGreater(net.ssh_timeout("中继  1200 ms"), b)
        self.assertGreater(net.ssh_timeout("", True), net.ssh_timeout(""))
        self.assertEqual(net.ssh_timeout("中继  4 s", True), 60)
        self.assertIn("StrictHostKeyChecking=yes", net.ssh_options(b))
        self.assertIn(f"ConnectTimeout={b}", net.ssh_options(b))

    def test_retry_before_work_only(self):
        with (
            patch.object(c, "lock"),
            patch.object(net, "probe", side_effect=["", "中继  955 ms"]),
            patch.object(sync, "Remote", side_effect=[ConnectionError(), MagicMock()]) as remote,
            patch("routes.listeners", return_value=set()),
        ):
            with sync.Session(lambda _: None) as s:
                self.assertEqual(len(s.nodes), 2)
            self.assertEqual(remote.call_count, 2)
            self.assertGreater(remote.call_args_list[1].args[0], remote.call_args_list[0].args[0])

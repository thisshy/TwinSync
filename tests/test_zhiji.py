"""Offline tests for the dedicated record merge. All roots and history are temporary."""

import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import core
import folder_roots
import worker
import zhiji_store as store
import zhiji_sync as sync


class Node:
    def __init__(self, root, side):
        self.state = root / "state"
        self.state.mkdir(parents=True)
        self.access = store.ZhijiStore(root, self.state, side)
        self.path = self.access.path
        self.path.parent.mkdir()
        self.side = side
        self.exports = []
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript("""
                CREATE TABLE replica(k TEXT PRIMARY KEY,kind TEXT NOT NULL,body TEXT NOT NULL,
                 rev INTEGER NOT NULL,origin TEXT NOT NULL,deleted INTEGER NOT NULL,seq INTEGER NOT NULL UNIQUE);
                CREATE TABLE sessions(id TEXT, expires INTEGER);
                CREATE TABLE settings(k TEXT,v TEXT);
                CREATE TABLE local_threads(id TEXT,title TEXT);
                INSERT INTO sessions VALUES ('LOCAL_SESSION',99);
                INSERT INTO local_threads VALUES('unknown','UNCLASSIFIED');
                INSERT INTO settings VALUES('last_scan','LOCAL_ONLY');
            """)

    def zhiji_preview(self):
        return self.access.preview()

    def zhiji_details(self, stamp, keys):
        return self.access.export(stamp, keys, review=True)

    def zhiji_index(self, *args):
        return self.access.index(*args)

    def zhiji_export(self, stamp, keys):
        self.exports += keys
        return self.access.export(stamp, keys)

    def zhiji_merge(self, *args):
        return self.access.merge(*args)

    def zhiji_mark(self, stamp):
        return self.access.mark(stamp)

    def add(self, key, data, rev=1, deleted=0, origin=None):
        raw = store.encode(data).decode()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(
                "INSERT OR REPLACE INTO replica VALUES(?,?,?,?,?,?,(SELECT coalesce(max(seq),0)+1 FROM replica))",
                (key, key.split(":")[0], raw, rev, origin or self.side, deleted),
            )

    def read(self):
        with closing(sqlite3.connect(self.path)) as db:
            return {
                k: None if deleted else json.loads(v)
                for k, v, deleted in db.execute("select k,body,deleted from replica")
            }


def question(text):
    return {"question": "question:01", "text": text, "ts": 1, "skip": False}


def message(tid, suffix, content):
    return dict(
        id="message:" + tid + ":" + suffix, tid=tid, role="user", text=content, ts=15, ordinal=1
    )


class ZhijiManual(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.d = Node(root / "台式机", "desktop")
        self.l = Node(root / "笔记本", "laptop")
        self.notes = []
        self.s = SimpleNamespace(
            route="UU", nodes={"desktop": self.d, "laptop": self.l}, note=self.notes.append
        )
        self.enterContext(patch.object(core, "STATE", self.d.state))
        self.enterContext(patch.object(core, "SIDE", "desktop"))

    def test_preview_reads_only_metadata_and_sync_goes_both_ways(self):
        self.d.add("message:t:1", message("t", "1", "D_PRIVATE"))
        self.l.add("answer:question:01", question("L_PRIVATE"))
        self.l.add("insight:i", {"id": "insight:i", "refs": [], "ts": 5, "title": "L_SENSITIVE"})
        self.l.add("preference:main", {"time": "09:10", "notify": True})
        before = [x.path.read_bytes() for x in (self.d, self.l)]
        plan = sync.preview(self.s)
        self.assertEqual(plan["pending"], {"laptop": 1, "desktop": 3})
        self.assertEqual(plan["counts"]["回答与反馈"], 1)
        for value in ("PRIVATE", "SENSITIVE", "UNCLASSIFIED", "LOCAL_ONLY", "LOCAL_SESSION"):
            self.assertNotIn(value, json.dumps(plan))
        self.assertFalse(self.d.exports or self.l.exports)
        self.assertEqual(before, [x.path.read_bytes() for x in (self.d, self.l)])
        self.assertFalse(list(self.d.state.iterdir()))
        result = sync.apply(self.s, plan)
        self.assertEqual(result["completed"], 4)
        self.assertEqual(self.d.read(), self.l.read())
        self.assertFalse(any(result["pending"].values()))
        self.assertNotIn("PRIVATE", str(self.notes))
        for file in self.d.state.iterdir():
            self.assertNotIn(b"PRIVATE", file.read_bytes())
        for node in (self.d, self.l):
            with closing(sqlite3.connect(node.path)) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM sessions").fetchone()[0], 1)
                self.assertEqual(
                    db.execute("SELECT count(distinct seq) FROM replica").fetchone()[0], 4
                )
        with self.assertRaises(ValueError):
            sync.apply(self.s, result)

    def test_offline_and_missing_database_never_create_data(self):
        self.s.nodes.pop("laptop")
        self.assertIn("laptop", sync.preview(self.s)["issues"])
        self.s.nodes["laptop"] = self.l
        self.l.path.unlink()
        plan = sync.preview(self.s)
        self.assertIn("laptop", plan["issues"])
        self.assertFalse(self.l.path.exists())
        with self.assertRaises(ValueError):
            sync.apply(self.s, plan)

    def test_single_edit_then_concurrent_feedback_needs_explicit_review(self):
        key = "answer:question:01"
        self.d.add(key, question("共同版本"))
        sync.apply(self.s, sync.preview(self.s))
        self.l.add(key, question("只改了一端"), rev=5)
        plan = sync.preview(self.s)
        self.assertFalse(plan["conflicts"])
        sync.apply(self.s, plan)
        self.d.add(key, question("左"), rev=7)
        self.l.add(key, question("右"), rev=9)
        before = self.d.read(), self.l.read()
        plan = sync.preview(self.s)
        self.assertEqual(set(plan["conflicts"]), {key})
        self.assertFalse(any(plan["pending"].values()))
        self.assertEqual(sync.details(self.s, plan)["desktop"][key], "左")
        for choices in (None, {key: "wrong"}, {key: "laptop", "extra": "desktop"}):
            with self.assertRaises(ValueError):
                sync.apply(self.s, plan, choices)
        self.assertEqual(before, (self.d.read(), self.l.read()))
        sync.apply(self.s, plan, {key: "desktop"})
        self.assertEqual(self.l.read()[key]["text"], "左")

    def test_concurrent_changes_reject_stale_plan(self):
        self.l.add("message:a:1", message("a", "1", "first"))
        plan = sync.preview(self.s)
        self.d.add("message:a:2", message("a", "2", "second"))
        with self.assertRaisesRegex(ValueError, "重新检查"):
            sync.apply(self.s, plan)
        self.assertFalse(self.l.exports)
        self.assertEqual(len(self.d.read()), 1)
        with self.assertRaisesRegex(ValueError, "重新检查"):
            self.d.zhiji_merge(plan["views"]["desktop"]["stamp"], store.pack({}), {}, [])

    def test_rollback_malformed_packet_and_unknown_kind(self):
        v = self.l.zhiji_preview()
        row = [store.encode(question("test")).decode(), 1, "laptop", 0]
        key = "answer:question:01"
        with self.assertRaises(ValueError):
            self.l.zhiji_merge(v["stamp"], store.pack({key: row}), {key: ["different"]}, [])
        self.assertEqual(self.l.read(), {})
        for bad in ("settings:1", "../local:1", "sessions:123"):
            with self.assertRaises(ValueError):
                self.l.zhiji_merge(v["stamp"], store.pack({bad: row}), {bad: []}, [])
        self.l.add("sessions:illegal", {})
        self.assertIn("laptop", sync.preview(self.s)["issues"])

    def test_excluded_identity_does_not_send_newly_authored_content(self):
        self.d.add("identity:t", {"owner": "other"})
        self.l.add("message:t:new", message("t", "new", "NOT_MINE"))
        self.l.add("thread:t", {"id": "t", "title": "NOT_MINE", "updated": 1})
        self.l.add("insight:x", dict(id="insight:x", ts=1, refs=[{"tid": "t"}], title="NOT_MINE"))
        result = sync.apply(self.s, sync.preview(self.s))
        self.assertEqual(self.l.exports, [])
        self.assertNotIn("NOT_MINE", str(self.d.read()))
        self.assertIsNone(self.l.read()["message:t:new"])
        self.assertFalse(any(result["pending"].values()))

    def test_interrupted_delivery_is_resumable(self):
        self.d.add("message:d:0", message("d", "0", "D"))
        self.l.add("message:l:0", message("l", "0", "L"))
        plan = sync.preview(self.s)
        with patch.object(self.l, "zhiji_merge", side_effect=ConnectionError("断开")):
            with self.assertRaises(ConnectionError):
                sync.apply(self.s, plan)
        self.assertFalse(self.d.access.state.exists())
        current = sync.preview(self.s)
        self.assertEqual(current["pending"], {"laptop": 1, "desktop": 0})
        sync.apply(self.s, current)
        self.assertEqual(self.d.read(), self.l.read())

    def test_wal_live_read_old_archive_and_tombstone(self):
        reader = self.enterContext(closing(sqlite3.connect(self.l.path)))
        reader.execute("PRAGMA journal_mode=WAL")
        self.d.add("thread:t", {"id": "t", "title": "新", "updated": 13, "archived": True}, rev=2)
        self.l.add("thread:t", {"id": "t", "title": "旧", "updated": 12, "archived": False}, rev=6)
        self.d.add("message:x:2", message("x", "2", "old"), rev=4)
        self.l.add("message:x:2", {}, rev=10, deleted=1)
        sync.apply(self.s, sync.preview(self.s))
        self.assertTrue(self.l.read()["thread:t"]["archived"])
        self.assertIsNone(self.d.read()["message:x:2"])
        self.assertEqual(reader.execute("SELECT count(*) FROM replica").fetchone()[0], 2)

    def test_no_duplicate_writes_on_same_content_and_different_clocks(self):
        msg = message("x", "1", "same")
        self.d.add(msg["id"], msg, rev=6)
        self.l.add(msg["id"], msg, rev=23)
        self.assertFalse(sync.preview(self.s)["changes"])
        self.assertEqual(self.d.exports + self.l.exports, [])

    def test_paths_and_worker_methods_are_fixed(self):
        for name in ("preview", "export", "index", "details", "merge", "mark"):
            self.assertIn("zhiji_" + name, worker.OPS)
        for path in (
            folder_roots.ZHIJI_HOME,
            folder_roots.ZHIJI_HOME / "data",
            folder_roots.ZHIJI_HOME.parent,
        ):
            with self.assertRaisesRegex(ValueError, "知己"):
                folder_roots._safe_root(str(path))


if __name__ == "__main__":
    unittest.main()

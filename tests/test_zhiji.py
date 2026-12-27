"""Offline tests for the one-way Zhiji mirror. All roots and history are temporary."""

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
        self.access = store.ZhijiStore(root)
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

    def zhiji_index(self, *args):
        return self.access.index(*args)

    def zhiji_export(self, stamp, keys):
        self.exports += keys
        return self.access.export(stamp, keys)

    def zhiji_replace(self, *args):
        return self.access.replace(*args)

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

    def test_each_direction_takes_the_source_even_when_older(self):
        for source, target in [(self.l, self.d), (self.d, self.l)]:
            with self.subTest(source=source.side):
                target.add("memory:target", {"id": "memory:target", "title": "REMOVE_ME"})
                target.add("answer:question:01", question("OTHER"), rev=55)
                source.add("answer:question:01", question(source.side), rev=2)
                k = "message:s:" + source.side
                source.add(k, message("s", source.side, "PRIVATE"))
                before = [x.path.read_bytes() for x in (source, target)]
                plan = sync.preview(self.s)
                self.assertEqual(before, [x.path.read_bytes() for x in (source, target)])
                summary = plan["directions"][source.side]
                self.assertEqual(summary["totals"], [1, 1, 1])
                self.assertEqual(summary["counts"]["消息"], [1, 0, 0])
                self.assertNotIn("PRIVATE", json.dumps(plan))
                self.assertNotIn("REMOVE_ME", json.dumps(plan))
                for node in (source, target):
                    node.exports.clear()
                result = sync.apply(self.s, plan, source.side)
                self.assertEqual(result["completed"], source.side)
                self.assertFalse(result["changes"])
                self.assertEqual(source.path.read_bytes(), before[0])
                self.assertEqual(source.read(), target.read())
                self.assertNotIn("memory:target", target.read())
                self.assertEqual(source.read()["answer:question:01"]["text"], source.side)
                self.assertEqual(target.exports, [])
                self.assertEqual(set(source.exports), {k, "answer:question:01"})
                self.assertNotIn("PRIVATE", str(self.notes))
                with closing(sqlite3.connect(target.path)) as db:
                    self.assertEqual(
                        db.execute("SELECT v FROM settings").fetchone(), ("LOCAL_ONLY",)
                    )
                    self.assertEqual(
                        db.execute("SELECT id FROM sessions").fetchone(), ("LOCAL_SESSION",)
                    )
                    self.assertEqual(
                        db.execute("SELECT title FROM local_threads").fetchone(), ("UNCLASSIFIED",)
                    )
                with self.assertRaises(ValueError):
                    sync.apply(self.s, result, source.side)

    def test_empty_source_offline_and_no_implicit_direction(self):
        self.d.add("message:t:a", message("t", "a", "old"))
        plan = sync.preview(self.s)
        self.assertEqual(plan["directions"]["laptop"]["totals"], [0, 0, 1])
        for side in (None, "", "other", {}):
            with self.assertRaises(ValueError):
                sync.apply(self.s, plan, side)
        self.assertEqual(len(self.d.read()), 1)
        self.s.nodes.pop("laptop")
        self.assertIn("laptop", sync.preview(self.s)["issues"])
        self.s.nodes["laptop"] = self.l
        self.l.path.unlink()
        plan = sync.preview(self.s)
        self.assertIn("laptop", plan["issues"])
        self.assertFalse(self.l.path.exists())
        with self.assertRaises(ValueError):
            sync.apply(self.s, plan, "laptop")

    def test_concurrent_changes_reject_stale_plan_on_both_sides(self):
        for n in (self.l, self.d):
            plan = sync.preview(self.s)
            n.add("answer:question:01", question(n.side))
            previous = self.d.read()
            with self.assertRaises(ValueError):
                sync.apply(self.s, plan, "laptop")
            self.assertEqual(self.d.read(), previous)
        self.assertFalse(self.l.exports)
        with self.assertRaisesRegex(ValueError, "重新检查"):
            self.d.zhiji_replace(plan["views"]["desktop"]["stamp"], store.pack({}), {}, [], {})

    def test_rollback_removals_and_writes_on_incomplete_snapshot(self):
        self.d.add("preference:main", {"time": "09:00"})
        v = self.d.zhiji_preview()
        key = "answer:question:01"
        row = [store.encode(question("test")).decode(), 1, "laptop", 0]
        previous = self.d.read()
        for expected in (["bad"], store.validate(key, row)):
            with self.assertRaises(ValueError):
                self.d.zhiji_replace(
                    v["stamp"], store.pack({key: row}), {key: expected}, ["preference:main"], {}
                )
            self.assertEqual(previous, self.d.read())
        for bad in ("settings:1", "../local:1", "sessions:123"):
            with self.assertRaises(ValueError):
                self.d.zhiji_replace(v["stamp"], store.pack({bad: row}), {bad: []}, [], {})
        self.l.add("sessions:illegal", {})
        self.assertIn("laptop", sync.preview(self.s)["issues"])

    def test_hidden_source_content_is_never_exported(self):
        self.d.add("identity:t", {"owner": "other"})
        self.d.add("message:t:new", message("t", "new", "NOT_MINE"))
        with self.assertRaises(ValueError):
            sync.apply(self.s, sync.preview(self.s), "desktop")
        self.assertFalse(self.l.read())

    def test_connection_failure_before_commit_is_resumable(self):
        self.d.add("message:t:d", message("t", "d", "D"))
        self.l.add("message:t:l", message("t", "l", "L"))
        before = self.d.read(), self.l.read()
        plan = sync.preview(self.s)
        with patch.object(self.l, "zhiji_replace", side_effect=ConnectionError("断开")):
            with self.assertRaises(ConnectionError):
                sync.apply(self.s, plan, "desktop")
        self.assertEqual(before, (self.d.read(), self.l.read()))
        sync.apply(self.s, plan, "desktop")
        self.assertEqual(self.l.read(), self.d.read())

    def test_removal_only_advances_live_reader_revision(self):
        self.d.add("message:x:2", message("x", "2", "remove"))
        for node in (self.d, self.l):
            node.add("message:x:3", message("x", "3", "keep"))
        reader = self.enterContext(closing(sqlite3.connect(self.d.path)))
        reader.execute("PRAGMA journal_mode=WAL")
        sync.apply(self.s, sync.preview(self.s), "laptop")
        self.assertGreater(reader.execute("SELECT max(seq) FROM replica").fetchone()[0], 2)
        self.assertEqual(self.d.read(), self.l.read())

    def test_tombstones_and_zhiji_discussions_journeys_letters(self):
        self.d.add("message:x:2", message("x", "2", "old"), rev=40)
        self.l.add("message:x:2", {}, rev=2, deleted=1)
        self.l.add("memory:gone", {}, rev=2, deleted=1)
        for k in ("feedback:journey:event", "feedback:letter:date"):
            self.l.add(k, {"id": k, "refs": []})
        for k in ("feedback:pin:question:q", "feedback:read:feedback:letter:date"):
            self.l.add(k, {"refs": []})
        self.l.add("feedback:talk:round", {"id": "talk:round", "text": "hello"})
        plan = sync.preview(self.s)
        self.assertEqual(plan["directions"]["laptop"]["totals"], [5, 0, 1])
        self.assertEqual(plan["directions"]["laptop"]["markers"], 1)
        sync.apply(self.s, plan, "laptop")
        self.assertEqual(self.l.read(), self.d.read())

    def test_no_duplicate_writes_on_same_content_and_different_clocks(self):
        msg = message("x", "1", "same")
        self.d.add(msg["id"], msg, rev=6)
        self.l.add(msg["id"], msg, rev=23)
        self.assertFalse(sync.preview(self.s)["changes"])
        self.assertEqual(self.d.exports + self.l.exports, [])

    def test_paths_and_worker_methods_are_fixed(self):
        for name in ("preview", "export", "index", "replace"):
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

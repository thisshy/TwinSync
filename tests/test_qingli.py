import json
import os
import sqlite3
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import core
import qingli_store as qs
import qingli_sync as sync
import worker


def change(start=4, parent=None, delete=False):
    uid = parent["Id"] if parent else str(uuid.uuid4())
    return {
        "Revision": str(uuid.uuid4()),
        "Parents": [parent["Revision"]] if parent else [],
        "Id": uid,
        "Value": None
        if delete
        else {"Id": uid, "Start": f"2024-03-{start:02}T00:00:00", "End": None},
        "Estimate": None
        if delete
        else {"Issued": "2024-03-01T00:00:00+08:00", "Expected": "2024-04-15T00:00:00"},
    }


class FakeNode:
    def __init__(self, root):
        self.state = root
        self.db = qs.Store(root)
        self.db.folder.mkdir(parents=True)
        (self.db.folder / "schema.json").write_text(json.dumps(qs.FORMAT))
        (root / "cycle-options.json").write_text('{"Enabled":true}')
        self.calendar_preview = lambda: {"issue": "未启用日历"}
        self.qingli_preview = self.db.preview
        self.qingli_merge = Mock(wraps=self.db.merge)
        self.qingli_export = Mock(wraps=self.db.export)

    def save(self, *rows):
        self.db.file.write_text(json.dumps(rows), encoding="utf-8")

    def read(self):
        return json.loads(self.db.file.read_text(encoding="utf-8"))


class CalendarTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.d = FakeNode(self.root / "desktop")
        self.l = FakeNode(self.root / "laptop")
        self.session = SimpleNamespace(
            nodes=dict(desktop=self.d, laptop=self.l),
            route="test",
            note=lambda text: None,
        )
        fake_state = patch.object(core, "STATE", self.root)
        fake_state.start()
        self.addCleanup(fake_state.stop)

    def sync(self):
        return sync.apply(self.session, sync.preview(self.session))

    def test_manual_preview_does_not_download_content_or_create_data(self):
        self.l.save(change())
        plan = sync.preview(self.session)
        self.assertEqual(plan["pending"], {"desktop": 1, "laptop": 0})
        self.assertNotIn("2024-", json.dumps(plan))
        for node in self.session.nodes.values():
            node.qingli_export.assert_not_called()
            node.qingli_merge.assert_not_called()
        self.assertFalse(self.d.db.file.exists())
        self.assertFalse((self.d.state / "cycle-write.lock").exists())

    def test_disabled_unavailable_missing_marker_and_incompatible(self):
        self.d.save(change())
        for marker in (None, {}, {"version": 2, "format": "qingli-cycle"}):
            path = self.l.db.folder / "schema.json"
            if marker is None:
                path.unlink()
            else:
                path.write_text(json.dumps(marker))
            self.assertFalse(sync.preview(self.session)["pending"])
        path.write_text(json.dumps(qs.FORMAT))
        (self.l.state / "cycle-options.json").write_text('{"Enabled":false}')
        self.assertFalse(sync.preview(self.session)["pending"])
        del self.session.nodes["laptop"]
        self.assertFalse(sync.preview(self.session)["pending"])
        self.d.qingli_export.assert_not_called()

    def test_worker_uses_fixed_local_paths_and_no_side_effect_on_preview(self):
        with patch.dict(os.environ, LOCALAPPDATA=str(self.root)):
            self.assertIn("issue", worker.OPS["qingli_preview"]())
            self.assertFalse((self.root / "QingLi").exists())
            node = FakeNode(self.root / "QingLi")
            node.save(change())
            view = worker.OPS["qingli_preview"]()
            self.assertEqual(worker.OPS["qingli_export"](view["stamp"]), node.read())
            with self.assertRaises(TypeError):
                worker.OPS["qingli_preview"]("../")

    def test_union_dedup_and_local_only_files(self):
        a, b = change(), change(19)
        self.d.save(a)
        self.l.save(b)
        for name in ("cycle-link.json", "planner.json", "weather.json", "cycle-inbox.json"):
            (self.l.state / name).write_text("private")
        self.assertEqual(self.sync()["completed"], 2)
        self.assertEqual(self.d.read(), [a, b])
        self.assertEqual(self.l.read(), [b, a])
        self.assertFalse(any(sync.preview(self.session)["pending"].values()))
        self.assertFalse((self.d.state / "planner.json").exists())
        for node in self.session.nodes.values():
            self.assertEqual(
                {p.name for p in node.db.folder.iterdir()}, {"schema.json", "cycle-data.json"}
            )
        for db in self.root.rglob("journal.sqlite"):
            with sqlite3.connect(db) as conn:
                log = str(list(conn.execute("select * from items")))
            conn.close()
            self.assertNotIn(a["Id"], log)
            self.assertNotIn("2024-", log)

    def test_offline_delete_retains_tombstone(self):
        a = change()
        delete = change(parent=a, delete=True)
        self.d.save(a)
        self.l.save(a, delete)
        self.assertFalse(self.sync()["conflict"])
        self.assertEqual(self.d.read(), [a, delete])
        self.l.qingli_merge.assert_not_called()

    def test_concurrent_edits_and_overlaps_keep_both(self):
        a = change()
        edit, remove = change(8, a), change(parent=a, delete=True)
        self.d.save(a, edit)
        self.l.save(a, remove)
        self.assertTrue(self.sync()["conflict"])
        self.assertEqual(self.l.read(), [a, remove, edit])
        self.assertEqual(self.d.read(), [a, edit, remove])
        self.assertTrue(sync._has_conflicts([a, change()]))

    def test_duplicate_id_different_payload_stops(self):
        a = change()
        self.d.save(a)
        self.l.save(dict(a, Estimate=None))
        with self.assertRaisesRegex(ValueError, "内容不同"):
            self.sync()
        self.d.qingli_merge.assert_not_called()

    def test_corrupt_log_foreign_parents_invalid_date_and_extra_fields(self):
        a, b = change(), change(8)
        for rows in (
            [a, a],
            [change(parent=a)],
            [a, dict(b, Parents=[a["Revision"]])],
            [dict(a, Title="unexpected")],
            [change(32)],
            [dict(b, Value=a["Value"])],
        ):
            self.l.save(*rows)
            self.assertIn("issue", self.l.qingli_preview())
        self.l.db.file.write_text("bad")
        self.assertFalse(sync.preview(self.session)["pending"])

    def test_stale_preview_or_change_at_write_does_not_overwrite(self):
        self.d.save(change())
        plan = sync.preview(self.session)
        newer = change(18)
        self.l.save(newer)
        with self.assertRaisesRegex(ValueError, "变化"):
            sync.apply(self.session, plan)
        with self.assertRaisesRegex(ValueError, "变化"):
            self.l.db.merge(plan["views"]["laptop"]["stamp"], [change()], "stale")
        self.assertEqual(self.l.read(), [newer])

    def test_recover_after_one_side_was_written(self):
        self.d.save(change())
        self.l.save(change(8))
        self.l.qingli_merge.side_effect = OSError("interrupted")
        with self.assertRaises(OSError):
            self.sync()
        self.assertEqual(len(self.d.read()), 2)
        self.l.qingli_merge.side_effect = None
        self.assertEqual(self.sync()["completed"], 1)
        self.assertEqual(len(self.l.read()), 2)
        self.assertEqual(self.d.qingli_merge.call_count, 1)

    def test_failed_replace_keeps_original_and_cleans_temporary_file(self):
        a = change()
        self.l.save(a)
        self.d.save(a, change(9))
        with patch("qingli_store.os.replace", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                self.sync()
        self.assertEqual(self.l.read(), [a])
        self.assertFalse(list(self.l.state.glob("qingli-ts-*")))

    def test_lock_contention(self):
        self.d.save(change())
        with qs._exclusive(self.l.state / "cycle-write.lock"):
            with patch("qingli_store.time.monotonic", side_effect=[1, 9]):
                with self.assertRaises(OSError):
                    self.sync()
        self.assertFalse(self.l.db.file.exists())
        self.assertEqual(self.sync()["completed"], 1)

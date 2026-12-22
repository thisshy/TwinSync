import json
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import core
import qingli_calendar as ca
import qingli_store as qs
import qingli_sync as sync


def version(parent=None, anniversary=False, deleted=False, **props):
    kind = "anniversary" if anniversary else "agenda"
    if parent:
        kind = parent["Kind"]
    base = parent and parent["Value"]
    if not base:
        base = (
            {"TogetherSince": "2021-05-02"}
            if kind == "anniversary"
            else {
                "Title": "样例安排",
                "Category": "科研",
                "Todo": False,
                "Start": "2023-05-16T10:00:00",
                "End": "2023-05-16T11:00:00",
                "AllDay": False,
                "Reminder": 15,
                "Repeat": 2,
                "Done": [],
            }
        )
    value = None if deleted else dict(base, **props)
    return {
        "Revision": str(uuid.uuid4()),
        "Parents": [parent["Revision"]] if parent else [],
        "Id": parent["Id"] if parent else ca.ANNIVERSARY if anniversary else str(uuid.uuid4()),
        "Kind": kind,
        "Value": value,
    }


class Endpoint:
    def __init__(self, root):
        self.state = root
        self.calendar = ca.CalendarStore(root)
        self.calendar.folder.mkdir(parents=True)
        self.cycle = qs.Store(root)
        for db in (self.calendar, self.cycle):
            (db.folder / db.marker).write_text(json.dumps(db.schema))
        self.qingli_preview = self.cycle.preview
        self.qingli_export = Mock(wraps=self.cycle.export)
        self.qingli_merge = Mock(wraps=self.cycle.merge)
        self.calendar_preview = self.calendar.preview
        self.calendar_export = Mock(wraps=self.calendar.export)
        self.calendar_merge = Mock(wraps=self.calendar.merge)
        self.calendar_details = Mock(wraps=self.calendar.details)

    def save(self, *rows):
        self.calendar.file.write_text(json.dumps(rows))

    def read(self):
        return json.loads(self.calendar.file.read_bytes())


class AgendaAndAnniversary(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.d = Endpoint(root / "d")
        self.l = Endpoint(root / "laptop_row")
        self.session = SimpleNamespace(
            nodes={"desktop": self.d, "laptop": self.l}, route="local", note=lambda _: None
        )
        state = patch.object(core, "STATE", root)
        state.start()
        self.addCleanup(state.stop)

    def preview(self):
        return sync.preview(self.session)

    def merge(self, choices=None):
        return sync.apply(self.session, self.preview(), choices)

    def test_three_groups_and_empty_repeat(self):
        self.d.save(version())
        self.l.save(version(anniversary=True))
        for end in (self.d, self.l):
            (end.state / "cycle-options.json").write_text('{"Enabled":true}')
        uid = str(uuid.uuid4())
        cycle = [
            dict(
                Id=uid,
                Revision=str(uuid.uuid4()),
                Parents=[],
                Value={"Id": uid, "Start": "2023-04-01T00:00:00", "End": None},
                Estimate=None,
            )
        ]
        self.l.cycle.file.write_text(json.dumps(cycle))
        plan = self.preview()
        self.assertEqual(plan["pending"], {"desktop": 2, "laptop": 1})
        self.assertEqual(plan["counts"], {"anniversary": 1, "agenda": 1, "cycle": 1})
        self.assertEqual(self.merge()["completed"], 3)
        self.assertEqual(self.d.calendar_preview(), self.l.calendar_preview())
        self.assertEqual(self.d.qingli_preview(), self.l.qingli_preview())
        self.assertFalse(any(self.preview()["pending"].values()))

    def test_cycle_disabled_and_private_local_state(self):
        self.d.save(version(), version(anniversary=True))
        for folder in (self.d.state, self.l.state):
            for name in ("preferences.json", "planner.json", "weather-x.json", "cycle-link.json"):
                (folder / name).write_text("local-only-" + folder.name)
        plan = self.preview()
        self.assertEqual(plan["pending"]["laptop"], 2)
        self.assertIn("cycle", plan["issues"])
        for term in ("样例安排", "2023-", "科研", "TogetherSince", "2021-"):
            self.assertNotIn(term, json.dumps(plan, ensure_ascii=False))
        for node in (self.d, self.l):
            node.calendar_export.assert_not_called()
            node.calendar_details.assert_not_called()
            node.calendar_merge.assert_not_called()
        self.merge()
        self.assertEqual(self.d.read(), self.l.read())
        for folder in (self.d.state, self.l.state):
            for name in ("preferences.json", "planner.json", "weather-x.json", "cycle-link.json"):
                self.assertEqual((folder / name).read_text(), "local-only-" + folder.name)
            self.assertFalse((folder / "Sync/cycle-data.json").exists())

    def test_todo_repeat_done_then_delete_then_undo(self):
        a = version(Todo=True)
        b = version(a, Done=["2023-05-16T00:00:00"], Reminder=5)
        self.l.save(a)
        self.d.save(a, b)
        self.merge()
        self.assertEqual(self.l.read(), [a, b])
        c = version(b, deleted=True)
        self.l.save(a, b, c)
        self.merge()
        self.assertIsNone(self.d.read()[-1]["Value"])
        self.d.save(a, b, c, version(c, Title="已恢复"))
        self.merge()
        self.assertEqual(self.l.read()[-1]["Value"]["Title"], "已恢复")

    def test_competing_dates_need_explicit_selection(self):
        d = version(anniversary=True)
        laptop_row = version(anniversary=True, TogetherSince="2020-07-06")
        self.d.save(d)
        self.l.save(laptop_row)
        plan = self.preview()
        self.assertEqual(list(plan["conflicts"]), [ca.ANNIVERSARY])
        self.assertEqual(sync.details(self.session, plan)["laptop"][ca.ANNIVERSARY], "2020-07-06")
        for choices in ({}, {ca.ANNIVERSARY: "unknown"}):
            with self.assertRaises(ValueError):
                sync.apply(self.session, plan, choices)
        self.assertEqual(self.d.read(), [d])
        self.assertEqual(self.l.read(), [laptop_row])
        self.merge({ca.ANNIVERSARY: "laptop"})
        last = self.d.read()[-1]
        self.assertEqual(last["Value"], laptop_row["Value"])
        self.assertEqual(set(last["Parents"]), {d["Revision"], laptop_row["Revision"]})
        self.assertEqual(self.l.read()[-1], last)
        self.assertFalse(any(self.preview()["pending"].values()))

    def test_clear_anniversary(self):
        a = version(anniversary=True)
        self.d.save(a)
        self.l.save(a, version(a, deleted=True))
        self.merge()
        self.assertIsNone(self.d.read()[-1]["Value"])

    def test_edit_vs_delete_retry_after_disconnection(self):
        a = version()
        self.d.save(a, version(a, deleted=True))
        self.l.save(a, version(a, Title="另一标题"))
        uid = a["Id"]
        details = sync.details(self.session, self.preview())
        self.assertIn("已删除", details["desktop"][uid])
        self.assertIn("另一标题", details["laptop"][uid])
        self.l.calendar_merge.side_effect = OSError("offline")
        with self.assertRaises(OSError):
            self.merge({uid: "desktop"})
        self.l.calendar_merge.side_effect = None
        self.assertFalse(self.preview()["conflicts"])
        self.merge()
        self.assertEqual(self.d.read()[-1], self.l.read()[-1])
        self.assertIsNone(self.l.read()[-1]["Value"])

    def test_same_edit_converges_without_manual_choice(self):
        a = version()
        self.d.save(a, version(a, Title="同一个修改"))
        self.l.save(a, version(a, Title="同一个修改"))
        self.assertFalse(self.preview()["conflicts"])
        self.merge()
        self.assertFalse(any(self.preview()["pending"].values()))

    def test_stale_preview_and_old_conflict_review(self):
        a = version()
        self.d.save(a, version(a, Title="A"))
        self.l.save(a, version(a, Title="B"))
        plan = self.preview()
        self.l.save(a, version(a, Title="C"))
        with self.assertRaises(ValueError):
            sync.details(self.session, plan)
        with self.assertRaises(ValueError):
            sync.apply(self.session, plan, {a["Id"]: "desktop"})
        self.assertEqual(self.l.read()[-1]["Value"]["Title"], "C")

    def test_no_other_fields_or_unknown_types(self):
        row = version()
        for alt in (
            version(Cities=[]),
            version(Notified=None),
            version(Draft=None),
            version(anniversary=True, ShowDays=True),
            version(Category=123),
            version(Start="not a date"),
            version(Repeat=9),
            version(anniversary=True, TogetherSince="2024-02-31"),
            dict(row, Kind="weather"),
            dict(row, Id=ca.ANNIVERSARY),
        ):
            with self.assertRaises(ValueError):
                ca.calendar_index([alt])

    def test_dangling_parent_duplicate_revision_conflicting_heads(self):
        a, b = version(), version()
        for rows in (
            [version(a)],
            [a, a],
            [a, b, dict(version(a), Id=b["Id"])],
            [a, version(a), version(a, deleted=True)],
        ):
            with self.assertRaises(ValueError):
                ca.calendar_index(rows)

    def test_corrupt_or_missing_marker_cannot_be_used_as_empty_source(self):
        self.d.save(version())
        schema = self.l.calendar.folder / self.l.calendar.marker
        schema.unlink()
        self.assertFalse(self.preview()["pending"])
        schema.write_text('{"format":"qingli-calendar","version":8}')
        self.assertFalse(self.preview()["pending"])
        self.l.calendar_merge.assert_not_called()

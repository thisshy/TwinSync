"""Two isolated Codex homes. No live sessions, external services or real settings."""

import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from test_codex import fixture, jobs, seed, sql

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import core as c
import cx_chats as ch
import cx_names
import cx_plan as plan
import manual_sync

D, L = "desktop", "laptop"
EARLY = "2025-03-01T11:20:05.1234567Z"
LATE = "2025-03-10T05:20:05+02:00"


def rename(home, uid, name, when=None):
    sql(home, ch.STATE, "UPDATE threads SET name=? WHERE id=?", name, uid)
    if when:
        with (home / cx_names.INDEX).open("a", encoding="utf8") as stream:
            print(json.dumps(dict(id=uid, thread_name=name, updated_at=when)), file=stream)


def names(home):
    return sql(home, ch.STATE, "SELECT name FROM threads")[0][0]


def log(home):
    return next((home / "sessions").rglob("*.jsonl"))


def setting(home):
    with log(home).open("ab") as stream:
        stream.write(b'{"type":"event_msg","payload":{"type":"thread_settings_applied"}}\n')


class ThreadNames(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.d, self.l = root / D, root / L
        self.s = SimpleNamespace(
            nodes={D: fixture(self.d), L: fixture(self.l)}, note=lambda _: None, errors=[]
        )
        self.enterContext(patch.object(ch, "running", return_value=False))
        self.enterContext(patch.object(c, "history"))

    def pair(self, **kwargs):
        uid = seed(self.d, age=400, **kwargs)
        seed(self.l, uid, age=900)
        return uid

    def scan(self):
        return plan.scan(self.s, ["chats"])

    def apply(self, p):
        return plan.apply(self.s, p, jobs(p))

    def test_rename_newer_than_other_name_but_older_than_other_activity(self):
        uid = self.pair()
        rename(self.d, uid, "Draft", EARLY)
        rename(self.l, uid, "最终名称", LATE)
        setting(self.d)
        setting(self.d)
        sql(self.d, ch.STATE, "UPDATE threads SET is_pinned=1,thread_section_id='my-section'")
        query = "SELECT title,cwd,is_pinned,thread_section_id,updated_at_ms FROM threads"
        before = sql(self.d, ch.STATE, query), log(self.d).read_bytes()
        snapshot = self.scan()
        self.assertEqual(snapshot["rows"][0]["title"], "Draft → 最终名称")
        self.assertTrue(jobs(snapshot)[0]["metadata_only"])
        self.assertEqual(plan.receivers(jobs(snapshot)), {D})
        with patch.object(self.s.nodes[L], "cx_export", side_effect=AssertionError):
            self.assertEqual(self.apply(snapshot), 1)
        self.assertEqual(before, (sql(self.d, ch.STATE, query), log(self.d).read_bytes()))
        self.assertEqual(names(self.d), "最终名称")
        self.assertEqual(cx_names.read_index(self.l), cx_names.read_index(self.d))
        self.assertEqual(self.scan()["rows"], [])
        self.assertEqual(manual_sync.chat_rows(self.s)[0], {})

    def test_name_without_history_and_previous_baseline(self):
        uid = seed(self.d, compressed=True)
        rename(self.d, uid, "X", EARLY)
        self.apply(self.scan())
        self.assertEqual(names(self.l), "X")
        self.assertEqual(cx_names.read_index(self.l), cx_names.read_index(self.d))
        rename(self.d, uid, "x")
        p = self.scan()
        self.assertEqual(jobs(p)[0]["side"], D)
        self.apply(p)
        self.assertEqual(names(self.l), "x")
        rename(self.l, uid, None)
        self.apply(self.scan())
        self.assertIsNone(names(self.d))
        self.assertEqual(self.scan()["rows"], [])
        self.assertNotIn(uid, cx_names.read_index(self.d))

    def test_no_clock_or_both_changed_requires_explicit_choice(self):
        uid = self.pair()
        rename(self.d, uid, "one")
        rename(self.l, uid, "two")
        for i in range(2):
            p = self.scan()
            self.assertFalse(jobs(p))
            choices = p["rows"][0]["choices"]
            self.assertEqual(len(choices), 2)
            plan.apply(self.s, p, choices["笔记本 → 台式机"])
            self.assertEqual(names(self.d), names(self.l))
            self.assertFalse(self.scan()["rows"])
            if not i:
                rename(self.d, uid, "left", LATE)
                rename(self.l, uid, "right", EARLY)

    def test_stale_and_malformed_index_is_not_rename_evidence(self):
        uid = self.pair()
        rename(self.d, uid, "before", LATE)
        rename(self.d, uid, "after")
        rename(self.l, uid, "other", EARLY)
        with (self.d / cx_names.INDEX).open("ab") as f:
            f.write(b'not-json\n{"id":[]}\n{}\n')
        self.assertFalse(jobs(self.scan()))
        rename(self.d, uid, "after", EARLY)
        self.assertFalse(jobs(self.scan()))

    def test_manual_marker_only_in_the_local_owner_namespace(self):
        uid = self.pair()
        key = cx_names.MARKER + json.dumps(["local", "account", uid], separators=(",", ":"))
        for home in [self.d, self.l]:
            sql(
                home,
                ch.STATE,
                "UPDATE threads SET creator_account_id='account',creator_user_id='user'",
            )
        sql(
            self.l,
            ch.UI,
            "INSERT INTO settings VALUES('electron-owner-atoms:source',?,'true')",
            key,
        )
        sql(
            self.d,
            ch.UI,
            "INSERT INTO settings VALUES('electron-owner-atoms:target','unrelated','1')",
        )
        rename(self.d, uid, "automatic")
        rename(self.l, uid, "manual", EARLY)
        self.apply(self.scan())
        self.assertEqual(names(self.d), "manual")
        self.assertEqual(
            sql(self.d, ch.UI, "SELECT scope,value FROM settings WHERE key=?", key),
            [("electron-owner-atoms:target", "true")],
        )

    def test_prefix_and_opposite_rename_need_both_idle(self):
        uid = self.pair(lines=("hello", "new"))
        rename(self.d, uid, "first", EARLY)
        rename(self.l, uid, "second", LATE)
        p = self.scan()
        job = jobs(p)[0]
        self.assertTrue(job["offset"] and job["rename_source"])
        self.assertEqual(plan.receivers([job]), {D, L})
        with (
            patch.object(self.s.nodes[D], "cx_busy", return_value=True),
            self.assertRaises(ValueError),
        ):
            self.apply(p)
        self.assertEqual(names(self.d), "first")
        self.apply(p)
        self.assertEqual(names(self.d), "second")
        self.assertEqual(log(self.d).read_bytes(), log(self.l).read_bytes())
        self.assertFalse(self.scan()["rows"])

    def test_fork_and_name_with_separate_choices(self):
        uid = self.pair(lines=("different",))
        rename(self.d, uid, "draft")
        rename(self.l, uid, "kept")
        p = self.scan()
        self.assertFalse(jobs(p))
        chosen = p["rows"][0]["choices"]["用笔记本名称"]
        self.assertEqual(chosen[0]["side"], D)
        plan.apply(self.s, p, chosen)
        self.assertEqual(names(self.d), "kept")
        self.assertEqual(sql(self.l, ch.HISTORY, "SELECT item FROM thread_items"), [("different",)])
        self.assertFalse(self.scan()["rows"])

    def test_project_and_name_change_in_opposite_directions(self):
        uid = self.pair(project=True)
        rename(self.l, uid, "new")
        p = self.scan()
        self.assertEqual(plan.receivers(jobs(p)), {D, L})
        self.apply(p)
        self.assertEqual(names(self.d), "new")
        self.assertEqual(
            sql(self.l, ch.STATE, "SELECT project_id FROM threads"), [("laptopserver",)]
        )
        self.assertFalse(self.scan()["rows"])

    def test_manual_name_only_and_manual_older_name_with_content(self):
        for content in (False, True):
            with self.subTest(content=content):
                uid = self.pair(lines=("hello", "new") if content else ("hello",))
                rename(self.d, uid, "from desktop", LATE)
                rename(self.l, uid, "from laptop", EARLY)
                p = manual_sync.scan(self.s, "chats", [])
                self.assertEqual(p["rows"][uid]["name_only"], not content)
                result = manual_sync.execute(
                    self.s, p, {uid: L}, False, threading.Event(), lambda _: None
                )
                self.assertFalse(result["rows"])
                self.assertEqual(
                    sql(self.d, ch.STATE, "SELECT name FROM threads WHERE id=?", uid),
                    [("from laptop",)],
                )
                self.assertFalse(self.scan()["rows"])

    def test_full_name_and_late_edit_without_timestamp_change(self):
        uid = self.pair()
        title = "A" * 160
        rename(self.d, uid, title + "1", EARLY)
        rename(self.l, uid, title + "2", LATE)
        p = self.scan()
        self.assertIn(title + "2", p["rows"][0]["tip"])
        rename(self.d, uid, title + "3")
        with self.assertRaises(RuntimeError):
            self.apply(p)
        self.assertEqual(names(self.d), title + "3")
        self.assertFalse(self.s.nodes[D].cx_names())

    def test_name_update_rolls_back_with_index_and_unrelated_rows(self):
        uid = self.pair()
        rename(self.d, uid, "old", EARLY)
        rename(self.l, uid, "new", LATE)
        original = (self.d / cx_names.INDEX).read_bytes()
        p = self.scan()

        def guard():
            if (self.d / cx_names.INDEX).read_bytes() != original:
                raise ValueError("busy")

        with (
            patch.object(ch, "require_idle", side_effect=guard),
            self.assertRaisesRegex(RuntimeError, "busy"),
        ):
            self.apply(p)
        self.assertEqual(names(self.d), "old")
        self.assertEqual((self.d / cx_names.INDEX).read_bytes(), original)
        self.assertFalse(self.s.nodes[D].cx_names())

    def test_only_complete_trailing_settings_are_ignored(self):
        self.pair()
        setting(self.d)
        self.assertFalse(self.scan()["rows"])
        with log(self.d).open("ab") as stream:
            stream.write(b'{"type":"response_item","payload":{"type":"thread_settings_applied"}}\n')
        self.assertTrue(jobs(self.scan()))

    def test_later_settings_do_not_erase_real_turns(self):
        uid = seed(self.d, age=300)
        seed(self.l, uid, age=500, lines=("hello", "real message"))
        setting(self.d)
        p = self.scan()
        self.assertFalse(jobs(p))
        self.assertIn("设置更新", p["rows"][0]["status"])
        self.assertEqual(set(manual_sync.chat_rows(self.s)[0][uid]["copies"]), {D, L})

    def test_fork_source_name_used_and_late_target_edit_refused(self):
        uid = self.pair(lines=("fork",))
        rename(self.d, uid, "new", LATE)
        rename(self.l, uid, "old", EARLY)
        p = self.scan()
        self.assertTrue(jobs(p)[0]["rename"])
        rename(self.l, uid, "changed")
        with self.assertRaises(RuntimeError):
            self.apply(p)
        self.assertEqual(names(self.l), "changed")
        rename(self.l, uid, "old", EARLY)
        self.apply(self.scan())
        self.assertEqual(names(self.l), "new")
        self.assertEqual(self.scan()["rows"], [])

    def test_ui_search_and_conflict_selection(self):
        from PySide6.QtWidgets import QApplication

        from cx_selection import Selection

        app = QApplication.instance() or QApplication([])
        uid = self.pair()
        rename(self.d, uid, "old")
        rename(self.l, uid, "other")
        w = Selection()
        self.addCleanup(w.close)
        w.set_plan(self.scan())
        app.processEvents()
        w.choose(True)
        self.assertFalse(w.selected())
        row = w.items[0]
        for term in ("old", "other"):
            w.find.setText(term)
            self.assertFalse(row.isHidden())
        w.tree.itemWidget(row, 4).setCurrentText("笔记本 → 台式机")
        self.assertEqual(row.text(2), "仅改名")
        self.assertEqual(w.selected()[0][2][0]["side"], L)

"""Read-only preview, scope controls and synthetic two-device review."""

import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QWidget
from test_codex import fixture, jobs, seed, sql
from test_cx_names import EARLY, LATE, rename
from test_cx_selection import sample_plan

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import core as c
import cx_chats as ch
import cx_names
import cx_plan as cx
from cx_dialog import CodexDialog
from cx_selection import Selection

D, L = "desktop", "laptop"


class PreviewReview(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(c, "STATE", root))
        self.enterContext(patch.object(ch, "running", return_value=False))
        self.d, self.l = root / D, root / L
        self.nodes = {D: fixture(self.d), L: fixture(self.l)}
        self.session = SimpleNamespace(nodes=self.nodes, note=lambda _: None, errors=[])

    def pair(self, **kwargs):
        uid = seed(self.d, age=400, **kwargs)
        seed(self.l, uid, age=900)
        return uid

    def scan(self):
        return cx.scan(self.session, ["chats"])

    def dialog(self, ordinary=None):
        parent = QWidget()
        self.addCleanup(parent.close)
        parent.selection = []
        with patch("cx_dialog.QTimer.singleShot"):
            dlg = CodexDialog(parent, ordinary is not None)
        self.addCleanup(dlg.close)
        dlg.setAttribute(Qt.WA_DontShowOnScreen)
        dlg.resize(990, 600)
        dlg.show()
        dlg.show_plan(dict(ordinary=ordinary, codex=self.scan(), error=""))
        self.app.processEvents()
        return dlg

    def test_batch_is_scoped_to_preview_and_rechecks_each_matching_pair(self):
        ids = [self.pair() for _ in range(4)]
        with (
            patch.object(cx_names, "read_index", wraps=cx_names.read_index) as names,
            patch.object(ch, "ro", wraps=ch.ro) as ro,
            patch.object(ch, "probe_batch", wraps=ch.probe_batch) as batch,
        ):
            self.assertEqual(self.scan()["rows"], [])
            self.assertEqual((batch.call_count, names.call_count, ro.call_count), (2, 4, 12))
        fresh = self.nodes[D].cx_scan(["chats"], int(time.time()))["rows"]
        sql(self.d, ch.STATE, "UPDATE threads SET archived=1 WHERE id=?", ids[0])
        sql(
            self.d,
            ch.HISTORY,
            "UPDATE thread_turns SET status='inProgress' WHERE thread_id=?",
            ids[1],
        )
        rename(self.d, ids[2], "新名字", EARLY)
        result = cx.probe_many(self.nodes[D], fresh)
        self.assertTrue(all(isinstance(result[k], str) for k in ids[:3]))
        self.assertEqual(
            result[ids[3]], self.nodes[D].cx_probe(ids[3], fresh[ids[3]], ids[3], None, True)
        )
        self.assertEqual([j["src_id"] for j in jobs(self.scan())], [ids[2]])

    def test_rename_during_batch_invalidates_only_the_changed_row(self):
        changed, same = self.pair(), self.pair()
        expected = self.nodes[D].cx_scan(["chats"], int(time.time()))["rows"]
        digest = ch._digest_log

        def edit(*args):
            if args[1] == changed:
                rename(self.d, changed, "途中改名", LATE)
            return digest(*args)

        with patch.object(ch, "_digest_log", side_effect=edit):
            result = cx.probe_many(self.nodes[D], expected)
        self.assertIn("已变化", result[changed])
        self.assertIsInstance(result[same], list)

    def test_batch_prefixes_and_write_revalidation(self):
        for compress in (False, True):
            self.pair(lines=("hello", "continued"), compressed=compress)
        with patch.object(ch, "probe_batch", wraps=ch.probe_batch) as batch:
            plan = self.scan()
            self.assertEqual(batch.call_count, 3)
        self.assertEqual(len(jobs(plan)), 2)
        self.assertTrue(all(j["offset"] for j in jobs(plan)))
        with patch.object(self.nodes[D], "cx_probe_batch", side_effect=ConnectionError("offline")):
            with self.assertRaises(ConnectionError):
                self.scan()
        first = jobs(plan)[0]
        rename(self.d, first["src_id"], "changed", EARLY)
        with patch.object(c, "history"), self.assertRaises(RuntimeError):
            cx.apply(self.session, plan, [first])

    def test_mixed_rename_prefers_baseline_even_with_older_name_time(self):
        uid = self.pair(lines=("hello", "continued"))
        rename(self.d, uid, "原名", LATE)
        rename(self.l, uid, "定稿", EARLY)
        self.nodes[D].cx_record_names({uid: cx_names.fingerprint(dict(name="原名", owner=""))})
        rename(self.l, self.pair(), "仅改名称", LATE)
        seed(self.d, age=3)
        dlg = self.dialog()
        item = next(i for i in dlg.selection.items if "定稿" in i.text(0))
        self.assertTrue(item.text(0).startswith("定稿"))
        self.assertIn("上次同步", item.text(0))
        self.assertIn("正文  台式机 → 笔记本", item.text(4))
        self.assertIn("名称  笔记本 → 台式机", item.text(4))
        self.assertIn("台式机已退出", dlg.status.text())
        self.assertIn("笔记本已退出", dlg.status.text())
        dlg.skipped.click()
        self.assertIn("隐藏 2", dlg.go.text())
        self.assertTrue(
            any(
                "两分钟" in i.text(3) and "重扫" in i.text(3)
                for i in dlg.selection.items
                if not i.isHidden()
            )
        )
        with patch("cx_dialog.confirm_sync", return_value=False) as confirm:
            dlg.apply()
        message = confirm.call_args.args[3]
        for text in ("续传 1", "仅改名 1", "正文取台式机", "名称取笔记本「定稿」", "隐藏的 2"):
            self.assertIn(text, message)

    def test_explicit_choice_updates_final_name_and_scope(self):
        uid = self.pair(lines=("fork",))
        rename(self.d, uid, "草稿")
        rename(self.l, uid, "保留")
        dlg = self.dialog()
        w = dlg.selection
        self.assertFalse(w.selected())
        item = w.items[0]
        combo = w.tree.itemWidget(item, 4)
        combo.setCurrentText("用笔记本名称")
        self.assertTrue(item.text(0).startswith("保留"))
        self.assertIn("最终名称「保留」", w.detail.toPlainText())
        self.assertIn("正文取台式机", item.text(2))
        item.parent().setExpanded(False)
        self.assertIn("隐藏 1", dlg.go.text())
        dlg.chosen.click()
        self.assertTrue(item.parent().isExpanded())
        self.assertNotIn("隐藏", dlg.go.text())
        combo.setCurrentText("用台式机名称")
        self.assertTrue(item.text(0).startswith("草稿"))
        combo.setCurrentIndex(0)
        self.assertFalse(w.selected())

    def test_keep_visible_never_creates_selections(self):
        w = Selection()
        self.addCleanup(w.close)
        w.set_plan(sample_plan())
        w.items[0].parent().setExpanded(False)
        w.kind.setCurrentText("聊天")
        self.assertEqual(w.hidden_count(folded=True), 3)
        w.keep_visible()
        self.assertEqual([i for i, _, _ in w.selected()], [1])
        w.kind.setCurrentText("完整记忆")
        w.keep_visible()
        w.choose(True)
        self.assertFalse(w.selected())

    def test_switch_risk_buttons_follow_current_decisions(self):
        meta = ["a" * 64, 120, 1700000000000000000]
        ordinary = dict(
            selected=[],
            conf=["a"],
            deleted=["b"],
            removals=["b"],
            files={D: {"a": meta, "b": meta}, L: {"a": meta}},
            ops=[],
            dirs=[],
            git={},
            equal={},
            errors=[],
        )
        dlg = self.dialog(ordinary)
        dlg.tabs.setCurrentIndex(1)
        for b, key in [(dlg.deleting, "b"), (dlg.unresolved, "a")]:
            self.assertTrue(b.isVisible() and b.isEnabled())
            b.click()
            self.assertEqual(dlg.tabs.currentIndex(), 0)
            self.assertEqual(dlg.desktop.tree.currentItem().text(0), key)
            combo = dlg.desktop.picks[key]
            combo.setCurrentIndex(combo.findData("skip" if key == "b" else D))
            self.assertFalse(b.isEnabled())
            self.assertIn("0", b.text())

"""The Codex selection widget consumes synthetic plans only."""

import sys
import time
import unittest
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from cx_plan import entry
from cx_selection import Selection

FORWARD = "台式机 → 笔记本"
REVERSE = "笔记本 → 台式机"
BOTH = "双方各保留两份"
STAMP = 1796399999


def sample_plan():
    a = dict(kind="chat", side="desktop", src={"bytes": 1024})
    b = dict(kind="chat", side="laptop", src={"bytes": 2048})
    rules = {
        FORWARD: [dict(kind="files", side="desktop")],
        REVERSE: [dict(kind="files", side="laptop")],
    }
    return dict(
        rows=[
            entry("聊天", "标题一", "新增", {FORWARD: [a]}, "Work", STAMP),
            entry("聊天", "日常", "续传", {REVERSE: [b]}, "无项目", STAMP),
            entry("聊天", "标题二", "分叉", {BOTH: [a, b]}, "Work", STAMP),
            entry("规则", "AGENTS.md", "版本不同，请选方向", rules, checked=False),
            entry("技能", "tool", "新增", {FORWARD: rules[FORWARD]}, tip="skills/tool/README.md"),
            entry("记忆笔记", "notes.md", "单边移除，保留原状"),
            entry(
                "完整记忆",
                "记忆目录",
                "覆盖接收端",
                {FORWARD: [dict(kind="memory", side="desktop")]},
                checked=False,
            ),
        ]
    )


class SelectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.widget = Selection()
        self.addCleanup(self.widget.close)
        self.plan = sample_plan()
        self.widget.set_plan(self.plan)

    def indices(self):
        return [i for i, row, jobs in self.widget.selected()]

    def test_groups_and_metadata_preserve_plan_order(self):
        w = self.widget
        self.assertEqual(w.tree.topLevelItemCount(), 6)
        self.assertIs(w.items[0].parent(), w.items[2].parent())
        self.assertIn("无项目", w.items[1].parent().text(0))
        self.assertEqual(w.items[0].text(1), time.strftime("%m-%d %H:%M", time.localtime(STAMP)))
        self.assertEqual(w.items[0].text(2), "1.0 KB")
        self.assertEqual(w.items[2].text(2), "3.0 KB")
        self.assertEqual(w.items[5].text(2), "—")
        self.assertEqual(self.indices(), [0, 1, 2, 4])
        self.assertEqual(w.actions[2], BOTH)
        self.assertIs(w.selected()[2][2], self.plan["rows"][2]["choices"][BOTH])

    def test_bulk_skips_collapsed_and_filtered_rows(self):
        w = self.widget
        group = w.items[0].parent()
        group.setExpanded(False)
        self.assertIn("已选 2", group.text(0))
        self.assertEqual(w.hidden_count(), 0)
        w.kind.setCurrentText("聊天")
        self.assertEqual(w.hidden_count(), 1)
        w.choose(False)
        self.assertEqual(self.indices(), [0, 2, 4])
        w.find.setText(" wORK ")
        w.direction.setCurrentText(BOTH)
        self.assertEqual(w.hidden_count(), 2)
        w.choose(False)
        self.assertEqual(self.indices(), [0, 2, 4])
        group.setExpanded(True)
        w.choose(False)
        self.assertEqual(self.indices(), [0, 4])
        w.choose(True)
        self.assertEqual(self.indices(), [0, 2, 4])
        w.find.setText("无匹配")
        self.assertTrue(group.isHidden())
        self.assertEqual(w.hidden_count(), 3)

    def test_conflict_requires_explicit_direction(self):
        w = self.widget
        item = w.items[3]
        combo = w.tree.itemWidget(item, 4)
        w.choose(False)
        w.direction.setCurrentText("待选方向")
        self.assertFalse(item.isHidden())
        self.assertFalse(item.flags() & Qt.ItemIsUserCheckable)
        w.choose(True)
        self.assertEqual(self.indices(), [])
        combo.setCurrentText(REVERSE)
        self.assertTrue(item.flags() & Qt.ItemIsUserCheckable)
        self.assertEqual(self.indices(), [3])
        self.assertEqual(w.hidden_count(), 1)
        w.direction.setCurrentText(REVERSE)
        self.assertEqual(w.hidden_count(), 0)
        self.assertEqual(w.selected()[0][2][0]["side"], "laptop")
        item.setCheckState(0, Qt.Unchecked)
        self.assertEqual(self.indices(), [])
        combo.setCurrentText(FORWARD)
        self.assertEqual(w.actions[3], FORWARD)
        self.assertEqual(w.selected()[0][2][0]["side"], "desktop")
        combo.setCurrentIndex(0)
        self.assertFalse(item.flags() & Qt.ItemIsUserCheckable)
        self.assertEqual(w.actions[3], "")
        self.assertEqual(self.indices(), [])

    def test_memory_requires_manual_check_and_skipped_rows_stay_disabled(self):
        w = self.widget
        w.choose(False)
        w.choose(True)
        self.assertEqual(self.indices(), [0, 1, 2, 4])
        self.assertFalse(w.items[5].flags() & Qt.ItemIsUserCheckable)
        w.kind.setCurrentText("完整记忆")
        w.items[6].setCheckState(0, Qt.Checked)
        self.assertEqual(self.indices(), [0, 1, 2, 4, 6])
        w.choose(False)
        w.choose(True)
        self.assertEqual(self.indices(), [0, 1, 2, 4])

    def test_search_filenames_notify_and_clear(self):
        w = self.widget
        events = []
        w.changed.connect(lambda: events.append((self.indices(), w.hidden_count())))
        w.find.setText("readme")
        self.assertEqual(events[-1], ([0, 1, 2, 4], 3))
        w.items[4].setCheckState(0, Qt.Unchecked)
        self.assertEqual(events[-1], ([0, 1, 2], 3))
        w.kind.setCurrentText("技能")
        w.direction.setCurrentText(FORWARD)
        w.clear()
        self.assertEqual(events[-1], ([], 0))
        self.assertEqual(w.actions, {})
        self.assertEqual(w.tree.topLevelItemCount(), 0)
        self.assertEqual(
            (w.find.text(), w.kind.currentIndex(), w.direction.currentIndex()), ("", 0, 0)
        )
        w.set_plan(self.plan)
        self.assertEqual(events[-1], ([0, 1, 2, 4], 0))

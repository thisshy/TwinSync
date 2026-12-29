"""Review safety and keyboard navigation using synthetic rows only."""

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton

import manual_sync as m
from manual_dialog import ActionPicker, ManualDialog
from sync_confirmation import DeleteReview

D, L = m.D, m.L


def files():
    def row(name, sides):
        return dict(
            title=name,
            copies=dict.fromkeys(sides),
            meta={s: ["x", 5000, 1798171800000000000 + (s == L)] for s in sides},
        )

    return {
        "a": row("文章/引用.bib", [D, L]),
        "b": row("文章/新增.tex", [D]),
        "c": row("文章/保留.tex", [L]),
    }


def chat(metadata=False):
    def info(name, date, named):
        return dict(
            title=name[:140],
            name=name,
            date=date,
            stamp=[date * 1000, 10, 9],
            count=5,
            bytes=2048,
            project="会议",
            named_at=named,
        )

    data = {
        D: info("实验记录 A", 1798111000, "2026-12-10T00:01:00.000000+00:00"),
        L: info("仪器监测", 1798110000, "2026-12-19T00:01:00.000000+00:00"),
    }
    return dict(
        title="实验记录 A / 仪器监测",
        meta=data,
        name_only=metadata,
        older_pair=metadata,
        copies={s: dict(rename=True, metadata_only=metadata) for s in (D, L)},
    )


class Review(unittest.TestCase):
    def setUp(self):
        self.app = QApplication.instance() or QApplication([])
        self.enterContext(patch.object(ManualDialog, "preview", lambda *_: None))

    def dialog(self, kind, rows):
        d = ManualDialog(None, [], chat=kind == "chats")
        self.addCleanup(d.close)
        d.setAttribute(Qt.WA_DontShowOnScreen)
        d.resize(910, 580)
        d.show()
        self.app.processEvents()
        d.show_plan(dict(kind=kind, rows=rows, skipped=0))
        return d

    def confirm(self, d):
        with patch("manual_dialog.confirm_sync", return_value=False) as question:
            d.apply()
        self.assertFalse(d.changed_data)
        return question.call_args.args

    def test_file_batch_selection_and_risk(self):
        d = self.dialog("files", files())
        d.batch(D)
        self.assertEqual(d.choices(), {"a": D, "b": D})
        self.assertEqual(d.risky, {"a"})
        self.assertIn("来源较早", d.items["a"][0].text(3))
        self.assertIn("全部保留", d.groups["仅笔记本"][0].text(0))
        self.assertIn("保留", d.items["c"][0].text(3))
        msg = self.confirm(d)[3]
        for part in (
            "新增 1",
            "覆盖 1",
            "来源较早 1",
            "文章/引用.bib",
            "台式机",
            "笔记本",
            ".000000001",
        ):
            self.assertIn(part, msg)
        d.review_buttons["risk"].click()
        self.assertTrue(d.items["b"][0].isHidden())
        d.batch(L)
        self.assertEqual(d.choices(), {"a": L, "b": D})
        self.assertFalse(d.risky)
        d.items["c"][0].setCheckState(0, Qt.Checked)
        self.assertEqual(d.choices()["c"], "drop_laptop")
        self.assertIn("将删除 1 项", d.groups["仅笔记本"][0].text(0))
        d.groups["双方都有"][0].setExpanded(False)
        d.search.setText("引用")
        self.assertIn("筛选隐藏 2 · 折叠 1", d.summary)
        d.review_buttons["selected"].click()
        self.assertTrue(
            all(not i.isHidden() and i.parent().isExpanded() for i, _ in d.items.values())
        )
        self.assertEqual(len(d.choices()), 3)

    def test_chat_clocks_and_old_metadata(self):
        d = self.dialog("chats", {"a": chat(), "b": chat(True)})
        d.batch(D)
        self.assertEqual(d.risky, {"a", "b"})
        item = d.items["b"][0]
        self.assertIn("实验记录 A", item.text(1))
        self.assertIn("仪器监测", item.text(2))
        self.assertIn("目标改名较新", item.text(3))
        self.assertIn("仅改名", item.text(3))
        self.assertIn("台式机", item.data(1, Qt.AccessibleTextRole))
        d.tree.setCurrentItem(item)
        self.assertIn("仪器监测", d.preview_text.toPlainText())
        self.assertIn("最终「实验记录 A」", d.preview_text.toPlainText())
        self.assertEqual(d.ensure_picker("b").findData(m.BOTH), -1)
        args = self.confirm(d)
        for part in (
            "覆盖正文 1",
            "仅改名 1",
            "目标改名较新",
            "旧对话",
            "退出笔记本",
            "实验记录 A",
            "仪器监测",
        ):
            self.assertIn(part, args[3])
        self.assertIn("最终名称「实验记录 A」", "\n".join(args[4]))
        self.assertEqual(m.risks("chats", chat(True), L), ())
        self.assertEqual(m.risks("chats", chat(), L), ("来源较早",))
        row = chat(True)
        row["copies"][D].update(rename=False, project="会议")
        self.assertEqual(m.risks("chats", row, D), ())
        self.assertEqual(m.effect("chats", row, D), "仅项目归属")
        with self.assertRaises(ValueError):
            m.validate(d.snapshot, {"b": m.BOTH})

    def test_chat_delete_two_copies(self):
        d = self.dialog("chats", {"my-chat": chat()})
        picker = d.ensure_picker("my-chat")
        picker.setCurrentIndex(picker.findData(m.BOTH))
        args = self.confirm(d)
        dlg = DeleteReview(*args[:6])
        self.addCleanup(dlg.close)
        labels = "\n".join(lab.text() for lab in dlg.findChildren(QLabel))
        self.assertIn("从两台设备永久删除 1 条对话，共 2 份", labels)
        self.assertIn("无法撤销", labels)
        left, right = dlg.paths.toPlainText().splitlines()
        self.assertIn("#1  台式机 · 会议 · 实验记录 A", left)
        self.assertNotIn("仪器监测", left)
        self.assertIn("#1  笔记本 · 会议 · 仪器监测", right)
        self.assertNotIn("实验记录 A", right)
        buttons = dlg.findChildren(QPushButton)
        self.assertEqual([b.text() for b in buttons if b.isDefault()], ["取消"])
        self.assertTrue(any("永久删除 1 条对话" in b.text() for b in buttons))

    def test_folder_and_file_units(self):
        row = dict(
            meta={s: dict(dirs=["docs", "docs/sub"], files={"docs/test.png": []}) for s in (D, L)},
            copies={},
            title="docs",
        )
        _, deletes = m.details(dict(kind="folders", rows={"docs": row}), {"docs": m.BOTH})
        self.assertIn("1 个文件夹，共 2 份", deletes.heading)
        self.assertIn("2 个子目录、2 个文件", deletes.heading)
        self.assertEqual(len(deletes), 6)
        _, deletes = m.details(dict(kind="files", rows=files()), {"a": m.BOTH})
        self.assertIn("1 个文件，共 2 份", deletes.heading)

    def test_lazy_editor_and_keyboard(self):
        row = files()["a"]
        d = self.dialog("files", {str(n): row for n in range(100)})
        self.assertFalse(d.findChildren(ActionPicker))
        d.batch(D)
        self.assertFalse(d.findChildren(ActionPicker))
        item = d.items["0"][0]
        d.tree.setCurrentItem(item, 3)
        QTest.keyClick(d.tree, Qt.Key_Space)
        self.assertEqual(len(d.choices()), 99)
        with patch.object(ActionPicker, "showPopup") as popup:
            QTest.keyClick(d.tree, Qt.Key_Return)
        popup.assert_called_once()
        pick = d.items["0"][1]
        self.assertIn("引用.bib", pick.accessibleName())
        pick.setCurrentIndex(pick.findData(L))
        self.assertEqual(d.choices()["0"], L)
        d.show_plan(dict(kind="files", rows={str(n): row for n in range(101)}, skipped=0))
        self.assertTrue(all(p is None for _, p in d.items.values()))

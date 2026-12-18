"""Use only simulated transfers, in-memory plans and disposable history."""

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from PySide6.QtWidgets import QApplication

import core as c
import cx_plan
import journal
import sync
from journal_ui import HistoryDialog

D, L = "desktop", "laptop"


def plan(*files):
    data = {D: {}, L: {}}
    for k, s in files:
        data[s][k] = ["digest", 10, 100]
    return dict(
        mode="files",
        online=True,
        base={},
        git={},
        files=data,
        dirs=[],
        equal={},
        ops=list(files),
        conf=[],
        deleted=[],
    )


class JournalTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(c, "STATE", self.root))
        self.s = sync.Session(lambda text: None)
        self.s.nodes = {D: Mock(), L: Mock()}
        self.s.nodes[D].base_get.return_value = {}
        self.copy = self.enterContext(patch("sync.copy"))

    def latest(self):
        entry = journal.runs()[0]
        self.assertLessEqual(entry["started"], entry["ended"])
        return entry["status"], [dict(r) for r in journal.details(entry["id"])]

    def test_files_and_pending(self):
        p = plan(("d.pdf", D), ("l.jpg", L))
        p.update(conf=["both.txt"], deleted=["gone.md"], dirs=[("data", L)])
        result, failed = self.s.apply(p, False)
        self.assertFalse(failed)
        self.assertIn(result[-1], c.history())
        status, items = self.latest()
        self.assertEqual(status, "成功")
        self.assertEqual([x["status"] for x in items], ["保留", "保留", "成功", "成功", "成功"])
        self.assertEqual(
            [x["direction"] for x in items[-2:]], ["台式机 → 笔记本", "笔记本 → 台式机"]
        )
        self.assertEqual(
            [x["name"] for x in items], ["both.txt", "gone.md", "data", "d.pdf", "l.jpg"]
        )

    def test_disconnect_and_failed_preflight(self):
        self.copy.side_effect = [None, BrokenPipeError("offline")]
        with self.assertRaises(BrokenPipeError):
            self.s.apply(plan(("ok", D), ("failed", L), ("later", L)), False)
        status, items = self.latest()
        self.assertEqual(status, "部分完成")
        self.assertEqual(
            [(x["name"], x["status"]) for x in items], [("ok", "成功"), ("failed", "失败")]
        )
        self.s.nodes[D].base_get.return_value = {"changed": "changed"}
        with self.assertRaises(ValueError):
            self.s.apply(plan(("ok", D)), False)
        self.assertEqual(self.latest(), ("失败", []))

    def test_git_skip_and_keys(self):
        p = plan(("bad/skip", L))
        row = {
            D: dict(
                changes={"ok.py": "digest", "old.md": "deleted"},
                keys={".env": "secret"},
                rules=True,
            )
        }
        p.update(git={"repo": row, "bad": {D: {}}}, mode="all")
        with patch.object(self.s, "git_sync", side_effect=["1234abcd", ValueError("error")]):
            self.assertTrue(self.s.apply(p, True)[1])
        status, items = self.latest()
        self.assertEqual(status, "部分完成")
        self.assertEqual(
            [x["kind"] for x in items],
            ["Git 仓库", "Git 提交", "Git 删除", "Git 规则", "Git 仓库", "文件复制"],
        )
        self.assertEqual(items[-1]["status"], "跳过")
        for token in ["digest", ".env", "secret"]:
            self.assertNotIn(token, str(items))

    def test_conflicts_and_deletion(self):
        p = plan(("file.doc", D), ("file.doc", L), ("gone", D))
        p.update(conf=["file.doc"], deleted=["gone"], base={"gone": "digest"})
        self.s.nodes[D].base_get.return_value = p["base"]
        self.assertFalse(self.s.resolve(p, {"file.doc": "both", "gone": "remove"})[1])
        status, items = self.latest()
        self.assertEqual(status, "成功")
        self.assertEqual([x["kind"] for x in items], ["保存副本", "保留两份", "同步删除"])
        self.assertIn("笔记本副本", items[0]["name"])
        self.copy.side_effect = ValueError("changed")
        self.assertTrue(self.s.resolve(p, {"file.doc": "laptop"})[1])
        self.assertEqual(self.latest()[0], "失败")

    def test_grouped_codex_redaction(self):
        jobs = [
            dict(
                kind="chat",
                side=D,
                src_id="PRIVATE_ID",
                src=dict(
                    title="标题" + "\nPRIVATE_TEXT",
                    owner="PRIVATE_OWNER",
                    project="项目",
                    body="PRIVATE_TEXT",
                ),
            ),
            dict(kind="files", side=L, items={"skills/demo/SKILL.md": ["PRIVATE_HASH", None]}),
            dict(kind="memory", side=L, src={"memories/test.md": "PRIVATE_HASH"}),
            dict(
                kind="chat",
                side=L,
                src_id="PRIVATE_OTHER_ID",
                src=dict(project="PRIVATE_MAIL@example.org", title="sk-PRIVATE_KEY_VALUE"),
            ),
        ]
        p = dict(rows=[dict(choices={"selected": jobs})], same={})
        for node in self.s.nodes.values():
            node.cx_rules.return_value = {}
            node.cx_busy.return_value = False
            node.cx_export.return_value = [0]
        self.s.nodes[D].cx_commit.side_effect = [None, None, ValueError("PRIVATE_ERROR")]
        with journal.run("切换设备", self.s):
            self.s.apply(plan(("d.pdf", D)), False)
            with self.assertRaises(RuntimeError):
                cx_plan.apply(self.s, p, jobs)
        self.assertEqual([r["title"] for r in journal.runs()], ["切换设备"])
        status, items = self.latest()
        self.assertEqual(status, "部分完成")
        self.assertEqual(items[-1]["status"], "失败")
        self.assertEqual(
            [x["name"] for x in items[1:]],
            ["项目 / 标题", "skills/demo/SKILL.md", "memories/test.md", "已隐藏 / 已隐藏"],
        )
        self.assertNotIn(b"PRIVATE_", (self.root / journal.DB).read_bytes())

    def test_handoff_uses_final_decision(self):
        p = plan(("keep", D), ("keep", L), ("pending", D), ("pending", L))
        p.update(conf=["keep", "pending"], ops=[])
        with journal.run("切换到笔记本", self.s):
            self.s.apply(p, False)
            self.s.resolve(p, {"keep": D})
        self.assertEqual(len(journal.runs()), 1)
        self.assertEqual(
            [(r["name"], r["status"]) for r in self.latest()[1]],
            [("keep", "成功"), ("pending", "保留")],
        )

    def test_isolated_store(self):
        store = self.root / "alternate"
        store.mkdir()
        s = SimpleNamespace(nodes={D: SimpleNamespace(state=store)})
        with journal.run("Codex 同步", s):
            pass
        self.assertFalse((self.root / journal.DB).exists())
        self.assertTrue((store / journal.DB).is_file())

    def test_unavailable_storage(self):
        (self.root / journal.DB).write_bytes(b"broken")
        with patch.object(c, "history", side_effect=OSError()):
            self.assertFalse(self.s.apply(plan(("file", D)), False)[1])
            self.copy.assert_called_once()
        dialog = HistoryDialog()
        self.addCleanup(dialog.close)
        self.assertIn("无法读取", dialog.count.text())

    def test_history_search_and_pages(self):
        with journal.run("文件同步") as log:
            for k in ["alpha.txt", "beta.md", "a%b.jpg"]:
                log.add("文件复制", k)
        with journal.run("无变化"):
            pass
        with patch("journal_ui.PAGE", 2):
            dialog = HistoryDialog()
            self.addCleanup(dialog.close)
            self.assertEqual(dialog.tree.topLevelItemCount(), 2)
            parent = dialog.tree.topLevelItem(1)
            self.assertEqual(parent.childCount(), 0)
            parent.setExpanded(True)
            self.assertIn("更多", parent.child(2).text(0))
            dialog.clicked(parent.child(2), 0)
            self.assertEqual(parent.child(2).text(3), "a%b.jpg")
            dialog.search.setText("%")
            dialog.refresh()
            self.assertEqual(dialog.tree.topLevelItemCount(), 1)
            self.assertEqual(dialog.tree.topLevelItem(0).childCount(), 1)
            self.assertEqual(dialog.tree.topLevelItem(0).child(0).text(3), "a%b.jpg")

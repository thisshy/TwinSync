import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from test_refresh import snapshot
from test_sync import Sandbox

import core as c
import link
import sync
from main import QApplication, Qt, Scopes, Window


class Upgrade(unittest.TestCase):
    def setUp(self):
        self.tmp = self.enterContext(tempfile.TemporaryDirectory())
        root = Path(self.tmp)
        self.d, self.l = root / "desktop", root / "laptop"
        for side in [self.d, self.l]:
            (side / "项目资料" / "drafts").mkdir(parents=True)
            (side / "项目资料" / "reports").mkdir()
        self.s = sync.Session(lambda message: None)
        self.s.nodes = {"desktop": Sandbox(self.d), "laptop": Sandbox(self.l)}
        self.s.hub = "desktop"
        self.enterContext(patch.object(c, "ROOT", self.d))
        self.enterContext(patch.object(c, "STATE", self.d / "state"))
        self.enterContext(
            patch.object(sync, "ThreadPoolExecutor", lambda count: ThreadPoolExecutor(1))
        )
        self.key = "项目资料/drafts/报告.txt"

    def scan(self):
        return self.s.scan("files", ["项目资料/drafts"])

    def test_nested_scope_ignores_siblings(self):
        (self.d / self.key).write_text("yes")
        (self.d / "项目资料/reports/excluded.txt").write_text("no")
        (self.l / "项目资料/a.txt").write_text("no")
        p = self.scan()
        self.assertEqual(p["ops"], [(self.key, "desktop")])
        self.assertEqual(p["tree"], ["项目资料/drafts"])
        self.assertFalse(self.s.apply(p, False)[1])
        self.assertFalse((self.l / "项目资料/reports/excluded.txt").exists())

    def deleted(self):
        for root in [self.d, self.l]:
            (root / self.key).write_bytes(b"current")
        self.s.apply(self.scan(), False)
        (self.l / self.key).unlink()
        p = self.scan()
        self.assertEqual(p["deleted"], [self.key])
        return p

    def test_delete_without_snapshot_and_recover_legacy_file(self):
        p = self.deleted()
        self.assertFalse(self.s.resolve(p, {self.key: "remove"})[1])
        self.assertFalse((self.d / self.key).exists())
        self.assertNotIn(self.key, c.base_get())
        self.assertFalse((c.STATE / "backups").exists())
        import time

        folder, key = time.strftime("%Y%m%d-%H%M%S"), self.key
        source = c.STATE / "backups" / folder / key
        source.parent.mkdir(parents=True)
        source.write_bytes(b"current")
        self.assertTrue(c.has_legacy_backups("backups"))
        c.recover(folder, key, c.recovery_plan(folder, key))
        self.assertEqual((self.d / key).read_bytes(), b"current")
        (self.d / key).write_bytes(b"next")
        expected = c.recovery_plan(folder, key)
        (self.d / key).write_bytes(b"edited")
        with self.assertRaises(ValueError):
            c.recover(folder, key, expected)
        c.recover(folder, key, c.recovery_plan(folder, key))
        self.assertEqual(len(c.backup_items()), 1)
        self.assertEqual((self.d / key).read_bytes(), b"current")

    def test_restore_missing(self):
        p = self.deleted()
        self.assertFalse(self.s.resolve(p, {self.key: "restore"})[1])
        self.assertEqual((self.l / self.key).read_bytes(), b"current")

    def test_changed_or_reappeared(self):
        p = self.deleted()
        (self.l / self.key).write_bytes(b"reappeared")
        self.assertTrue(self.s.resolve(p, {self.key: "remove"})[1])
        (self.l / self.key).unlink()
        (self.d / self.key).write_bytes(b"edited")
        self.assertTrue(self.s.resolve(p, {self.key: "remove"})[1])
        self.assertEqual((self.d / self.key).read_bytes(), b"edited")

    def test_interrupted_transfer(self):
        content = b"hello" * 700000
        (self.d / self.key).write_bytes(content)
        info = self.scan()["files"]["desktop"][self.key]
        with patch.object(c, "RESUME_BYTES", 1000):
            dst = self.s.nodes["laptop"]
            self.assertEqual(dst.start(self.key, info, None, True), 0)
            dst.write(content[:77777])
            dst.close()
            self.assertFalse((self.l / self.key).exists())
            offsets = []
            link.copy(
                self.s.nodes["desktop"], dst, self.key, info, progress=lambda *v: offsets.append(v)
            )
            self.assertEqual(offsets[0], (77777, 0))
            self.assertEqual((self.l / self.key).read_bytes(), content)
            self.assertFalse(list((self.l / "state/partial").glob("*.part")))

    def test_corrupt_cache_never_replaces_file(self):
        (self.d / self.key).write_bytes(b"hello")
        info = self.scan()["files"]["desktop"][self.key]
        dst = self.s.nodes["laptop"]
        with patch.object(c, "RESUME_BYTES", 1):
            dst.start(self.key, info, None, True)
            dst.write(b"XXX")
            dst.close()
            with self.assertRaisesRegex(ValueError, "内容校验失败"):
                link.copy(self.s.nodes["desktop"], dst, self.key, info)
            self.assertFalse((self.l / self.key).exists())
            link.copy(self.s.nodes["desktop"], dst, self.key, info)
            self.assertEqual((self.l / self.key).read_bytes(), b"hello")

    def test_picker_and_selection(self):
        self.app = QApplication.instance() or QApplication([])
        with patch("main.read_prefs", return_value={}):
            self.enterContext(patch("main.write_prefs"))
            w = Window()
            self.addCleanup(w.close)
            dlg = Scopes(w)
            dlg.set_all(False)
            dlg.load(dlg.items["项目资料"])
            dlg.items["项目资料/drafts"].setCheckState(0, Qt.Checked)
            self.assertEqual(dlg.chosen, {"项目资料/drafts"})
            dlg.items["项目资料"].setCheckState(0, Qt.Checked)
            dlg.items["项目资料/reports"].setCheckState(0, Qt.Unchecked)
            self.assertEqual(dlg.chosen, {"项目资料/drafts"})
            w.display(snapshot(["some.pdf", "other.png"]))
            w.search.setText("pdf")
            w.tick_visible(False)
            self.assertEqual(w.selected_plan()["ops"], [("other.png", "desktop")])
            self.assertIn("1 项被筛选隐藏", w.selection_hint.text())
            w.display(snapshot(["new.txt"]))
            self.assertEqual(w.selected_plan()["ops"], [("new.txt", "desktop")])
            self.assertFalse(w.search.text())

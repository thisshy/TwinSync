import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import core as c
import folder_roots as r
import manual_sync
import sync
from link import Local


class Endpoint:
    def __init__(self, root, side):
        self.side = side
        self.root = root
        self.desktop = root / "Desktop"
        self.state = root / "state"
        self.desktop.mkdir(parents=True)
        self.state.mkdir()
        self.local = Local()

    def __getattr__(self, name):
        def call(*a, **kw):
            with patch.multiple(c, ROOT=self.desktop, STATE=self.state, SIDE=self.side):
                return getattr(self.local, name)(*a, **kw)

        return call


class FolderPairs(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.d = Endpoint(root / "d", "desktop")
        self.l = Endpoint(root / "l", "laptop")
        self.a = self.d.root / "项目资料"
        self.b = self.l.root / "另一目录" / "资料"
        self.a.mkdir()
        self.pair = r.mapping("试验资料", str(self.a), str(self.b))
        self.key = r.key_for(self.pair)
        self.session = sync.Session(lambda _: None)
        self.session.nodes = {"desktop": self.d, "laptop": self.l}
        self.session.hub = "desktop"
        self.enterContext(
            patch.multiple(
                c, REPOS={}, CONFIG={}, STATE=root, ROOT=root / "desktop", SIDE="desktop"
            )
        )
        self.enterContext(patch.object(sync, "ThreadPoolExecutor", lambda n: ThreadPoolExecutor(1)))

    def attach(self):
        return r.reconcile(self.session.nodes, self.d.external_config(), {self.key: self.pair})

    def scan(self, selection=None):
        return self.session.scan("files", selection or [], False, False)

    def run_plan(self, p):
        self.assertFalse(p["errors"])
        report = self.session.apply(p, False)
        self.assertFalse(report[1], report)

    def test_real_file_copy_both_ways_and_empty_directory(self):
        (self.a / "样例.txt").write_text("abc")
        (self.a / "空目录").mkdir()
        self.attach()
        self.assertIn(self.key, self.l.folders())
        p = self.scan()
        self.assertFalse(self.b.exists())
        self.assertEqual(p["ops"], [(self.key + "/样例.txt", "desktop")])
        self.run_plan(p)
        self.assertTrue((self.b / "空目录").is_dir())
        self.assertEqual((self.b / "样例.txt").read_text(), "abc")
        (self.b / "样例.txt").write_text("edited version")
        self.run_plan(self.scan())
        self.assertEqual((self.a / "样例.txt").read_text(), "edited version")
        self.assertFalse(self.scan()["ops"])

    def test_same_name_desktop_stays_independent_and_subtree(self):
        (self.a / "子目录").mkdir()
        (self.a / "子目录" / "work.txt").write_text("external")
        (self.a / "other.txt").write_text("no")
        other = self.d.desktop / self.a.name
        other.mkdir()
        (other / "other.txt").write_text("desktop")
        self.attach()
        self.assertEqual(self.d.subfolders(self.key), [self.key + "/子目录"])
        p = self.scan([self.key + "/子目录"])
        self.run_plan(p)
        self.assertTrue((self.b / "子目录" / "work.txt").is_file())
        self.assertFalse((self.b / "other.txt").exists())
        self.assertFalse((self.l.desktop / self.a.name).exists())
        self.run_plan(self.scan())
        self.assertEqual((self.b / "other.txt").read_text(), "no")
        self.assertEqual((self.l.desktop / self.a.name / "other.txt").read_text(), "desktop")

    def test_external_rename_and_removal_do_not_cross_roots(self):
        src = self.a / "old.txt"
        src.write_text("unique")
        self.attach()
        self.run_plan(self.scan())
        src.rename(self.a / "new.txt")
        p = self.scan()
        self.assertEqual(p["moves"], [(self.key + "/old.txt", self.key + "/new.txt", "desktop")])
        self.run_plan(p)
        self.assertTrue((self.b / "new.txt").is_file())
        (self.a / "new.txt").unlink()
        (self.d.desktop / "unrelated.txt").write_text("unique")
        p = self.scan()
        self.assertFalse(p["moves"])
        self.assertIn(("unrelated.txt", "desktop"), p["ops"])
        self.assertIn(self.key + "/new.txt", p["deleted"])

    def test_missing_or_replaced_root_cannot_propagate_deletion(self):
        (self.a / "keep.txt").write_text("original")
        self.attach()
        self.run_plan(self.scan())
        self.a.rename(self.a.with_name("moved"))
        for i in range(2):
            p = self.scan()
            self.assertTrue(p["errors"])
            self.assertFalse(p.get("removals"))
            self.assertFalse(p["ops"])
            self.assertTrue((self.b / "keep.txt").is_file())
            if i == 0:
                self.a.mkdir()

    def test_remove_only_detaches_and_disables_stale_paths(self):
        first = self.attach()
        (self.a / "keep.txt").write_text("keep")
        self.run_plan(self.scan())
        stale = self.l.external_config()
        removed = r.reconcile(self.session.nodes, first, {})
        self.assertNotIn(self.key, self.d.folders())
        self.assertNotIn(self.key, self.l.folders())
        self.assertFalse(r.combine([stale, removed])["items"])
        self.assertTrue((self.a / "keep.txt").exists() and (self.b / "keep.txt").exists())
        with self.assertRaises(ValueError):
            self.l.check_absent(self.key + "/test")
        self.assertNotEqual(self.key, r.key_for(r.mapping("试验资料", str(self.a), str(self.b))))

    def test_offline_registration_and_offline_removal_reconcile(self):
        first = r.reconcile({"desktop": self.d}, self.d.external_config(), {self.key: self.pair})
        self.assertNotIn(self.key, self.l.folders())
        self.scan()
        self.assertIn(self.key, self.l.folders())
        r.reconcile({"desktop": self.d}, first, {})
        self.scan()
        self.assertNotIn(self.key, self.l.folders())

    def test_duplicate_overlap_and_self_rejected_before_any_save(self):
        for folder in (self.d.desktop, self.d.desktop / "x", self.d.root):
            pair = r.mapping("bad", str(folder), str(self.b))
            with self.assertRaises(ValueError):
                r.reconcile(self.session.nodes, self.d.external_config(), {r.key_for(pair): pair})
        sub = r.mapping("inside", str(self.a / "inside"), str(self.b / "sub"))
        with self.assertRaises(ValueError):
            r.reconcile(
                self.session.nodes,
                self.d.external_config(),
                {self.key: self.pair, r.key_for(sub): sub},
            )
        self.assertFalse(self.l.external_config()["items"])
        self.assertFalse(self.d.external_config()["items"])

    def test_invalid_and_sensitive_paths(self):
        for p in (
            "",
            "C:\\",
            "relative",
            r"\\share\dir",
            r"D:\data\..\other",
            r"D:\data\.ssh",
            r"C:\path\CON",
            r"D:\a\b:ads",
            r"%USERPROFILE%\.codex",
        ):
            with self.assertRaises(ValueError, msg=p):
                r.mapping("bad", p, str(self.b))
        self.assertEqual(
            r.suggest(r"C:\Users\me\Documents\work", r"C:\Users\me", r"C:\Users\other"),
            r"C:\Users\other\Documents\work",
        )

    def test_git_links_and_ignored_files_excluded(self):
        self.attach()
        (self.a / ".env").write_text("not transferred")
        (self.a / "repo" / ".git").mkdir(parents=True)
        (self.a / "repo" / ".git" / "HEAD").write_text("ref: refs/heads/main")
        (self.a / "repo" / "file.txt").write_text("no")
        p = self.scan()
        self.assertFalse(p["ops"])
        self.assertIn(self.key + "/repo", p["blocked"])
        with self.assertRaises(ValueError):
            self.d.check_absent(self.key + "/../escape")
        with self.assertRaises(ValueError):
            self.d.check_absent(self.key + "/repo/x")
        with self.assertRaises(ValueError):
            self.d.check_absent(self.key + "/.env")

    def test_root_not_a_deletable_manual_folder(self):
        self.attach()
        (self.a / "inner").mkdir()
        rows = manual_sync.folder_rows(self.scan())
        self.assertNotIn(self.key, rows)
        self.assertIn(self.key + "/inner", rows)
        with self.assertRaises(ValueError):
            self.d.check_absent(self.key)

    def test_identity_includes_mapping_and_cannot_be_retargeted(self):
        self.attach()
        old = self.d.external_config()
        changed = dict(old["items"][self.key], desktop=str(self.a.with_name("other")))
        with self.assertRaises(ValueError):
            self.d.external_save(old, dict(old, items={self.key: changed}))
        with self.assertRaises(ValueError):
            self.d.external_save({"items": {}, "removed": []}, old)
        self.assertEqual(self.d.external_config(), old)

    def test_closed_selector_does_not_open_connection(self):
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication, QWidget

        from folder_ui import Scopes

        app = QApplication.instance() or QApplication([])
        win = QWidget()
        win.prefs = {}
        win.folders = []
        win.selection = []
        win.known_dirs = []
        win.online = True
        win.setAttribute(Qt.WA_DontShowOnScreen)
        with patch.object(c, "ROOT", self.d.desktop), patch("cx_dialog.Work") as work:
            dlg = Scopes(win)
            app.processEvents()
            work.assert_not_called()
            dlg.close()
        win.close()

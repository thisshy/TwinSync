import base64
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import core as c
import network_info
import worker
from link import worker_command
from settings import read_config, save_config, validate


class Pairing(unittest.TestCase):
    def test_public_profile_and_negotiation(self):
        with tempfile.TemporaryDirectory() as d:
            file = Path(d) / "config.json"
            save_config(file, {"side": "laptop", "peer": "desktop-peer", "ignore": ["private"]})
            with patch.multiple(c, CONFIG_FILE=file, CONFIG={}, SIDE="", OTHER="", REPOS={}):
                self.assertTrue(c.configure())
                self.assertEqual(c.OTHER, "desktop")
                self.assertEqual(network_info.ping_args()[-1], "desktop-peer")
                hello = worker.hello()
                self.assertEqual(hello["side"], "laptop")
                self.assertEqual(hello["ignore"], ["private"])
                self.assertFalse(hello["allow_private_keys"])
                self.assertNotIn("root", hello)
                self.assertNotIn("peer", hello)

    def test_desktop_folder_does_not_include_application_state(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            home = root / "work" / "TwinSync"
            state = home / "state"
            state.mkdir(parents=True)
            (home / "config.json").write_text("{}")
            (root / "work" / "notes.txt").write_text("demo")
            hidden = root / "work" / ".hidden"
            hidden.mkdir()
            (hidden / "private.txt").write_text("demo")
            with patch.multiple(c, HOME=home, STATE=state, ROOT=root, CONFIG={}, REPOS={}):
                scan = c.file_scan(["work"])
                self.assertEqual(set(scan["files"]), {"work/notes.txt"})
                self.assertFalse(c.subfolders("work"))
                for key in ("work/TwinSync/config.json", "work/.hidden/private.txt"):
                    with self.assertRaises(ValueError):
                        c.file_target(key, True)

    def test_role_has_no_dependency_on_the_local_machine_name(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "config.json"
            self.assertEqual(read_config(f), {})
            cfg = {
                "side": "laptop",
                "peer": "desktop-peer",
                "repos": {"docs": "github.com/owner/docs"},
            }
            save_config(f, cfg)
            self.assertEqual(read_config(f), cfg)
            self.assertEqual(json.loads(f.read_text()), cfg)

    def test_example_has_no_repositories(self):
        f = Path(__file__).resolve().parents[1] / "config.example.json"
        settings = read_config(f)
        self.assertEqual(settings["repos"], {})
        self.assertNotIn("machine", settings)

    def test_reject_bad_alias_and_paths(self):
        cfg = {"side": "desktop", "peer": "laptop-peer"}
        for extra in (
            {"peer": "-v"},
            {"peer": "name name"},
            {"repos": {"../a": "github.com/a/b"}},
            {"repos": {"data": "file:///local"}},
            {"side": "other"},
            {"remote_dir": "relative"},
        ):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                validate({**cfg, **extra})

    def test_worker_command_with_spaces(self):
        for frozen, target in [(False, "src/worker.py"), (True, "app/TwinSyncWorker.exe")]:
            cmd = worker_command(Path("folder's name") / "同步", frozen)
            script = base64.b64decode(cmd.split()[-1]).decode("utf-16-le")
            self.assertIn("folder''s name", script)
            self.assertIn(target, script)

    def test_first_launch_dialog(self):
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QApplication, QDialogButtonBox, QLineEdit, QPlainTextEdit

        from setup_dialog import configure

        app = QApplication.instance() or QApplication([])

        def fill():
            dlg = app.activeModalWidget()
            dlg.findChildren(QLineEdit)[0].setText("laptop-peer")
            dlg.findChild(QPlainTextEdit).setPlainText("docs = github.com/owner/docs")
            dlg.findChild(QDialogButtonBox).button(QDialogButtonBox.Save).click()

        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "config.json"
            QTimer.singleShot(25, fill)
            self.assertTrue(configure(f, {}))
            data = read_config(f)
            self.assertEqual(data["peer"], "laptop-peer")
            self.assertEqual(data["repos"], {"docs": "github.com/owner/docs"})

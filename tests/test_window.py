import subprocess
import sys
import time
import unittest
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


class SingleWindow(unittest.TestCase):
    def setUp(self):
        self.id = str(uuid.uuid4())
        self.name = "Local\\TwinSync.Test." + self.id
        self.folder = Path(__file__).resolve().parents[1] / "src"

    def spawn(self, source):
        return subprocess.Popen(
            [sys.executable, "-c", source, self.id, self.name],
            cwd=self.folder,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

    def test_simultaneous_and_restart(self):
        source = """import sys,time
from single_window import acquire
m=acquire(sys.argv[1],sys.argv[2])
print(bool(m))
if m:time.sleep(.6)
"""
        # No GUI is created here, so a waiter takes over after a crashed owner.
        first = self.spawn(source.replace("print(bool(m))", "print(bool(m),flush=True)"))
        try:
            self.assertEqual(first.stdout.readline().strip(), "True")
            second = self.spawn(source)
            out, err = second.communicate(timeout=10)
            self.assertEqual(out.strip(), "True", err)
        finally:
            first.communicate(timeout=5)

    def test_reopen_existing(self):
        from PySide6.QtWidgets import QApplication, QDialog, QWidget

        from single_window import acquire, close

        app = QApplication.instance() or QApplication([])
        m = acquire(self.id, self.name)
        win = QWidget()
        win.setWindowTitle(self.id)
        self.assertIsNotNone(m)
        try:
            for modal in (False, True):
                other = self.spawn("""import sys
from single_window import acquire
print(acquire(sys.argv[1],sys.argv[2]) is None)
""")
                if not modal:
                    time.sleep(0.25)
                    win.showMinimized()
                else:
                    dialog = QDialog(win)
                    dialog.setModal(True)
                    dialog.show()
                deadline = time.monotonic() + 6
                while time.monotonic() < deadline and other.poll() is None:
                    app.processEvents()
                    time.sleep(0.01)
                out, err = other.communicate(timeout=4)
                app.processEvents()
                self.assertEqual(out.strip(), "True", err)
                self.assertTrue(win.isVisible())
                self.assertFalse(win.isMinimized())
                if modal:
                    self.assertTrue(dialog.isVisible())
                    dialog.close()
        finally:
            win.close()
            close(m)

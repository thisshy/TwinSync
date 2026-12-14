"""Regression checks for Windows ACLs on items published by the SSH worker."""

import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from test_codex import fixture, seed
from test_cx_backup import legacy_batch

import core as c
import cx_backup as backup
import cx_chats as chat
import cx_plan as plan


def protected(path):
    """Inspect the DACL, not just whether the creating process can read its own file."""
    result = subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            "$ErrorActionPreference='Stop'; $p=$env:TWIN_TEST_PATH; "
            "if ([IO.Directory]::Exists($p)) { [IO.Directory]::GetAccessControl($p).AreAccessRulesProtected } "
            "else { [IO.File]::GetAccessControl($p).AreAccessRulesProtected }",
        ],
        env={**os.environ, "TWIN_TEST_PATH": str(path)},
        capture_output=True,
        check=True,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    return result.stdout.strip()


class PublishedPermissions(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.src = fixture(self.root / "src")
        self.dst = fixture(self.root / "dst")
        self.enterContext(patch.object(c, "STATE", self.dst.state))
        self.enterContext(patch.object(chat, "running", return_value=False))

    def transfer(self, job):
        try:
            meta = self.src.cx_export(job)
            self.dst.cx_receive()
            while chunk := self.src.cx_pull():
                self.dst.cx_push(chunk)
            self.dst.cx_commit(job, meta)
        finally:
            self.src.cx_clear()
            self.dst.cx_clear()

    def test_fresh_rollout_inherits_permissions(self):
        uid = seed(self.src.home)
        item = chat.catalog(self.src.home, int(time.time()))["rows"][uid]
        self.transfer(plan.chat_job("desktop", uid, item))
        target = next((self.dst.home / "sessions").rglob("*.jsonl"))
        self.assertEqual(protected(target), b"False")
        self.assertEqual(
            target.read_bytes(), next((self.src.home / "sessions").rglob("*.jsonl")).read_bytes()
        )

    def test_compressed_update_and_restore_inherit_permissions(self):
        uid = seed(self.dst.home, compressed=True)
        seed(self.src.home, uid, lines=("hello", "world"))
        target = next((self.dst.home / "sessions").rglob("*.zst"))
        original = target.read_bytes()
        nodes = {"desktop": self.src, "laptop": self.dst}
        now = int(time.time())
        inv = {side: chat.catalog(node.home, now) for side, node in nodes.items()}
        row = plan.chat_plan(nodes, inv, lambda _: None)[0]
        job = next(iter(row["choices"].values()))[0]
        with legacy_batch(self.dst, job) as batch:
            self.transfer(job)
        self.assertEqual(protected(target), b"False")
        self.assertNotEqual(target.read_bytes(), original)
        restore = backup.preview(self.dst, c.CODEX_BACKUP_DIR, batch.name)
        backup.restore(self.dst, restore)
        self.assertEqual(target.read_bytes(), original)
        self.assertEqual(protected(target), b"False")
        self.assertFalse(list(target.parent.glob(".twinsync-*")))

    def test_published_directory_and_cleanup(self):
        result = self.root / "published"
        with self.assertRaisesRegex(RuntimeError, "abort"):
            with c.staging_dir(self.root) as stage:
                folder = stage / "tree"
                folder.mkdir()
                (folder / "file").write_bytes(b"demo")
                folder.rename(result)
                raise RuntimeError("abort")
        self.assertFalse(stage.exists())
        self.assertEqual(protected(result), b"False")
        self.assertEqual(protected(result / "file"), b"False")

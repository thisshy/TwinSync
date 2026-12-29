"""Exercise sync boundaries on throwaway roots, local Git remotes and synthetic chat stores."""

import json
import os
import sqlite3
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import test_sync
from test_codex import fixture, jobs, seed, sql
from test_cx_names import rename, setting
from test_sync import Sandbox

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import core as c
import cx_chats as ch
import cx_plan as plan
import journal
import manual_sync as manual
import sync

D, L = "desktop", "laptop"
OLD = 30 * 86400


class FileGuards(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.d, self.l = root / D, root / L
        self.key = "docs/notes.txt"
        for home in (self.d, self.l):
            (home / "docs").mkdir(parents=True)
            (home / self.key).write_bytes(b"one")
        self.session = sync.Session(lambda _: None)
        self.session.nodes = {D: Sandbox(self.d), L: Sandbox(self.l)}
        self.enterContext(patch.object(c, "ROOT", self.d))
        self.enterContext(patch.object(c, "STATE", self.d / "state"))
        self.enterContext(patch.object(sync, "ThreadPoolExecutor", lambda _: ThreadPoolExecutor(1)))
        self.apply(self.scan())

    def scan(self):
        return self.session.scan("files", ["docs"])

    def apply(self, p):
        self.assertFalse(self.session.apply(p, False)[1])

    def test_restored_after_both_absent(self):
        saved = self.d.parent / "saved"
        (self.d / self.key).rename(saved)
        (self.l / self.key).unlink()
        self.scan()
        saved.rename(self.d / self.key)  # even the same file ID can return
        for _ in range(2):
            p = self.scan()
            self.assertNotIn(self.key, p["removals"])
            self.assertTrue(self.key in p["conf"] or self.key in p["deleted"])
            self.apply(p)
            self.assertEqual((self.d / self.key).read_bytes(), b"one")

    def test_pre_upgrade_scan_cache_does_not_prove_a_pair(self):
        with closing(sqlite3.connect(self.d / "state" / "hash.sqlite")) as db, db:
            db.execute("DROP TABLE unpaired")
        (self.l / self.key).unlink()
        for _ in range(2):
            preview = self.scan()
            self.assertIn(self.key, preview["conf"])
            self.assertNotIn(self.key, preview["removals"])

    def test_recreated_without_intermediate_scan(self):
        for home in (self.l, self.d):
            (home / self.key).unlink()
        (self.l / self.key).write_bytes(b"one")
        for _ in range(2):
            self.assertNotIn(self.key, self.scan()["removals"])

    def test_different_scope_does_not_disable_genuine_delete(self):
        self.session.scan("files", ["."])
        (self.d / self.key).unlink()
        self.assertEqual(self.scan()["removals"], [self.key])

    def test_same_size_same_time_replacement_after_preview_is_protected(self):
        (self.d / self.key).unlink()
        preview = self.scan()
        old = self.l / self.key
        stamp = old.stat()
        temp = self.l / "new"
        temp.write_bytes(old.read_bytes())
        os.utime(temp, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        os.replace(temp, old)
        self.assertTrue(self.session.apply(preview, False)[1])
        self.assertEqual(old.read_bytes(), b"one")

    def test_return_to_agreement_reenables_normal_deletion(self):
        (self.d / self.key).unlink()
        (self.l / self.key).unlink()
        self.scan()
        for home in (self.d, self.l):
            (home / self.key).write_bytes(b"one")
        self.apply(self.scan())
        (self.l / self.key).unlink()
        self.assertEqual(self.scan()["removals"], [self.key])

    def test_newly_copied_file_supports_deletion_in_both_directions(self):
        for side in (self.l, self.d):
            key = "docs/" + side.name + ".txt"
            (self.d / key).write_bytes(b"test")
            self.apply(self.scan())
            (side / key).unlink()
            self.assertEqual(self.scan()["removals"], [key])
            self.apply(self.scan())


class GitGuards(unittest.TestCase):
    setUp = test_sync.Integration.setUp
    run_git = test_sync.Integration.run_git

    def test_scan_includes_tail_and_crosses_chunks(self):
        for position in (8190, 262142, 1048570):
            (self.a / "deep.md").write_bytes(b"x" * position + b"ghp_" + b"0" * 36)
            found = self.s.nodes[D].repo_info(self.r)
            self.assertNotIn("deep.md", found["changes"])
            self.assertIn("deep.md", found["secrets"])

    def test_new_secret_after_preview_stops_before_staging(self):
        p = self.a / "base.md"
        p.write_bytes(b"ok" * 20000)
        node = self.s.nodes[D]
        changes = node.repo_info(self.r)["changes"]
        p.write_bytes(b"ok" * 20000 + b"github_pat_" + b"0" * 50)
        with self.assertRaisesRegex(ValueError, "变化"):
            node.commit_files(self.r, changes)
        self.assertFalse(self.run_git(self.a, "diff", "--cached", "--name-only"))

    def test_protected_ignore_rules_are_not_generated_or_committed(self):
        p = self.a / ".gitignore"
        sample = b"#" * 10000 + b"ghs_" + b"0" * 40
        p.write_bytes(sample)
        node = self.s.nodes[D]
        with self.assertRaisesRegex(ValueError, "敏感"):
            node.commit_files(self.r, {}, True)
        self.assertEqual(p.read_bytes(), sample)
        self.assertFalse(self.run_git(self.a, "diff", "--cached", "--name-only"))

    def test_previous_unpushed_blob_is_checked(self):
        base = self.run_git(self.a, "rev-parse", "HEAD")
        p = self.a / "base.md"
        p.write_bytes(b"z" * 9000 + b"-----BEGIN " + b"RSA PRIVATE KEY-----")
        self.run_git(self.a, "commit", "-am", "sample")
        p.write_bytes(b"safe")
        self.run_git(self.a, "commit", "-am", "clean")
        with self.assertRaisesRegex(ValueError, "敏感|受保护"):
            self.s.nodes[D].push(self.r, base, [])
        self.assertEqual(self.run_git(self.bare, "rev-parse", "main"), base)


class ChatGuards(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.d, self.l = root / D, root / L
        self.session = SimpleNamespace(
            nodes={D: fixture(self.d), L: fixture(self.l)}, note=lambda _: None, errors=[]
        )
        self.enterContext(patch.object(ch, "running", return_value=False))
        self.enterContext(patch.object(c, "history"))

    def scan(self):
        return plan.scan(self.session, ["chats"])

    def apply(self, snapshot):
        return plan.apply(self.session, snapshot, jobs(snapshot))

    def manual(self):
        return manual.scan(self.session, "chats", [])

    def execute(self, snapshot, choices):
        return manual.execute(
            self.session, snapshot, choices, False, threading.Event(), lambda _: None
        )

    def roots(self, *paths):
        config = {"laptoplocal": {"name": "Desktop", "rootPaths": list(map(str, paths))}}
        sql(
            self.l,
            ch.UI,
            "UPDATE settings SET value=? WHERE key=?",
            json.dumps(config),
            ch.PROJECTS,
        )

    def test_identical_log_but_different_turns(self):
        uid = seed(self.d)
        seed(self.l, uid, compressed=True)
        sql(self.l, ch.HISTORY, "UPDATE thread_turns SET turn_id='changed'")
        result = self.scan()
        self.assertFalse(jobs(result))
        self.assertIn("轮次", str(result["rows"]))
        manual_result = self.manual()
        self.assertNotIn(uid, manual_result["rows"])
        self.assertEqual(manual_result["skipped"], 1)
        self.assertIn("轮次", manual_result["skip_details"][0]["reason"])

    def test_old_shared_thread_recent_rename_is_metadata_only(self):
        uid = seed(self.d, age=OLD)
        seed(self.l, uid, age=OLD)
        rename(self.d, uid, "新名字", datetime.now(UTC).isoformat())
        result = self.scan()
        self.assertEqual(len(jobs(result)), 1)
        self.assertTrue(jobs(result)[0]["metadata_only"])
        with patch.object(self.session.nodes[D], "cx_export", side_effect=AssertionError):
            self.apply(result)
        self.assertEqual(sql(self.l, ch.STATE, "SELECT name FROM threads"), [("新名字",)])
        self.assertFalse(self.scan()["rows"])

    def test_moving_to_project_updates_local_cwd(self):
        uid = seed(self.d, project=True, age=500)
        seed(self.l, uid, age=900)
        dest = self.l / "work"
        dest.mkdir()
        self.roots(dest)
        self.apply(self.scan())
        self.assertEqual(sql(self.l, ch.STATE, "SELECT cwd FROM threads"), [(str(dest),)])

    def test_skipped_during_manual_verification_is_not_success(self):
        uid = seed(self.d)
        snapshot = self.manual()

        def disable(message):
            if "正在复查" in message:
                sql(self.l, ch.STATE, "UPDATE threads SET archived=1")

        self.session.note = disable
        with self.assertRaisesRegex(ValueError, "复查"):
            self.execute(snapshot, {uid: D})
        self.assertEqual(sql(self.l, ch.STATE, "SELECT archived FROM threads"), [(1,)])
        with patch.object(c, "STATE", self.session.nodes[c.SIDE].state):
            self.assertNotEqual(journal.runs()[0]["status"], "成功")

    def test_different_turn_ordinal_or_status_blocks_rename(self):
        uid = seed(self.d, lines=("one", "two"))
        seed(self.l, uid, lines=("one", "two"))
        rename(self.d, uid, "name")
        sql(self.d, ch.HISTORY, "UPDATE thread_turns SET rollout_ordinal=-1 WHERE turn_id='0'")
        self.assertFalse(jobs(self.scan()))
        self.assertEqual(self.manual()["skipped"], 1)
        sql(
            self.d,
            ch.HISTORY,
            "UPDATE thread_turns SET rollout_ordinal=0,status='failed' WHERE turn_id='0'",
        )
        self.assertFalse(jobs(self.scan()))
        self.assertEqual(self.manual()["skipped"], 1)

    def test_settings_tail_with_index_conflict_is_not_a_fork(self):
        uid = seed(self.d, age=400)
        seed(self.l, uid)
        setting(self.d)
        sql(self.l, ch.HISTORY, "UPDATE thread_turns SET turn_id='other'")
        self.assertFalse(jobs(self.scan()))
        self.assertEqual(self.manual()["skipped"], 1)

    def test_old_move_and_name_can_travel_in_opposite_directions(self):
        uid = seed(self.d, project=True, age=OLD)
        seed(self.l, uid, age=OLD)
        self.session.nodes[D].cx_record_projects({uid: ch.project_hash("")})
        rename(self.l, uid, "笔记本改名", datetime.now(UTC).isoformat())
        target = self.l / "here"
        target.mkdir()
        self.roots(target)
        result = self.scan()
        self.assertEqual(plan.receivers(jobs(result)), {D, L})
        self.assertTrue(jobs(result)[0]["metadata_only"])
        self.apply(result)
        self.assertEqual(sql(self.l, ch.STATE, "SELECT cwd FROM threads"), [(str(target),)])
        self.assertEqual(sql(self.d, ch.STATE, "SELECT name FROM threads"), [("笔记本改名",)])
        self.assertFalse(self.scan()["rows"])

    def test_old_unconfirmed_project_needs_a_choice_and_cannot_delete(self):
        uid = seed(self.d, age=OLD, project=True, lines=("one",))
        seed(self.l, uid, age=OLD, lines=("two",))
        result = self.scan()
        self.assertFalse(jobs(result))
        self.assertEqual(len(result["rows"][0]["choices"]), 2)
        snapshot = self.manual()
        self.assertTrue(snapshot["rows"][uid]["older_pair"])
        for action in (manual.BOTH, "keep_desktop", "drop_laptop"):
            with self.assertRaisesRegex(ValueError, "旧对话"):
                manual.validate(snapshot, {uid: action})
        with patch.object(self.session.nodes[D], "cx_export", side_effect=AssertionError):
            after = self.execute(snapshot, {uid: D})
        self.assertFalse(after["rows"])
        self.assertEqual(sql(self.l, ch.HISTORY, "SELECT item FROM thread_items"), [("two",)])
        self.assertEqual(
            sql(self.l, ch.STATE, "SELECT project_id FROM threads"), [("laptopserver",)]
        )
        self.assertFalse(self.scan()["rows"])

    def test_old_matching_or_unpaired_ids_do_not_read_chat_files(self):
        uid = seed(self.d, age=OLD)
        seed(self.l, uid, age=OLD, lines=("different",))
        orphan = seed(self.d, age=OLD)
        rename(self.d, orphan, "new", datetime.now(UTC).isoformat())
        for condition in ("archived=1", "agent_role='child'"):
            ignored = seed(self.d, age=OLD)
            seed(self.l, ignored, project=True, age=OLD)
            sql(self.l, ch.STATE, "UPDATE threads SET " + condition + " WHERE id=?", ignored)
        with patch.object(ch, "open_log", side_effect=AssertionError):
            self.assertFalse(self.scan()["rows"])
            self.assertFalse(manual.scan(self.session, "chats", [], include_equal=True)["rows"])

    def test_missing_or_ambiguous_project_target_keeps_previous_assignment(self):
        uid = seed(self.d, project=True, age=400)
        seed(self.l, uid, age=900)
        a, b = self.l / "a", self.l / "b"
        before = sql(self.l, ch.STATE, "SELECT cwd, project_id FROM threads")
        self.roots(a)
        with self.assertRaisesRegex(RuntimeError, "目录"):
            self.apply(self.scan())
        a.mkdir()
        b.mkdir()
        self.roots(a, b)
        with self.assertRaisesRegex(RuntimeError, "目录"):
            self.apply(self.scan())
        self.assertEqual(sql(self.l, ch.STATE, "SELECT cwd, project_id FROM threads"), before)
        self.assertEqual(ch.catalog(self.l, 0)["rows"][uid]["project"], "")

    def test_manual_body_replacement_and_move_use_receivers_folder(self):
        uid = seed(self.d, project=True, lines=("winner",))
        seed(self.l, uid, lines=("other",))
        dest = self.l / "new-project"
        dest.mkdir()
        self.roots(dest)
        self.execute(self.manual(), {uid: D})
        self.assertEqual(sql(self.l, ch.STATE, "SELECT cwd FROM threads"), [(str(dest),)])
        self.assertEqual(sql(self.l, ch.HISTORY, "SELECT item FROM thread_items"), [("winner",)])

    def test_move_out_uses_local_projectless_root(self):
        uid = seed(self.d, project=True)
        seed(self.l, uid)
        self.execute(self.manual(), {uid: L})
        cwd = Path(sql(self.d, ch.STATE, "SELECT cwd FROM threads")[0][0])
        self.assertTrue(cwd.is_dir())
        self.assertTrue(cwd.is_relative_to(self.d / "workspaces"))

    def test_turns_changed_after_probe_abort_inside_transaction(self):
        uid = seed(self.d, project=True, age=400)
        seed(self.l, uid)
        preview = self.scan()
        original = ch.connect_target

        def race(home):
            sql(home, ch.HISTORY, "UPDATE thread_turns SET turn_id='late'")
            return original(home)

        with patch.object(ch, "connect_target", side_effect=race):
            with self.assertRaisesRegex(RuntimeError, "轮次"):
                self.apply(preview)
        self.assertEqual(ch.catalog(self.l, 0)["rows"][uid]["project"], "")

    def test_late_local_cwd_change_blocks_move(self):
        uid = seed(self.d, project=True, age=400)
        seed(self.l, uid)
        preview = self.scan()
        sql(self.l, ch.STATE, "UPDATE threads SET cwd=?", str(self.l / "different"))
        with self.assertRaisesRegex(RuntimeError, "变化"):
            self.apply(preview)
        self.assertEqual(
            sql(self.l, ch.STATE, "SELECT cwd FROM threads"), [(str(self.l / "different"),)]
        )

    def test_both_vanish_during_copy_verification_is_not_success(self):
        uid = seed(self.d)
        snapshot = self.manual()

        def disappear(message):
            if "正在复查" in message:
                for h in (self.d, self.l):
                    sql(h, ch.STATE, "DELETE FROM threads WHERE id=?", uid)

        self.session.note = disappear
        with self.assertRaisesRegex(ValueError, "复查"):
            self.execute(snapshot, {uid: D})

    def test_a_skipped_unselected_thread_does_not_block_success(self):
        uid = seed(self.d)
        seed(self.l, age=2)
        result = self.execute(self.manual(), {uid: D})
        self.assertFalse(result["rows"])
        self.assertEqual(result["skipped"], 1)

    def test_archived_instead_of_removed_fails_verification(self):
        uid = seed(self.d)

        def archive(*args):
            sql(self.d, ch.STATE, "UPDATE threads SET archived=1 WHERE id=?", uid)

        with patch.object(self.session.nodes[D], "cx_remove_chat", side_effect=archive):
            with self.assertRaisesRegex(ValueError, "复查"):
                self.execute(self.manual(), {uid: manual.BOTH})

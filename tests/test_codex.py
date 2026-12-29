"""Synthetic Windows Codex stores. Never use the user's home or running app."""

import json
import sqlite3
import sys
import tempfile
import time
import unittest
import uuid
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import core as c
import cx_chats as chat
import cx_plan as plan
from cx_store import DBS, MEM, Store


def sql(home, name, query, *args):
    with closing(sqlite3.connect(home / name)) as db, db:
        return db.execute(query, args).fetchall()


def fixture(home):
    home.mkdir()
    # Keep projectless workspaces inside the disposable test profile.
    (home / "config.toml").write_text(
        "projectlessWorkspaceRoot = " + json.dumps(str(home / "workspaces")), encoding="utf8"
    )
    for name, version in ((chat.STATE, 64), (chat.HISTORY, 10)):
        sql(home, name, "CREATE TABLE _sqlx_migrations(version int,success int)")
        sql(home, name, "INSERT INTO _sqlx_migrations VALUES(?,1)", version)
    for table in (
        "projects(id text,name text)",
        "thread_spawn_edges(child_thread_id text)",
        "thread_dynamic_tools(thread_id text,position int)",
        """threads(id text PRIMARY KEY,rollout_path text,created_at int,updated_at int,updated_at_ms int,
                      source text,thread_source text,attached_thread_parent_id text,agent_role text,agent_path text,
                      archived int,archived_at int,history_mode text,name text,title text,project_id text,cwd text,
                      is_pinned int,thread_section_id text,section_position real,section_entered_at_ms int,
                      creator_user_id text,creator_account_id text)""",
    ):
        sql(home, chat.STATE, "CREATE TABLE " + table)
    sql(home, chat.STATE, "INSERT INTO projects VALUES(?,?)", home.name + "server", "Desktop")
    sql(
        home,
        chat.HISTORY,
        "CREATE TABLE thread_turns(thread_id text,turn_id text,rollout_ordinal int,status text)",
    )
    for t in chat.H_TABLES[1:]:
        sql(home, chat.HISTORY, "CREATE TABLE " + t + "(thread_id text,item text)")
    sql(
        home,
        chat.UI,
        "CREATE TABLE settings(scope text,key text,value text,PRIMARY KEY(scope,key))",
    )
    project = {home.name + "local": {"name": "Desktop", "rootPaths": [str(home)]}}
    sql(
        home,
        chat.UI,
        'INSERT INTO settings VALUES("global",?,?)',
        chat.PROJECTS,
        json.dumps(project),
    )
    state = home / "test-state"
    state.mkdir()
    return Store(home, state)


def seed(home, uid=None, project=False, lines=("hello",), compressed=False, age=900):
    uid = uid or str(uuid.uuid4())
    head = {"type": "session_meta", "payload": {"id": uid, "session_id": uid}}
    text = "\n".join(json.dumps(r, separators=(",", ":")) for r in (head, *lines)) + "\n"
    path = home / "sessions" / ("rollout-" + uid + ".jsonl")
    path.parent.mkdir(exist_ok=True)
    if compressed:
        Path(str(path) + ".zst").write_bytes(chat.zstd.compress(text.encode()))
    else:
        path.write_text(text, encoding="utf8", newline="")
    now = int(time.time()) - age
    sql(
        home,
        chat.STATE,
        """INSERT INTO threads(id,rollout_path,created_at,updated_at,updated_at_ms,source,
        archived,history_mode,title,project_id,cwd) VALUES(?,?,?,?,?,'vscode',0,'paginated','Test',?,?)""",
        uid,
        str(path),
        now,
        now,
        now * 1000,
        None if project else home.name + "server",
        str(home),
    )
    with closing(chat.ro(home, chat.UI)) as db:
        ui = chat.settings(db)
    k = chat.ASSIGN if project else chat.LOOSE
    if project:
        ui[k][uid] = {"projectKind": "local", "projectId": home.name + "local"}
    else:
        ui[k].append(uid)
    sql(home, chat.UI, "INSERT OR REPLACE INTO settings VALUES('global',?,?)", k, json.dumps(ui[k]))
    for i, v in enumerate(lines):
        sql(
            home, chat.HISTORY, "INSERT INTO thread_turns VALUES(?,?,?,'completed')", uid, str(i), i
        )
        sql(home, chat.HISTORY, "INSERT INTO thread_items VALUES(?,?)", uid, v)
    return uid


def jobs(p):
    return [j for r in p["rows"] if r["checked"] for js in r["choices"].values() for j in js]


class CodexTests(unittest.TestCase):
    def setUp(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.d = tmp / "desktop"
        self.l = tmp / "laptop"
        self.s = SimpleNamespace(
            nodes={"desktop": fixture(self.d), "laptop": fixture(self.l)},
            note=lambda _: None,
            errors=[],
        )
        self.enterContext(patch.object(c, "history"))
        self.enterContext(patch.object(chat, "running", return_value=False))

    def scan(self, *flags):
        return plan.scan(self.s, flags or ["chats"])

    def apply(self, p):
        return plan.apply(self.s, p, jobs(p))

    def assert_no_snapshots(self):
        for node in self.s.nodes.values():
            for folder in c.CODEX_BACKUP_DIRS:
                self.assertFalse((node.state / folder).exists())
            self.assertFalse(list(node.home.rglob(".twinsync-*")))

    def history_v11(self, home):
        sql(home, chat.HISTORY, "UPDATE _sqlx_migrations SET version=11")
        sql(home, chat.HISTORY, "DROP TABLE thread_history_projection_state")
        sql(
            home,
            chat.HISTORY,
            """CREATE TABLE thread_history_projection_state(
            thread_id TEXT PRIMARY KEY, next_rollout_byte_offset INTEGER NOT NULL,
            next_rollout_ordinal INTEGER NOT NULL, items_revision TEXT,
            items_revision_byte_offset INTEGER)""",
        )

    def test_agent_main_history_v11_roundtrip(self):
        import manual_sync

        for home in (self.d, self.l):
            self.history_v11(home)
        uid = seed(self.d, project=True, compressed=True)
        sql(self.d, chat.STATE, "UPDATE threads SET thread_source='agent_created_thread'")
        sql(
            self.d,
            chat.HISTORY,
            "INSERT INTO thread_history_projection_state VALUES(?,100,3,'revision-1',90)",
            uid,
        )
        manual, skipped = manual_sync.chat_rows(self.s)
        self.assertEqual((set(manual), skipped), ({uid}, 0))
        self.assertEqual(self.apply(self.scan()), 1)
        self.assertEqual(
            sql(self.l, chat.STATE, "SELECT id,thread_source,project_id FROM threads"),
            [(uid, "agent_created_thread", "laptopserver")],
        )
        query = "SELECT * FROM thread_history_projection_state"
        self.assertEqual(sql(self.l, chat.HISTORY, query), [(uid, 100, 3, "revision-1", 90)])
        self.assertFalse(jobs(self.scan()))

    def test_agent_main_only(self):
        active = seed(self.d)
        for field, value in (
            ("attached_thread_parent_id", active),
            ("agent_role", "worker"),
            ("agent_path", "/root/child"),
            ("archived", 1),
            ("archived_at", 10),
        ):
            child = seed(self.d)
            sql(self.d, chat.STATE, f"UPDATE threads SET {field}=? WHERE id=?", value, child)
        child = seed(self.d)
        sql(self.d, chat.STATE, "INSERT INTO thread_spawn_edges VALUES(?)", child)
        seed(self.d, age=15 * 86400)
        sql(self.d, chat.STATE, "UPDATE threads SET thread_source='agent_created_thread'")
        self.assertEqual([job["src_id"] for job in jobs(self.scan())], [active])
        sql(self.d, chat.STATE, "UPDATE threads SET thread_source='subagent' WHERE id=?", active)
        self.assertFalse(jobs(self.scan()))

    def test_incompatible_history_versions_stop_before_transfer(self):
        seed(self.d)
        self.history_v11(self.d)
        with self.assertRaisesRegex(ValueError, "数据库结构不一致"):
            self.scan()
        sql(self.l, chat.HISTORY, "UPDATE _sqlx_migrations SET version=11")
        with self.assertRaisesRegex(ValueError, "索引与版本不符"):
            self.scan()
        sql(self.l, chat.HISTORY, "UPDATE _sqlx_migrations SET version=12")
        with self.assertRaisesRegex(ValueError, "版本 12"):
            self.scan()
        self.assertEqual(sql(self.l, chat.STATE, "SELECT COUNT(*) FROM threads"), [(0,)])

    def test_sidebar_wins_and_ids_are_local(self):
        grouped = seed(self.d, project=True)
        loose = seed(self.l)
        self.assertEqual(self.apply(self.scan()), 2)
        self.assertEqual(
            sql(self.l, chat.STATE, "SELECT project_id,cwd FROM threads WHERE id=?", grouped),
            [("laptopserver", str(self.l))],
        )
        self.assertEqual(
            sql(self.d, chat.STATE, "SELECT project_id FROM threads WHERE id=?", loose), [(None,)]
        )
        with closing(chat.ro(self.l, chat.UI)) as db:
            ui = chat.settings(db)
            self.assertEqual(ui[chat.ASSIGN][grouped]["projectId"], "laptoplocal")
            self.assertIn(grouped, ui[chat.ORDER]["laptoplocal"]["threadIds"])
        with closing(chat.ro(self.d, chat.UI)) as db:
            self.assertIn(loose, chat.settings(db)[chat.LOOSE])
        self.assertEqual(self.scan()["rows"], [])
        self.assert_no_snapshots()

    def test_inactive_and_archived(self):
        seed(self.d, age=15 * 86400)
        sub = seed(self.d)
        sql(self.d, chat.STATE, "INSERT INTO thread_spawn_edges VALUES(?)", sub)
        archived = seed(self.l)
        seed(self.d, archived)
        sql(self.d, chat.STATE, "UPDATE threads SET archived=1 WHERE id=?", archived)
        active = seed(self.l)
        sql(
            self.l,
            chat.HISTORY,
            "UPDATE thread_turns SET status='inProgress' WHERE thread_id=?",
            active,
        )
        seed(self.l, age=1)
        p = self.scan()
        self.assertEqual(p["counts"], [0, 3])
        self.assertFalse(jobs(p))

    def test_missing_project(self):
        seed(self.d, project=True)
        sql(self.l, chat.UI, "DELETE FROM settings")
        self.assertFalse(jobs(self.scan()))

    def test_offline_guard_and_late_edit(self):
        uid = seed(self.d)
        p = self.scan()
        with (
            patch.object(chat, "running", return_value=True),
            self.assertRaisesRegex(ValueError, "退出"),
        ):
            self.apply(p)
        self.assert_no_snapshots()
        sql(self.d, chat.STATE, "UPDATE threads SET archived=1 WHERE id=?", uid)
        with self.assertRaisesRegex(RuntimeError, "归档"):
            self.apply(p)
        self.assertEqual(sql(self.l, chat.STATE, "SELECT id FROM threads"), [])

    def test_prefix_and_compression(self):
        uid = seed(self.d, lines=("first", "second"), age=500)
        seed(self.l, uid, lines=("first",), compressed=True)
        p = self.scan()
        self.assertGreater(jobs(p)[0]["offset"], 0)
        self.apply(p)
        self.assertEqual(self.scan()["rows"], [])
        self.assertEqual(len(sql(self.l, chat.HISTORY, "SELECT * FROM thread_items")), 2)
        self.assert_no_snapshots()

    def test_fork_newer_shorter_overwrites_one_id(self):
        uid = seed(self.l, project=True, lines=("new",), age=400)
        seed(self.d, uid, project=True, lines=("old", "old2"), age=900, compressed=True)
        sql(self.d, chat.STATE, "UPDATE threads SET is_pinned=1,name='local'")
        plan1 = self.scan()
        self.assertEqual(len(jobs(plan1)), 1)
        job = jobs(plan1)[0]
        self.assertEqual((job["side"], job["src_id"], job["dest_id"]), ("laptop", uid, uid))
        self.assertTrue(job["fork"])
        self.assertEqual(self.apply(plan1), 1)
        self.assertFalse(self.scan()["rows"])
        for h in (self.d, self.l):
            self.assertEqual(sql(h, chat.STATE, "SELECT id FROM threads"), [(uid,)])
            self.assertEqual(sql(h, chat.HISTORY, "SELECT item FROM thread_items"), [("new",)])
        self.assertEqual(
            sql(self.d, chat.STATE, "SELECT name,is_pinned,cwd FROM threads"),
            [("local", 1, str(self.d))],
        )
        self.assertTrue(list((self.d / "sessions").rglob("*.zst")))
        self.assert_no_snapshots()

    def test_fork_uses_milliseconds_and_skips_ties(self):
        uid = seed(self.d, lines=("D",))
        seed(self.l, uid, lines=("L",))
        stamp = int(time.time()) - 600
        for h in (self.d, self.l):
            sql(
                h,
                chat.STATE,
                "UPDATE threads SET updated_at=?,updated_at_ms=?",
                stamp,
                stamp * 1000,
            )
        self.assertFalse(jobs(self.scan()))
        sql(self.d, chat.STATE, "UPDATE threads SET updated_at_ms=updated_at_ms+1")
        sql(self.l, chat.HISTORY, "UPDATE thread_turns SET turn_id='other'")
        p = self.scan()
        self.assertEqual([j["side"] for j in jobs(p)], ["desktop"])
        self.apply(p)
        self.assertFalse(self.scan()["rows"])
        self.assertEqual(sql(self.l, chat.HISTORY, "SELECT item FROM thread_items"), [("D",)])

    def test_fork_refuses_stale_target_then_follows_newer_project(self):
        uid = seed(self.d, lines=("new",), age=500)
        seed(self.l, uid, lines=("old",), age=900)
        p = self.scan()
        sql(self.l, chat.STATE, "UPDATE threads SET updated_at_ms=updated_at_ms+1")
        with self.assertRaises(RuntimeError):
            self.apply(p)
        self.assertEqual(sql(self.l, chat.HISTORY, "SELECT item FROM thread_items"), [("old",)])
        self.assertFalse(self.s.nodes["desktop"].cx_projects())
        sql(self.l, chat.UI, "DELETE FROM settings WHERE key=?", chat.LOOSE)
        p = self.scan()
        self.assertEqual(jobs(p)[0]["project"], "")
        self.apply(p)
        self.assertFalse(self.scan()["rows"])
        self.assertEqual(sql(self.l, chat.STATE, "SELECT project_id FROM threads"), [(None,)])

    def move(self, home, uid, into):
        # Match a sidebar-only edit: no new turn or timestamp, no change to threads.project_id.
        with closing(chat.connect_target(home)) as db, db:
            chat.assign_project(
                db, chat.settings(db, "sidebar."), uid, home.name + "local" if into else None
            )

    def test_either_recent_and_shorter_prefix_wins(self):
        uid = seed(self.l, lines=("hello",), age=400, project=True)
        seed(self.d, uid, lines=("hello", "older"), age=18 * 86400, compressed=True)
        stale = seed(self.d, age=20 * 86400)
        seed(self.l, stale, lines=("different",), age=16 * 86400)
        p = self.scan()
        self.assertEqual(p["counts"], [0, 1])
        self.assertEqual([j["dest_id"] for j in jobs(p)], [uid])
        self.assertEqual(jobs(p)[0]["side"], "laptop")
        self.assertTrue(jobs(p)[0]["fork"])
        self.apply(p)
        self.assertEqual(
            sql(self.d, chat.STATE, "SELECT project_id FROM threads WHERE id=?", uid),
            [("desktopserver",)],
        )
        self.assertEqual(
            sql(self.d, chat.HISTORY, "SELECT item FROM thread_items WHERE thread_id=?", uid),
            [("hello",)],
        )
        self.assertEqual(self.scan()["rows"], [])
        self.assert_no_snapshots()

    def test_old_peer_prefix_and_archived_or_spawned_peers(self):
        uid = seed(self.d, lines=("a", "b"), age=14 * 86400 - 600)
        seed(self.l, uid, lines=("a",), age=16 * 86400)
        for mode in ("archived", "child"):
            other = seed(self.d)
            seed(self.l, other, age=21 * 86400)
            if mode == "archived":
                sql(self.l, chat.STATE, "UPDATE threads SET archived=1 WHERE id=?", other)
            else:
                sql(self.l, chat.STATE, "INSERT INTO thread_spawn_edges VALUES(?)", other)
        p = self.scan()
        self.assertEqual(len(p["rows"]), 1)
        self.assertGreater(jobs(p)[0]["offset"], 0)
        self.apply(p)
        self.assertEqual(self.scan()["rows"], [])

    def test_sidebar_only_moves_both_ways_without_replacing_history(self):
        uid = seed(self.d)
        self.apply(self.scan())
        files = [next((h / "sessions").rglob("*.jsonl")) for h in (self.d, self.l)]
        before = [(f.stat().st_mtime_ns, f.read_bytes()) for f in files]
        self.move(self.l, uid, True)
        sql(
            self.l,
            chat.STATE,
            "UPDATE threads SET updated_at=updated_at-1500000,updated_at_ms=updated_at_ms-1500000000",
        )
        first = self.scan()
        self.assertEqual(jobs(first)[0]["side"], "laptop")
        self.assertTrue(jobs(first)[0]["project_only"])
        with patch.object(self.s.nodes["laptop"], "cx_export", side_effect=AssertionError):
            self.apply(first)
        self.assertEqual(self.scan()["rows"], [])
        self.assertEqual(
            sql(self.d, chat.STATE, "SELECT project_id FROM threads"), [("desktopserver",)]
        )
        with closing(chat.ro(self.d, chat.UI)) as db:
            ui = chat.settings(db)
            self.assertEqual(ui[chat.ASSIGN][uid]["projectId"], "desktoplocal")
            self.assertIn(uid, ui[chat.ORDER]["desktoplocal"]["threadIds"])
            self.assertNotIn(uid, ui[chat.LOOSE])
        self.move(self.d, uid, False)
        second = self.scan()
        self.assertEqual(jobs(second)[0]["side"], "desktop")
        self.apply(second)
        self.assertEqual(self.scan()["rows"], [])
        with closing(chat.ro(self.l, chat.UI)) as db:
            ui = chat.settings(db)
            self.assertIn(uid, ui[chat.LOOSE])
            self.assertNotIn(uid, ui[chat.ASSIGN])
            self.assertNotIn(uid, ui[chat.ORDER]["laptoplocal"]["threadIds"])
        self.assertEqual(before, [(f.stat().st_mtime_ns, f.read_bytes()) for f in files])
        self.assert_no_snapshots()

    def test_newer_content_and_opposite_project_move(self):
        uid = seed(self.d, lines=("new",), age=600)
        seed(self.l, uid, lines=("old",), age=900)
        self.s.nodes["desktop"].cx_record_projects({uid: chat.project_hash("")})
        self.move(self.l, uid, True)
        p = self.scan()
        self.assertEqual(plan.receivers(jobs(p)), {"desktop", "laptop"})
        self.assertEqual(jobs(p)[0]["side"], "desktop")
        self.assertTrue(jobs(p)[0]["reproject_source"])
        self.apply(p)
        self.assertEqual(self.scan()["rows"], [])
        for h in (self.d, self.l):
            self.assertEqual(
                sql(h, chat.STATE, "SELECT project_id FROM threads"), [(h.name + "server",)]
            )
            self.assertEqual(sql(h, chat.HISTORY, "SELECT item FROM thread_items"), [("new",)])
        self.assert_no_snapshots()

    def test_project_only_rollback_and_late_move(self):
        uid = seed(self.d, project=True, age=500)
        seed(self.l, uid, age=900)
        sql(self.l, chat.STATE, "UPDATE threads SET project_id=NULL")
        p = self.scan()
        with (
            patch.object(chat, "assign_project", side_effect=ValueError("changed")),
            self.assertRaises(RuntimeError),
        ):
            self.apply(p)
        self.assertEqual(sql(self.l, chat.STATE, "SELECT project_id FROM threads"), [(None,)])
        self.assertEqual(len(jobs(self.scan())), 1)
        self.move(self.l, uid, True)
        with self.assertRaises(RuntimeError):
            self.apply(p)
        self.assertEqual(self.scan()["rows"], [])

    def test_equal_timestamp_move_follows_initiating_device(self):
        uid = seed(self.d, project=True)
        seed(self.l, uid)
        stamp = int(time.time()) - 500
        for h in (self.d, self.l):
            sql(
                h,
                chat.STATE,
                "UPDATE threads SET updated_at=?, updated_at_ms=?",
                stamp,
                stamp * 1000,
            )
        for side in ("desktop", "laptop"):
            with patch.object(c, "SIDE", side):
                self.assertEqual(jobs(self.scan())[0]["side"], side)
        self.assertEqual(self.s.nodes["desktop"].cx_projects(), {})

    def test_fork_legacy_copies_stay_local(self):
        uid = seed(self.d, lines=("D",), age=700)
        seed(self.l, uid, lines=("L",), age=400)
        seed(self.d, plan.twin_id(uid, "laptop"), lines=("legacy",))
        seed(self.l, plan.twin_id(uid, "desktop"), lines=("legacy",))
        p = self.scan()
        self.assertEqual([j["dest_id"] for j in jobs(p)], [uid])
        self.apply(p)
        self.assertFalse(self.scan()["rows"])
        for home in (self.d, self.l):
            self.assertEqual(len(sql(home, chat.STATE, "SELECT id FROM threads")), 2)

    def test_fork_import_failure_keeps_original(self):
        uid = seed(self.d, lines=("new",), age=300)
        seed(self.l, uid, lines=("old",), age=900)
        page = self.scan()
        path = next((self.l / "sessions").glob("*.jsonl"))
        original = path.read_bytes()
        sql(
            self.l,
            chat.HISTORY,
            "CREATE TRIGGER fail BEFORE INSERT ON thread_items "
            "BEGIN SELECT RAISE(ABORT,'test'); END",
        )
        with self.assertRaises(RuntimeError):
            self.apply(page)
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(sql(self.l, chat.HISTORY, "SELECT item FROM thread_items"), [("old",)])

    def test_skill_allowlist_applies_on_scan_and_receive(self):
        for key in ("one", "two"):
            source = self.d / "skills" / key
            source.mkdir(parents=True)
            (source / "SKILL.md").write_text("test")
        cfg = self.s.nodes["laptop"].state / "codex-skill-allowlist.json"
        cfg.write_text('["one"]')
        page = self.scan("skills")
        self.assertEqual([row["title"] for row in page["rows"]], ["one"])
        cfg.write_text("[]")
        with self.assertRaisesRegex(RuntimeError, "技能"):
            self.apply(page)
        self.assertFalse((self.l / "skills").exists())
        self.assertFalse(jobs(self.scan("skills")))
        cfg.write_text('["one"]')
        self.assertEqual(self.apply(self.scan("skills")), 1)
        self.assertTrue((self.l / "skills/one/SKILL.md").exists())
        self.assertFalse((self.l / "skills/two").exists())

    def test_failed_insert_rolls_back(self):
        seed(self.d)
        sql(
            self.l,
            chat.HISTORY,
            "CREATE TRIGGER fail BEFORE INSERT ON thread_items BEGIN SELECT RAISE(ABORT,'test'); END",
        )
        with self.assertRaisesRegex(RuntimeError, "test"):
            self.apply(self.scan())
        self.assertFalse(sql(self.l, chat.STATE, "SELECT id FROM threads"))
        self.assertFalse(list((self.l / "sessions").rglob("*.jsonl")))
        self.assert_no_snapshots()

    def test_preferences(self):
        for h in (self.d, self.l):
            (h / "AGENTS.md").write_text(h.name)
        skill = self.d / "skills" / "sample"
        skill.mkdir(parents=True)
        for name in ("SKILL.md", "auth.json", ".env", "config.toml"):
            (skill / name).write_text("demo")
        note = Path("memories_v2/extensions/ad_hoc/notes/test.md")
        (self.l / note).parent.mkdir(parents=True)
        (self.l / note).write_text("one")
        flags = ("skills", "rules", "notes")
        p = self.scan(*flags)
        rule = next(r for r in p["rows"] if r["kind"] == "规则")
        self.assertEqual(len(rule["choices"]), 2)
        self.assertFalse(rule["checked"])
        self.assertEqual(self.apply(p), 2)
        self.assertEqual((self.d / note).read_text(), "one")
        self.assertEqual([f.name for f in (self.l / "skills" / "sample").iterdir()], ["SKILL.md"])
        (self.d / note).write_text("two")
        self.apply(self.scan(*flags))
        self.assertEqual((self.l / note).read_text(), "two")
        (self.l / note).unlink()
        self.assertFalse(jobs(self.scan(*flags)))

    def test_memory_opt_in(self):
        for h in (self.d, self.l):
            for m, db in zip(MEM, DBS):
                (h / m).mkdir()
                (h / m / "memo.md").write_text(h.name)
                sql(h, db, "CREATE TABLE stage1_outputs(id text)")
                sql(h, db, "INSERT INTO stage1_outputs VALUES(?)", h.name)
        p = plan.scan(self.s, ["notes"], "desktop")
        self.assertFalse(jobs(p))
        self.assertEqual(plan.apply(self.s, p, next(iter(p["rows"][0]["choices"].values()))), 1)
        self.assertEqual(sql(self.l, DBS[0], "SELECT * FROM stage1_outputs"), [("desktop",)])
        self.assertEqual((self.l / MEM[1] / "memo.md").read_text(), "desktop")
        self.assert_no_snapshots()
        self.assertEqual(plan.scan(self.s, ["notes"], "desktop")["rows"], [])

    def test_rules_rollback_on_late_failure(self):
        import io
        import zipfile

        dst = self.s.nodes["laptop"]
        items = {}
        skill = "skills/test/SKILL.md"
        with zipfile.ZipFile(io.BytesIO(), "w") as archive:
            for key in ("AGENTS.md", skill):
                target = dst.home / key
                target.parent.mkdir(exist_ok=True, parents=True)
                target.write_bytes(b"before")
                old = c.hashfile(target)
                target.write_bytes(b"after")
                items[key] = [c.hashfile(target), old]
                target.write_bytes(b"before")
                archive.writestr(key, b"after")
            rename = Path.rename

            def fail_second(path, target):
                if target == dst.home / skill and path.name == "new":
                    raise PermissionError("busy")
                return rename(path, target)

            with patch.object(Path, "rename", fail_second), self.assertRaises(PermissionError):
                dst.import_files(items, archive)
            for key in items:
                self.assertEqual((dst.home / key).read_bytes(), b"before")
            self.assert_no_snapshots()
            dst.import_files(items, archive)
            for key in items:
                self.assertEqual((dst.home / key).read_bytes(), b"after")
            self.assert_no_snapshots()

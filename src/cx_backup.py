"""Local Codex snapshots. These actions are deliberately absent from the peer RPC."""

import ctypes
import hashlib
import json
import msvcrt
import os
import shutil
import stat
import tempfile
import time
import zipfile
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path

import core as c
import cx_chats as ch
import cx_store as cs
from cx_chats import ensure

INDEX = "restore.json"
DATABASES = (ch.STATE, ch.HISTORY, ch.UI)


def atomic_json(file, data):
    with tempfile.NamedTemporaryFile("w", dir=file.parent, delete=False, encoding="utf8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(f.name, file)


@contextmanager
def guard(state):
    # Coordinate with the worker without triggering unrelated desktop maintenance.
    with c.path(state, "sync.lock").open("a+b") as lock:
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise RuntimeError("同步任务正在运行，请稍后再试。") from None
        yield


def tree(folder):
    def fail(error):
        raise error

    for root, dirs, files in os.walk(folder, onerror=fail):
        for name in (*dirs, *files):
            p = Path(root) / name
            st = p.lstat()
            ensure(
                not st.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT,
                "备份含链接或云占位文件",
            )
            if not stat.S_ISDIR(st.st_mode):
                ensure(st.st_nlink == 1, "备份含硬链接")
                yield p


def disk_size(p):
    n = p.stat().st_size
    if not p.stat().st_file_attributes & stat.FILE_ATTRIBUTE_COMPRESSED:
        return n
    high = ctypes.c_ulong()
    low = ctypes.windll.kernel32.GetCompressedFileSizeW(str(p), ctypes.byref(high)) & 0xFFFFFFFF
    return high.value * 2**32 + low if low != 0xFFFFFFFF else n


def locate(state, kind, name):
    created = c.backup_created_ns(name)
    ensure(kind in c.CODEX_BACKUP_DIRS and created, "备份名称无效")
    ensure(created >= time.time_ns() - c.CODEX_BACKUP_DAYS * 86400 * 10**9, "备份已过期，请刷新")
    folder = c.path(state, kind + "/" + name)
    ensure(folder.is_dir(), "备份已移动，请刷新")
    return folder


def legacy(folder):
    data = dict(files={}, chats={}, memory=None, legacy=True)
    prefs = c.path(folder, "preferences")
    if prefs.exists():
        for p in tree(prefs):
            k = p.relative_to(prefs).as_posix()
            cs.filetype(k)
            data["files"][k] = [None, None]
    log = c.path(folder, "threads.jsonl")
    if log.exists():
        for line in log.read_text(encoding="utf8").splitlines():
            item = json.loads(line)
            if item["had_original"]:
                data["chats"][item["id"]] = [None, None]
    if c.path(folder, "memory-before").is_dir():
        data["memory"] = [None, None]
    return data


def index(folder):
    path = c.path(folder, INDEX)
    if not path.exists():
        return legacy(folder)
    data = json.loads(path.read_text(encoding="utf8"))
    ensure(data["version"] == 1 and not data.get("legacy"), "不支持的备份版本")
    return data


def summary(data):
    parts = []
    if data["chats"]:
        parts.append(f"聊天 {len(data['chats'])} 条")
    counts = {}
    for k in data["files"]:
        label = cs.filetype(k)
        counts[label] = counts.get(label, 0) + 1
    parts.extend(f"{k} {n} 份" for k, n in counts.items())
    if data["memory"]:
        parts.append("完整记忆")
    return "  ·  ".join(parts) or "没有可恢复的原件"


def inventory(state):
    with guard(state):
        issues = c.prune_codex_backups(state)
        batches = []
        for kind in c.CODEX_BACKUP_DIRS:
            base = c.path(state, kind)
            if not base.exists():
                continue
            for f in sorted(base.iterdir(), reverse=True):
                if not c.backup_created_ns(f.name):
                    continue
                try:
                    folder = locate(state, kind, f.name)
                    total = sum(disk_size(p) for p in tree(folder))
                    info = index(folder)
                    label = (
                        "旧版" if info.get("legacy") else "恢复前" if info.get("undo") else "同步前"
                    )
                    batches.append(
                        (
                            kind,
                            f.name,
                            total,
                            label,
                            summary(info),
                            bool(info["chats"] or info["files"] or info["memory"]),
                        )
                    )
                except (OSError, ValueError, KeyError, TypeError) as exc:
                    issues.append(f.name + " · " + str(exc))
        batches.sort(key=lambda row: row[1], reverse=True)
        return batches, issues


def initialize(root, undo=False):
    atomic_json(root / INDEX, dict(version=1, chats={}, files={}, memory=None, undo=undo))


def record(root, group, pairs):
    data = index(root)
    if group == "memory":
        data[group] = pairs
    else:
        data[group].update(pairs)
    atomic_json(root / INDEX, data)


def digest(obj):
    return hashlib.sha256(
        json.dumps(obj, sort_keys=True, default=lambda b: b.hex()).encode()
    ).hexdigest()


def chat_snapshot(home, uid, backup=None):
    ensure(ch.valid_id(uid), "聊天编号无效")
    base = backup or home
    rows = ch.data_rows(base, uid)
    ensure(
        len(rows["threads"]) == 1 and rows["thread_items"] and rows["thread_turns"], "聊天索引缺失"
    )
    head = rows["threads"][0]
    ensure(ch.eligible(head, 0) and head["history_mode"] == "paginated", "对话已归档或格式变化")
    with (
        closing(ch.ro(base, ch.STATE)) as db,
        closing(ch.ro(base, ch.UI)) as sidebar,
        closing(ch.ro(base, ch.HISTORY)) as hist,
    ):
        schema = ch.compatible(db, hist)
        ui = ch.settings(sidebar)
        project = ch.membership(head, ui, ch.projects(db, ui))
        owner = ch.identity(head["creator_user_id"], head["creator_account_id"])
        ensure(not owner or ch.latest_owner(db) == owner, "账号已变化")
    # Backup DB rows point to original absolute paths. Resolve only inside this installation.
    path = ch.clean_path(head["rollout_path"])
    ensure(path.is_relative_to(home / "sessions"), "聊天路径不匹配")
    rel = path.relative_to(home)
    file = ch.file_for(base, dict(head, rollout_path=str(base / rel)))
    ensure(file.stat().st_nlink == 1, "聊天文件含硬链接")
    with ch.open_log(file) as log:
        meta = json.loads(log.readline(4 * 1024 * 1024))["payload"]
        ensure(
            meta["id"] == uid and not meta.get("history_base"), "聊天文件与索引不符或依赖其他对话"
        )
    turns = rows["thread_turns"]
    ensure(
        max(turns, key=lambda t: t["rollout_ordinal"])["status"]
        in ("completed", "interrupted", "failed"),
        "对话尚未结束",
    )
    stamp = digest(
        [
            schema,
            project,
            {t: sorted(map(digest, entries)) for t, entries in rows.items()},
            c.hashfile(file),
        ]
    )
    return stamp, file, rows, project


def preview(store, kind, name):
    with guard(store.state):
        return prepare(store, kind, name)


def prepare(store, kind, name):
    ch.require_idle()
    root = locate(store.state, kind, name)
    # Check the entire tree including WAL/SHM sidecars before SQLite opens files.
    for _ in tree(root):
        pass
    data = index(root)
    home = store.home
    if data["chats"]:
        for key in DATABASES:
            with closing(ch.ro(root, key)) as db:
                ensure(db.execute("PRAGMA quick_check").fetchone()[0] == "ok", "聊天备份数据库损坏")
    plan = dict(
        kind=kind,
        name=name,
        legacy=data.get("legacy", False),
        files={},
        chats={},
        memory=None,
        skip=[],
        details=[],
    )

    def include(pair, before, after, title):
        if not plan["legacy"]:
            ensure(pair[0] == before, "备份校验失败 · " + title)
        if before == after:
            return False
        if not plan["legacy"] and pair[1] != after:
            plan["skip"].append(title + " 已变化")
            return False
        plan["details"].append(title)
        return True

    for k, pair in data["files"].items():
        before = c.hashfile(cs.safe(c.path(root, "preferences"), k))
        after = cs.digest_file(cs.safe(home, k))
        if include(pair, before, after, k):
            plan["files"][k] = [before, after]
    for uid, pair in data["chats"].items():
        before, old, rows, project = chat_snapshot(home, uid, root)
        title = rows["threads"][0]["name"] or rows["threads"][0]["title"] or uid
        try:
            after, current, live, present = chat_snapshot(home, uid)
            a, b = rows["threads"][0], live["threads"][0]
            ensure(
                old.relative_to(root) == current.relative_to(home) and project == present,
                "路径或项目改变",
            )
            ensure(
                all(a[k] == b[k] for k in ("creator_user_id", "creator_account_id")),
                "账号或项目变化",
            )
        except (ValueError, OSError) as exc:
            plan["skip"].append(title + " · " + str(exc))
            continue
        if include(pair, before, after, "聊天 · " + title):
            plan["chats"][uid] = [before, after]
    if data["memory"]:
        memory = c.path(root, "memory-before")
        before = cs.memory_manifest(memory)
        after = cs.memory_manifest(home)
        if include(data["memory"], digest(before), digest(after), "完整记忆（两版目录和数据库）"):
            plan["memory"] = [before, after]
    return plan


def restore_chats(home, root, undo, pairs):
    # Back up the present indexes first. Replace only the affected thread rows,
    # leaving unrelated history, project order, sidebar and settings untouched.
    for name in DATABASES:
        cs.save_sqlite(home, name, undo / name)
    stage = {}
    with ExitStack() as stack:
        for uid, (before, after) in pairs.items():
            original, source, rows, _ = chat_snapshot(home, uid, root)
            live, target, _, _ = chat_snapshot(home, uid)
            ensure((original, live) == (before, after), "聊天已改变，请重新选择")
            saved = c.path(undo, target.relative_to(home).as_posix())
            saved.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(target, saved)
            ensure(chat_snapshot(home, uid, undo)[0] == after, "恢复前聊天备份校验失败")
            # Each rollout must inherit from its own sessions/year/month/day directory.
            staged = stack.enter_context(c.staging_dir(target.parent)) / "new"
            shutil.copy2(source, staged)
            ensure(
                c.hashfile(staged) == c.hashfile(source)
                and chat_snapshot(home, uid, root)[0] == before,
                "原始备份已改变",
            )
            stage[uid] = (rows, target, staged)
        record(undo, "chats", {uid: pair[::-1] for uid, pair in pairs.items()})
        ch.require_idle()
        with closing(ch.connect_target(home)) as db:
            db.execute("BEGIN IMMEDIATE")
            swapped = []
            try:
                for uid, (rows, target, staged) in stage.items():
                    ensure(chat_snapshot(home, uid)[0] == pairs[uid][1], "聊天已变化")
                    head = rows["threads"][0]
                    if head["project_id"]:
                        ensure(
                            db.execute(
                                "SELECT 1 FROM projects WHERE id=?", (head["project_id"],)
                            ).fetchone(),
                            "原项目已移除",
                        )
                    columns = [
                        r[1] for r in db.execute("PRAGMA table_info(threads)") if r[1] != "id"
                    ]
                    ensure(set(columns) == set(head) - {"id"}, "聊天索引版本不匹配")
                    cols = ",".join('"' + k.replace('"', '""') + '"=?' for k in columns)
                    db.execute(
                        "UPDATE threads SET " + cols + " WHERE id=?",
                        [head[k] for k in columns] + [uid],
                    )
                    for t in reversed(ch.TABLES[1:]):
                        prefix = "history." if t in ch.H_TABLES else "main."
                        db.execute("DELETE FROM " + prefix + t + " WHERE thread_id=?", (uid,))
                    for t in ch.TABLES[1:]:
                        for row in rows[t]:
                            ch.add_row(db, t, row)
                ch.require_idle()
                for uid, (_, target, staged) in stage.items():
                    previous = staged.with_name("old")
                    ensure(
                        c.hashfile(target) == c.hashfile(undo / target.relative_to(home)),
                        "聊天文件发生变化",
                    )
                    os.replace(target, previous)
                    swapped.append((previous, target))
                    staged.rename(target)
                db.commit()
            except BaseException:
                db.rollback()
                for previous, target in reversed(swapped):
                    os.replace(previous, target)
                raise


def restore(store, plan):
    home = store.home
    with guard(store.state):
        ensure(prepare(store, plan["kind"], plan["name"]) == plan, "预览后内容有变化，请重新选择")
        ensure(plan["details"], "没有可以恢复的项目")
        root = locate(store.state, plan["kind"], plan["name"])
        dest = cs.Store(home, store.state)
        undo = dest.save_dir(undo=True)
        try:
            if plan["chats"]:
                restore_chats(home, root, undo, plan["chats"])
            if plan["files"]:
                files = plan["files"]
                with tempfile.TemporaryFile(dir=store.state) as stream:
                    with zipfile.ZipFile(stream, "w") as z:
                        for k in files:
                            z.write(cs.safe(c.path(root, "preferences"), k), k)
                    ch.require_idle()
                    with zipfile.ZipFile(stream) as z:
                        dest.import_files(files, z)
                    record(undo, "files", {k: pair[::-1] for k, pair in files.items() if pair[1]})
            if plan["memory"]:
                before, after = plan["memory"]
                with tempfile.TemporaryDirectory(dir=store.state) as tmp:
                    with zipfile.ZipFile(Path(tmp) / "restore.zip", "w") as z:
                        cs.export_memory(c.path(root, "memory-before"), z, before, Path(tmp))
                    with zipfile.ZipFile(Path(tmp) / "restore.zip") as z:
                        cs.import_memory(home, dict(src=before, dst=after), z, undo)
                    record(undo, "memory", [digest(after), digest(before)])
        except Exception as exc:
            raise RuntimeError(
                f"恢复中断，部分项目可能已恢复。请检查恢复前备份 {undo.name}。{exc}"
            ) from exc
        return undo.name

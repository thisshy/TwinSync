"""Narrow per-device operations exposed to the other TwinSync peer."""

import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import tempfile
import zipfile
from contextlib import ExitStack, closing
from pathlib import Path

import core as c
import cx_chats as ch
import cx_transfer
import retention as retain
from cx_chats import ensure

MEM = ("memories", "memories_v2")
DBS = tuple(k + "_1.sqlite" for k in MEM)
RULE = "AGENTS.md"
SPECIAL = {
    "auth.json",
    "config.toml",
    "credentials",
    "credentials.json",
    "tokens.json",
    "secrets.json",
    "auth.db",
    ".npmrc",
    ".netrc",
}


def skip_name(n):
    return (
        c.skip(n)
        or n.lower() in SPECIAL
        or n.startswith(".system")
        or c.SECRET.match(n)
        or n.lower().endswith(
            (".pfx", ".p12", ".crt", ".sqlite", ".sqlite-wal", ".sqlite-shm", ".db", ".cookie")
        )
    )


def files(root):
    if not root.is_dir():
        return
    for folder, dirs, items in os.walk(root):

        def allowed(n):
            return (
                not skip_name(n)
                and not (Path(folder) / n).lstat().st_file_attributes
                & stat.FILE_ATTRIBUTE_REPARSE_POINT
            )

        dirs[:] = [n for n in dirs if allowed(n)]
        for n in items:
            if allowed(n):
                yield Path(folder) / n


def filetype(key):
    if key == RULE:
        return "规则"
    parts = key.split("/")
    ensure(not any(skip_name(n) for n in parts), "不允许传输的文件")
    if len(parts) >= 3 and parts[0] == "skills" and not parts[1].startswith("."):
        return "技能"
    if (
        len(parts) == 5
        and parts[0] in MEM
        and parts[1:4] == ["extensions", "ad_hoc", "notes"]
        and parts[-1].endswith(".md")
    ):
        return "记忆笔记"
    raise ValueError("文件超出 Codex 同步范围")


def safe(home, key):
    filetype(key)
    p = c.path(home, key)
    ensure(
        p.is_relative_to(home) and (not p.exists() or p.is_file() and p.stat().st_nlink == 1),
        "文件路径不安全",
    )
    return p


def enumerate_files(home, flags):
    if "rules" in flags and c.path(home, RULE).is_file():
        yield RULE
    if "skills" in flags:
        root = c.path(home, "skills")
        if root.is_dir():
            for d in root.iterdir():
                if (
                    d.name.startswith(".")
                    or skip_name(d.name)
                    or d.is_symlink()
                    or d.is_junction()
                    or not d.is_dir()
                ):
                    continue
                if not (d / "SKILL.md").is_file():
                    continue
                for f in files(d):
                    yield f.relative_to(home).as_posix()
    if "notes" in flags:
        for m in MEM:
            folder = c.path(home, m + "/extensions/ad_hoc/notes")
            for f in folder.glob("*.md"):
                if f.is_file() and not skip_name(f.name) and not f.is_symlink():
                    yield f.relative_to(home).as_posix()


def digest_file(p):
    if not p.exists():
        return None
    return c.hashfile(p)


def skill_allowlist(state):
    path = c.path(state, "codex-skill-allowlist.json")
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    ensure(
        isinstance(data, list) and all(isinstance(name, str) and name for name in data),
        "本机技能同步名单格式有误",
    )
    return [name.casefold() for name in data]


def skill_allowed(key, allowed):
    return (
        allowed is None or not key.startswith("skills/") or key.split("/")[1].casefold() in allowed
    )


def check_skills(state, items):
    if any(key.startswith("skills/") for key in items):
        allowed = skill_allowlist(state)
        ensure(
            all(skill_allowed(key, allowed) for key in items), "技能不在本机同步名单中，请重新扫描"
        )


def rules_inventory(home, flags):
    return {k: digest_file(safe(home, k)) for k in enumerate_files(home, flags)}


def memory_hash(conn):
    # SQLite backup rewrites header counters, the schema cookie and writer version.
    raw = conn.serialize()
    return hashlib.sha256(raw[:24] + raw[28:40] + raw[44:92] + raw[100:]).hexdigest()


def memory_manifest(home):
    items = {}
    for name in MEM:
        root = c.path(home, name)
        ensure(root.is_dir(), "本机没有完整的双版本记忆目录")
        for f in files(root):
            items[f.relative_to(home).as_posix()] = c.hashfile(f)
    for name in DBS:
        with closing(ch.ro(home, name)) as conn:
            ensure(conn.execute("PRAGMA quick_check").fetchone()[0] == "ok", "记忆库损坏")
            items[name] = memory_hash(conn)
    return items


def export_memory(home, z, expected, folder):
    ch.require_idle()
    ensure(memory_manifest(home) == expected, "记忆已变化，请重新扫描")
    for k in expected:
        if k in DBS:
            save_sqlite(home, k, folder / k)
            z.write(folder / k, k)
        else:
            z.write(c.path(home, k), k)
    ensure(memory_manifest(home) == expected, "生成快照时记忆发生变化")


def import_memory(home, job, z):
    ch.require_idle()
    expected = job["src"]
    ensure(memory_manifest(home) == job["dst"], "接收端记忆已发生变化")
    ensure(set(z.namelist()) == set(expected) and all(n in expected for n in DBS), "无效记忆快照")
    with c.staging_dir(home) as staging:
        for k in expected:
            if k not in DBS:
                names = k.split("/")
                ensure(names[0] in MEM and not any(skip_name(n) for n in names), "不允许的记忆路径")
            dest = c.path(staging, k)
            dest.parent.mkdir(parents=True, exist_ok=True)
            with z.open(k) as src, dest.open("xb") as out:
                shutil.copyfileobj(src, out)
            if k in DBS:
                with closing(ch.ro(staging, k)) as db:
                    ensure(
                        db.execute("PRAGMA quick_check").fetchone()[0] == "ok", "快照完整性检查失败"
                    )
                    ensure(
                        db.execute(
                            "SELECT count(*) FROM sqlite_master WHERE name='stage1_outputs'"
                        ).fetchone()[0],
                        "记忆格式不匹配",
                    )
                    ensure(memory_hash(db) == expected[k], "记忆数据库快照不一致")
            else:
                ensure(c.hashfile(dest) == expected[k], "记忆文件验证失败")
        for name in MEM:
            ensure((staging / name).is_dir(), "快照缺少记忆目录")
            current = c.path(home, name)
            for path in current.rglob("*"):
                ensure(
                    not path.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT,
                    "记忆目录含链接，无法安全替换",
                )
            # Keep the receiving installation's private Git metadata local.
            if (current / ".git").is_dir():
                shutil.copytree(current / ".git", staging / name / ".git")
            elif (current / ".git").exists():
                raise ValueError("记忆目录的 Git 布局不受支持")
        ensure(memory_manifest(home) == job["dst"], "接收端记忆已变化")
        ch.require_idle()
        previous = staging / "previous"
        previous.mkdir()
        old = []
        new = []
        try:
            for k in [*MEM, *DBS, *[db + x for db in DBS for x in ("-wal", "-shm", "-journal")]]:
                current = c.path(home, k)
                if not current.exists():
                    continue
                os.replace(current, previous / k)
                old.append(k)
            for k in (*MEM, *DBS):
                (staging / k).rename(home / k)
                new.append(k)
        except BaseException:
            for k in reversed(new):
                os.replace(home / k, staging / k)
            for k in reversed(old):
                os.replace(previous / k, home / k)
            raise


def save_sqlite(home, name, out):
    with closing(ch.ro(home, name)) as source, closing(sqlite3.connect(out)) as dest:
        source.backup(dest)
        ensure(dest.execute("PRAGMA quick_check").fetchone()[0] == "ok", "导出的记忆数据库校验失败")


class Store:
    def __init__(self, home=None, state=None):
        self.home = (home or Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")).resolve()
        self.state = state or c.STATE
        self.temp = None
        self.io = None
        self.partial = None

    def cx_rules(self):
        return retain.load(self.state)

    def cx_edit_rules(self, previous, updated):
        retain.change(self.state, previous, updated)

    def cx_check_chat(self, uid, expected, digest, recent):
        ch.check_removable(self.home, uid, expected, digest, recent)
        return True

    def cx_scan(self, flags, now):
        ensure(self.home.is_dir(), "未找到本机 Codex 数据目录")
        out = {"running": ch.running(), "files": rules_inventory(self.home, flags)}
        if "skills" in flags:
            out["skill_allowlist"] = skill_allowlist(self.state)
        if "chats" in flags:
            out.update(ch.catalog(self.home, now))
            out["kept"] = [r["key"] for r in self.cx_rules().values() if r["kind"] == "chats"]
        if "memory" in flags:
            out["memory"] = memory_manifest(self.home)
        return out

    def cx_counterparts(self, ids, now):
        return ch.catalog(self.home, now, ids)["rows"]

    def cx_check_absent(self, uid):
        ensure(ch.valid_id(uid), "无效对话编号")
        with closing(ch.ro(self.home, ch.STATE)) as db:
            ensure(
                not db.execute("SELECT 1 FROM threads WHERE id=?", (uid,)).fetchone(),
                "另一端出现同一对话，请重扫",
            )

    def cx_remove_chat(self, uid, expected, digest, recent):
        ch.remove_chat(self.home, uid, expected, digest, recent)

    def cx_metadata(self, job, source=False):
        ch.set_metadata(self.home, job, source)

    def _chat_baseline(self, field, entries=None):
        path = c.path(self.state, f"codex-{field}.json")
        seen = json.loads(path.read_text(encoding="utf8")) if path.exists() else {}
        if entries is None:
            return seen
        for uid, digest in entries.items():
            ensure(ch.valid_id(uid) and re.fullmatch("[0-9a-f]{64}", digest), "无效的对话同步记录")
            seen[uid] = digest
        with c.staging_dir(self.state) as tmp:
            target = tmp / "data"
            target.write_text(json.dumps(seen), encoding="utf8")
            os.replace(target, path)

    def cx_projects(self):
        return self._chat_baseline("projects")

    def cx_record_projects(self, entries):
        self._chat_baseline("projects", entries)

    def cx_names(self):
        return self._chat_baseline("names")

    def cx_record_names(self, entries):
        self._chat_baseline("names", entries)

    def cx_probe(self, uid, expected, canonical, limit=None, compare=False):
        return ch.probe(self.home, uid, expected, canonical, limit, compare)

    def cx_probe_batch(self, expected, limits=None):
        return ch.probe_batch(self.home, expected, limits)

    def cx_busy(self):
        return ch.running()

    def cx_prior(self):
        f = c.path(self.state, "codex-hashes.json")
        return json.loads(f.read_text(encoding="utf8")) if f.exists() else {}

    def cx_record(self, entries):
        seen = self.cx_prior()
        for k, value in entries.items():
            filetype(k)
            ensure(re.fullmatch("[0-9a-f]{64}", value), "无效同步记录")
            seen[k] = value
        out = c.path(self.state, "codex-hashes.json")
        tmp = c.path(self.state, "codex-hashes.tmp")
        tmp.write_text(json.dumps(seen, ensure_ascii=False), encoding="utf8")
        os.replace(tmp, out)

    def cx_clear(self):
        self.partial = None
        if self.io:
            self.io.close()
        self.io = None
        if self.temp:
            self.temp.cleanup()
        self.temp = None

    def scratch(self):
        self.cx_clear()
        self.temp = tempfile.TemporaryDirectory(dir=self.state, prefix=".twinsync-codex-")
        return Path(self.temp.name)

    def cx_export(self, job):
        root = self.scratch()
        pack = root / "payload.zip"
        with zipfile.ZipFile(pack, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=2) as z:
            kind = job["kind"]
            if kind == "chat":
                ch.export_chat(self.home, job, z)
            elif kind == "memory":
                export_memory(self.home, z, job["src"], root)
            elif kind == "files":
                check_skills(self.state, job["items"])
                for k, (sha, _) in job["items"].items():
                    f = safe(self.home, k)
                    ensure(digest_file(f) == sha, "设置文件已变化，请重新扫描")
                    z.write(f, k)
            else:
                raise ValueError("不支持的任务类型")
        self.io = pack.open("rb")
        return [pack.stat().st_size, c.hashfile(pack)]

    def cx_pull(self):
        return self.io.read(2 * 1024 * 1024)

    def cx_receive(self, uid=None, meta=None):
        self.cx_clear()
        if uid is None:
            self.io = (self.scratch() / "payload.zip").open("xb")
            return
        ensure(ch.valid_id(uid), "无效对话编号")
        self.io = cx_transfer.open_part(self.state, uid, meta)
        self.partial = (uid, meta)
        offset = self.io.tell()
        return [offset, cx_transfer.prefix(self.io, offset)]

    def cx_seek(self, offset, digest):
        ensure(self.io and self.io.mode == "rb" and offset > 0, "没有可续传的聊天包")
        if cx_transfer.prefix(self.io, offset) == digest:
            return True
        self.io.seek(0)
        return False

    def cx_restart(self):
        ensure(self.partial and self.io and not self.io.closed, "没有待接收的聊天包")
        self.io.seek(0)
        self.io.truncate(0)

    def cx_push(self, data):
        if self.partial:
            ensure(self.io.tell() + len(data) <= self.partial[1][0], "聊天包超出预期大小")
        self.io.write(data)
        if self.partial:
            self.io.flush()

    def import_files(self, items, z):
        ensure(set(items) == set(z.namelist()) and len(items) == len(z.namelist()), "清单不匹配")
        # Verify the entire batch first. Keep originals only until the last rename succeeds.
        with ExitStack() as stack:
            staged = []
            for key, (sha, old) in items.items():
                target = safe(self.home, key)
                ensure(digest_file(target) == old, "接收端文件已变化，请重扫")
                target.parent.mkdir(parents=True, exist_ok=True)
                folder = stack.enter_context(c.staging_dir(target.parent))
                incoming = folder / "new"
                with z.open(key) as inp, incoming.open("xb") as out:
                    shutil.copyfileobj(inp, out)
                ensure(c.hashfile(incoming) == sha, "文件校验失败")
                staged.append((key, target, incoming, old, sha))
            applied = []
            try:
                for key, target, incoming, old, sha in staged:
                    ensure(
                        safe(self.home, key) == target and digest_file(target) == old,
                        "接收端文件已变化，请重扫",
                    )
                    previous = incoming.with_name("old")
                    if old is not None:
                        target.rename(previous)
                    try:
                        incoming.rename(target)
                    except BaseException:
                        if previous.exists() and not target.exists():
                            previous.rename(target)
                        raise
                    applied.append((target, previous, sha))
            except BaseException:
                for target, previous, sha in reversed(applied):
                    if digest_file(target) != sha:
                        continue
                    if previous.exists():
                        os.replace(previous, target)
                    else:
                        target.unlink()
                raise

    def cx_commit(self, job, meta):
        if not self.partial:
            return self._commit(job, meta)
        ensure(job["kind"] == "chat" and self.partial == (job["dest_id"], meta), "聊天包不匹配")
        part = Path(self.io.name)
        try:
            return self._commit(job, meta)
        finally:
            self.cx_clear()
            part.unlink(missing_ok=True)

    def _commit(self, job, meta):
        pack = Path(self.io.name)
        self.io.close()
        ensure([pack.stat().st_size, c.hashfile(pack)] == meta, "传输不完整，未写入")
        with zipfile.ZipFile(pack) as z:
            if job["kind"] == "chat":
                ch.validate_destination(self.home, job)
                ch.import_chat(self.home, job, z)
            elif job["kind"] == "files":
                check_skills(self.state, job["items"])
                self.import_files(job["items"], z)
            elif job["kind"] == "memory":
                import_memory(self.home, job, z)
            else:
                raise ValueError("任务类型不支持")
        return True

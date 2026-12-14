"""Narrow per-device operations exposed to the other TwinSync peer."""

import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import tempfile
import time
import zipfile
from contextlib import closing
from pathlib import Path

import core as c
import cx_chats as ch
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


def import_memory(home, job, z, backup):
    ch.require_idle()
    expected = job["src"]
    ensure(memory_manifest(home) == job["dst"], "接收端记忆已发生变化")
    ensure(set(z.namelist()) == set(expected) and all(n in expected for n in DBS), "无效记忆快照")
    with tempfile.TemporaryDirectory(dir=home, prefix=".twinsync-memory-") as tmp:
        staging = Path(tmp)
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
        save = backup / "memory-before"
        save.mkdir(parents=True, exist_ok=False)
        previous = staging / "previous"
        previous.mkdir()
        old = []
        new = []
        try:
            for k in [*MEM, *DBS, *[db + x for db in DBS for x in ("-wal", "-shm", "-journal")]]:
                current = c.path(home, k)
                if not current.exists():
                    continue
                if current.is_dir():
                    shutil.copytree(current, save / k)
                else:
                    shutil.copy2(current, save / k)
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
        ensure(dest.execute("PRAGMA quick_check").fetchone()[0] == "ok", "本机数据库备份失败")


class Store:
    def __init__(self, home=None, state=None):
        self.home = (home or Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")).resolve()
        self.state = state or c.STATE
        self.backup = None
        self.have_db = False
        self.temp = None
        self.io = None
        self.receiving = False

    def cx_scan(self, flags, now):
        ensure(self.home.is_dir(), "未找到本机 Codex 数据目录")
        out = {"running": ch.running(), "files": rules_inventory(self.home, flags)}
        if "skills" in flags:
            out["skill_allowlist"] = skill_allowlist(self.state)
        if "chats" in flags:
            out.update(ch.catalog(self.home, now))
        if "memory" in flags:
            out["memory"] = memory_manifest(self.home)
        return out

    def cx_probe(self, uid, expected, canonical, limit=None):
        return ch.probe(self.home, uid, expected, canonical, limit)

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

    def cx_receive(self):
        self.io = (self.scratch() / "payload.zip").open("xb")

    def cx_push(self, data):
        self.io.write(data)

    def save_dir(self, undo=False):
        if not self.backup:
            import cx_backup as backups

            # Called with the same local sync lock as normal transfers.
            if not undo:
                c.prune_codex_backups(self.state)
            self.backup = c.path(
                self.state,
                c.CODEX_BACKUP_DIR
                + "/"
                + time.strftime("%Y%m%d-%H%M%S")
                + "-"
                + str(time.time_ns()),
            )
            self.backup.mkdir(parents=True, exist_ok=False)
            backups.initialize(self.backup, undo)
        return self.backup

    def backup_chat(self, job):
        root = self.save_dir()
        if not self.have_db:
            for name in (ch.STATE, ch.HISTORY, ch.UI):
                save_sqlite(self.home, name, root / name)
            self.have_db = True
        original = ch.single(self.home, job["dest_id"], job["dst"])
        if original:
            dest = root / original.relative_to(self.home)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(original, dest)
        with (root / "threads.jsonl").open("a", encoding="utf8") as log:
            log.write(json.dumps(dict(id=job["dest_id"], had_original=bool(original))) + "\n")

    def import_files(self, items, z):
        ensure(set(items) == set(z.namelist()), "清单不匹配")
        folder = self.save_dir() / "preferences"
        previous = []
        for k, (sha, old) in items.items():
            path = safe(self.home, k)
            ensure(digest_file(path) == old, "接收端文件已变化，请重扫")
            with z.open(k) as f:
                ensure(hashlib.file_digest(f, "sha256").hexdigest() == sha, "文件校验失败")
        try:
            for k, (sha, old) in items.items():
                p = safe(self.home, k)
                p.parent.mkdir(parents=True, exist_ok=True)
                if old:
                    dest = c.path(folder, k)
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(p, dest)
                    ensure(c.hashfile(dest) == old, "备份失败")
                with tempfile.NamedTemporaryFile(
                    dir=p.parent, delete=False, prefix=".twinsync-"
                ) as out:
                    tmp = Path(out.name)
                    with z.open(k) as inp:
                        shutil.copyfileobj(inp, out)
                try:
                    ensure(c.hashfile(tmp) == sha and digest_file(p) == old, "文件已变化")
                    if old:
                        os.replace(tmp, p)
                    else:
                        tmp.rename(p)
                    previous.append((p, k, old, sha))
                finally:
                    tmp.unlink(missing_ok=True)
        except BaseException:
            for p, k, old, sha in reversed(previous):
                if digest_file(p) != sha:
                    continue
                if old:
                    shutil.copy2(folder / k, p)
                else:
                    p.unlink()
            raise

    def cx_commit(self, job, meta):
        import cx_backup as backups

        pack = Path(self.io.name)
        self.io.close()
        ensure([pack.stat().st_size, c.hashfile(pack)] == meta, "传输不完整，未写入")
        with zipfile.ZipFile(pack) as z:
            if job["kind"] == "chat":
                ch.validate_destination(self.home, job)
                self.backup_chat(job)
                uid = job["dest_id"]
                if job["dst"]:
                    before = backups.chat_snapshot(self.home, uid, self.backup)[0]
                    ensure(
                        before == backups.chat_snapshot(self.home, uid)[0],
                        "聊天备份与当前版本不一致",
                    )
                ch.import_chat(self.home, job, z)
                if job["dst"]:
                    after = backups.chat_snapshot(self.home, uid)[0]
                    backups.record(self.backup, "chats", {uid: [before, after]})
            elif job["kind"] == "files":
                check_skills(self.state, job["items"])
                self.import_files(job["items"], z)
                backups.record(
                    self.backup,
                    "files",
                    {k: [old, new] for k, (new, old) in job["items"].items() if old},
                )
            elif job["kind"] == "memory":
                import_memory(self.home, job, z, self.save_dir())
                backups.record(
                    self.backup, "memory", [backups.digest(job[k]) for k in ("dst", "src")]
                )
            else:
                raise ValueError("任务类型不支持")
        return True

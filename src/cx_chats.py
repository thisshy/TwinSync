"""Codex Desktop 26.1209 local sessions. Only offline recipients may be changed."""

import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import time
from contextlib import closing
from pathlib import Path

import core as c
import cx_names
import cx_transfer

try:
    from compression import zstd
except ImportError:  # Python 3.12 and 3.13
    from backports import zstd

DAYS = 14
STATE = "state_5.sqlite"
HISTORY = "thread_history_1.sqlite"
UI = ".codex-global-state.sqlite"
H_TABLES = (
    "thread_turns",
    "thread_items",
    "thread_realtime_items",
    "thread_history_projection_state",
)
TABLES = ("threads", "thread_dynamic_tools", *H_TABLES)
ASSIGN = "thread-project-assignments"
LOOSE = "projectless-thread-ids"
HOSTS = "thread-project-membership-host-ids"
ORDER = "sidebar-project-thread-orders"
PROJECTS = "local-projects"
SETTINGS = (PROJECTS, ASSIGN, LOOSE, HOSTS, ORDER)


def ensure(condition, why):
    if not condition:
        raise ValueError(why)


def clean_path(s):
    return Path(str(s).removeprefix("\\\\?\\"))


def valid_id(uid):
    return isinstance(uid, str) and bool(
        re.fullmatch(r"[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}", uid)
    )


def running():
    # Include other clients that might be writing the same SQLite stores.
    cp = subprocess.run(
        ["tasklist.exe", "/FO", "CSV", "/NH"],
        capture_output=True,
        creationflags=c.FLAGS,
        timeout=10,
        check=True,
    )
    # The current Windows package uses ChatGPT.exe for its shell and codex.exe
    # for its helpers. The shell can outlive the last helper during shutdown.
    rows = cp.stdout.lower().splitlines()
    if any(row.startswith(b'"codex.exe",') for row in rows):
        return True
    # A separate ChatGPT installation can use the same executable name.
    for row in rows:
        match = re.match(rb'^"chatgpt.exe","(\d+)"', row)
        if match and _package_shell(int(match[1])):
            return True
    return False


def _package_shell(pid):
    import ctypes
    from ctypes import wintypes as w

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    query = kernel.QueryFullProcessImageNameW
    query.argtypes = (w.HANDLE, w.DWORD, w.LPWSTR, ctypes.POINTER(w.DWORD))
    kernel.OpenProcess.restype = w.HANDLE
    handle = kernel.OpenProcess(0x1000, False, pid)
    if not handle:
        return True
    try:
        buf = ctypes.create_unicode_buffer(32768)
        length = w.DWORD(len(buf))
        if not query(handle, 0, buf, ctypes.byref(length)):
            return True
        return "\\openai.codex_" in buf.value.lower()
    finally:
        kernel.CloseHandle(w.HANDLE(handle))


def require_idle():
    ensure(not running(), "接收端 Codex 尚在运行，请先退出该端应用和命令行。")


def ro(home, name):
    f = c.path(home, name)
    conn = sqlite3.connect(f.as_uri() + "?mode=ro", uri=True, timeout=8)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON")
    return conn


# Verified on both installations. An unrelated migration may change the version
# without changing any tables, triggers, indexes or foreign keys we depend on.
KNOWN_SHAPES = {
    64: "924d58e40d6dd5e4816b8e893ed5d74f6e95cc014d067f3c3b26c7e6c8a4b5d4",
    11: "3e94fd7313ecbb02ef7c9875ed7b95018cd5705b538ba77553afbdc95e9c1a0d",
}


def shape(conn, tables):
    """Structure that reads, inserts, updates or cascaded deletes can touch."""
    objects = []
    for table in sorted(tables):
        definitions = conn.execute(
            "SELECT type, name, sql FROM sqlite_master WHERE tbl_name=? ORDER BY type, name",
            (table,),
        )
        for kind, name, sql in definitions:
            objects.append((kind, name, (sql or "").replace("\r\n", "\n").strip()))
    # Include new references into our tables, even if they were added elsewhere.
    refs = conn.execute(
        """SELECT m.name, f.* FROM sqlite_master m JOIN pragma_foreign_key_list(m.name) f
           WHERE m.type='table' ORDER BY m.name, f.id, f.seq"""
    )
    objects.extend(tuple(r) for r in refs if r[3] in tables)
    return hashlib.sha256(repr(objects).encode()).hexdigest()


def compatible(state, hist):
    parts = []
    for conn, tables, versions in [(state, TABLES[:2], (64,)), (hist, H_TABLES, (10, 11))]:
        v = conn.execute("SELECT max(version) FROM _sqlx_migrations WHERE success=1").fetchone()[0]
        label = "主索引" if conn is state else "聊天历史索引"
        ensure(
            not conn.execute("SELECT 1 FROM _sqlx_migrations WHERE success<>1 LIMIT 1").fetchone(),
            f"Codex {label}升级未完成，已暂停聊天同步。",
        )
        if v not in versions:
            latest = versions[-1]
            watched = (*tables, "thread_spawn_edges", "projects") if conn is state else tables
            ensure(
                isinstance(v, int) and v > latest and shape(conn, watched) == KNOWN_SHAPES[latest],
                f"Codex {label}版本 {v} 的表结构无法确认，已暂停聊天同步。",
            )
            v = latest
        parts.append(v)
        for table in tables:
            cols = [(r[1], r[2].upper()) for r in conn.execute(f"PRAGMA table_info({table})")]
            ensure(cols, "缺少 Codex 索引表")
            if table == "thread_history_projection_state":
                # v11 adds two nullable fields. Preserve them with the full projection row.
                revision = {"items_revision": "TEXT", "items_revision_byte_offset": "INTEGER"}
                found = {name: kind for name, kind in cols if name in revision}
                ensure(found == (revision if v == 11 else {}), "Codex 聊天历史索引与版本不符")
            parts.append((table, cols))
    return hashlib.sha256(repr(parts).encode()).hexdigest()


def settings(db, prefix=""):
    data = {k: [] if k == LOOSE else {} for k in SETTINGS}
    for k, v in db.execute(
        "SELECT key,value FROM " + prefix + "settings WHERE scope='global' AND key IN (?,?,?,?,?)",
        SETTINGS,
    ):
        data[k] = json.loads(v)
    ensure(
        all(isinstance(data[k], list if k == LOOSE else dict) for k in SETTINGS),
        "不支持的侧栏数据格式",
    )
    data["marked_names"] = cx_names.markers(db, prefix)
    return data


def identity(user, account):
    return hashlib.sha256(f"{user}:{account}".encode()).hexdigest() if user and account else ""


def latest_owner(state):
    owner = state.execute(
        "SELECT creator_user_id,creator_account_id FROM threads WHERE creator_user_id IS NOT NULL AND creator_account_id IS NOT NULL AND archived=0 ORDER BY updated_at DESC LIMIT 1"
    ).fetchone()
    return identity(*owner) if owner else ""


def update_order(a, b):
    """Compare last updates at the finest resolution available on both devices."""
    x, y = a["stamp"][0], b["stamp"][0]
    if not all(isinstance(v, int) and v > 0 for v in (x, y)):
        x, y = a["date"], b["date"]
    return (x > y) - (x < y)


def manual_pair(job):
    """Only a reviewed full replacement may override update order."""
    side = job.get("manual_from")
    if not side:
        return False
    ensure(
        side in ("desktop", "laptop")
        and side == job.get("side")
        and job.get("fork")
        and job.get("dst")
        and job["src_id"] == job["dest_id"]
        and not job.get("offset"),
        "手动覆盖必须对应已核对的同一条聊天",
    )
    ensure(
        max(job["src"]["date"], job["dst"]["date"]) >= int(time.time()) - DAYS * 86400,
        "对话已超出两周",
    )
    return True


def validate_fork(job):
    src, dst = job["src"], job["dst"]
    ensure(
        job["src_id"] == job["dest_id"] and dst and not job.get("offset"),
        "分叉覆盖必须对应同一条已有对话",
    )
    ensure(src["owner"] == dst["owner"], "分叉对话的账号不一致")
    ensure(manual_pair(job) or update_order(src, dst) > 0, "来源并非更新的对话，已停止覆盖")
    hashes = job["fork"]
    ensure(
        hashes["src"] != hashes["dst"]
        and all(re.fullmatch("[a-f0-9]{64}", hashes[k]) for k in ("src", "dst")),
        "分叉对话缺少有效的校验信息",
    )


def validate_destination(home, job):
    require_idle()
    if job.get("fork"):
        validate_fork(job)
    with (
        closing(ro(home, STATE)) as state,
        closing(ro(home, HISTORY)) as hist,
        closing(ro(home, UI)) as side,
    ):
        ensure(compatible(state, hist) == job["src"]["schema"], "接收端 Codex 索引结构已改变")
        owner = job["src"]["owner"]
        ensure(not owner or latest_owner(state) == owner, "接收端账号不匹配")
        if job.get("dst"):
            ensure(
                job["src_id"] == job["dest_id"] and owner == job["dst"]["owner"],
                "对话编号或账号不匹配",
            )
            ensure(
                manual_pair(job) or update_order(job["src"], job["dst"]) >= 0,
                "来源对话早于目标，已停止覆盖",
            )
        match(job.get("project", job["src"]["project"]), projects(state, settings(side)))


def projects(db, ui):
    # Desktop uses a local sidebar UUID and a separate app-server UUID.
    by_name = {}
    for uid, name in db.execute("SELECT id,name FROM projects"):
        by_name.setdefault(name.strip().casefold(), []).append(uid)
    out = {}
    for key, m in ui[PROJECTS].items():
        name = m["name"].strip()
        matches = by_name.get(name.casefold(), [])
        out[key] = dict(
            name=name,
            server=matches[0] if len(matches) == 1 else None,
            roots=m.get("rootPaths", []),
            ambiguous=len(matches) > 1,
        )
    for k in out:
        if sum(p["name"].casefold() == out[k]["name"].casefold() for p in out.values()) > 1:
            out[k]["ambiguous"] = True
    return out


def membership(row, ui, project_map):
    uid = row["id"]
    assign = ui[ASSIGN].get(uid)
    if assign:
        ensure(
            assign.get("projectKind") == "local" and ui[HOSTS].get(uid, "local") == "local",
            "不是本地项目",
        )
        key = assign.get("projectId")
        ensure(key in project_map and uid not in ui[LOOSE], "项目已移除或归属不明确")
    elif uid in ui[LOOSE] or not row["project_id"]:
        return ""
    else:
        keys = [k for k, v in project_map.items() if v["server"] == row["project_id"]]
        ensure(len(keys) == 1, "原项目已不存在")
        key = keys[0]
    ensure(not project_map[key]["ambiguous"], "同名项目无法区分")
    return project_map[key]["name"]


def match(name, mapping):
    if not name:
        return None
    keys = [k for k, v in mapping.items() if v["name"].casefold() == name.casefold()]
    ensure(len(keys) == 1 and not mapping[keys[0]]["ambiguous"], "接收端缺少同名项目或项目重名")
    return keys[0]


def assign_project(conn, ui, uid, key, *, removing=False):
    ui[ASSIGN].pop(uid, None)
    ui[HOSTS].pop(uid, None)
    ui[LOOSE] = [i for i in ui[LOOSE] if i != uid]
    for entry in ui[ORDER].values():
        if isinstance(entry, dict) and uid in entry.get("threadIds", []):
            entry["threadIds"] = [i for i in entry["threadIds"] if i != uid]
    if key:
        ui[ASSIGN][uid] = {"projectKind": "local", "projectId": key}
        ui[HOSTS][uid] = "local"
        ui[ORDER].setdefault(key, {}).setdefault("threadIds", []).insert(0, uid)
    elif not removing:
        ui[LOOSE].append(uid)
    for k in (ASSIGN, LOOSE, HOSTS, ORDER):
        conn.execute(
            "INSERT INTO sidebar.settings(scope,key,value) VALUES('global',?,?) ON CONFLICT(scope,key) DO UPDATE SET value=excluded.value",
            (k, json.dumps(ui[k], ensure_ascii=False, separators=(",", ":"))),
        )


def file_for(home, row):
    p = clean_path(row["rollout_path"])
    ensure(p.is_relative_to(home / "sessions") and valid_id(row["id"]), "会话不在本机活动目录")
    key = p.relative_to(home).as_posix()
    ensure(
        key.endswith(row["id"] + ".jsonl") or key.endswith(row["id"] + ".jsonl.zst"),
        "会话文件名与 ID 不符",
    )
    files = [c.path(home, k) for k in (key.removesuffix(".zst"), key.removesuffix(".zst") + ".zst")]
    found = [f for f in files if f.is_file()]
    ensure(len(found) == 1, "会话文件缺失或存在多个版本")
    return found[0]


def open_log(f):
    return zstd.open(f, "rb") if f.suffix == ".zst" else f.open("rb")


def eligible(row, cutoff):
    return (
        not row["archived"]
        and row["archived_at"] is None
        and row["updated_at"] >= cutoff
        and row["source"] in ("cli", "vscode", "appServer")
        and row["thread_source"] in (None, "user", "agent_created_thread")
        and not row["attached_thread_parent_id"]
        and not row["agent_role"]
        and not row["agent_path"]
    )


def turns_for(db, uid, *, attached=False):
    table = "history.thread_turns" if attached else "thread_turns"
    return db.execute(
        f"SELECT status,turn_id,rollout_ordinal FROM {table} WHERE thread_id=? "
        "ORDER BY rollout_ordinal DESC,turn_id",
        (uid,),
    ).fetchall()


def turn_fingerprint(turns):
    return hashlib.sha256(repr([tuple(t) for t in turns]).encode()).hexdigest()


def describe(home, row, hist, ui, pm, now, index):
    uid = row["id"]
    name = ((row["name"] or row["title"] or "").strip() or "未命名对话").splitlines()[0][:140]
    result = dict(title=name, date=row["updated_at"], project="", reason="", count=0)
    try:
        result["project"] = membership(row, ui, pm)
        ensure(row["history_mode"] == "paginated", "当前会话格式不支持")
        turns = turns_for(hist, uid)
        result["count"] = len(turns)
        ensure(
            turns and turns[0][0] in ("completed", "interrupted", "failed"),
            "对话正在进行或索引未完成",
        )
        ensure(now - row["updated_at"] >= 120, "刚刚更新，静置两分钟后再试")
        file = file_for(home, row)
        st = file.stat()
        with open_log(file) as stream:
            first = json.loads(stream.readline(4 * 1024 * 1024))["payload"]
        ensure(first.get("id") == uid, "会话内容与 ID 不符")
        ensure(not first.get("history_base"), "依赖其他对话的分支暂不单独迁移")
        result.update(
            **cx_names.metadata(row, ui, index),
            turn_ids=turn_fingerprint(turns),
            stamp=[row["updated_at_ms"], st.st_size, st.st_mtime_ns],
            bytes=st.st_size,
            cwd_hash=hashlib.sha256((row["cwd"] or "").encode()).hexdigest(),
            owner=identity(row["creator_user_id"], row["creator_account_id"]),
        )
    except (OSError, ValueError, KeyError, zstd.ZstdError) as exc:
        result["reason"] = str(exc)[:160]
    return result


def catalog(home, now, requested=None):
    # For older threads, exchange only metadata fingerprints until both devices
    # report the same ID with differing names or project memberships.
    with (
        closing(ro(home, STATE)) as state,
        closing(ro(home, HISTORY)) as hist,
        closing(ro(home, UI)) as side,
    ):
        schema = compatible(state, hist)
        ui = settings(side)
        ui[LOOSE] = set(ui[LOOSE])
        pm = projects(state, ui)
        eligible_rows = """ FROM threads WHERE archived=0 AND archived_at IS NULL
                 AND NOT EXISTS(SELECT 1 FROM thread_spawn_edges WHERE child_thread_id=threads.id)"""
        query = "SELECT *" + eligible_rows
        archived = []
        older = {}
        if requested is None:
            archived = [
                r[0]
                for r in state.execute(
                    "SELECT id FROM threads WHERE archived<>0 OR archived_at IS NOT NULL"
                )
            ]
            ids = [r[0] for r in state.execute("SELECT id FROM threads")]
            cutoff = now - DAYS * 86400
            old_query = (
                "SELECT id,name,project_id,updated_at,source,thread_source,attached_thread_parent_id,"
                "agent_role,agent_path,archived,archived_at" + eligible_rows
            )
            for row in state.execute(old_query + " AND updated_at<?", (cutoff,)):
                if not eligible(row, 0):
                    continue
                try:
                    project = membership(row, ui, pm).casefold()
                except ValueError:
                    project = None
                fields = [row["name"] or None, project]
                older[row["id"]] = hashlib.sha256(json.dumps(fields).encode()).hexdigest()
            records = state.execute(
                query + " AND updated_at>=? ORDER BY updated_at DESC", (cutoff,)
            )
        else:
            ids = []
            cutoff = 0
            records = (r for uid in requested for r in state.execute(query + " AND id=?", (uid,)))
        rows = {}
        index = cx_names.read_index(home)
        for row in records:
            if eligible(row, cutoff):
                rows[row["id"]] = dict(describe(home, row, hist, ui, pm, now, index), schema=schema)
        return dict(
            rows=rows,
            archived=archived,
            older=older,
            ids=ids,
            projects=pm,
            schema=schema,
            owner=latest_owner(state),
        )


def project_hash(name):
    return hashlib.sha256(name.casefold().encode()).hexdigest()


def single(home, uid, expected, *, allow_old=False):
    with (
        closing(ro(home, STATE)) as db,
        closing(ro(home, HISTORY)) as hist,
        closing(ro(home, UI)) as side,
    ):
        row = db.execute("SELECT * FROM threads WHERE id=?", (uid,)).fetchone()
        if not expected:
            ensure(not row, "目标已存在同 ID 对话，需重新扫描")
            return
        check = _file_checker(home, db, hist, side)
        return check(row, expected, allow_old)


def _file_checker(home, db, hist, side):
    schema = compatible(db, hist)
    ui = settings(side)
    ui[LOOSE] = set(ui[LOOSE])
    pm = projects(db, ui)
    index = cx_names.read_index(home)

    def check(row, expected, allow_old):
        now = int(time.time())
        ensure(
            row
            and eligible(row, 0 if allow_old else now - DAYS * 86400)
            and not db.execute(
                "SELECT 1 FROM thread_spawn_edges WHERE child_thread_id=?", (row["id"],)
            ).fetchone(),
            "对话已归档、过期或移除",
        )
        meta = dict(describe(home, row, hist, ui, pm, now, index), schema=schema)
        ensure(meta == expected and not meta["reason"], "扫描后对话或项目已变化，请重新扫描")
        return file_for(home, row)

    return check


def _versions(home, *databases):
    versions = [db.execute("PRAGMA data_version").fetchone()[0] for db in databases]
    path = c.path(home, cx_names.INDEX)
    if path.exists():
        st = path.stat()
        versions.extend((st.st_ino, st.st_size, st.st_mtime_ns))
    return versions


def probe_batch(home, expected, limits=None):
    """Recheck the scan on fresh connections. No read state survives this request."""
    result = {}
    with (
        closing(ro(home, STATE)) as db,
        closing(ro(home, HISTORY)) as hist,
        closing(ro(home, UI)) as side,
    ):
        before = _versions(home, db, hist, side)
        check = _file_checker(home, db, hist, side)
        owner = latest_owner(db)
        for uid, info in expected.items():
            try:
                ensure(valid_id(uid) and info and not info["reason"], "无效对话")
                ensure(not info["owner"] or info["owner"] == owner, "对话账号不匹配")
                row = db.execute("SELECT * FROM threads WHERE id=?", (uid,)).fetchone()
                f = check(row, info, allow_old=True)
                limit = limits[uid] if limits is not None else None
                digest = _digest_log(f, uid, uid, limit, limit is None)
                st = f.stat()
                ensure(
                    info["stamp"][1:] == [st.st_size, st.st_mtime_ns],
                    "核验时对话已变化，请重新扫描",
                )
                result[uid] = digest
            except (ConnectionError, TimeoutError):
                raise
            except (ValueError, RuntimeError, OSError, zstd.ZstdError) as exc:
                result[uid] = str(exc)[:180] or "会话核验失败"
        if before != _versions(home, db, hist, side):
            # Activity elsewhere in Codex should not invalidate unrelated threads.
            fresh = catalog(home, int(time.time()), expected)
            for uid, info in expected.items():
                if fresh["rows"].get(uid) != info or (
                    info["owner"] and info["owner"] != fresh["owner"]
                ):
                    result[uid] = "核验期间对话或项目已变化，请重新扫描"
    return result


def remap(line, old, new):
    if old == new or old not in line:
        return line
    # Equal-length identifiers retain byte offsets. Never replace message text.
    for field in (b"thread_id", b"session_id", b"id"):
        if field == b"id" and b'"type":"session_meta"' not in line:
            continue
        start = b'"' + field + b'":"'
        line = line.replace(start + old + b'"', start + new + b'"')
    return line


def log_blocks(file, src, dst):
    with open_log(file) as inp:
        if src == dst:
            while data := inp.read(1024 * 1024):
                yield data
        else:
            import io

            a, b = src.encode(), dst.encode()
            with io.BufferedReader(inp) as buf:
                for line in buf:
                    yield remap(line, a, b)


def history_end(tail):
    """Ignore only complete trailing settings events, never a turn or an interior record."""
    end = len(tail)
    while end and tail[end - 1] == 10:
        start = tail.rfind(b"\n", 0, end - 1) + 1
        if not start or b"thread_settings_applied" not in tail[start:end]:
            break
        try:
            event = json.loads(tail[start:end])
            if (
                event["type"] != "event_msg"
                or event["payload"]["type"] != "thread_settings_applied"
            ):
                break
        except (TypeError, KeyError, ValueError):
            break
        end = start
    return end


def probe(home, uid, expected, canonical, limit=None, compare=False):
    f = single(home, uid, expected, allow_old=True)
    ensure(f and valid_id(canonical), "无效对话")
    return _digest_log(f, uid, canonical, limit, compare)


def _digest_log(f, uid, canonical, limit, compare):
    n = 0
    sha = hashlib.sha256()
    tail = b""
    for chunk in log_blocks(f, uid, canonical):
        if limit is not None:
            chunk = chunk[: limit - n]
        n += len(chunk)
        if compare:
            # Keep a bounded tail, even for very large compressed histories.
            data = tail + chunk
            sha.update(memoryview(data)[:-65536])
            tail = data[-65536:]
        else:
            sha.update(chunk)
        if n == limit:
            break
    if not compare:
        return [n, sha.hexdigest()]
    body = sha.copy()
    end = history_end(tail)
    body.update(tail[:end])
    sha.update(tail)
    return [n, sha.hexdigest(), body.hexdigest(), n - len(tail) + end]


def same_history(a, b, left, right):
    if left[1] != right[1] and left[2] != right[2]:
        return False
    ensure(
        a["turn_ids"] == b["turn_ids"] and a["count"] == b["count"],
        "聊天文件一致，但数据库轮次索引不同，已跳过。请在两端核对后重扫",
    )
    return True


def data_rows(home, uid):
    with closing(ro(home, STATE)) as state, closing(ro(home, HISTORY)) as hist:
        state.execute("BEGIN")
        hist.execute("BEGIN")
        data = {}
        for table in TABLES:
            key = "id" if table == "threads" else "thread_id"
            db = hist if table in H_TABLES else state
            data[table] = [
                dict(r) for r in db.execute(f"SELECT * FROM {table} WHERE {key}=?", (uid,))
            ]
        return data


def export_chat(home, job, z):
    uid, dst = job["src_id"], job["dest_id"]
    f = single(home, uid, job["src"], allow_old=manual_pair(job))
    ensure(valid_id(dst), "无效对话编号")
    prefix = job.get("offset", 0)
    rows = data_rows(home, uid)
    ensure(
        len(rows["threads"]) == 1 and rows["thread_turns"] and rows["thread_items"],
        "对话索引不完整",
    )
    # Never export machine-specific runtime paths or activate remote tools.
    h = rows["threads"][0]
    h["rollout_path"] = ""
    h["cwd"] = str(clean_path(h["cwd"])).replace(str(Path.home()), "%USERPROFILE%")
    for t, records in rows.items():
        for r in records:
            r["id" if t == "threads" else "thread_id"] = dst
    sha = hashlib.sha256()
    n = 0
    with z.open(cx_transfer.member("history"), "w", force_zip64=True) as out:
        for chunk in log_blocks(f, uid, dst):
            sha.update(chunk)
            if n + len(chunk) > prefix:
                out.write(chunk[max(0, prefix - n) :])
            n += len(chunk)
    ensure(n > prefix, "会话没有新增内容")
    if job.get("fork"):
        validate_fork(job)
        ensure(sha.hexdigest() == job["fork"]["src"], "来源对话内容已变化，请重新扫描")
    z.writestr(
        cx_transfer.member("metadata"),
        json.dumps(
            dict(hash=sha.hexdigest(), size=n, rows=rows), separators=(",", ":"), ensure_ascii=False
        ),
    )
    single(home, uid, job["src"], allow_old=manual_pair(job))


def project_cwd(project, current=""):
    """Choose a directory on the receiving device, never the sender's absolute path."""
    paths = project.get("roots")
    ensure(isinstance(paths, list) and paths, "本机项目缺少工作目录，已跳过")
    ensure(all(isinstance(p, str) and p for p in paths), "本机项目目录无效")
    roots = {clean_path(p) for p in paths}
    ensure(all(p.is_absolute() and not p.drive.startswith("\\") for p in roots), "本机项目目录无效")
    if len(roots) > 1:
        here = clean_path(current or "")
        roots = {p for p in roots if here.is_relative_to(p)}
        ensure(len(roots) == 1, "本机项目有多个工作目录，无法确定目标，已跳过")
    chosen = roots.pop()
    ensure(chosen.is_dir(), "本机项目目录不存在，已跳过")
    return str(chosen)


def moved_cwd(home, uid, row, project):
    if project:
        return project_cwd(project, row["cwd"])
    # Moving out of a project must not leave the previous project's directory active.
    return local_cwd(home, uid, {"cwd": ""}, None)


def local_cwd(root, uid, h, project):
    # Only map the active workspace. Keep absolute references in old messages unchanged.
    if project:
        return project_cwd(project)
    original = h["cwd"].replace("%USERPROFILE%", str(Path.home()))
    p = clean_path(original)
    if p.is_absolute() and not p.drive.startswith("\\") and p.is_dir():
        return str(p)
    import tomllib

    base = Path.home() / "Documents" / "Codex"
    try:
        cfg = tomllib.loads((root / "config.toml").read_text(encoding="utf-8-sig"))
        folder = cfg.get("projectlessWorkspaceRoot") or cfg.get("desktop", {}).get(
            "projectlessWorkspaceRoot"
        )
        if folder and Path(folder).is_absolute() and not Path(folder).drive.startswith("\\"):
            base = Path(folder)
    except (OSError, ValueError):
        pass
    target = c.path(base, "TwinSync/" + uid)
    target.mkdir(parents=True, exist_ok=True)
    return str(target)


def connect_target(home):
    db = sqlite3.connect(c.path(home, STATE).as_uri() + "?mode=rw", uri=True, timeout=4)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    for file, key in [(HISTORY, "history"), (UI, "sidebar")]:
        db.execute("ATTACH DATABASE ? AS " + key, (c.path(home, file).as_uri() + "?mode=rw",))
    return db


def add_row(db, table, entry):
    prefix = "history." if table in H_TABLES else "main."
    cols = [r[1] for r in db.execute("PRAGMA " + prefix + "table_info(" + table + ")")]
    ensure(set(entry) == set(cols), "数据库列不一致")
    db.execute(
        "INSERT INTO " + prefix + table + " VALUES (" + ",".join("?" for _ in cols) + ")",
        [entry[k] for k in cols],
    )


def check_target(conn, row, expected, ui, pm):
    ensure(
        row
        and eligible(row, 0)
        and row["updated_at_ms"] == expected["stamp"][0]
        and row["updated_at"] == expected["date"]
        and identity(row["creator_user_id"], row["creator_account_id"]) == expected["owner"]
        and not conn.execute(
            "SELECT 1 FROM thread_spawn_edges WHERE child_thread_id=?", (row["id"],)
        ).fetchone(),
        "目标对话已变化",
    )
    ensure(
        turn_fingerprint(turns_for(conn, row["id"], attached=True)) == expected["turn_ids"],
        "目标轮次索引已变化，请重扫",
    )
    ensure(membership(row, ui, pm) == expected["project"], "目标项目已变化")
    ensure(
        hashlib.sha256((row["cwd"] or "").encode()).hexdigest() == expected["cwd_hash"],
        "目标工作目录已变化，请重扫",
    )
    ensure((row["name"] or None) == expected["name"], "目标对话名称已变化")
    ensure(
        ((row["creator_account_id"], row["id"]) in ui["marked_names"]) == expected["manual_name"],
        "目标对话命名状态已变化",
    )


def set_metadata(home, job, source=False):
    """Write only the reviewed fields. A project move and a rename may travel opposite ways."""
    require_idle()
    uid = job["dest_id"]
    src, dst = job["src"], job["dst"]
    ensure(
        valid_id(uid)
        and uid == job["src_id"]
        and src["owner"] == dst["owner"]
        and src["schema"] == dst["schema"],
        "对话编号、账号或结构不匹配",
    )
    ensure(
        max(src["date"], dst["date"]) >= int(time.time()) - DAYS * 86400
        or (
            job.get("metadata_only")
            and job.get("older_pair")
            and not job.get("fork")
            and not job.get("offset")
        ),
        "对话已超出两周",
    )
    expected, other = (src, dst) if source else (dst, src)
    digest = job["src_digest" if source else "dst_digest"]
    move = (
        job.get("reproject_source")
        if source
        else "project" in job and not job.get("reproject_source")
    )
    rename = job.get("rename_source" if source else "rename")
    ensure(move or rename, "没有确认的改名或项目变更")
    ensure(probe(home, uid, expected, uid)[1] == digest, "对话内容已变化，请重新扫描")
    with closing(connect_target(home)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        ui = settings(conn, "sidebar.")
        pm = projects(conn, ui)
        row = conn.execute("SELECT * FROM threads WHERE id=?", (uid,)).fetchone()
        check_target(conn, row, expected, ui, pm)
        ensure(not expected["owner"] or latest_owner(conn) == expected["owner"], "接收端账号不匹配")
        require_idle()
        if move:
            name = other["project"]
            ensure(name == job["project"], "项目方向已变化")
            key = match(name, pm)
            cwd = moved_cwd(home, uid, row, pm.get(key))
            conn.execute(
                "UPDATE threads SET project_id=?,cwd=? WHERE id=?",
                (pm[key]["server"] if key else None, cwd, uid),
            )
            assign_project(conn, ui, uid, key)
        if rename:
            conn.execute("UPDATE threads SET name=? WHERE id=?", (other["name"], uid))
            cx_names.set_marker(conn, row, ui, other["manual_name"])
        updated = conn.execute("SELECT * FROM threads WHERE id=?", (uid,)).fetchone()
        ensure(
            (updated["name"] or None) == (other if rename else expected)["name"], "对话名称核对失败"
        )
        ensure(
            membership(updated, settings(conn, "sidebar."), pm).casefold()
            == (other if move else expected)["project"].casefold(),
            "侧栏项目核对失败",
        )
        if move:
            ensure(updated["cwd"] == cwd, "工作目录核对失败")
        with cx_names.index_update(home, uid, other if rename else None):
            require_idle()
            conn.commit()


def import_chat(home, job, z):
    uid = job["dest_id"]
    ensure(valid_id(uid), "无效对话编号")
    f = single(home, uid, job["dst"], allow_old=True)
    meta = json.loads(z.read("metadata"))
    data = meta["rows"]
    h = data["threads"][0]
    ensure(
        identity(h["creator_user_id"], h["creator_account_id"]) == job["src"]["owner"],
        "对话账号有变化",
    )
    ensure(
        h["id"] == uid
        and eligible(h, 0 if manual_pair(job) else int(time.time()) - DAYS * 86400)
        and len(data["threads"]) == 1,
        "只允许导入最近两周的主对话",
    )
    for table in TABLES[1:]:
        ensure(all(r["thread_id"] == uid for r in data[table]), "会话索引混入其他对话")
    turns = data["thread_turns"]
    ensure(len(turns) == job["src"]["count"] and turns and data["thread_items"], "会话索引不完整")
    ensure(
        max(turns, key=lambda r: r["rollout_ordinal"])["status"]
        in ("completed", "interrupted", "failed"),
        "对话尚未结束",
    )
    offset = job.get("offset", 0)
    fork = job.get("fork")
    ensure(
        h["updated_at_ms"] == job["src"]["stamp"][0] and h["updated_at"] == job["src"]["date"],
        "来源对话更新时间已变化",
    )
    if fork:
        validate_fork(job)
        ensure(meta["hash"] == fork["src"], "来源对话与扫描结果不符")
    ensure(bool(f) == bool(offset or fork), "不能覆盖未确认的对话")
    ensure((h["name"] or None) == job["src"]["name"], "来源对话名称已变化")
    update_name = not f or job.get("rename")
    if f and job["src"]["name"] != job["dst"]["name"]:
        ensure(bool(job.get("rename")) != bool(job.get("rename_source")), "请核对改名方向")
    if not f:
        stamp = time.strftime("%Y-%m-%dT%H-%M-%S", time.localtime(h["created_at"]))
        rel = (
            "sessions/" + stamp[:10].replace("-", "/") + "/rollout-" + stamp + "-" + uid + ".jsonl"
        )
        f = c.path(home, rel)
        ensure(not f.exists() and not Path(str(f) + ".zst").exists(), "同名会话文件已存在")
    f.parent.mkdir(parents=True, exist_ok=True)
    with c.staging_dir(f.parent) as tmp:
        new = tmp / "new"
        n = 0
        sha = hashlib.sha256()
        with new.open("wb") as of:
            if offset:
                with open_log(f) as old:
                    while chunk := old.read(1024 * 1024):
                        sha.update(chunk)
                        of.write(chunk)
                        n += len(chunk)
                ensure(n == offset and sha.hexdigest() == job["prefix"], "原对话已变化，不覆盖")
            with z.open("history") as src:
                while chunk := src.read(1024 * 1024):
                    sha.update(chunk)
                    of.write(chunk)
                    n += len(chunk)
        ensure(n == meta["size"] and sha.hexdigest() == meta["hash"], "对话校验失败")
        with new.open("rb") as test:
            head = json.loads(test.readline(4 * 1024 * 1024))["payload"]
        ensure(
            head.get("id") == uid and not head.get("history_base"), "对话 ID 不一致或依赖其他历史"
        )
        if f.suffix == ".zst":
            with new.open("rb") as inp, zstd.open(tmp / "compressed", "wb") as out:
                shutil.copyfileobj(inp, out)
            new = tmp / "compressed"
        single(home, uid, job["dst"], allow_old=True)
        require_idle()
        with closing(connect_target(home)) as conn:
            before = tmp / "old"
            swapped = False
            try:
                conn.execute("BEGIN IMMEDIATE")
                ui = settings(conn, "sidebar.")
                name = job.get("project", job["src"]["project"])
                pm = projects(conn, ui)
                key = match(name, pm)
                old = conn.execute("SELECT * FROM threads WHERE id=?", (uid,)).fetchone()
                ensure(bool(old) == bool(offset or fork), "目标对话已变化")
                if old:
                    check_target(conn, old, job["dst"], ui, pm)
                    if fork:
                        digest = hashlib.sha256()
                        for block in log_blocks(f, uid, uid):
                            digest.update(block)
                        ensure(digest.hexdigest() == fork["dst"], "目标对话内容已变化，请重新扫描")
                    else:
                        old_turns = {
                            t[0]
                            for t in conn.execute(
                                "SELECT turn_id FROM history.thread_turns WHERE thread_id=?", (uid,)
                            )
                        }
                        ensure(old_turns <= {t["turn_id"] for t in turns}, "对话发生分叉")
                    if not update_name:
                        h["name"] = old["name"]
                    for col in (
                        "cwd",
                        "is_pinned",
                        "thread_section_id",
                        "section_position",
                        "section_entered_at_ms",
                        "creator_user_id",
                        "creator_account_id",
                    ):
                        h[col] = old[col]
                    if name.casefold() != job["dst"]["project"].casefold():
                        h["cwd"] = moved_cwd(home, uid, old, pm.get(key))
                else:
                    h.update(
                        cwd=local_cwd(home, uid, h, pm.get(key)),
                        thread_section_id=None,
                        section_position=None,
                        section_entered_at_ms=None,
                        is_pinned=0,
                    )
                h["project_id"] = pm[key]["server"] if key else None
                h["rollout_path"] = str(f).removesuffix(".zst")
                if old:
                    cols = [
                        r[1] for r in conn.execute("PRAGMA table_info(threads)") if r[1] != "id"
                    ]
                    ensure(set(cols) == set(h) - {"id"}, "聊天表结构不匹配")
                    conn.execute(
                        "UPDATE threads SET "
                        + ",".join('"' + k + '"=?' for k in cols)
                        + " WHERE id=?",
                        [h[k] for k in cols] + [uid],
                    )
                    for t in TABLES[1:]:
                        conn.execute(
                            "DELETE FROM "
                            + ("history." if t in H_TABLES else "main.")
                            + t
                            + " WHERE thread_id=?",
                            (uid,),
                        )
                else:
                    add_row(conn, "threads", h)
                for t in TABLES[1:]:
                    for r in data[t]:
                        add_row(conn, t, r)
                if update_name:
                    cx_names.set_marker(conn, h, ui, job["src"]["manual_name"])
                if not old or name.casefold() != job["dst"]["project"].casefold():
                    assign_project(conn, ui, uid, key)
                saved = conn.execute("SELECT * FROM threads WHERE id=?", (uid,)).fetchone()
                ensure(saved and saved["cwd"] == h["cwd"], "工作目录核对失败")
                ensure(
                    membership(saved, settings(conn, "sidebar."), pm).casefold() == name.casefold(),
                    "侧栏项目核对失败",
                )
                require_idle()
                if old:
                    os.replace(f, before)
                try:
                    new.rename(f)
                    swapped = True
                    with cx_names.index_update(home, uid, job["src"] if update_name else None):
                        require_idle()
                        conn.commit()
                except Exception:
                    if swapped:
                        f.unlink(missing_ok=True)
                    if before.exists():
                        os.replace(before, f)
                    raise
            except Exception:
                conn.rollback()
                raise


def check_removable(home, uid, expected, digest, recent):
    require_idle()
    ensure(
        valid_id(uid) and expected and recent >= int(time.time()) - DAYS * 86400, "删除范围已变化"
    )
    ensure(probe(home, uid, expected, uid)[1] == digest, "待删除对话已变化，请重新扫描")
    with closing(ro(home, STATE)) as conn:
        ensure(
            not conn.execute(
                "SELECT 1 FROM threads WHERE attached_thread_parent_id=?", (uid,)
            ).fetchone(),
            "存在关联对话，已跳过删除",
        )
        if any(
            r[1] == "parent_thread_id"
            for r in conn.execute("PRAGMA table_info(thread_spawn_edges)")
        ):
            ensure(
                not conn.execute(
                    "SELECT 1 FROM thread_spawn_edges WHERE parent_thread_id=?", (uid,)
                ).fetchone(),
                "存在子对话，已跳过删除",
            )


def remove_chat(home, uid, expected, digest, recent):
    """Delete one reviewed local thread. Roll the log back on SQL failure."""
    require_idle()
    ensure(
        valid_id(uid) and expected and recent >= int(time.time()) - DAYS * 86400, "删除范围已变化"
    )
    f = single(home, uid, expected, allow_old=True)
    with c.staging_dir(f.parent) as tmp, closing(connect_target(home)) as conn:
        old = tmp / "old"
        try:
            conn.execute("BEGIN IMMEDIATE")
            ui = settings(conn, "sidebar.")
            row = conn.execute("SELECT * FROM threads WHERE id=?", (uid,)).fetchone()
            check_target(conn, row, expected, ui, projects(conn, ui))
            ensure(
                not expected["owner"] or latest_owner(conn) == expected["owner"], "对话账号不一致"
            )
            ensure(
                not conn.execute(
                    "SELECT 1 FROM threads WHERE attached_thread_parent_id=?", (uid,)
                ).fetchone(),
                "存在关联对话，已跳过删除",
            )
            if any(
                r[1] == "parent_thread_id"
                for r in conn.execute("PRAGMA table_info(thread_spawn_edges)")
            ):
                ensure(
                    not conn.execute(
                        "SELECT 1 FROM thread_spawn_edges WHERE parent_thread_id=?", (uid,)
                    ).fetchone(),
                    "存在子对话，已跳过删除",
                )
            ensure(
                file_for(home, row) == f and probe(home, uid, expected, uid)[1] == digest,
                "待删除的对话已变化",
            )
            assign_project(conn, ui, uid, None, removing=True)
            pinned = conn.execute(
                "SELECT value FROM sidebar.settings WHERE scope='global' AND key='pinned-thread-ids'"
            ).fetchone()
            if pinned:
                pins = json.loads(pinned[0])
                if isinstance(pins, list) and uid in pins:
                    conn.execute(
                        "UPDATE sidebar.settings SET value=? WHERE scope='global' AND key='pinned-thread-ids'",
                        (json.dumps([x for x in pins if x != uid]),),
                    )
            for table in reversed(TABLES[1:]):
                prefix = "history." if table in H_TABLES else "main."
                conn.execute("DELETE FROM " + prefix + table + " WHERE thread_id=?", (uid,))
            if conn.execute(
                "SELECT 1 FROM main.sqlite_master WHERE type='table' AND name='thread_read_receipts'"
            ).fetchone():
                conn.execute("DELETE FROM thread_read_receipts WHERE thread_id=?", (uid,))
            conn.execute("DELETE FROM threads WHERE id=?", (uid,))
            require_idle()
            f.rename(old)
            conn.commit()
        except BaseException:
            conn.rollback()
            if old.exists():
                old.rename(f)
            raise

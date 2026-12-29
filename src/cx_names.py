"""Codex display names have a separate timeline from conversation activity."""

import hashlib
import json
from contextlib import contextmanager
from datetime import UTC, datetime

import core as c

INDEX = "session_index.jsonl"
MARKER = "manually-named-thread:"


def read_index(home):
    """Only the last entry for this ID can corroborate the current database name."""
    path = c.path(home, INDEX)
    result = {}
    if not path.exists():
        return result
    with path.open("rb") as stream:
        for line in stream:
            try:
                entry = json.loads(line)
                uid = entry["id"]
                result[uid] = None
                stamp = datetime.fromisoformat(entry["updated_at"])
                if stamp.tzinfo and isinstance(entry["thread_name"], str):
                    result[uid] = (
                        entry["thread_name"],
                        stamp.astimezone(UTC).isoformat(timespec="microseconds"),
                    )
            except (KeyError, TypeError, ValueError, OverflowError):
                continue
    return result


def markers(db, prefix):
    # These keys belong to a specific local account. Never copy the settings tree.
    marked = {}
    for scope, key, value in db.execute(
        "SELECT scope,key,value FROM " + prefix + "settings "
        "WHERE scope GLOB 'electron-owner-atoms:*' AND key GLOB 'manually-named-thread:*'"
    ):
        try:
            parts = json.loads(key[len(MARKER) :])
            if (
                isinstance(parts, list)
                and len(parts) == 3
                and parts[0] == "local"
                and value == "true"
            ):
                marked[parts[1], parts[2]] = scope
        except (ValueError, TypeError):
            continue
    return marked


def metadata(row, ui, index):
    name = row["name"] or None
    entry = index.get(row["id"])
    return dict(
        name=name,
        named_at=entry[1] if name and entry and entry[0] == name else "",
        manual_name=(row["creator_account_id"], row["id"]) in ui["marked_names"],
    )


def fingerprint(info):
    return hashlib.sha256(json.dumps([info["owner"], info["name"]]).encode()).hexdigest()


def decision(desktop, laptop, prior):
    """The displayed reason must follow the exact branch used for the decision."""
    if prior:
        if prior == fingerprint(desktop):
            return "laptop", "上次同步后仅此端改名"
        if prior == fingerprint(laptop):
            return "desktop", "上次同步后仅此端改名"
        return None, "上次同步后两端均改名"
    if not desktop["name"] or not laptop["name"]:
        return ("desktop" if desktop["name"] else "laptop"), "仅此端有名称"
    a, b = desktop["named_at"], laptop["named_at"]
    if a and b and a != b:
        return ("desktop" if a > b else "laptop"), "改名时间较晚"
    if bool(a) != bool(b) and desktop["manual_name"] != laptop["manual_name"]:
        if a and desktop["manual_name"]:
            return "desktop", "有手动命名记录"
        if b and laptop["manual_name"]:
            return "laptop", "有手动命名记录"
    return None, "改名时间相同" if a and b else "缺少可靠改名记录"


def direction(desktop, laptop, prior):
    return decision(desktop, laptop, prior)[0]


def chosen(job):
    return job["dst"] if job.get("rename_source") else job["src"]


def set_marker(conn, row, ui, manual):
    uid, account = row["id"], row["creator_account_id"]
    if not account:
        return
    # Resolve the local owner namespace, including a fresh profile with no renames.
    scopes = {s for (a, _), s in ui["marked_names"].items() if a == account}
    if not scopes and not ui["marked_names"]:
        scopes = {
            r[0]
            for r in conn.execute(
                "SELECT DISTINCT scope FROM sidebar.settings WHERE scope GLOB 'electron-owner-atoms:*'"
            )
        }
    if len(scopes) != 1:
        return
    scope = scopes.pop()
    key = MARKER + json.dumps(["local", account, uid], separators=(",", ":"))
    if manual:
        conn.execute(
            "INSERT INTO sidebar.settings(scope,key,value) VALUES(?,?,'true') "
            "ON CONFLICT(scope,key) DO UPDATE SET value=excluded.value",
            (scope, key),
        )
    else:
        conn.execute("DELETE FROM sidebar.settings WHERE scope=? AND key=?", (scope, key))


@contextmanager
def index_update(home, uid, info):
    """Publish a rename alongside the SQLite commit. Preserve unrelated index lines."""
    if not info:
        yield
        return
    path = c.path(home, INDEX)
    existed = path.exists()
    if existed and path.stat().st_nlink != 1:
        raise ValueError("对话名称索引存在硬链接，已停止写入")
    # Never invent a source timestamp. An unindexed name stays in threads.name.
    if not info["named_at"] and not existed:
        yield
        return
    original = path.read_bytes() if existed else b""
    updated = original
    if info["name"] and info["named_at"]:
        entry = dict(id=uid, thread_name=info["name"], updated_at=info["named_at"])
        if updated and not updated.endswith(b"\n"):
            updated += b"\n"
        updated += json.dumps(entry, ensure_ascii=False, separators=(",", ":")).encode() + b"\n"
    else:
        # A cleared or unindexed name must not revive an older rename on a later scan.
        def belongs(line):
            try:
                return json.loads(line)["id"] == uid
            except (KeyError, TypeError, ValueError):
                return False

        updated = b"".join(line for line in original.splitlines(keepends=True) if not belongs(line))
    if updated == original:
        yield
        return
    with c.staging_dir(home) as stage:
        new, previous = stage / "index", stage / "before"
        new.write_bytes(updated)
        if existed:
            if path.read_bytes() != original:
                raise ValueError("对话名称索引已变化，请重新扫描")
            path.rename(previous)
        try:
            new.rename(path)
            yield
        except BaseException:
            if previous.exists():
                previous.replace(path)
            elif not new.exists():
                path.unlink(missing_ok=True)
            raise

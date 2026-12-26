"""Local storage adapter used only by the explicit Zhiji dialog.

Only the record table is portable. The search index, device settings, browser
sessions, backups and unclassified conversation titles stay on their machine.
"""

import base64
import hashlib
import json
import os
import re
import sqlite3
import tempfile
import time
import zlib
from contextlib import contextmanager
from pathlib import Path

import core as c
from folder_roots import ZHIJI_HOME

SIDES = ("desktop", "laptop")
TYPES = {
    "thread": "对话",
    "message": "对话",
    "insight": "洞察与回顾",
    "question": "洞察与回顾",
    "reflection": "洞察与回顾",
    "report": "洞察与回顾",
    "feedback": "回答与反馈",
    "answer": "回答与反馈",
    "identity": "记忆与归属",
    "memory": "记忆与归属",
    "preference": "偏好设置",
}
EDITABLE = {"identity", "feedback", "answer", "preference"}
CHANGED = "知己记录已变化，请重新检查。已完成的更新会保留。"
INVALID = "知己数据格式不兼容，请核对两台电脑的知己版本。"
MISSING = "请先安装并启动一次知己，再重新检查。"
BUSY = "暂时无法读取或保存知己数据，请稍后重新检查。"
LIMIT = 128 * 1024 * 1024
LARGE = "本次知己数据超出单批大小，未继续合并。"
MAX_ITEM = 4 * 1024 * 1024


class Issue(ValueError):
    pass


def require(ok, text=INVALID):
    if not ok:
        raise Issue(text)


def encode(value):
    return json.dumps(
        value, ensure_ascii=False, separators=(",", ":"), sort_keys=True, allow_nan=False
    ).encode()


def sha(value):
    return hashlib.sha256(value).hexdigest()


def pack(rows):
    raw = encode(rows)
    require(len(raw) <= LIMIT, LARGE)
    return base64.b64encode(zlib.compress(raw, 3)).decode("ascii")


def unpack(packet):
    try:
        require(isinstance(packet, str) and len(packet) <= 2 * LIMIT)
        z = zlib.decompressobj()
        raw = z.decompress(base64.b64decode(packet, validate=True), LIMIT + 1)
        require(len(raw) <= LIMIT and z.eof and not z.unused_data)
        result = json.loads(raw)
        require(isinstance(result, dict))
        return result
    except (ValueError, RecursionError, zlib.error, TypeError):
        raise Issue(INVALID) from None


def kind_of(key):
    require(isinstance(key, str) and re.fullmatch(r"[\w:.-]{2,256}", key))
    kind, _, rest = key.partition(":")
    require(kind in TYPES and rest)
    return kind


def bucket(key):
    # Keep messages and their thread in one bucket. Equal buckets never cross SSH.
    suffix = key.split(":", 2)[1]
    return hashlib.sha256(suffix.encode()).digest()[0]


def metadata(key, row):
    """No prompts, names, answers or summaries are part of preview data."""
    kind = kind_of(key)
    body, rev, origin, deleted = row
    require(type(rev) is int and 0 < rev < 2**63 - 1 and origin in SIDES)
    require(type(deleted) is int and deleted in (0, 1) and isinstance(body, str))
    payload = body.encode()
    require(len(payload) <= MAX_ITEM, LARGE)
    logical = 0
    refs = []
    if deleted:
        require(body == "{}")
    elif kind in {"thread", "identity", "insight", "question", "memory", "report", "reflection"}:
        value = json.loads(body)
        require(isinstance(value, dict))
        if kind == "thread":
            logical = int(value["updated"])
        elif kind == "identity":
            require(value["owner"] in ("mine", "unknown", "other"))
            logical = value["owner"]
        else:
            logical = int(value.get("ts", 0))
            refs = sorted({r["tid"] for r in value.get("refs", [])})
    return [sha(bytes([deleted]) + payload), rev, origin, deleted, logical, refs]


def validate(key, row):
    meta = metadata(key, row)
    if not meta[3]:
        kind = kind_of(key)
        data = json.loads(row[0])
        require(isinstance(data, dict))
        if kind == "message":
            require(data.get("id") == key and data.get("tid") == key.split(":", 2)[1])
            require(data.get("role") in ("user", "assistant") and isinstance(data.get("text"), str))
        elif kind == "thread":
            require(data.get("id") == key.partition(":")[2] and isinstance(data.get("title"), str))
        elif kind == "preference":
            require(key == "preference:main" and set(data) <= {"name", "time", "enabled", "notify"})
        elif kind in ("answer", "feedback"):
            field = "question" if kind == "answer" else "id"
            require(data.get(field) == key.partition(":")[2])
        elif kind != "identity":
            require(data.get("id") == key)
    return meta


def _catalog(db):
    # A global version lets us reject stale requests, including a write undone
    # after preview. Local sequence numbers never enter the content comparison.
    summaries = {}
    edits = {}
    owners = {}
    groups = {}
    high = 0
    for key, kind, body, rev, origin, deleted, seq in db.execute(
        "SELECT k,kind,body,rev,origin,deleted,seq FROM replica ORDER BY k"
    ):
        require(kind_of(key) == kind)
        meta = metadata(key, (body, rev, origin, deleted))
        summaries[key] = meta
        high = max(high, seq)
        b = str(bucket(key))
        if b not in groups:
            groups[b] = hashlib.sha256()
        groups[b].update(encode([key, meta[0]]))
        if kind in EDITABLE:
            edits[sha(key.encode())] = meta[0]
        if kind == "identity" and not deleted:
            owners[key.partition(":")[2]] = meta[4]
    groups = {k: h.hexdigest() for k, h in groups.items()}
    stamp = sha(encode([high, groups]))
    return dict(groups=groups, stamp=stamp, owners=owners), summaries, edits


def _summary(key, data):
    kind = kind_of(key)
    if kind == "identity":
        return {"mine": "本人", "unknown": "待确认", "other": "其他人"}[data["owner"]]
    if kind == "preference":
        return " · ".join(
            [
                data.get("name", ""),
                data.get("time", ""),
                "启用分析" if data.get("enabled") else "暂停分析",
                "提醒" if data.get("notify") else "不提醒",
            ]
        )
    if kind == "feedback":
        return (
            ("已收藏 · " if data.get("star") else "")
            + {"agree": "认可", "disagree": "不认可", "later": "稍后", "": "未评价"}.get(
                data.get("vote", ""), "未评价"
            )
            + "\n"
            + data.get("note", "")
        )
    if kind == "answer":
        return "已跳过" if data.get("skip") else data.get("text", "")
    raise Issue(INVALID)


class ZhijiStore:
    def __init__(self, root, state, side):
        self.root = Path(root)
        self.path = self.root / "data" / "zhiji.db"
        self.state = Path(state) / "zhiji-versions.json"
        self.side = side

    @contextmanager
    def database(self, write=False):
        db = None
        try:
            require(self.path.is_file(), MISSING)
            require(self.path.resolve() == self.path.absolute())
            require(
                not any(
                    p.is_symlink() or p.is_junction()
                    for p in (self.root, self.path.parent, self.path)
                )
            )
            uri = self.path.as_uri() + ("?mode=rw" if write else "?mode=ro")
            if not write and not Path(str(self.path) + "-wal").exists():
                uri += "&immutable=1"
            db = sqlite3.connect(uri, uri=True, timeout=5)
            db.execute("PRAGMA trusted_schema=OFF")
            if not write:
                db.execute("PRAGMA query_only=ON")
            with db:
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                require(
                    db.execute("SELECT type FROM sqlite_master WHERE name='replica'").fetchone()
                    == ("table",)
                )
                require(
                    {r[1] for r in db.execute("PRAGMA table_info(replica)")}
                    == {"k", "kind", "body", "rev", "origin", "deleted", "seq"}
                )
                require(
                    not db.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='trigger' AND tbl_name='replica'"
                    ).fetchone()
                )
                yield db
        except Issue:
            raise
        except (sqlite3.Error, OSError):
            raise Issue(BUSY) from None
        except (
            KeyError,
            AttributeError,
            ValueError,
            OverflowError,
            TypeError,
            IndexError,
            RecursionError,
        ):
            raise Issue(INVALID) from None
        finally:
            if db is not None:
                db.close()

    def _base(self):
        if self.side != "desktop" or not self.state.is_file():
            return {}
        require(
            self.state.resolve() == self.state.absolute()
            and self.state.stat().st_size < 8 * 1024 * 1024
        )
        base = json.loads(self.state.read_bytes())
        require(
            isinstance(base, dict)
            and all(re.fullmatch("[0-9a-f]{64}", s) for pair in base.items() for s in pair)
        )
        return base

    def preview(self):
        try:
            with self.database() as db:
                summary, _, _ = _catalog(db)
                summary["base"] = self._base()
                return summary
        except Issue as e:
            return {"issue": str(e)}

    def index(self, stamp, groups):
        with self.database() as db:
            summary, rows, _ = _catalog(db)
            require(stamp == summary["stamp"], CHANGED)
            selected = set(groups)
            return pack({k: v for k, v in rows.items() if str(bucket(k)) in selected})

    def export(self, stamp, keys, *, review=False):
        with self.database() as db:
            summary, _, _ = _catalog(db)
            require(stamp == summary["stamp"], CHANGED)
            result = {}
            size = 0
            for key in keys:
                kind = kind_of(key)
                row = db.execute(
                    "SELECT body,rev,origin,deleted FROM replica WHERE k=?", (key,)
                ).fetchone()
                require(row, CHANGED)
                validate(key, row)
                if review:
                    require(kind in EDITABLE)
                    result[key] = "已移除" if row[3] else _summary(key, json.loads(row[0]))[:5000]
                else:
                    size += len(row[0].encode())
                    require(size <= LIMIT, LARGE)
                    result[key] = row
            return result if review else pack(result)

    def merge(self, stamp, packet, expected, remove):
        rows = unpack(packet)
        require(set(rows) == set(expected) and not set(rows).intersection(remove))
        with self.database(write=True) as db:
            summary, current, _ = _catalog(db)
            require(stamp == summary["stamp"], CHANGED)
            for key, row in rows.items():
                require(validate(key, row) == expected[key], CHANGED)
            seq = db.execute("SELECT coalesce(max(seq),0) FROM replica").fetchone()[0]
            rev = max(
                time.time_ns() // 1000,
                db.execute("SELECT coalesce(max(rev),0)+1 FROM replica").fetchone()[0],
            )
            for key in remove:
                require(
                    kind_of(key) in {"thread", "message", "insight", "memory", "question", "report"}
                )
                require(key not in current or not current[key][3])
                rows[key] = ["{}", rev, self.side, 1]
                rev += 1
            for key, (body, revision, origin, deleted) in rows.items():
                seq += 1
                db.execute(
                    """INSERT INTO replica(k,kind,body,rev,origin,deleted,seq)
                    VALUES(?,?,?,?,?,?,?) ON CONFLICT(k) DO UPDATE SET
                    kind=excluded.kind,body=excluded.body,rev=excluded.rev,origin=excluded.origin,
                    deleted=excluded.deleted,seq=excluded.seq""",
                    (key, kind_of(key), body, revision, origin, deleted, seq),
                )
        return len(rows)

    def mark(self, stamp):
        require(self.side == "desktop")
        with self.database() as db:
            summary, _, edits = _catalog(db)
            require(stamp == summary["stamp"], CHANGED)
            fd, p = tempfile.mkstemp(dir=self.state.parent, prefix="zhiji-", suffix=".tmp")
            try:
                with os.fdopen(fd, "wb") as f:
                    f.write(encode(edits))
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(p, self.state)
            finally:
                Path(p).unlink(missing_ok=True)
        return True


def _local():
    return ZhijiStore(ZHIJI_HOME, c.STATE, c.SIDE)


def zhiji_preview():
    return _local().preview()


def zhiji_index(stamp, groups):
    return _local().index(stamp, groups)


def zhiji_details(stamp, keys):
    return _local().export(stamp, keys, review=True)


def zhiji_export(stamp, keys):
    return _local().export(stamp, keys)


def zhiji_merge(stamp, packet, expected, remove):
    return _local().merge(stamp, packet, expected, remove)


def zhiji_mark(stamp):
    return _local().mark(stamp)

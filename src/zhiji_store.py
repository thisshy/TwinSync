"""Local storage adapter used only by the explicit Zhiji dialog.

Only the record table is portable. The search index, device settings, browser
sessions, backups and unclassified conversation titles stay on their machine.
"""

import base64
import hashlib
import json
import re
import sqlite3
import zlib
from contextlib import contextmanager
from pathlib import Path

from folder_roots import ZHIJI_HOME

SIDES = ("desktop", "laptop")
TYPES = {
    "thread": "对话",
    "message": "消息",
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
CHANGED = "知己记录已变化，请重新检查后再确认方向。"
INVALID = "知己数据格式不兼容，请核对两台电脑的知己版本。"
MISSING = "请先安装并启动一次知己，再重新检查。"
BUSY = "暂时无法读取或保存知己数据，请稍后重新检查。"
LIMIT = 128 * 1024 * 1024
LARGE = "本次知己数据超出单批大小，未执行覆盖。"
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
    kind_of(key)
    require(isinstance(row, (list, tuple)) and len(row) == 4)
    body, rev, origin, deleted = row
    require(type(rev) is int and 0 < rev < 2**63 - 1 and origin in SIDES)
    require(type(deleted) is int and deleted in (0, 1) and isinstance(body, str))
    payload = body.encode()
    require(len(payload) <= MAX_ITEM, LARGE)
    if deleted:
        require(body == "{}")
    return [sha(bytes([deleted]) + payload), deleted]


def validate(key, row):
    meta = metadata(key, row)
    if not meta[1]:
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
        elif key.startswith(("feedback:journey:", "feedback:letter:")):
            require(data.get("id") == key and isinstance(data.get("refs"), list))
        elif key.startswith(("feedback:pin:", "feedback:read:")):
            require(set(data) == {"refs"} and isinstance(data["refs"], list))
        elif kind in ("answer", "feedback"):
            field = "question" if kind == "answer" else "id"
            require(data.get(field) == key.partition(":")[2])
        elif kind == "identity":
            require(data.get("owner") in ("mine", "unknown", "other"))
        else:
            require(data.get("id") == key)
    return meta


def _catalog(db):
    # A global version lets us reject stale requests, including a write undone
    # after preview. Local sequence numbers never enter the content comparison.
    summaries = {}
    excluded = set()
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
        if kind == "identity" and not deleted:
            owner = json.loads(body)["owner"]
            require(owner in ("mine", "unknown", "other"))
            if owner != "mine":
                excluded.add(key.partition(":")[2])
    groups = {k: h.hexdigest() for k, h in groups.items()}
    stamp = sha(encode([high, groups]))
    return dict(groups=groups, stamp=stamp), summaries, excluded


class ZhijiStore:
    def __init__(self, root):
        self.root = Path(root)
        self.path = self.root / "data" / "zhiji.db"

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

    def preview(self):
        try:
            with self.database() as db:
                summary, _, _ = _catalog(db)
                return summary
        except Issue as e:
            return {"issue": str(e)}

    def index(self, stamp, groups):
        with self.database() as db:
            summary, rows, _ = _catalog(db)
            require(stamp == summary["stamp"], CHANGED)
            selected = set(groups)
            return pack({k: v for k, v in rows.items() if str(bucket(k)) in selected})

    def export(self, stamp, keys):
        with self.database() as db:
            summary, _, excluded = _catalog(db)
            require(stamp == summary["stamp"], CHANGED)
            result = {}
            size = 0
            for key in keys:
                row = db.execute(
                    "SELECT body,rev,origin,deleted FROM replica WHERE k=?", (key,)
                ).fetchone()
                require(row, CHANGED)
                validate(key, row)
                if excluded and not row[3]:
                    if kind_of(key) in ("message", "thread"):
                        require(key.split(":", 2)[1] not in excluded)
                    require(
                        not any(r["tid"] in excluded for r in json.loads(row[0]).get("refs", []))
                    )
                size += len(row[0].encode())
                require(size <= LIMIT, LARGE)
                result[key] = row
            return pack(result)

    def replace(self, stamp, packet, expected, remove, groups):
        """Change only this replica. A failed digest check rolls back the whole operation."""
        rows = unpack(packet)
        require(set(rows) == set(expected) and not set(rows).intersection(remove))
        require(len(set(remove)) == len(remove))
        with self.database(write=True) as db:
            summary, current, _ = _catalog(db)
            require(stamp == summary["stamp"] and set(remove) <= current.keys(), CHANGED)
            for key, row in rows.items():
                require(validate(key, row) == expected[key], CHANGED)
            seq = db.execute("SELECT coalesce(max(seq),0) FROM replica").fetchone()[0]
            db.executemany("DELETE FROM replica WHERE k=?", [(key,) for key in remove])
            for key, (body, revision, origin, deleted) in rows.items():
                seq += 1
                db.execute(
                    """INSERT INTO replica(k,kind,body,rev,origin,deleted,seq)
                    VALUES(?,?,?,?,?,?,?) ON CONFLICT(k) DO UPDATE SET
                    kind=excluded.kind,body=excluded.body,rev=excluded.rev,origin=excluded.origin,
                    deleted=excluded.deleted,seq=excluded.seq""",
                    (key, kind_of(key), body, revision, origin, deleted, seq),
                )
            # Zhiji watches max(seq), including a separate maximum for its search index.
            # Even removing a non-final row must invalidate the running app's cached view.
            if remove:
                db.execute(
                    """UPDATE replica SET seq=? WHERE k=(
                    SELECT k FROM replica ORDER BY kind IN ('thread','message','identity') DESC,
                    seq DESC LIMIT 1)""",
                    (seq + 1,),
                )
            final, _, _ = _catalog(db)
            require(final["groups"] == groups, "覆盖核对失败，已回滚本次写入。")
        return len(rows) + len(remove)


def zhiji_preview():
    return ZhijiStore(ZHIJI_HOME).preview()


def zhiji_index(stamp, groups):
    return ZhijiStore(ZHIJI_HOME).index(stamp, groups)


def zhiji_export(stamp, keys):
    return ZhijiStore(ZHIJI_HOME).export(stamp, keys)


def zhiji_replace(stamp, packet, expected, remove, groups):
    return ZhijiStore(ZHIJI_HOME).replace(stamp, packet, expected, remove, groups)

"""Local metadata only. A history failure must never change a transfer result."""

import re
import sqlite3
import time
from collections import Counter
from contextlib import closing, contextmanager, suppress
from contextvars import ContextVar

import core as c

DB = "journal.sqlite"
SIDE = {"desktop": "台式机", "laptop": "笔记本"}
TO = {"desktop": "台式机 → 笔记本", "laptop": "笔记本 → 台式机"}
FROM = {"desktop": TO["laptop"], "laptop": TO["desktop"]}
_current = ContextVar("journal", default=None)
_sensitive = re.compile(
    r"[\w.+-]+@[\w.-]+|(?:sk-|gh[pousr]_|github_pat_|eyJ)[\w.-]{8,}|"
    r"-----BEGIN .*KEY|(?:password|api[_-]?key|token|密码|密钥)\s*[:=]",
    re.I,
)


def clean(value):
    # Titles can be derived from the first prompt. Never store multiline text.
    title = (value or "").partition("\n")[0].partition("\r")[0].strip()
    return "已隐藏" if _sensitive.search(title) else title[:140]


def legacy(line):
    with suppress(Exception):
        c.history(line)


def _now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


class Log:
    def __init__(self, title):
        self.title = title
        self.started = _now()
        self.items = []
        self.pending = {}
        self.failed = False

    def fail(self):
        self.failed = True

    def add(self, kind, name, direction="", status="成功"):
        item = (kind, name, direction, status)
        # A handoff can first copy ordinary files and then resolve conflicts.
        # Keep the final decision for each path instead of counting it twice.
        if kind in ("文件冲突", "单边删除"):
            self.pending[name] = len(self.items)
        if name in self.pending and kind in (
            "解决冲突",
            "按修改时间",
            "保留两份",
            "恢复文件",
            "同步删除",
        ):
            self.items[self.pending.pop(name)] = item
        else:
            self.items.append(item)
        if status == "失败":
            self.fail()

    def git(self, repo, row, head=""):
        # Only use reviewed names, never the hashes of files, secrets or remote URLs.
        with suppress(Exception):
            status = "成功" if head else "失败"
            aligned = head and all(
                x.get("head", "").startswith(head)
                and x.get("ref", "").startswith(head)
                and not any(x.get(k) for k in ("changes", "rules", "keys"))
                for x in row.values()
            )
            if aligned:
                self.add("Git 仓库", repo + " · " + head, "", "已对齐")
                return
            direction = "两端及 main" if len(row) > 1 else "本机及 main"
            if head:
                hub = row.get("desktop") or row.get("laptop") or {}
                targets = [
                    SIDE[s] for s, x in row.items() if not (x.get("head") or "").startswith(head)
                ]
                if targets and (hub.get("ref") or "").startswith(head):
                    direction = "main → " + ("两端" if len(targets) > 1 else targets[0])
            self.add("Git 仓库", repo + (" · " + head if head else ""), direction, status)
            for side, x in row.items():
                for key, digest in x.get("changes", {}).items():
                    if c.SECRET.match(key.split("/")[-1]):
                        continue
                    kind = "Git 删除" if digest == "deleted" else "Git 提交"
                    self.add(kind, repo + "/" + key, SIDE[side] + " → main", status)
            if any(x.get("rules") for x in row.values()):
                self.add("Git 规则", repo + "/.gitignore", "main", status)

    def codex(self, job, ok=True):
        with suppress(Exception):
            status = "成功" if ok else "失败"
            side = TO[job["side"]]
            if job["kind"] == "chat":
                src = job["src"]
                name = (
                    (clean(job.get("project", src.get("project"))) or "无项目")
                    + " / "
                    + (
                        clean((job["dst"] if job.get("rename_source") else src).get("title"))
                        or "未命名对话"
                    )
                )
                self.add(
                    "Codex 项目"
                    if job.get("project_only")
                    else "Codex 改名"
                    if job.get("metadata_only")
                    else "Codex 聊天",
                    name,
                    side,
                    status,
                )
            elif job["kind"] in ("files", "memory"):
                memory = job["kind"] == "memory"
                for key in job["src"] if memory else job["items"]:
                    kind = (
                        "完整记忆"
                        if memory
                        else {"AGENTS.md": "规则", "skills": "技能"}.get(
                            key.split("/")[0], "记忆笔记"
                        )
                    )
                    sensitive = _sensitive.search(key) or any(
                        c.SECRET.match(part) for part in key.split("/")
                    )
                    self.add("Codex " + kind, "已隐藏" if sensitive else key, side, status)

    def save(self, state):
        counts = Counter(item[3] for item in self.items)
        status = ("部分完成" if counts["成功"] else "失败") if self.failed else "成功"
        summary = "  ·  ".join(f"{k} {v}" for k, v in counts.items()) or (
            "操作中断" if self.failed else "无需更改"
        )
        if self.failed and not counts["失败"] and self.items:
            summary += "  ·  操作中断"
        with closing(sqlite3.connect(state / DB, timeout=0.3)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS runs(
                id INTEGER PRIMARY KEY, started TEXT, ended TEXT, title TEXT, status TEXT, summary TEXT)""")
            db.execute("""CREATE TABLE IF NOT EXISTS items(
                run INTEGER, kind TEXT, name TEXT, direction TEXT, status TEXT)""")
            db.execute("CREATE INDEX IF NOT EXISTS by_run ON items(run)")
            rid = db.execute(
                "INSERT INTO runs VALUES(NULL,?,?,?,?,?)",
                (self.started, _now(), self.title, status, summary),
            ).lastrowid
            db.executemany(
                "INSERT INTO items VALUES(?,?,?,?,?)", ((rid, *item) for item in self.items)
            )


@contextmanager
def run(title, session=None):
    """Nested sync operations on one worker thread share a single history entry."""
    outer = _current.get()
    log = outer or Log(title)
    token = _current.set(log)
    try:
        yield log
    except BaseException:
        log.fail()
        raise
    finally:
        _current.reset(token)
        if outer is None:
            with suppress(Exception):
                state = c.STATE
                if session is not None:
                    # A standalone Codex Store can have its own isolated state.
                    node = session.nodes.get(c.SIDE) or next(iter(session.nodes.values()), None)
                    if node is not None:
                        state = getattr(node, "__dict__", {}).get("state", state)
                log.save(state)


def _read(query, params):
    path = c.STATE / DB
    if not path.exists():
        return []
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.3)) as db:
        db.row_factory = sqlite3.Row
        return db.execute(query, params).fetchall()


_match = "INSTR(LOWER(kind || ' ' || name),LOWER(?))"


def _filters(search, status):
    clauses, params = [], []
    if search:
        clauses.append(_match)
        params.append(search)
    if status == "失败或跳过":
        clauses.append("status IN ('失败','跳过')")
    elif status:
        clauses.append("status=?")
        params.append(status)
    return "".join(" AND " + clause for clause in clauses), params


def runs(search="", status=""):
    filters, params = _filters(search, status)
    query = (
        f"SELECT *, EXISTS(SELECT 1 FROM items WHERE run=runs.id{filters}) AS expandable FROM runs"
    )
    if filters:
        query = "SELECT * FROM (" + query + ") WHERE expandable"
        # A failed preflight or interruption may have no failed detail row.
        if not search and status in ("失败", "失败或跳过"):
            query += " OR status IN ('失败','部分完成')"
    return _read(query + " ORDER BY id DESC", params)


def details(rid, offset=0, limit=500, search="", status=""):
    filters, params = _filters(search, status)
    return _read(
        "SELECT * FROM items WHERE run=?" + filters + " ORDER BY rowid LIMIT ? OFFSET ?",
        (rid, *params, limit, offset),
    )

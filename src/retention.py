"""Single-device retention metadata and local, manifest-checked removal operations."""

import json
import os
import sqlite3
import stat
from contextlib import closing

import core as c
from folder_roots import root_key

D, L = "desktop", "laptop"
SIDES = (D, L)
KINDS = {"files": "文件", "folders": "文件夹", "chats": "聊天"}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def within(path, root):
    k, r = path.casefold(), root.casefold()
    return k == r or k.startswith(r + "/")


def token(kind, key):
    return ("chat:" if kind == "chats" else "path:") + key.casefold()


def load(state):
    dbpath = state / "pairs.sqlite"
    if not dbpath.exists():
        return {}
    with closing(sqlite3.connect(dbpath.as_uri() + "?mode=ro", uri=True)) as db:
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='retention'"
        ).fetchone():
            return {}
        return {k: json.loads(v) for k, v in db.execute("SELECT k,rule FROM retention")}


def change(state, previous, updated):
    """Clear old baselines with the rule so a release can never propagate deletion."""
    with closing(sqlite3.connect(state / "pairs.sqlite")) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS retention(k TEXT PRIMARY KEY,rule TEXT NOT NULL)")
        existing = {k: json.loads(v) for k, v in db.execute("SELECT k,rule FROM retention")}
        require(previous == existing, "单端保留规则有变化，请重新扫描")
        paths = set()
        for k in previous.keys() | updated.keys():
            if previous.get(k) == updated.get(k):
                continue
            for r in (previous.get(k), updated.get(k)):
                if not r:
                    continue
                require(
                    r["kind"] in KINDS and r["owner"] in SIDES and k == token(r["kind"], r["key"]),
                    "保留规则不正确",
                )
                if r["kind"] != "chats":
                    require(
                        all(
                            p not in ("", ".", "..") and ":" not in p and "\\" not in p
                            for p in r["key"].split("/")
                        ),
                        "无效的保留路径",
                    )
                    paths.add(r["key"].casefold())
            if k in updated:
                db.execute(
                    "INSERT OR REPLACE INTO retention VALUES(?,?)",
                    (k, json.dumps(updated[k], ensure_ascii=False)),
                )
            else:
                db.execute("DELETE FROM retention WHERE k=?", (k,))
        if paths:
            db.execute("CREATE TABLE IF NOT EXISTS pairs(k TEXT PRIMARY KEY,sha TEXT)")
            deleted = [(k,) for (k,) in db.execute("SELECT k FROM pairs") if covered(k, paths)]
            db.executemany("DELETE FROM pairs WHERE k=?", deleted)


def get_rules():
    return load(c.STATE)


def set_rules(previous, updated):
    change(c.STATE, previous, updated)


def covered(key, roots):
    parts = key.casefold().split("/")
    return any("/".join(parts[:i]) in roots for i in range(1, len(parts) + 1))


def watch(rules, side):
    return {
        r["key"]: r.get("identity", "")
        for r in rules.values()
        if r["owner"] == side and r["kind"] != "chats"
    }


class Tracker:
    def __init__(self, watching):
        self.paths = {s.casefold() for s in watching}
        self.ids = set(watching.values()) - {""}
        self.found = {}

    def check(self, key, file, folder, identity=None):
        if not self.paths:
            return
        if identity is None:
            identity = c.file_identity(file)
        if key.casefold() in self.paths or identity in self.ids:
            self.found[key] = ["folders" if folder else "files", identity]


def protect(nodes, plan, scans, rules):
    edited = dict(rules)
    for k, r in rules.items():
        if r["kind"] == "chats":
            continue
        found = scans[r["owner"]].get("tracked", {})
        locations = [
            key
            for key, (kind, i) in found.items()
            if kind == r["kind"]
            and i
            and i == r.get("identity")
            and root_key(key) == root_key(r["key"])
        ]
        if len(locations) != 1:
            locations = [
                key
                for key, (kind, i) in found.items()
                if kind == r["kind"] and key.casefold() == r["key"].casefold()
            ]
        if len(locations) != 1:
            continue
        name = locations[0]
        dest = token(r["kind"], name)
        require(dest == k or dest not in edited, "保留路径重叠，请核对单端保留规则")
        edited.pop(k)
        edited[dest] = dict(r, key=name, title=name, identity=found[name][1])
    if edited != rules:
        nodes[D].set_rules(rules, edited)
    roots = {r["key"].casefold() for r in edited.values() if r["kind"] != "chats"}
    plan["path_rules"] = {k: v for k, v in edited.items() if v["kind"] != "chats"}
    plan["device_dirs"] = {}
    for s, v in scans.items():
        if roots:
            v["files"] = {k: i for k, i in v["files"].items() if not covered(k, roots)}
            v["dirs"] = [k for k in v["dirs"] if not covered(k, roots)]
        plan["device_dirs"][s] = v["dirs"]


def check_plan(nodes, plan):
    if "path_rules" not in plan:
        return
    current = {k: v for k, v in nodes[D].get_rules().items() if v["kind"] != "chats"}
    require(plan["path_rules"] == current, "单端保留规则已变化，请重新扫描")


def checked_path(key, folder):
    require(root_key(key) != key, "不能删除自定义目录根，请在选择同步目录中移除关联")
    require(key and key.split("/")[0] not in c.REPOS, "整目录操作仅适用于普通目录")
    p = c.path(c.ROOT, key)
    require(
        c.file_target(key, False) == p and p != c.HOME and c.HOME not in p.parents,
        "不能操作程序目录或链接",
    )
    st = p.lstat()
    require(
        not st.st_file_attributes
        & (stat.FILE_ATTRIBUTE_REPARSE_POINT | stat.FILE_ATTRIBUTE_SYSTEM),
        "不能操作链接或系统文件",
    )
    if folder:
        require(
            p.is_dir() and not p.name.startswith(".") and not c.standalone(p),
            "不能操作仓库或受保护目录",
        )
    else:
        require(p.is_file(), "文件已变化")
    return p


def check_item(kind, key, meta):
    if kind == "files":
        p = c.file_target(key, True)
        require(p.is_file() and p.stat().st_mtime_ns == meta[2], "文件已变化，请重扫")
        c.check_previous(p, meta)
    else:
        require(kind == "folders", "无效类型")
        p = checked_path(key, True)
        require(
            key in meta["dirs"] and not set(meta["dirs"]).intersection(meta["files"]),
            "缺少目录清单",
        )
        names = set()
        stack = [key]
        while stack:
            sub = stack.pop()
            folder = checked_path(sub, True)
            with os.scandir(folder) as entries:
                for entry in entries:
                    rel = sub + "/" + entry.name
                    require(
                        not entry.stat(follow_symlinks=False).st_file_attributes
                        & stat.FILE_ATTRIBUTE_REPARSE_POINT,
                        "目录内存在链接，已停止",
                    )
                    if entry.is_dir(follow_symlinks=False):
                        require(rel in meta["dirs"], "存在未列入清单的目录 · " + rel)
                        stack.append(rel)
                    else:
                        require(rel in meta["files"], "存在未列入清单的文件 · " + rel)
                        checked_path(rel, False)
                        check_item("files", rel, meta["files"][rel])
                    names.add(rel)
        require(names | {key} == set(meta["dirs"]) | set(meta["files"]), "目录内容已变化，请重扫")
    return c.file_identity(p)


def erase_folder(key, meta):
    check_item("folders", key, meta)
    for name, info in meta["files"].items():
        checked_path(name, False)
        c.remove_synced(name, info)
    for sub in sorted(meta["dirs"], key=lambda k: k.count("/"), reverse=True):
        checked_path(sub, True).rmdir()
    return True


def forget_path(key, folder):
    with closing(sqlite3.connect(c.STATE / "pairs.sqlite")) as db, db:
        keys = [
            (k,)
            for (k,) in db.execute("SELECT k FROM pairs")
            if (within(k, key) if folder else k.casefold() == key.casefold())
        ]
        db.executemany("DELETE FROM pairs WHERE k=?", keys)

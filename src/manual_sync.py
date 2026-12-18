"""Explicit per-item choices. Automatic sync plans are never modified."""

import time
from collections import Counter

import cx_chats as ch
import cx_plan as cx
import file_changes as fc
import handoff
import journal
from cx_chats import ensure
from sync import LABEL

D, L = "desktop", "laptop"
PEER = fc.PEER
REMOVE = {"drop_" + s: s for s in PEER}


def caption(action):
    if action in REMOVE:
        return "删除 · " + LABEL[REMOVE[action]]
    if action in PEER:
        return LABEL[action] + " → " + LABEL[PEER[action]]
    return "选择操作"


def file_rows(p):
    ensure(p["online"] and len(p["files"]) == 2, "请确认两台电脑都在线")
    ensure(not p["errors"], " · ".join(p["errors"][:3]))
    files = p["files"]
    keys = set(files[D]) | set(files[L])
    # Case-only changes and file/directory collisions need the ordinary rename workflow.
    counts = Counter(k.casefold() for k in keys)
    dirs = {k.casefold() for k in p.get("tree", ())}
    rows = {}
    for key in sorted(keys - p["equal"].keys(), key=str.casefold):
        if counts[key.casefold()] != 1 or key.casefold() in dirs:
            continue
        meta = {s: files[s][key] for s in PEER if key in files[s]}
        rows[key] = dict(title=key, meta=meta, copies={s: None for s in meta})
    return rows


def chat_rows(session, only=None):
    nodes = session.nodes
    now = int(time.time())
    inv = {s: nodes[s].cx_scan(["chats"], now) for s in PEER}
    ensure(inv[D]["schema"] == inv[L]["schema"], "两端 Codex 数据库结构不一致")
    ids = {s: set(inv[s]["ids"]) for s in PEER}
    rows = {s: dict(inv[s]["rows"]) for s in PEER}
    keys = set(rows[D]) | set(rows[L])
    if only is not None:
        keys.intersection_update(only)
    for s in PEER:
        keys.difference_update(cx.twin_id(uid, s) for uid in ids[s] if ch.valid_id(uid))
    for s in PEER:
        missing = (keys & ids[s]) - rows[s].keys()
        if missing:
            rows[s].update(nodes[s].cx_counterparts(sorted(missing), now))
    result = {}
    skipped = 0
    for uid in sorted(
        keys, key=lambda k: max(rows[s].get(k, {}).get("date", 0) for s in PEER), reverse=True
    ):
        fc.checkpoint(session)
        infos = {s: rows[s][uid] for s in PEER if uid in rows[s]}
        if (
            not ch.valid_id(uid)
            or not infos
            or any(uid in ids[s] and s not in infos for s in PEER)
            or any(i.get("reason") for i in infos.values())
        ):
            skipped += 1
            continue
        owners = {i["owner"] for i in infos.values()}
        if len(owners) != 1 or any(
            owner and any(inv[s]["owner"] != owner for s in PEER) for owner in owners
        ):
            skipped += 1
            continue
        try:
            digests = {s: nodes[s].cx_probe(uid, i, uid)[1] for s, i in infos.items()}
        except (OSError, ValueError, RuntimeError):
            skipped += 1
            continue
        identical = len(infos) == 2 and digests[D] == digests[L]
        if identical and infos[D]["project"].casefold() == infos[L]["project"].casefold():
            continue
        copies = {}
        for s, info in infos.items():
            other = PEER[s]
            try:
                ch.match(info["project"], inv[other]["projects"])
            except ValueError:
                continue
            job = cx.chat_job(s, uid, info, infos.get(other))
            if identical:
                job.update(project_only=True, project=info["project"], project_digest=digests[s])
            elif len(infos) == 2:
                job.update(
                    manual_from=s,
                    fork={"src": digests[s], "dst": digests[other]},
                    project=info["project"],
                )
            copies[s] = job
        if not copies:
            skipped += 1
            continue
        title = " / ".join(
            dict.fromkeys((i["project"] or "无项目") + " · " + i["title"] for i in infos.values())
        )
        result[uid] = dict(
            title=title, meta=infos, copies=copies, hashes=digests, project_only=identical
        )
    return result, skipped


def scan(session, kind, scope, only=None):
    ensure(set(session.nodes) == set(PEER), "手动同步需要两台电脑都在线")
    ensure(kind in ("files", "chats"), "请选择文件或聊天")
    data = dict(kind=kind, scope=list(scope))
    if kind == "files":
        p = session.scan("files", list(scope), False, False)
        rows = file_rows(p)
        extra = len((set(p["files"][D]) | set(p["files"][L])) - p["equal"].keys()) - len(rows)
        data.update(plan=p, rows=rows, skipped=extra + len(p.get("blocked", ())))
    else:
        session.note("核对最近 14 天的主对话和项目归属…")
        rows, skipped = chat_rows(session, only)
        data.update(rows=rows, skipped=skipped)
    return data


def receivers(kind, choices):
    return (
        {REMOVE[a] if a in REMOVE else PEER[a] for a in choices.values()}
        if kind == "chats"
        else set()
    )


def validate(snapshot, choices):
    ensure(choices, "还没有选择操作")
    for k, a in choices.items():
        row = snapshot["rows"].get(k)
        ensure(
            row and (a in row["copies"] or (a in REMOVE and REMOVE[a] in row["meta"])),
            "选择与本次预览不符",
        )


def execute(session, snapshot, choices, wait, cancel, notify):
    validate(snapshot, choices)
    kind, scope = snapshot["kind"], snapshot["scope"]
    session.cancel_event = cancel
    required = receivers(kind, choices)
    if required:
        handoff.wait_idle(session, required, wait, cancel, notify)
    notify("正在核对所选版本…")
    fc.checkpoint(session)
    session.note("写入前重新核对所选版本…")
    fresh = scan(session, kind, scope, choices)
    for k in choices:
        ensure(
            fresh["rows"].get(k) == snapshot["rows"][k],
            "扫描后已有变化，请重扫 · " + snapshot["rows"][k]["title"],
        )
    fc.checkpoint(session)
    copies = [(k, a) for k, a in choices.items() if a in PEER]
    deletes = [(k, REMOVE[a]) for k, a in choices.items() if a in REMOVE]
    rows = fresh["rows"]
    with journal.run("手动同步 · " + ("文件" if kind == "files" else "聊天"), session) as log:
        if copies and kind == "files":
            plan = dict(
                fresh["plan"],
                ops=copies,
                conf=[],
                deleted=[],
                dirs=[],
                moves=[],
                removals=[],
                git={},
                equal={},
            )
            _, errors = session.apply(plan, False)
            ensure(not errors, "未完成复制，未执行删除。" + " ".join(errors[:3]))
        elif copies:
            jobs = [rows[k]["copies"][s] for k, s in copies]
            plan = dict(
                rows=[dict(choices={s: [j]}) for (_, s), j in zip(copies, jobs)],
                same={},
                same_projects={},
            )
            cx.apply(session, plan, jobs)
        for k, s in deletes:
            fc.checkpoint(session)
            meta = rows[k]["meta"]
            node = session.nodes[s]
            peer = session.nodes[PEER[s]]
            title = rows[k]["title"]
            session.note("删除 · " + LABEL[s] + " · " + title)
            try:
                if kind == "files":
                    if len(meta) == 1:
                        peer.check_absent(k)
                    # Don't propagate this local-only deletion to the surviving copy.
                    session.nodes[D].base_remove(k)
                    node.remove_synced(k, meta[s])
                else:
                    if len(meta) == 1:
                        peer.cx_check_absent(k)
                    node.cx_remove_chat(
                        k, meta[s], rows[k]["hashes"][s], max(i["date"] for i in meta.values())
                    )
            except Exception:
                log.add("手动删除", title, LABEL[s], "失败")
                raise
            log.add("手动删除", title, LABEL[s])
    session.note("正在复查…")
    after = scan(session, kind, scope)
    for k, a in choices.items():
        row = after["rows"].get(k)
        if a in REMOVE:
            ensure(not row or REMOVE[a] not in row["meta"], "删除尚未确认，请重新扫描")
        else:
            ensure(not row, "复查时仍有差异，请重扫 · " + rows[k]["title"])
    return after

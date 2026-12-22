"""One explicit QingLi exchange, independent of desktop, handoff and Codex plans."""

import journal
from qingli_store import CHANGED, index, require, stamp_for

SIDES = ("desktop", "laptop")
DIRECTIONS = {"desktop": "笔记本 → 台式机", "laptop": "台式机 → 笔记本"}


def preview(session, _waiting=None):
    views = {}
    for side in SIDES:
        if side not in session.nodes:
            views[side] = {"issue": "未连接，请检查设备和线路"}
        else:
            views[side] = session.nodes[side].qingli_preview()
    plan = {"views": views, "pending": {}, "route": session.route}
    if any("issue" in view for view in views.values()):
        return plan
    a, b = (views[side]["entries"] for side in SIDES)
    require(
        all(a[key] == b[key] for key in a.keys() & b.keys()),
        "同一版本在两端内容不同，已停止合并。请在晴历中核对。",
    )
    plan["pending"] = {"desktop": len(b.keys() - a.keys()), "laptop": len(a.keys() - b.keys())}
    return plan


def _has_conflicts(rows):
    # QingLi resolves concurrent edits and overlapping dates in its own UI.
    superseded = {p.lower() for row in rows for p in row["Parents"]}
    heads = {}
    for row in rows:
        if row["Revision"].lower() in superseded:
            continue
        uid, value = row["Id"].lower(), row["Value"]
        dates = None
        if value:
            start = value["Start"][:10]
            dates = (start, (value["End"] or start)[:10])
        if uid in heads and heads[uid] != dates:
            return True
        heads[uid] = dates
    spans = sorted(dates for dates in heads.values() if dates)
    return any(a[1] >= b[0] for a, b in zip(spans, spans[1:]))


def apply(session, plan):
    require(any(plan["pending"].values()), "没有可同步的晴历记录")
    session.note("正在核对两端版本…")
    current = preview(session)
    require(current["views"] == plan["views"] and current["pending"] == plan["pending"], CHANGED)
    views = plan["views"]
    # Both logs must match the approved preview before the first write.
    logs = {}
    for side in SIDES:
        view = views[side]
        rows = session.nodes[side].qingli_export(view["stamp"])
        require(index(rows) == view["entries"], CHANGED)
        logs[side] = rows

    additions = {}
    for side, peer in (SIDES, SIDES[::-1]):
        known = views[side]["entries"]
        additions[side] = [row for row in logs[peer] if row["Revision"].lower() not in known]
    merged = logs["desktop"] + additions["desktop"]
    expected = stamp_for(index(merged))
    conflict = _has_conflicts(merged)
    with journal.run("晴历同步", session) as log:
        for side in SIDES:
            delta = additions[side]
            if not delta:
                continue
            session.note("正在合并 · " + DIRECTIONS[side])
            try:
                saved = session.nodes[side].qingli_merge(views[side]["stamp"], delta, expected)
                require(saved == expected, CHANGED)
            except Exception:
                log.add("晴历", "数据更新", DIRECTIONS[side], "失败")
                raise
            log.add("晴历", "数据更新", DIRECTIONS[side])
        # Recheck both endpoints, including a source that received no changes.
        result = preview(session)
        require(
            all(view.get("stamp") == expected for view in result["views"].values()),
            "两端状态已变化，请重新检查。已合并的修改可以安全重试。",
        )
    result["completed"] = sum(map(len, additions.values()))
    result["conflict"] = conflict
    return result

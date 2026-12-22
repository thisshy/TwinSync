"""One explicit QingLi exchange, independent of desktop, handoff and Codex plans."""

import journal
import qingli_calendar as cal
from qingli_store import CHANGED, index, require, stamp_for

SIDES = ("desktop", "laptop")
DIRECTIONS = {"desktop": "笔记本 → 台式机", "laptop": "台式机 → 笔记本"}
LABELS = {"agenda": "日程与待办", "anniversary": "恋爱纪念日", "cycle": "周期与预测"}


def _scan(session, group):
    views = {}
    for side in SIDES:
        if side not in session.nodes:
            views[side] = {"issue": "未连接，请检查设备和线路"}
            continue
        node = session.nodes[side]
        views[side] = node.calendar_preview() if group == "calendar" else node.qingli_preview()
    if any("issue" in view for view in views.values()):
        return views, None
    a, b = (views[side]["entries"] for side in SIDES)
    require(
        all(a[key] == b[key] for key in a.keys() & b.keys()),
        "同一版本在两端内容不同，已停止合并。请在晴历中核对。",
    )
    return views, a | b


def preview(session, _waiting=None):
    """Compare metadata only. A disabled cycle feature never blocks the calendar."""
    plan = {"route": session.route, "pending": {}, "counts": {}, "conflicts": {}, "issues": {}}
    for group, field in (("calendar", "calendar_views"), ("cycle", "views")):
        views, union = _scan(session, group)
        plan[field] = views
        if union is None:
            plan["issues"][group] = {
                side: view["issue"] for side, view in views.items() if "issue" in view
            }
            continue
        if group == "calendar":
            plan["conflicts"] = cal.conflicts(union)
        for side in SIDES:
            missing = union.keys() - views[side]["entries"].keys()
            plan["pending"][side] = plan["pending"].get(side, 0) + len(missing)
            for rev in missing:
                kind = union[rev]["kind"] if group == "calendar" else "cycle"
                plan["counts"][kind] = plan["counts"].get(kind, 0) + 1
    return plan


def details(session, plan):
    """Called only on an explicit request to compare differing calendar versions."""
    ids = sorted(plan["conflicts"])
    require(ids and all(side in session.nodes for side in SIDES), CHANGED)
    result = {}
    for side in SIDES:
        stamp = plan["calendar_views"][side]["stamp"]
        items = session.nodes[side].calendar_details(stamp, ids)
        require(set(items) == set(ids), CHANGED)
        result[side] = items
    return result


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


def _prepare(session, views, calendar, choices):
    """Check both logs and prepare both deltas before writing either side."""
    logs = {}
    build_index = cal.calendar_index if calendar else index
    for side in SIDES:
        view = views[side]
        node = session.nodes[side]
        export = node.calendar_export if calendar else node.qingli_export
        rows = export(view["stamp"])
        require(build_index(rows) == view["entries"], CHANGED)
        logs[side] = rows
    extra = []
    if calendar:
        entries = views["desktop"]["entries"] | views["laptop"]["entries"]
        extra = cal.resolve(entries, logs, choices)
    additions = {}
    for side, peer in (SIDES, SIDES[::-1]):
        known = views[side]["entries"]
        additions[side] = [
            row for row in logs[peer] if row["Revision"].lower() not in known
        ] + extra
    merged = logs["desktop"] + additions["desktop"]
    expected = stamp_for(build_index(merged))
    return additions, expected, not calendar and _has_conflicts(merged)


def apply(session, plan, choices=None):
    require(any(plan["pending"].values()), "没有可同步的晴历记录")
    choices = choices or {}
    require(set(choices) == set(plan["conflicts"]), "请逐项核对冲突")
    session.note("正在核对两端版本…")
    current = preview(session)
    for field in ("views", "calendar_views", "pending", "conflicts"):
        require(plan[field] == current[field], CHANGED)
    jobs = []
    conflict = False
    for calendar, field in ((True, "calendar_views"), (False, "views")):
        views = current[field]
        if any("issue" in view for view in views.values()):
            continue
        if views["desktop"]["stamp"] == views["laptop"]["stamp"]:
            continue
        additions, expected, check = _prepare(session, views, calendar, choices)
        conflict = conflict or check
        jobs.append((calendar, field, additions, expected))
    with journal.run("晴历同步", session) as log:
        for calendar, field, additions, expected in jobs:
            for side in SIDES:
                delta = additions[side]
                if not delta:
                    continue
                session.note("正在合并 · " + DIRECTIONS[side])
                node = session.nodes[side]
                merge = node.calendar_merge if calendar else node.qingli_merge
                try:
                    saved = merge(current[field][side]["stamp"], delta, expected)
                    require(saved == expected, CHANGED)
                except Exception:
                    log.add("晴历", "数据更新", DIRECTIONS[side], "失败")
                    raise
                log.add("晴历", "数据更新", DIRECTIONS[side])
        result = preview(session)
        for _, field, _, expected in jobs:
            require(
                all(view.get("stamp") == expected for view in result[field].values()),
                "两端状态已变化，请重新检查。已合并的修改可以安全重试。",
            )
        require(
            result["issues"] == plan["issues"] and not any(result["pending"].values()),
            "检查期间有新的更改，请重新检查。",
        )
    result["completed"] = sum(current["pending"].values())
    result["conflict"] = conflict
    return result

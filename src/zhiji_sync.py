"""Manual Zhiji exchange using an existing TwinSync session. No polling, sockets or scheduled jobs."""

import journal
from zhiji_store import CHANGED, EDITABLE, SIDES, TYPES, kind_of, require, sha, unpack

DIRECTION = {"desktop": "笔记本 → 台式机", "laptop": "台式机 → 笔记本"}
TITLES = {
    "identity": "对话归属",
    "answer": "问题回答",
    "feedback": "反馈与收藏",
    "preference": "偏好设置",
}


def _pick(key, left, right, base):
    """Return source side, or None if the owner must choose."""
    if not left or not right:
        return "desktop" if left else "laptop"
    kind = kind_of(key)
    if kind in EDITABLE:
        previous = base.get(sha(key.encode()))
        if left[0] == previous:
            return "laptop"
        if right[0] == previous:
            return "desktop"
        if previous or left[2] != right[2]:
            return None

    # Thread labels and daily entries follow their source time, not import order.
    def rank(row):
        source_time = (
            row[4]
            if kind in {"thread", "reflection", "report"} and not (left[3] or right[3])
            else 0
        )
        return (source_time, row[1], row[2], row[0])

    return "desktop" if rank(left) > rank(right) else "laptop"


def _orders(plan, choices):
    views = plan["views"]
    owners = views["desktop"]["owners"] | views["laptop"]["owners"]
    pairs = plan["changes"]
    selected = {}
    for key, by_side in pairs.items():
        kind = kind_of(key)
        source = choices.get(key) or _pick(
            key, by_side["desktop"], by_side["laptop"], views["desktop"]["base"]
        )
        if not source:
            plan["conflicts"][key] = TITLES[kind]
            continue
        selected[key] = source
        if kind == "identity":
            owners[key.partition(":")[2]] = by_side[source][4]
    excluded = {tid for tid, value in owners.items() if value != "mine"}
    moves = {side: {} for side in SIDES}
    erase = {side: [] for side in SIDES}
    for key, source in selected.items():
        by_side = pairs[key]
        kind = kind_of(key)
        target = "laptop" if source == "desktop" else "desktop"
        value = by_side[source]
        tid = key.split(":", 2)[1]
        # An exclusion is authoritative, even if the peer added messages offline.
        # Exchange only deletion markers for the affected material.
        if (kind in {"thread", "message"} and tid in excluded) or any(
            excluded.intersection(r[5]) for r in by_side.values() if r
        ):
            for side, row in by_side.items():
                if not row or not row[3]:
                    erase[side].append(key)
        else:
            if (
                kind in {"thread", "message"}
                and owners.get(tid) == "mine"
                and value[3]
                and by_side[target]
                and not by_side[target][3]
            ):
                source, target = target, source
                value = by_side[source]
            moves[target][key] = value
    return moves, erase


def preview(session, _waiting=None):
    views = {}
    issues = {}
    for side in SIDES:
        if side not in session.nodes:
            issues[side] = "未连接，请检查设备和线路"
            continue
        view = session.nodes[side].zhiji_preview()
        if "issue" in view:
            issues[side] = view["issue"]
        else:
            views[side] = view
    plan = dict(
        route=session.route,
        issues=issues,
        views=views,
        changes={},
        pending={},
        counts={},
        conflicts={},
    )
    if issues:
        return plan
    a, b = (views[side]["groups"] for side in SIDES)
    different = sorted(k for k in a.keys() | b.keys() if a.get(k) != b.get(k))
    if different:
        indexes = {
            side: unpack(session.nodes[side].zhiji_index(views[side]["stamp"], different))
            for side in SIDES
        }
        for key in sorted(indexes["desktop"].keys() | indexes["laptop"].keys()):
            rows = {side: indexes[side].get(key) for side in SIDES}
            if all(rows.values()) and rows["desktop"][0] == rows["laptop"][0]:
                continue
            plan["changes"][key] = rows
        require(plan["changes"], CHANGED)
    moves, erase = _orders(plan, {})
    for side in SIDES:
        plan["pending"][side] = len(moves[side]) + len(erase[side])
        for key in [*moves[side], *erase[side]]:
            group = TYPES[kind_of(key)]
            plan["counts"][group] = plan["counts"].get(group, 0) + 1
    return plan


def details(session, plan):
    keys = sorted(plan["conflicts"])
    require(keys and all(side in session.nodes for side in SIDES), CHANGED)
    result = {}
    for side in SIDES:
        values = session.nodes[side].zhiji_details(plan["views"][side]["stamp"], keys)
        require(set(values) == set(keys), CHANGED)
        result[side] = values
    return result


def apply(session, plan, choices=None):
    choices = choices or {}
    require(not plan["issues"] and plan["changes"], "没有可同步的知己记录。")
    require(
        choices.keys() == plan["conflicts"].keys() and all(v in SIDES for v in choices.values()),
        "请先逐项核对冲突。",
    )
    session.note("正在核对两台电脑上的知己记录…")
    current = preview(session)
    require(
        all(current[k] == plan[k] for k in ("views", "changes", "conflicts", "issues")), CHANGED
    )
    moves, erase = _orders(current, choices)
    nodes = session.nodes
    stamps = {side: current["views"][side]["stamp"] for side in SIDES}
    parcels = {}
    # Both exports must succeed before either machine starts writing.
    for side, peer in (SIDES, SIDES[::-1]):
        if moves[side] or erase[side]:
            parcels[side] = nodes[peer].zhiji_export(stamps[peer], sorted(moves[side]))
    total = 0
    with journal.run("知己同步", session) as log:
        for side, packet in parcels.items():
            session.note("正在合并知己 · " + DIRECTION[side])
            try:
                count = nodes[side].zhiji_merge(stamps[side], packet, moves[side], erase[side])
                require(count == len(moves[side]) + len(erase[side]), CHANGED)
            except Exception:
                log.add("知己", "数据更新", DIRECTION[side], "失败")
                raise
            total += count
            log.add("知己", f"{count} 项更新", DIRECTION[side])
        session.note("正在复查知己记录…")
        result = preview(session)
        require(not result["issues"] and not result["changes"], CHANGED)
        nodes["desktop"].zhiji_mark(result["views"]["desktop"]["stamp"])
    result["completed"] = total
    return result

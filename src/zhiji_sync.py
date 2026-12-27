"""Explicit, one-way Zhiji snapshot replacement. Preview exchanges fingerprints only."""

import journal
from zhiji_store import CHANGED, SIDES, TYPES, kind_of, require, unpack

PEER = {"laptop": "desktop", "desktop": "laptop"}
DIRECTION = {"laptop": "笔记本 → 台式机", "desktop": "台式机 → 笔记本"}
CATEGORIES = tuple(dict.fromkeys([*TYPES.values(), "后来呢与来信"]))


def category(key):
    if key.startswith(("feedback:letter:", "feedback:journey:", "feedback:read:")):
        return "后来呢与来信"
    return TYPES[kind_of(key)]


def breakdown(changes, source):
    """Count visible effects separately from internal deletion markers."""
    counts = {name: [0, 0, 0] for name in CATEGORIES}
    target = PEER[source]
    markers = 0
    for key, pair in changes.items():
        before = bool(pair[target] and not pair[target][1])
        after = bool(pair[source] and not pair[source][1])
        if not before and not after:
            markers += 1
            continue
        column = 1 if before and after else 2 if before else 0
        counts[category(key)][column] += 1
    return dict(counts=counts, totals=list(map(sum, zip(*counts.values()))), markers=markers)


def preview(session, _waiting=None):
    views, issues = {}, {}
    for side in SIDES:
        if side not in session.nodes:
            issues[side] = "未连接，请检查设备和线路"
            continue
        view = session.nodes[side].zhiji_preview()
        if "issue" in view:
            issues[side] = view["issue"]
        else:
            views[side] = view
    plan = dict(route=session.route, issues=issues, views=views, changes={}, directions={})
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
            if rows["desktop"] != rows["laptop"]:
                plan["changes"][key] = rows
        require(plan["changes"], CHANGED)
    plan["directions"] = {side: breakdown(plan["changes"], side) for side in SIDES}
    return plan


def apply(session, plan, source):
    require(source in SIDES, "请明确选择作为来源的电脑。")
    require(not plan["issues"] and plan["changes"], "没有可覆盖的知己记录。")
    target = PEER[source]
    sender, receiver = session.nodes[source], session.nodes[target]
    views = plan["views"]
    session.note("正在核对两台电脑上的知己记录…")
    for side in SIDES:
        require(session.nodes[side].zhiji_preview() == views[side], CHANGED)

    changes = plan["changes"]
    expected = {k: pair[source] for k, pair in changes.items() if pair[source] is not None}
    remove = [k for k, pair in changes.items() if pair[source] is None]
    direction = DIRECTION[source]
    with journal.run("知己单向同步", session) as log:
        try:
            session.note("正在读取来源数据 · " + direction)
            packet = sender.zhiji_export(views[source]["stamp"], sorted(expected))
            session.note("正在覆盖并核对目标端 · " + direction)
            count = receiver.zhiji_replace(
                views[target]["stamp"], packet, expected, remove, views[source]["groups"]
            )
            require(count == len(changes), CHANGED)
        except Exception:
            log.add("知己", "单向同步", direction, "失败")
            raise
        added, changed, removed = plan["directions"][source]["totals"]
        log.add("知己", f"新增 {added} · 改写 {changed} · 移除 {removed}", direction)
    try:
        result = preview(session)
    except Exception as exc:
        raise RuntimeError("目标端已写入，未能复查两端，请重新检查。") from exc
    result["completed"] = source
    return result

"""Shared confirmation-to-verification workflow for Codex and device handoff."""

import core as c
import cx_plan as cx
import journal
from cx_chats import ensure
from sync import LABEL


class Cancelled(Exception):
    pass


def pending_git(row):
    ref = (row.get("desktop") or row.get("laptop") or {}).get("ref")
    return not ref or any(
        x.get("head") != ref
        or any(x.get(k) for k in ("missing", "changes", "keys", "rules", "err", "error"))
        for x in row.values()
    )


def counts(p):
    if not p:
        return 0, 0, 0
    return (
        len(p["ops"]) + len(p["dirs"]) + len(p.get("moves", ())),
        sum(pending_git(row) for row in p["git"].values()),
        len(p["conf"]) + len(p["deleted"]),
    )


def preview(session, scope, flags, source=""):
    ensure(len(session.nodes) == 2, "双机连接未建立，请确认另一端已开机且 Tailscale 在线。")
    # None means standalone Codex. [] is the full set of folders in the main UI.
    ordinary = session.scan("all", list(scope), False, True) if scope is not None else None
    error = ""
    if flags or source:
        try:
            plan = cx.scan(session, flags, source)
        except Exception as e:
            if scope is None:
                raise
            error = "Codex 未完成检查 · " + str(e)[:200]
            plan = None
    else:
        ensure(scope is not None, "请至少选择一类 Codex 内容")
        plan = None
    if not plan:
        plan = dict(rows=[], running=[], flags=[], counts=[0, 0], projects=[], same={})
    return dict(
        ordinary=ordinary, codex=plan, scope=scope, flags=list(flags), source=source, error=error
    )


def issues(snapshot):
    p = snapshot["ordinary"]
    notes = list(p["errors"]) if p else []
    if snapshot["error"]:
        notes.append(snapshot["error"])
    if p and p.get("blocked"):
        notes.append(f"跳过受保护路径 {len(p['blocked'])} 处")
    return notes


def wait_idle(session, sides, wait, cancel, notify):
    """Only a user-confirmed wait may block. No process is ever terminated."""
    ensure(len(session.nodes) == 2, "另一台电脑离线，请重新扫描")
    seen = set()
    while True:
        if cancel.is_set():
            raise Cancelled()
        busy = [s for s in sorted(sides) if session.nodes[s].cx_busy()]
        if not busy:
            if not seen:
                break
            # Let the shell finish flushing its stores before the last check.
            if cancel.wait(1):
                raise Cancelled()
            if not any(session.nodes[s].cx_busy() for s in sides):
                break
            continue
        names = "、".join(LABEL[s] for s in busy)
        ensure(wait, "请先完全退出" + names + "的 Codex，尚未写入。")
        seen.update(busy)
        notify("请完全退出" + names + "上的 Codex 和命令行。退出后自动继续，可取消等待。")
        if cancel.wait(2):
            raise Cancelled()
    if cancel.is_set():
        raise Cancelled()
    return seen


def _review(session, snap, jobs):
    # Nothing that was skipped, started or edited during the wait is auto-approved.
    fresh = cx.scan(session, snap["flags"], snap["source"])
    available = [j for r in fresh["rows"] for opt in r["choices"].values() for j in opt]
    ensure(
        all(j in available for j in jobs),
        "等待期间所选 Codex 内容发生变化，请重新扫描并确认，尚未写入。",
    )


def _ordinary(session, plan, actions):
    ensure(not plan["errors"], "桌面扫描有错误，请修复后重新扫描。")
    errors = []
    if (
        plan["ops"]
        or plan["dirs"]
        or plan.get("moves")
        or any(pending_git(x) for x in plan["git"].values())
        or any(plan["base"].get(k) != v for k, v in plan["equal"].items())
    ):
        _, errors = session.apply(dict(plan, removals=[]), True)
    if actions and not errors:
        # The file phase updates baseline records on this same locked session.
        base = session.nodes["desktop"].base_get()
        ensure(
            all(base.get(k) == plan["base"].get(k) for k in actions),
            "冲突文件记录发生变化，已停止处理。",
        )
        _, errors = session.resolve(dict(plan, base=base), actions)
    return errors


def execute(session, snapshot, jobs, actions, wait, reopen, cancel, notify):
    p = snapshot["ordinary"]
    target = c.OTHER if p is not None else ""
    plan = snapshot["codex"]
    required = cx.receivers(jobs)
    if p:
        ensure(not p["errors"], "文件或仓库尚未核实，请先处理扫描提示。")
    seen = wait_idle(session, required, wait, cancel, notify)
    if seen:
        session.note("重新核对等待期间的变化")
        _review(session, snapshot, jobs)
    if cancel.is_set():
        raise Cancelled()
    notify("")
    if cancel.is_set():
        raise Cancelled()
    session.cancel_event = cancel
    if p:
        ensure(
            session.nodes["desktop"].base_get() == p.get("base", {}),
            "等待期间同步记录已变化，请重新扫描。",
        )
    title = "切换到" + LABEL[target] if target else "Codex 同步"
    errors = []
    notes = []
    done = 0
    with journal.run(title, session) as log:
        try:
            if p:
                errors.extend(_ordinary(session, p, actions))
            if jobs and not errors:
                done = cx.apply(session, plan, jobs)
            elif jobs:
                errors.append("桌面同步有未完成项，尚未写入 Codex。")
        except Exception as exc:
            errors.append(str(exc))
        session.note("正在复查两台设备的差异")
        try:
            after = preview(session, snapshot["scope"], snapshot["flags"], snapshot["source"])
            if after["error"]:
                errors.append(after["error"])
            if after["ordinary"]:
                errors.extend(after["ordinary"]["errors"])
        except Exception as exc:
            errors.append("复查未完成 · " + str(exc))
            after = None
        if errors:
            log.fail()
        if reopen and not errors and not cancel.is_set():
            opened = {s for s in required if LABEL[s] in plan["running"]} | seen
            for side in [target] if target else sorted(opened):
                session.note("正在打开" + LABEL[side] + "的 Codex")
                try:
                    notes.append(LABEL[side] + "的 Codex " + session.nodes[side].reopen_codex())
                except Exception as e:
                    notes.append(LABEL[side] + "未确认启动 Codex，请手动打开。" + str(e)[:90])
    return dict(after=after, errors=errors, notes=notes, done=done)


def report(result):
    snapshot = result["after"]
    if not snapshot:
        return "同步结果待核实，请重新扫描。"
    p = snapshot["ordinary"]
    f, g, x = counts(p)
    remaining = len(snapshot["codex"]["rows"])
    if result["errors"]:
        return "有未完成项，请查看结果并重新核对。"
    if not p:
        return (
            f"已传输 {result['done']} 项，复查后还有 {remaining} 项差异或跳过项。"
            if remaining
            else "已复查，所选 Codex 范围没有剩余差异。"
        )
    if not (f + g + x + remaining) and not issues(snapshot):
        return LABEL[c.OTHER] + "已就绪，已核对所选范围。"
    details = [
        f"{n} 项{kind}"
        for n, kind in (
            (f, "文件或目录"),
            (g, "仓库"),
            (x, "冲突与删除"),
            (remaining, "Codex 差异或跳过项"),
        )
        if n
    ]
    if issues(snapshot):
        details.append("扫描提示")
    return "复查后仍有" + "、".join(details) + "。"

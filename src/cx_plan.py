"""Plan the independent Codex page. No writes during planning."""

import time
import uuid
from collections import defaultdict

import journal
from cx_chats import ensure, match, update_order, valid_id
from cx_store import filetype, skill_allowed
from network_info import Rate
from sync import LABEL

D, L = "desktop", "laptop"
OTHER = {D: L, L: D}


def twin_id(uid, side):
    # Recognize pre-2.2.3 mirrors only. New transfers always use the original ID.
    return str(uuid.uuid5(uuid.UUID(uid), "TwinSync-2.1/" + side))


def entry(kind, title, status, choices=None, project="", when=0, checked=True, tip=""):
    return dict(
        kind=kind,
        title=title,
        status=status,
        choices=choices or {},
        project=project,
        date=when,
        checked=bool(choices and checked),
        tip=tip,
    )


def chat_job(side, uid, info, old=None, *, offset=0, prefix="", fork=None):
    job = dict(
        kind="chat",
        side=side,
        src_id=uid,
        dest_id=uid,
        src=info,
        dst=old,
        offset=offset,
        prefix=prefix,
    )
    if fork:
        job["fork"] = fork
    return job


def chat_plan(nodes, inv, note):
    ensure(inv[D]["schema"] == inv[L]["schema"], "两端 Codex 数据库结构不一致")
    rows = {s: inv[s]["rows"] for s in OTHER}
    ids = {s: set(inv[s]["ids"]) for s in OTHER}
    keys = set(rows[D]) | set(rows[L])
    # Older releases generated a separate ID for each copy. Leave those copies local.
    mirrors = {twin_id(uid, side) for side in OTHER for uid in ids[side] if valid_id(uid)}
    results = []

    def compare(side, uid):
        other = OTHER[side]
        x, y = rows[side][uid], rows[other].get(uid)

        def line(status, job=None, tip=""):
            choices = {}
            if job:
                source = job["side"]
                choices[LABEL[source] + " → " + LABEL[OTHER[source]]] = [job]
            title = job["src"]["title"] if job else x["title"]
            results.append(
                entry(
                    "聊天",
                    title,
                    status,
                    choices,
                    x["project"] or "无项目",
                    max(x["date"], y["date"] if y else 0),
                    tip=tip or status,
                )
            )

        if x["reason"] or (y and y["reason"]):
            return line(x["reason"] or y["reason"])
        if not y and uid in ids[other]:
            return line("另一端已存在，超出同步范围")
        if x["owner"] and any(inv[s]["owner"] != x["owner"] for s in OTHER):
            return line("对话账号不匹配")
        match(x["project"], inv[other]["projects"])
        if not y:
            return line(f"新增 · {x['count']} 轮", chat_job(side, uid, x))
        if y["owner"] and any(inv[s]["owner"] != y["owner"] for s in OTHER):
            return line("对话账号不匹配")
        if x["project"].casefold() != y["project"].casefold():
            return line("两端项目不同，跳过更新")
        match(y["project"], inv[side]["projects"])
        n1, h1 = nodes[side].cx_probe(uid, x, uid)
        n2, h2 = nodes[other].cx_probe(uid, y, uid)
        if h1 == h2:
            return
        if n1 != n2:
            sender, new, old, n, prefix = (side, x, y, n2, h2) if n1 > n2 else (other, y, x, n1, h1)
            if nodes[sender].cx_probe(uid, new, uid, n)[1] == prefix:
                return line(
                    f"续传 · {old['count']} → {new['count']} 轮",
                    chat_job(sender, uid, new, old, offset=n, prefix=prefix),
                )

        # Neither log extends the other. Compare Codex's timestamps, never file dates or sizes.
        if x["owner"] != y["owner"]:
            return line("分叉 · 账号不同，跳过")
        order = update_order(x, y)
        if not order:
            return line(
                "分叉 · 更新时间相同，跳过", tip="无法判断哪边更新，请在要保留的一端续聊后重扫。"
            )
        sender, new, old, src_hash, dst_hash = (
            (side, x, y, h1, h2) if order > 0 else (other, y, x, h2, h1)
        )
        job = chat_job(sender, uid, new, old, fork={"src": src_hash, "dst": dst_hash})
        stamps = [
            LABEL[s] + " " + time.strftime("%m-%d %H:%M:%S", time.localtime(r["date"]))
            for s, r in ((side, x), (other, y))
        ]
        line(
            "分叉 · 新版覆盖旧版",
            job,
            "\n".join(
                stamps
                + [
                    f"保留{LABEL[sender]}的 {new['count']} 轮，覆盖另一端的 {old['count']} 轮。覆盖前自动备份。"
                ]
            ),
        )

    def recent(uid):
        return max(rows[s].get(uid, {}).get("date", 0) for s in OTHER)

    for uid in sorted(keys - mirrors, key=recent, reverse=True):
        side = D if uid in rows[D] else L
        try:
            ensure(valid_id(uid), "不支持的会话编号")
            compare(side, uid)
        except ValueError as exc:
            r = rows[side][uid]
            results.append(
                entry(
                    "聊天", r["title"], str(exc), project=r["project"] or "无项目", when=r["date"]
                )
            )
    return results


def preferences_plan(inv, seen):
    groups = defaultdict(dict)
    same = {}
    left, right = inv[D]["files"], inv[L]["files"]
    for key in sorted(set(left) | set(right)):
        if not all(skill_allowed(key, inv[side].get("skill_allowlist")) for side in OTHER):
            continue
        a, b = left.get(key), right.get(key)
        if a == b:
            same[key] = a
            continue
        kind = filetype(key)
        title = key.split("/")[1] if kind == "技能" else key
        prior = seen.get(key)
        if not a or not b:
            side = "absent" if prior else D if a else L
        else:
            side = L if prior == a else D if prior == b else "conflict"
        groups[(kind, title, side)][key] = [a, b]
    rows = []
    for (kind, title, direction), files in groups.items():
        choices = {}
        for s in OTHER:
            if direction not in (s, "conflict"):
                continue
            label = LABEL[s] + " → " + LABEL[OTHER[s]]
            choices[label] = [
                dict(
                    kind="files",
                    side=s,
                    items={k: pair if s == D else pair[::-1] for k, pair in files.items()},
                )
            ]
        status = (
            "单边移除，保留原状"
            if direction == "absent"
            else "版本不同，请选方向"
            if direction == "conflict"
            else "新增或更新"
        ) + (" · " + str(len(files)) + " 个文件" if len(files) > 1 else "")
        rows.append(
            entry(
                kind,
                title,
                status,
                choices,
                checked=direction in OTHER,
                tip="\n".join(files)[:3500],
            )
        )
    return rows, same


def scan(session, flags, mem_source=""):
    nodes = session.nodes
    ensure(len(nodes) == 2, "需要两台电脑同时在线。" + " ".join(session.errors)[:250])
    if mem_source:
        flags = [k for k in flags if k != "notes"] + ["memory"]
    ensure(flags, "请至少勾选一项")
    now = int(time.time())
    inv = {}
    for side in OTHER:
        session.note("读取" + LABEL[side] + "的 Codex 索引")
        inv[side] = nodes[side].cx_scan(flags, now)
    rows = []
    if "chats" in flags:
        session.note("核对最近 14 天对话、项目和更新时间")
        rows += chat_plan(nodes, inv, session.note)
    add, same = preferences_plan(inv, nodes[D].cx_prior())
    rows.extend(add)
    if mem_source:
        dst = OTHER[mem_source]
        label = LABEL[mem_source] + " → " + LABEL[dst]
        job = dict(
            kind="memory", side=mem_source, src=inv[mem_source]["memory"], dst=inv[dst]["memory"]
        )
        if job["src"] != job["dst"]:
            rows.append(
                entry(
                    "完整记忆",
                    "两版记忆目录、笔记和数据库",
                    "覆盖接收端全部记忆",
                    {label: [job]},
                    checked=False,
                )
            )
    return dict(
        rows=rows,
        same=same,
        running=[LABEL[s] for s in OTHER if inv[s]["running"]],
        counts=[len(inv[s].get("rows", {})) for s in OTHER],
        flags=flags,
        projects=sorted(
            {x["name"] for x in inv[D].get("projects", {}).values()}
            & {x["name"] for x in inv[L].get("projects", {}).values()}
        ),
    )


def receivers(jobs):
    return {OTHER[j["side"]] for j in jobs if j["kind"] in ("chat", "memory")} | {
        j["side"] for j in jobs if j["kind"] == "memory"
    }


def apply(session, plan, jobs):
    with journal.run("Codex 同步", session) as log:
        return _apply(session, plan, jobs, log)


def _apply(session, plan, jobs, log):
    nodes = session.nodes
    ensure(len(nodes) == 2, "另一台电脑离线，请重新扫描")
    ensure(jobs, "没有勾选同步内容")
    allowed = [j for r in plan["rows"] for opt in r["choices"].values() for j in opt]
    ensure(all(j in allowed for j in jobs), "同步清单已改变")
    busy = [LABEL[s] for s in receivers(jobs) if nodes[s].cx_busy()]
    ensure(not busy, "请先完全退出以下设备的 Codex 再试，尚未开始写入。" + "、".join(busy))
    done = 0
    for idx, job in enumerate(jobs, 1):
        s = job["side"]
        peer = OTHER[s]
        a = nodes[s]
        b = nodes[peer]
        title = f"{idx}/{len(jobs)}  {LABEL[s]} → {LABEL[peer]}"
        session.note("校验并打包  " + title)
        committed = False
        try:
            meta = a.cx_export(job)
            b.cx_receive()
            sent = 0
            rate = Rate()
            last = 0
            while sent < meta[0]:
                block = a.cx_pull()
                ensure(block, "传输中断")
                b.cx_push(block)
                sent += len(block)
                when = time.monotonic()
                speed = rate.add(len(block))
                if when - last > 0.25 or sent == meta[0]:
                    session.note(f"{title}    {sent / meta[0]:.0%}    {speed / 1048576:.1f} MB/s")
                    if getattr(session, "progress", None):
                        session.progress(sent, meta[0], speed)
                    last = when
            session.note("接收端备份与校验  " + title)
            b.cx_commit(job, meta)
            committed = True
            done += 1
            log.codex(job)
            if job["kind"] == "files":
                nodes[D].cx_record({k: v[0] for k, v in job["items"].items()})
            journal.legacy("Codex · " + title + " · " + job["kind"] + " · 已完成")
        except Exception as exc:
            if not committed:
                log.codex(job, False)
            raise RuntimeError(f"已完成 {done} 项，第 {idx} 项未确认，请重扫。{exc}") from exc
        finally:
            try:
                a.cx_clear()
            finally:
                b.cx_clear()
    if plan["same"]:
        nodes[D].cx_record(plan["same"])
    return done

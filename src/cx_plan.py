"""Plan the independent Codex page. No writes during planning."""

import time
import uuid
from collections import defaultdict

import journal
from cx_chats import ensure, match, valid_id
from cx_store import filetype
from network_info import Rate
from sync import LABEL

D, L = "desktop", "laptop"
OTHER = {D: L, L: D}


def twin_id(uid, side):
    # Reproducible, independent copies. Preserve both original IDs on their home devices.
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


def chat_job(side, a, b, info, old=None, branch="", offset=0, prefix=""):
    return dict(
        kind="chat",
        side=side,
        src_id=a,
        dest_id=b,
        src=info,
        dst=old,
        branch=branch,
        offset=offset,
        prefix=prefix,
    )


def chat_plan(nodes, inv, note):
    ensure(inv[D]["schema"] == inv[L]["schema"], "两端 Codex 数据库结构不一致")
    rows = {s: inv[s]["rows"] for s in OTHER}
    ids = {s: set(inv[s]["ids"]) for s in OTHER}
    keys = set(rows[D]) | set(rows[L])
    # Match already split pairs by origin. Never resurrect an archived counterpart.
    mirrors = {
        (s, uid): twin_id(uid, s)
        for s in OTHER
        for uid in ids[s]
        if valid_id(uid) and twin_id(uid, s) in ids[OTHER[s]]
    }
    targets = set(mirrors.values())
    results = []
    for (s, uid), mirror in mirrors.items():
        y = rows[OTHER[s]].get(mirror)
        if uid not in rows[s] and y:
            results.append(
                entry(
                    "聊天",
                    y["title"],
                    "原对话超出同步范围，保留分支",
                    project=y["project"] or "无项目",
                    when=y["date"],
                )
            )

    def compare(side, a, b, split=False):
        other = OTHER[side]
        x = rows[side].get(a)
        y = rows[other].get(b)
        if not x:
            return

        def line(status, choices=None, checked=True, tip=""):
            results.append(
                entry(
                    "聊天",
                    x["title"],
                    status,
                    choices,
                    x["project"] or "无项目",
                    max(x["date"], y["date"] if y else 0),
                    checked,
                    tip or status,
                )
            )

        if x["reason"] or (y and y["reason"]):
            return line(x["reason"] or y["reason"])
        if not y and b in ids[other]:
            return line("另一端已存在，超出同步范围")
        if x["owner"] and (inv[other]["owner"] != x["owner"] or inv[side]["owner"] != x["owner"]):
            return line("对话账号不匹配")
        match(x["project"], inv[other]["projects"])
        if not y:
            action = LABEL[side] + " → " + LABEL[other]
            branch = LABEL[side] + "分支" if split else ""
            return line(
                ("独立分支" if split else "新增") + f" · {x['count']} 轮",
                {action: [chat_job(side, a, b, x, branch=branch)]},
            )
        if y["owner"] and inv[side]["owner"] != y["owner"]:
            return line("接收端账号不匹配")
        match(y["project"], inv[side]["projects"])
        n1, h1 = nodes[side].cx_probe(a, x, a)
        n2, h2 = nodes[other].cx_probe(b, y, a)
        if h1 == h2:
            if x["project"] != y["project"]:
                return line("两端已有聊天的项目归属不同，保留原状")
            return
        long, sid, did, new, old, n, expected = (
            (side, a, b, x, y, n2, h2) if n1 > n2 else (other, b, a, y, x, n1, h1)
        )
        if n1 != n2 and nodes[long].cx_probe(sid, new, a, n)[1] == expected:
            if new["project"].casefold() != old["project"].casefold():
                return line("两端项目不同，跳过更新")
            peer = OTHER[long]
            # Verify the receiver's physical prefix after logical branch matching.
            target_hash = nodes[peer].cx_probe(did, old, did)[1] if did != a else expected
            if nodes[long].cx_probe(sid, new, did, n)[1] != target_hash:
                return line("分支引用不同，跳过更新")
            return line(
                f"续传 · {old['count']} → {new['count']} 轮",
                {
                    LABEL[long] + " → " + LABEL[peer]: [
                        chat_job(long, sid, did, new, old, offset=n, prefix=target_hash)
                    ]
                },
            )
        if split:
            return line("独立分支再次分叉，双方原件保留")
        jobs = []
        for source, meta in [(side, x), (other, y)]:
            new_id = twin_id(a, source)
            ensure(new_id not in ids[OTHER[source]], "分支编号已在另一端使用")
            jobs.append(chat_job(source, a, new_id, meta, branch=LABEL[source] + "分支"))
        line(
            "分叉 · " + str(x["count"]) + " / " + str(y["count"]) + " 轮",
            {"双方各保留两份": jobs},
            True,
            "两台电脑均保留本机原对话，另一端以独立分支导入，各自保留原项目。",
        )

    for uid in sorted(
        keys - targets,
        key=lambda k: max(rows[s].get(k, {}).get("date", 0) for s in OTHER),
        reverse=True,
    ):
        s = D if uid in rows[D] else L
        try:
            ensure(valid_id(uid), "不支持的会话编号")
            if (D, uid) in mirrors or (L, uid) in mirrors:
                for source in OTHER:
                    if uid in rows[source]:
                        compare(source, uid, twin_id(uid, source), True)
            else:
                compare(s, uid, uid)
        except ValueError as e:
            r = rows[s][uid]
            results.append(
                entry("聊天", r["title"], str(e), project=r["project"] or "无项目", when=r["date"])
            )
    return results


def preferences_plan(inv, seen):
    groups = defaultdict(dict)
    same = {}
    left, right = inv[D]["files"], inv[L]["files"]
    for key in sorted(set(left) | set(right)):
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
        session.note("核对最近 14 天对话、项目和分支")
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

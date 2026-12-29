"""Plan the independent Codex page. No writes during planning."""

import time
import uuid
from collections import defaultdict
from datetime import UTC, datetime

import core as c
import cx_names
import cx_transfer
import journal
from cx_chats import DAYS, ensure, match, project_hash, same_history, update_order, valid_id
from cx_store import filetype, skill_allowed
from file_changes import checkpoint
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


def project_side(x, y, prior, order):
    # A sidebar move need not change the last message timestamp.
    if prior == project_hash(x["project"]):
        return L
    if prior == project_hash(y["project"]):
        return D
    return (D if order > 0 else L) if order else c.SIDE


def metadata_job(side, uid, src, dst, digests, *, move=False, rename=False):
    job = chat_job(side, uid, src, dst)
    job.update(metadata_only=True, src_digest=digests[side], dst_digest=digests[OTHER[side]])
    if move:
        job.update(project=src["project"], project_only=not rename)
    if rename:
        job["rename"] = True
    return job


def older_changes(inv):
    a, b = (inv[s].get("older", {}) for s in OTHER)
    return {uid for uid in a.keys() & b.keys() if a[uid] != b[uid]}


def older_choices(uid, pair, inv, digests, prior, prior_name, now):
    """An old message timestamp cannot decide a sidebar edit. Never offer body transfer."""
    x, y = pair[D], pair[L]
    moved = x["project"].casefold() != y["project"].casefold()
    renamed = x["name"] != y["name"]
    project = None
    if moved and prior in {project_hash(i["project"]) for i in pair.values()}:
        project = project_side(x, y, prior, 0)
    name = None
    reason = ""
    if renamed:
        name, reason = cx_names.decision(x, y, prior_name)
        if name and not prior_name:
            stamp = pair[name]["named_at"]
            cutoff = datetime.fromtimestamp(now - DAYS * 86400, UTC).isoformat(
                timespec="microseconds"
            )
            if not stamp or stamp < cutoff:
                name = None
                reason = "无近期改名记录"
    options = {}
    for p in list(OTHER) if moved and not project else [project]:
        if p:
            try:
                match(pair[p]["project"], inv[OTHER[p]]["projects"])
            except ValueError:
                continue
        for n in list(OTHER) if renamed and not name else [name]:
            side = p or n
            if not side:
                continue
            job = metadata_job(
                side, uid, pair[side], pair[OTHER[side]], digests, move=moved, rename=n == side
            )
            job["older_pair"] = True
            if n and n != side:
                job.update(rename_source=True, project_only=False)
            fields = []
            if p:
                fields.append(LABEL[p] + "归属")
            if n:
                fields.append(LABEL[n] + "名称")
            options["用" + "、".join(fields)] = [job]
    return options, bool((moved and not project) or (renamed and not name)), reason


def probe_many(node, expected, limits=None, session=None):
    """One response per ID: digest fields or a reason to skip just this row."""
    results = {}
    ids = list(expected)
    for start in range(0, len(ids), 64):
        checkpoint(session)
        batch = {uid: expected[uid] for uid in ids[start : start + 64]}
        try:
            if len(batch) == 1:
                uid, info = next(iter(batch.items()))
                limit = limits[uid] if limits is not None else None
                results[uid] = node.cx_probe(uid, info, uid, limit, limit is None)
            else:
                bounds = {uid: limits[uid] for uid in batch} if limits is not None else None
                reply = node.cx_probe_batch(batch, bounds)
                ensure(reply.keys() == batch.keys(), "批量核验结果不完整，请重新扫描")
                results.update(reply)
        except (ConnectionError, TimeoutError):
            raise
        except (ValueError, RuntimeError, OSError) as exc:
            results.update(dict.fromkeys(batch, str(exc)[:180] or "会话核验失败"))
    return results


def _body_source(order, left_size, right_size):
    return D if order > 0 or (not order and left_size > right_size) else L


def _compare_logs(nodes, rows, keys, inv, older):
    # Only request digests for supported pairs under the same current account.
    pairs = []
    for uid in keys & rows[D].keys() & rows[L].keys():
        x, y = rows[D][uid], rows[L][uid]
        if not valid_id(uid) or x["reason"] or y["reason"] or x["owner"] != y["owner"]:
            continue
        if not x["owner"] or all(inv[s]["owner"] == x["owner"] for s in OTHER):
            pairs.append(uid)
    full = {s: probe_many(nodes[s], {k: rows[s][k] for k in pairs}) for s in OTHER}
    limits = {s: {} for s in OTHER}
    for uid in pairs:
        a, b = full[D][uid], full[L][uid]
        if uid in older or isinstance(a, str) or isinstance(b, str):
            continue
        if a[1] == b[1] or a[2] == b[2]:
            continue
        order = update_order(rows[D][uid], rows[L][uid])
        source = _body_source(order, a[0], b[0])
        target = OTHER[source]
        size, _, _, end = full[source][uid]
        n = full[target][uid][0]
        # Use uncompressed lengths. A settings-only tail may need a reverse prefix too.
        if size > n:
            limits[source][uid] = n
        if end < min(size, n) and rows[source][uid]["count"] < rows[target][uid]["count"]:
            limits[target][uid] = end
    prefixes = {
        s: probe_many(nodes[s], {k: rows[s][k] for k in limits[s]}, limits[s]) for s in OTHER
    }
    return full, prefixes


def _verified(probes, side, uid):
    value = probes[side][uid]
    if isinstance(value, str):
        raise ValueError(LABEL[side] + " · " + value)
    return value


def chat_plan(nodes, inv, note, now=None, same_projects=None, same_names=None):
    ensure(inv[D]["schema"] == inv[L]["schema"], "两端 Codex 数据库结构不一致")
    rows = {s: inv[s]["rows"].copy() for s in OTHER}
    ids = {s: set(inv[s]["ids"]) for s in OTHER}
    older = older_changes(inv)
    keys = set(rows[D]) | set(rows[L]) | older
    keys.difference_update(inv[D].get("kept", ()))
    # Older releases generated a separate ID for each copy. Leave those copies local.
    mirrors = {twin_id(uid, side) for side in OTHER for uid in ids[side] if valid_id(uid)}
    now = int(time.time()) if now is None else now
    prior = nodes[D].cx_projects()
    prior_names = nodes[D].cx_names()
    for s in OTHER:
        missing = (keys & ids[s]) - rows[s].keys() - mirrors
        if missing:
            rows[s].update(nodes[s].cx_counterparts(sorted(missing), now))
    full, prefixes = _compare_logs(nodes, rows, keys - mirrors, inv, older)
    results = []

    def compare(side, uid):
        other = OTHER[side]
        x, y = rows[side][uid], rows[other].get(uid)

        def line(status, job=None, tip="", *, options=None, names="", choose=False, reason=""):
            choices = options or {}
            if job and not options:
                source = job["side"]
                choices[LABEL[source] + " → " + LABEL[OTHER[source]]] = [job]
            title = names or (job["src"]["title"] if job else x["title"])
            group = job.get("project", job["src"]["project"]) if job else x["project"]
            times = [
                LABEL[s] + "  " + time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(info["date"]))
                for s, info in ((side, x), (other, y))
                if info and info["date"]
            ]
            results.append(
                entry(
                    "聊天",
                    title,
                    status,
                    choices,
                    group or "无项目",
                    max(x["date"], y["date"] if y else 0),
                    checked=len(choices) == 1 and not choose,
                    tip="\n".join([tip or status, *times]),
                )
            )

            if reason:
                results[-1]["name_reason"] = reason

        if not y and (uid in ids[other] or uid in older):
            # Archived, child and attached threads are never reintroduced.
            return
        if x["reason"] or (y and y["reason"]):
            problems = []
            for device, info in ((side, x), (other, y)):
                if info and info["reason"]:
                    why = info["reason"]
                    if "两分钟" in why:
                        retry = time.strftime("%m-%d %H:%M:%S", time.localtime(info["date"] + 120))
                        why = "静置两分钟\n" + retry + " 后重扫"
                    problems.append(LABEL[device] + " · " + why)
            return line("\n".join(problems))
        if x["owner"] and any(inv[s]["owner"] != x["owner"] for s in OTHER):
            return line("对话账号不匹配")
        if not y:
            match(x["project"], inv[other]["projects"])
            return line(f"新增 · {x['count']} 轮", chat_job(side, uid, x))
        if x["owner"] != y["owner"]:
            return line("对话账号不匹配")

        # Both devices have this ID. Resolve membership independently of content.
        left = _verified(full, D, uid)
        right = _verified(full, L, uid)
        n1, h1 = left[:2]
        n2, h2 = right[:2]
        digests = {D: h1, L: h2}
        identical = same_history(x, y, left, right)
        if uid in older:
            if x["project"].casefold() == y["project"].casefold() and x["name"] == y["name"]:
                return
            pair = {D: x, L: y}
            options, choose, reason = older_choices(
                uid, pair, inv, digests, prior.get(uid), prior_names.get(uid), now
            )
            if not options:
                return line("接收端缺少同名项目或项目重名")
            tips = ["只核对旧对话的名称和项目归属，两端正文各自保留。"]
            for device, info in pair.items():
                tips.append(
                    LABEL[device] + " · " + (info["project"] or "无项目") + " · " + info["title"]
                )
            title = x["title"] if x["name"] == y["name"] else x["title"] + " / " + y["title"]
            return line(
                "旧对话，请选方向" if choose else "旧对话 · 仅更新信息",
                tip="\n".join(tips),
                options=options,
                names=title,
                choose=choose,
                reason=reason,
            )
        order = update_order(x, y)
        moved = x["project"].casefold() != y["project"].casefold()
        if moved:
            project_from = project_side(x, y, prior.get(uid), order)
            target = rows[project_from][uid]["project"]
            match(target, inv[OTHER[project_from]]["projects"])
            move = "移入 " + target if target else "移出项目"
        elif same_projects is not None:
            same_projects[uid] = project_hash(x["project"])

        renamed = x["name"] != y["name"]
        if not renamed and same_names is not None:
            same_names[uid] = cx_names.fingerprint(x)
        job = None
        if identical:
            if not moved and not renamed:
                return
            status = move if moved else ""
            if moved:
                job = metadata_job(
                    project_from,
                    uid,
                    rows[project_from][uid],
                    rows[OTHER[project_from]][uid],
                    digests,
                    move=True,
                )
        else:
            # Only continue a prefix if the longer log is not older.
            sender = _body_source(order, n1, n2)
            new, old, size, n, src_hash, dst_hash = (
                (x, y, n1, n2, h1, h2) if sender == D else (y, x, n2, n1, h2, h1)
            )
            # Opening a thread can append settings and advance updated_at even when
            # the peer alone continued the conversation. Do not erase those turns.
            _, _, body, end = full[sender][uid]
            if (
                end < min(size, n)
                and new["count"] < old["count"]
                and _verified(prefixes, OTHER[sender], uid)[1] == body
            ):
                return line(
                    "设置更新较晚，跳过", tip="另一端有新增轮次。请在手动同步中核对要保留的版本。"
                )
            if size > n and _verified(prefixes, sender, uid)[1] == dst_hash:
                job = chat_job(sender, uid, new, old, offset=n, prefix=dst_hash)
                status = "续传"
            elif order:
                job = chat_job(sender, uid, new, old, fork={"src": src_hash, "dst": dst_hash})
                status = "新版覆盖"
            else:
                return line(
                    "更新时间相同，跳过", tip="历史已分叉，请在手动同步中核对要保留的版本。"
                )
            if moved:
                job["project"] = target
                if project_from != sender:
                    job.update(reproject_source=True, src_digest=src_hash)
                    move = LABEL[sender] + move
                status += " · " + move
        if not renamed:
            return line(status, job)

        # The log, the project and the user-visible name may each have a different source.
        def with_name(side):
            if not job:
                return metadata_job(
                    side, uid, rows[side][uid], rows[OTHER[side]][uid], digests, rename=True
                )
            choice = dict(job, project_only=False)
            if side == job["side"]:
                choice.update(rename=True)
            else:
                choice.update(rename_source=True, src_digest=digests[job["side"]])
            return choice

        source, reason = cx_names.decision(x, y, prior_names.get(uid))
        tips = []
        if job:
            tips.append(status + " · " + LABEL[job["side"]] + " → " + LABEL[OTHER[job["side"]]])
        else:
            tips.append("只修改名称，聊天记录和项目归属不变。")
        for device, info in ((D, x), (L, y)):
            text = LABEL[device] + " · " + (info["name"] or info["title"])
            if info["named_at"]:
                text += (
                    datetime.fromisoformat(info["named_at"])
                    .astimezone()
                    .strftime("  ·  命名于 %Y-%m-%d %H:%M:%S.%f")
                )
            tips.append(text)
        prefix = status + " · " if status else ""
        if not source:
            options = {
                ("用" + LABEL[s] + "名称" if job else LABEL[s] + " → " + LABEL[OTHER[s]]): [
                    with_name(s)
                ]
                for s in OTHER
            }
            return line(
                prefix + "改名，请选方向",
                job,
                "\n".join(tips),
                options=options,
                names=x["title"] + " / " + y["title"],
                reason=reason,
            )
        before, after = rows[OTHER[source]][uid], rows[source][uid]
        status = prefix + ("用" + LABEL[source] + "名称" if job else "改名")
        line(
            status,
            with_name(source),
            "\n".join(tips),
            names=before["title"] + " → " + after["title"],
            reason=reason,
        )

    def recent(uid):
        return max(rows[s].get(uid, {}).get("date", 0) for s in OTHER)

    for uid in sorted(keys - mirrors, key=recent, reverse=True):
        if uid not in rows[D] and uid not in rows[L]:
            continue
        side = D if uid in rows[D] else L
        try:
            ensure(valid_id(uid), "不支持的会话编号")
            compare(side, uid)
        except (ValueError, RuntimeError, OSError) as exc:
            if isinstance(exc, (ConnectionError, TimeoutError)):
                raise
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
    same_projects = {}
    same_names = {}
    if "chats" in flags:
        session.note("核对近 14 天对话及两端已有旧对话的名称和项目")
        rows += chat_plan(nodes, inv, session.note, now, same_projects, same_names)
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
        same_projects=same_projects,
        same_names=same_names,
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
        j["side"]
        for j in jobs
        if j["kind"] == "memory" or j.get("reproject_source") or j.get("rename_source")
    }


def apply(session, plan, jobs):
    with journal.run("Codex 同步", session) as log:
        return _apply(session, plan, jobs, log)


def _apply(session, plan, jobs, log):
    nodes = session.nodes
    ensure(len(nodes) == 2, "另一台电脑离线，请重新扫描")
    ensure(jobs, "没有勾选同步内容")
    if any(j["kind"] == "chat" for j in jobs):
        live = nodes[D].cx_rules()
        ensure(
            all("chat:" + j["src_id"] not in live for j in jobs if j["kind"] == "chat"),
            "聊天已设为单端保留，请重扫",
        )
    allowed = [j for r in plan["rows"] for opt in r["choices"].values() for j in opt]
    ensure(all(j in allowed for j in jobs), "同步清单已改变")
    chats = [j["src_id"] for j in jobs if j["kind"] == "chat"]
    ensure(len(chats) == len(set(chats)), "同一对话只能选择一个方向")
    busy = [LABEL[s] for s in receivers(jobs) if nodes[s].cx_busy()]
    ensure(not busy, "请先完全退出以下设备的 Codex 再试，尚未开始写入。" + "、".join(busy))
    same_projects = plan.get("same_projects", {})
    done = 0
    for idx, job in enumerate(jobs, 1):
        checkpoint(session)
        s = job["side"]
        peer = OTHER[s]
        a = nodes[s]
        b = nodes[peer]
        title = f"{idx}/{len(jobs)}  {LABEL[s]} → {LABEL[peer]}"
        session.note(("核对对话信息  " if job.get("metadata_only") else "校验并打包  ") + title)
        committed = False
        try:
            if job.get("metadata_only"):
                uid = job["src_id"]
                ensure(
                    a.cx_probe(uid, job["src"], uid)[1] == job["src_digest"],
                    "来源对话已变化，请重新扫描",
                )
                b.cx_metadata(job)
            else:
                meta = a.cx_export(job)
                sent = cx_transfer.begin(a, b, job, meta)
                if sent:
                    session.note(f"{title} · 从 {sent / meta[0]:.0%} 处续传聊天")
                rate = Rate()
                last = 0
                while sent < meta[0]:
                    checkpoint(session)
                    block = a.cx_pull()
                    ensure(block, "传输中断")
                    b.cx_push(block)
                    sent += len(block)
                    when = time.monotonic()
                    speed = rate.add(len(block))
                    if when - last > 0.25 or sent == meta[0]:
                        session.note(
                            f"{title}    {sent / meta[0]:.0%}    {speed / 1048576:.1f} MB/s"
                        )
                        if getattr(session, "progress", None):
                            session.progress(sent, meta[0], speed)
                        last = when
                session.note("接收端校验与写入  " + title)
                checkpoint(session)
                b.cx_commit(job, meta)
            if job.get("reproject_source") or job.get("rename_source"):
                a.cx_metadata(job, True)
            committed = True
            done += 1
            log.codex(job)
            if job["kind"] == "chat" and "same_projects" in plan:
                nodes[D].cx_record_projects(
                    {job["dest_id"]: project_hash(job.get("project", job["src"]["project"]))}
                )
                nodes[D].cx_record_names(
                    {job["dest_id"]: cx_names.fingerprint(cx_names.chosen(job))}
                )
            if job["kind"] == "files":
                nodes[D].cx_record({k: v[0] for k, v in job["items"].items()})
            journal.legacy("Codex · " + title + " · " + job["kind"] + " · 已完成")
        except Exception as exc:
            if not committed:
                log.codex(job, False)
            hint = ""
            if job["kind"] == "chat" and isinstance(exc, (ConnectionError, TimeoutError)):
                hint = "重新扫描并确认同一对话后，将从有效断点续传。"
            raise RuntimeError(f"已完成 {done} 项，第 {idx} 项未确认，请重扫。{hint}{exc}") from exc
        finally:
            for node in (a, b):
                try:
                    node.cx_clear()
                except (ConnectionError, TimeoutError):
                    # A closed SSH pipe must not hide the original error or skip local cleanup.
                    pass
    if same_projects:
        nodes[D].cx_record_projects(same_projects)
    if plan.get("same_names"):
        nodes[D].cx_record_names(plan["same_names"])
    if plan["same"]:
        nodes[D].cx_record(plan["same"])
    return done

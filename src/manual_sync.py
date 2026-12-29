"""Explicit per-item choices. Automatic sync plans are never modified."""

import time
from collections import Counter, defaultdict
from datetime import datetime

import core as c
import cx_chats as ch
import cx_plan as cx
import file_changes as fc
import handoff
import journal
import retention as retain
from cx_chats import ensure
from folder_roots import display as display_path
from sync import LABEL

D, L = "desktop", "laptop"
PEER = fc.PEER
REMOVE = {"drop_" + s: s for s in PEER}


BOTH = "drop_both"
RESTORE = "resume"
KEEP = {"keep_" + side: side for side in PEER}


def owner(row, action):
    if action in KEEP:
        return KEEP[action]
    if action in REMOVE and len(row["meta"]) == 2:
        return PEER[REMOVE[action]]
    return ""


def targets(row, action):
    if action == BOTH:
        return list(row["meta"])
    if action in REMOVE:
        return [REMOVE[action]]
    if action in KEEP:
        return [s for s in row["meta"] if s != KEEP[action]]
    return []


def caption(action):
    if action == RESTORE:
        return "恢复双向同步"
    if action == BOTH:
        return "两端删除"
    if action in KEEP:
        return "仅保留在" + LABEL[KEEP[action]]
    if action in REMOVE:
        return "删除 · " + LABEL[REMOVE[action]]
    if action in PEER:
        return LABEL[action] + " → " + LABEL[PEER[action]]
    return "选择操作"


def file_rows(p, include_equal=False):
    ensure(p["online"] and len(p["files"]) == 2, "请确认两台电脑都在线")
    ensure(not p["errors"], " · ".join(p["errors"][:3]))
    files = p["files"]
    keys = set(files[D]) | set(files[L])
    # Case-only changes and file/directory collisions need the ordinary rename workflow.
    counts = Counter(k.casefold() for k in keys)
    dirs = {k.casefold() for k in p.get("tree", ())}
    rows = {}
    for key in sorted(keys if include_equal else keys - p["equal"].keys(), key=str.casefold):
        if counts[key.casefold()] != 1 or key.casefold() in dirs:
            continue
        meta = {s: files[s][key] for s in PEER if key in files[s]}
        same = key in p["equal"]
        rows[key] = dict(
            title=display_path(key),
            meta=meta,
            copies={} if same else {s: None for s in meta},
            same=same,
        )
    return rows


def folder_rows(p):
    ensure(p["online"] and len(p["files"]) == 2, "请确认两台电脑都在线")
    ensure(not p["errors"], " · ".join(p["errors"][:3]))
    rows = {}
    collisions = {k.casefold() for files in p["files"].values() for k in files}
    excluded = (
        set(p.get("linked", ()))
        | set(p.get("blocked", ()))
        | {r["key"] for r in p.get("path_rules", {}).values()}
    )
    dirs = set().union(*p["device_dirs"].values())
    counts = Counter(k.casefold() for k in dirs)
    from folder_roots import root_key

    for k in sorted(dirs, key=str.casefold):
        if root_key(k) == k:
            continue
        if k.split("/")[0] in c.REPOS or counts[k.casefold()] > 1 or k.casefold() in collisions:
            continue
        if any(retain.within(k, old) or retain.within(old, k) for old in excluded):
            continue
        rows[k] = dict(title=display_path(k), meta={}, copies={})
    for side, folders in p["device_dirs"].items():
        for k in folders:
            if k in rows:
                rows[k]["meta"][side] = {"dirs": [], "files": {}}

        def ancestors(key):
            parts = key.split("/")
            for n in range(1, len(parts) + 1):
                parent = rows.get("/".join(parts[:n]))
                if parent and side in parent["meta"]:
                    yield parent["meta"][side]

        for k in folders:
            for data in ancestors(k):
                data["dirs"].append(k)
        for k, info in p["files"][side].items():
            for data in ancestors(k):
                data["files"][k] = info
        for row in rows.values():
            if side in row["meta"]:
                row["meta"][side]["dirs"].sort()
    return rows


def chat_rows(session, only=None, include_equal=False, details=None, verify=()):
    nodes = session.nodes
    now = int(time.time())
    inv = {s: nodes[s].cx_scan(["chats"], now) for s in PEER}
    ensure(inv[D]["schema"] == inv[L]["schema"], "两端 Codex 数据库结构不一致")
    ids = {s: set(inv[s]["ids"]) for s in PEER}
    rows = {s: dict(inv[s]["rows"]) for s in PEER}
    older = cx.older_changes(inv)
    held = set(inv[D].get("kept", ()))
    older.difference_update(held)
    recent = set(rows[D]) | set(rows[L])
    # A successful metadata update can leave no differing row in the default view.
    # Request positive evidence for each reviewed ID, even across the 14-day boundary.
    extra = (set(verify) & (ids[D] | ids[L])) - recent
    keys = recent | older | extra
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
    archived = {s: set(inv[s].get("archived", ())) for s in PEER}
    review = {}
    for uid in sorted(
        keys, key=lambda k: max(rows[s].get(k, {}).get("date", 0) for s in PEER), reverse=True
    ):
        fc.checkpoint(session)
        infos = {s: rows[s][uid] for s in PEER if uid in rows[s]}
        problems = []
        if not ch.valid_id(uid) or not infos:
            problems.append("对话编号或索引无效")
        for side in PEER:
            if uid in ids[side] and side not in infos:
                why = "已归档" if uid in archived[side] else "附属对话或暂不支持的类型"
                problems.append(f"{LABEL[side]} · {why}")
            elif reason := infos.get(side, {}).get("reason"):
                problems.append(f"{LABEL[side]} · {reason}")
        if not problems:
            owners = {i["owner"] for i in infos.values()}
            if len(owners) != 1 or any(
                owner and any(inv[s]["owner"] != owner for s in PEER) for owner in owners
            ):
                problems.append("两端对话所属账号不一致")
        review[uid] = infos, problems

    # Batch only eligible previews. Re-read each reviewed ID for apply and verification.
    previews = {}
    if only is None and not verify:
        for side in PEER:
            expected = {
                uid: infos[side]
                for uid, (infos, issues) in review.items()
                if not issues and side in infos
            }
            previews[side] = cx.probe_many(nodes[side], expected, session=session)
    for uid, (infos, problems) in review.items():
        fc.checkpoint(session)
        probes = {}
        if not problems:
            for side, info in infos.items():
                try:
                    probe = (
                        previews[side][uid]
                        if previews
                        else nodes[side].cx_probe(uid, info, uid, None, True)
                    )
                    if isinstance(probe, str):
                        raise ValueError(probe)
                    probes[side] = probe
                except (ConnectionError, TimeoutError):
                    raise
                except (OSError, ValueError, RuntimeError) as error:
                    problems.append(f"{LABEL[side]} · 核验失败，{str(error)[:150]}")
        pair = len(infos) == 2
        identical = False
        if pair and not problems:
            try:
                identical = ch.same_history(infos[D], infos[L], probes[D], probes[L])
            except ValueError as error:
                problems.append(str(error))
        if uid in older and not pair:
            problems.append("旧对话已发生变化，请重扫")
        if problems:
            skipped += 1
            if details is not None:
                display = max(infos.values(), key=lambda r: r["date"], default={})
                details.append(
                    dict(
                        uid=uid,
                        title=display.get("title") or "未命名对话",
                        project=display.get("project") or "无项目",
                        reason=" / ".join(problems),
                    )
                )
            continue
        digests = {s: p[1] for s, p in probes.items()}
        old_pair = uid not in recent
        metadata = identical or (old_pair and pair)
        moved = pair and infos[D]["project"].casefold() != infos[L]["project"].casefold()
        renamed = pair and infos[D]["name"] != infos[L]["name"]
        same = metadata and not moved and not renamed
        if same and uid not in verify and (old_pair or not include_equal):
            continue
        copies = {}
        for s, info in infos.items():
            other = PEER[s]
            try:
                ch.match(info["project"], inv[other]["projects"])
            except ValueError:
                continue
            job = cx.chat_job(s, uid, info, infos.get(other))
            if metadata:
                job = cx.metadata_job(
                    s, uid, info, infos[other], digests, move=moved, rename=renamed
                )
                if old_pair:
                    job["older_pair"] = True
            elif len(infos) == 2:
                job.update(
                    manual_from=s,
                    rename=renamed,
                    fork={"src": digests[s], "dst": digests[other]},
                    project=info["project"],
                )
            copies[s] = job
        if same or uid in held or (old_pair and not pair):
            copies = {}

        title = " / ".join(
            dict.fromkeys((i["project"] or "无项目") + " · " + i["title"] for i in infos.values())
        )
        result[uid] = dict(
            title=title,
            meta=infos,
            copies=copies,
            hashes=digests,
            project_only=metadata and moved and not renamed,
            name_only=metadata and renamed and not moved,
            name_and_project=metadata and renamed and moved,
            older_pair=old_pair,
            same=same,
            held=uid in held,
        )
    return result, skipped


def rules_for(session):
    node = session.nodes[D]
    return getattr(node, "get_rules", node.cx_rules)()


def save_rules(session, before, after):
    if before != after:
        node = session.nodes[D]
        getattr(node, "set_rules", node.cx_edit_rules)(before, after)


def scan(session, kind, scope, only=None, include_equal=False, *, verify=()):
    ensure(set(session.nodes) == set(PEER), "手动同步需要两台电脑都在线")
    ensure(kind in ("files", "folders", "chats", "rules"), "未知同步类型")
    data = dict(kind=kind, scope=list(scope), include_equal=include_equal)
    if kind == "rules":
        rules = rules_for(session)
        rows = {
            k: dict(
                title=retain.KINDS[r["kind"]] + " · " + r["title"], meta={r["owner"]: r}, copies={}
            )
            for k, r in rules.items()
        }
        data.update(rows=rows, skipped=0)
    elif kind in ("files", "folders"):
        p = session.scan("files", list(scope), False, False)
        if kind == "folders":
            rows = folder_rows(p)
            extra = len(set().union(*p["device_dirs"].values())) - len(rows)
        else:
            rows = file_rows(p, include_equal)
            extra = len(
                (set(p["files"][D]) | set(p["files"][L]))
                - (set() if include_equal else p["equal"].keys())
            ) - len(rows)
        data.update(plan=p, rows=rows, skipped=extra + len(p.get("blocked", ())))
    else:
        session.note("核对近 14 天主对话及两端已有旧对话的名称和项目…")
        data["skip_details"] = []
        rows, skipped = chat_rows(session, only, include_equal, data["skip_details"], verify)
        data.update(rows=rows, skipped=skipped)
    return data


def receivers(kind, choices, rows=None):
    if kind != "chats":
        return set()
    return {
        s
        for k, a in choices.items()
        for s in ([PEER[a]] if a in PEER else targets(rows[k] if rows else {"meta": PEER}, a))
    }


def validate(snapshot, choices):
    ensure(choices, "还没有选择操作")
    for k, a in choices.items():
        row = snapshot["rows"].get(k)
        ensure(row, "选择与本次预览不符")
        if snapshot["kind"] == "rules":
            ensure(a == RESTORE, "请选择恢复双向同步")
        elif row.get("older_pair"):
            ensure(
                a in row["copies"] and row["copies"][a].get("metadata_only"),
                "旧对话仅可更新名称和项目，不能覆盖正文、保留单端或删除",
            )
        else:
            ensure(
                a in row["copies"]
                or a == BOTH
                or KEEP.get(a) in row["meta"]
                or REMOVE.get(a) in row["meta"],
                "选择与本次预览不符",
            )
    if snapshot["kind"] == "folders":
        selected = {k.casefold() for k in choices}
        for key in choices:
            ensure(
                not retain.covered(key.rpartition("/")[0], selected),
                "父文件夹和子文件夹不能同时选择 · " + key,
            )


def chat_title(meta):
    return meta.get("name") or meta["title"]


def chat_label(meta):
    return (meta.get("project") or "无项目") + " · " + chat_title(meta)


def effect(kind, row, side):
    """Describe the selected write, independently of which device supplied it."""
    if side not in PEER:
        return caption(side)
    if PEER[side] not in row["meta"]:
        return "新增正文" if kind == "chats" else "新增"
    if kind != "chats":
        return "覆盖"
    job = row["copies"][side]
    if not job.get("metadata_only"):
        return "覆盖正文"
    if job.get("rename"):
        return "仅名称和归属" if "project" in job else "仅改名"
    return "仅项目归属"


def risks(kind, row, side):
    """Only compare clocks for fields this choice replaces."""
    if side not in PEER or PEER[side] not in row["meta"]:
        return ()
    src, dst = row["meta"][side], row["meta"][PEER[side]]
    if kind == "files":
        return ("来源较早",) if src[2] < dst[2] else ()
    job = row["copies"][side]
    warnings = []
    if not job.get("metadata_only"):
        earlier = (
            ch.update_order(src, dst) < 0
            if src.get("stamp") and dst.get("stamp")
            else src["date"] < dst["date"]
        )
        if earlier:
            warnings.append("来源较早")
    # The names index records normalized UTC timestamps, separate from last activity.
    if job.get("rename") and src.get("named_at") and src["named_at"] < dst.get("named_at", ""):
        warnings.append("目标改名较新")
    return tuple(warnings)


def local_time(seconds, fraction=""):
    stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(seconds))
    return stamp + ("." + fraction.rstrip("0") if fraction.rstrip("0") else "")


def name_time(meta):
    stamp = meta.get("named_at")
    if not stamp:
        return "时间未知"
    date = datetime.fromisoformat(stamp).astimezone()
    return date.replace(tzinfo=None).isoformat(" ")


def risk_notice(kind, row, side):
    flags = risks(kind, row, side)
    if not flags:
        return ""
    other = PEER[side]
    texts = []
    if kind == "files":
        title = row["title"]
        for s in (side, other):
            secs, ns = divmod(row["meta"][s][2], 10**9)
            texts.append(LABEL[s] + " " + local_time(secs, f"{ns:09d}"))
    else:
        title = "最终名称「" + chat_title(row["meta"][side]) + "」"
        precise = all(i.get("stamp") and (i["stamp"][0] or 0) > 0 for i in row["meta"].values())
        for s in (side, other):
            info = row["meta"][s]
            fields = [LABEL[s] + "「" + chat_title(info) + "」"]
            if "来源较早" in flags:
                secs, ms = divmod(info["stamp"][0], 1000) if precise else (info["date"], 0)
                fields.append("活动 " + local_time(secs, f"{ms:03d}"))
            if "目标改名较新" in flags:
                fields.append("改名 " + name_time(info))
            texts.append("  ".join(fields))
    return "、".join(flags) + " · " + title + "\n" + "  →  ".join(texts)


class DeletionLines(list):
    """Keep physical paths for the existing review API and count logical objects separately."""

    def __init__(self, kind):
        super().__init__()
        self.kind = kind
        self.objects = self.copies = self.files = self.directories = 0
        self.sides = set()

    @property
    def subject(self):
        unit = {"chats": "条对话", "files": "个文件", "folders": "个文件夹"}[self.kind]
        return f"{self.objects} {unit}"

    @property
    def heading(self):
        where = "两台设备" if len(self.sides) == 2 else LABEL[next(iter(self.sides))]
        text = f"从{where}永久删除 {self.subject}，共 {self.copies} 份"
        if self.kind == "folders":
            text += f"（含 {self.directories - self.copies} 个子目录、{self.files} 个文件）"
        return text

    def add(self, key, row, sides):
        self.objects += 1
        self.copies += len(sides)
        self.sides.update(sides)
        for side in sides:
            prefix = f"#{self.objects}  {LABEL[side]} · "
            meta = row["meta"][side]
            if self.kind == "folders":
                self.directories += len(meta["dirs"])
                self.files += len(meta["files"])
                self.extend(prefix + "文件夹 · " + display_path(f) for f in meta["dirs"])
                self.extend(prefix + display_path(f) for f in sorted(meta["files"]))
            elif self.kind == "chats":
                self.append(prefix + chat_label(meta) + " · " + key[-8:])
            else:
                self.append(prefix + row["title"])


def details(snapshot, choices):
    kind = snapshot["kind"]
    groups = defaultdict(list)
    deletes = DeletionLines(kind)
    for key, action in choices.items():
        row = snapshot["rows"][key]
        name = row["title"]
        if kind == "chats":
            if action in PEER:
                name = "最终名称「" + chat_title(row["meta"][action]) + "」"
                name += " · " + (row["meta"][action]["project"] or "无项目")
                if row.get("older_pair"):
                    name += " · 旧对话保留两端正文"
            else:
                name = "，".join(
                    LABEL[s] + "「" + chat_title(i) + "」" for s, i in row["meta"].items()
                )
            name += " · " + key[-8:]
        groups[effect(kind, row, action)].append(caption(action) + " · " + name)
        if sides := targets(row, action):
            deletes.add(key, row, sides)
    lines = []
    for effect_name, entries in groups.items():
        lines.append(f"【{effect_name} · {len(entries)} 项】")
        lines.extend(entries)
    return lines, deletes


def preflight(session, kind, k, row, action):
    ids = {}
    meta = row["meta"]
    for s, i in meta.items():
        node = session.nodes[s]
        if kind == "chats":
            if s in targets(row, action):
                node.cx_check_chat(k, i, row["hashes"][s], max(x["date"] for x in meta.values()))
            else:
                ensure(node.cx_probe(k, i, k)[1] == row["hashes"][s], "来源聊天已变化")
        else:
            ids[s] = node.check_item(kind, k, i)
    for s in set(PEER) - meta.keys():
        if kind == "chats":
            session.nodes[s].cx_check_absent(k)
        else:
            session.nodes[s].check_absent(k)
    return ids


def remove_or_keep(session, kind, key, row, action, ids, log):
    # Keep the last remaining side protected if a two-device deletion is interrupted.
    meta = row["meta"]
    keep = owner(row, action)
    remove = targets(row, action)
    token = retain.token(kind, key)
    rules = rules_for(session)
    guard = keep or (remove[-1] if len(remove) == 2 else "")
    if guard:
        rule = dict(
            kind=kind,
            key=key,
            title=chat_label(meta[guard]) if kind == "chats" else row["title"],
            owner=guard,
            identity=ids.get(guard, ""),
        )
        updated = dict(rules)
        updated[token] = rule
        save_rules(session, rules, updated)
        rules = updated
    for s in remove:
        fc.checkpoint(session)
        name = chat_label(meta[s]) if kind == "chats" else row["title"]
        session.note("删除 · " + LABEL[s] + " · " + name)
        node = session.nodes[s]
        try:
            if kind == "files":
                node.remove_synced(key, meta[s])
            elif kind == "folders":
                node.erase_folder(key, meta[s])
            else:
                node.cx_remove_chat(
                    key, meta[s], row["hashes"][s], max(i["date"] for i in meta.values())
                )
        except Exception:
            log.add("手动删除", name, LABEL[s], "失败")
            raise
        log.add("手动删除", name, LABEL[s])
    if keep:
        log.add("单端保留", rule["title"], LABEL[keep])
    else:
        updated = dict(rules)
        updated.pop(token, None)
        save_rules(session, rules, updated)
        if not guard and kind != "chats":
            session.nodes[D].forget_path(key, kind == "folders")


def verify_chats(session, before, choices, after):
    """Missing or skipped rows are not evidence of a successful copy or deletion."""
    skipped = {item["uid"]: item["reason"] for item in after["skip_details"]}
    for uid, action in choices.items():
        prior = before[uid]
        row = after["rows"].get(uid)
        error = "操作已执行，复查未确认，请重扫 · " + prior["title"]
        if uid in skipped:
            raise ValueError(error + " · " + skipped[uid])
        if action in PEER:
            job = prior["copies"][action]
            source = job["src"]
            expected = (
                prior["hashes"]
                if job.get("metadata_only")
                else dict.fromkeys(PEER, prior["hashes"][action])
            )
            ensure(
                row
                and row["same"]
                and row["hashes"] == expected
                and not row["held"]
                and all(
                    info["owner"] == source["owner"]
                    and info["name"] == source["name"]
                    and info["project"].casefold() == source["project"].casefold()
                    and info["turn_ids"]
                    == (prior["meta"][s] if job.get("metadata_only") else source)["turn_ids"]
                    for s, info in row["meta"].items()
                ),
                error,
            )
        else:
            keep = owner(prior, action)
            for side in PEER:
                if side == keep:
                    ensure(
                        row
                        and row["held"]
                        and row["meta"] == {keep: prior["meta"][keep]}
                        and row["hashes"] == {keep: prior["hashes"][keep]},
                        error,
                    )
                else:
                    try:
                        session.nodes[side].cx_check_absent(uid)
                    except (ValueError, RuntimeError) as exc:
                        raise ValueError(error + " · " + str(exc)) from exc
        if row and (row.get("older_pair") or (row["same"] and not after["include_equal"])):
            after["rows"].pop(uid)


def execute(session, snapshot, choices, wait, cancel, notify):
    validate(snapshot, choices)
    kind, scope = snapshot["kind"], snapshot["scope"]
    session.cancel_event = cancel
    required = receivers(kind, choices, snapshot["rows"])
    if required:
        handoff.wait_idle(session, required, wait, cancel, notify)
    notify("正在核对所选版本…")
    fc.checkpoint(session)
    show = snapshot.get("include_equal", False)
    fresh = scan(session, kind, scope, choices, show)
    rows = fresh["rows"]
    for k in choices:
        ensure(
            rows.get(k) == snapshot["rows"][k],
            "扫描后已有变化，请重扫 · " + snapshot["rows"][k]["title"],
        )
    fc.checkpoint(session)
    if kind == "rules":
        rules = rules_for(session)
        with journal.run("恢复双向同步", session) as log:
            for k in choices:
                ensure(rules.get(k) == next(iter(rows[k]["meta"].values())), "规则已变化")
            save_rules(session, rules, {k: r for k, r in rules.items() if k not in choices})
            for k in choices:
                log.add("恢复双向同步", rows[k]["title"], "双向")
        return scan(session, kind, scope)
    copies = [(k, a) for k, a in choices.items() if a in PEER]
    updates = [(k, a) for k, a in choices.items() if a not in PEER]
    ids = {}
    for k, a in updates:
        fc.checkpoint(session)
        ids[k] = preflight(session, kind, k, rows[k], a)
    with journal.run("手动同步 · " + retain.KINDS[kind], session) as log:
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
        for k, a in updates:
            fc.checkpoint(session)
            if copies or len(updates) > 1:
                ids[k] = preflight(session, kind, k, rows[k], a)
            remove_or_keep(session, kind, k, rows[k], a, ids[k], log)
        session.note("正在复查…")
        after = scan(session, kind, scope, include_equal=show, verify=choices)
        if kind == "chats":
            try:
                verify_chats(session, rows, choices, after)
            except (ValueError, RuntimeError, OSError):
                log.add("聊天复查", "部分操作未确认，请重扫", "", "失败")
                raise
        else:
            for k, a in choices.items():
                row = after["rows"].get(k)
                if a in PEER:
                    ensure(
                        not row or row.get("same"), "复查时仍有差异，请重扫 · " + rows[k]["title"]
                    )
                else:
                    for side in targets(rows[k], a):
                        ensure(not row or side not in row["meta"], "删除尚未确认，请重新扫描")
        return after

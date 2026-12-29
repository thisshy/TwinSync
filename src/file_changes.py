"""Classify ordinary file operations and apply only the reviewed paths."""

from collections import defaultdict

import core as c
import journal

PEER = {"desktop": "laptop", "laptop": "desktop"}
LABEL = {"desktop": "台式机", "laptop": "笔记本"}


def retry_plan(before, after):
    """Only still-pending approved operations, in the same direction and version."""

    def unchanged(key):
        return all(
            before["files"].get(s, {}).get(key) == after["files"].get(s, {}).get(key) for s in PEER
        )

    def shared(tag):
        old = {tuple(row) for row in before.get(tag, ())}
        return [
            row
            for row in after.get(tag, ())
            if tuple(row) in old and all(unchanged(key) for key in row[:-1])
        ]

    result = dict(after, ops=shared("ops"), dirs=shared("dirs"), moves=shared("moves"), equal={})
    result["removals"] = [
        key
        for key in after.get("removals", ())
        if key in before.get("removals", ()) and unchanged(key)
    ]
    result["git"] = {
        repo: pair
        for repo, pair in after["git"].items()
        if before["git"].get(repo) == pair
        and any(
            x.get("changes")
            or x.get("rules")
            or x.get("missing")
            or x.get("head") != pair.get("desktop", pair.get("laptop", {})).get("ref")
            for x in pair.values()
        )
    }
    return result


def checkpoint(session):
    event = getattr(session, "cancel_event", None)
    if event is not None and event.is_set() is True:
        raise StopRequested()


class StopRequested(Exception):
    def __init__(self):
        super().__init__("同步已取消，已完成的操作保留。")


def kind(old, new):
    return "改名" if old.rpartition("/")[0] == new.rpartition("/")[0] else "移动"


def changed(plan, old, new, side):
    files = plan["files"]
    return c.comparable(files[side][new]) != c.comparable(files[PEER[side]][old])


def action(plan, old, new, side):
    return kind(old, new) + ("并更新" if changed(plan, old, new, side) else "")


def transfers(plan):
    return list(plan["ops"]) + [
        (new, side) for old, new, side in plan.get("moves", ()) if changed(plan, old, new, side)
    ]


def describe(plan, old, new, side):
    return f"{action(plan, old, new, side)} · {LABEL[PEER[side]]} · {old} → {new}"


def deletion_list(plan, keys):
    return [
        ("台式机" if key in plan["files"]["desktop"] else "笔记本") + " · " + key for key in keys
    ]


def match_edits(plan, nodes, moves, removals, review):
    """Pair an edited file with its original only on unambiguous evidence."""
    files, base = plan["files"], plan["base"]
    candidates = {
        s: {k for k, t in plan["ops"] if t == s and k not in files[PEER[s]]} for s in PEER
    }
    if not any(candidates.values()) and not plan["deleted"]:
        return
    targets = {k for k, _ in plan["ops"]} | set(plan["conf"])
    gone = set()
    if all(candidates.values()):
        gone = base.keys() - files["desktop"].keys() - files["laptop"].keys()
        selected = set(plan.get("selected", ()))
        if selected:
            gone = {
                key
                for key in gone
                if any(
                    key.startswith(folder + "/") or (folder == "." and "/" not in key)
                    for folder in selected
                )
            }
    links = defaultdict(set)
    origins = defaultdict(set)
    for side in PEER:
        # Include occupied targets and independently renamed peers to catch conflicts.
        missing = (base.keys() & files[PEER[side]].keys()) - files[side].keys() | gone
        names = targets & files[side].keys()
        if not missing or not names:
            continue
        for old, news in nodes[side].move_candidates(sorted(missing), sorted(names)).items():
            if old not in missing or not set(news) <= names:
                raise ValueError("文件身份记录与本次扫描不一致")
            for new in news:
                links[old].add((new, side))
                origins[new, side].add(old)
    held = set()
    exact = {old: new for old, new, _ in moves}
    removed = set(removals)
    for old, matches in links.items():
        if len(matches) == 1:
            new, side = next(iter(matches))
            if exact.get(old) == new and len(origins[new, side]) == 1:
                continue
            if (
                old in removed
                and new in candidates[side]
                and new not in review
                and new not in base
                and len(origins[new, side]) == 1
                and changed(plan, old, new, side)
            ):
                moves.append((old, new, side))
                held.add(old)
                continue
        # A stale cache key that is gone on both sides, without a second rename,
        # is not evidence for either a deletion or a conflict.
        if all(old not in files[s] for s in PEER) and len({s for _, s in matches}) == 1:
            continue
        held.add(old)
        if old in exact:
            review.add(exact[old])
        review.update(new for new, _ in matches)
    removals[:] = [key for key in removals if key not in held]


def confirm_copies(nodes, copies):
    """A complete copy establishes a pair even before the next scan."""
    local = {side: {} for side in PEER}
    for key, (side, info, received) in copies.items():
        if len(info) > 4:
            local[side][key] = info[4]
            local[PEER[side]][key] = received
    for side, identities in local.items():
        if identities:
            nodes[side].confirm_pairs(identities)


def record_copies(nodes, copies):
    nodes["desktop"].base_put({k: c.comparable(item[1]) for k, item in copies.items()})
    confirm_copies(nodes, copies)
    copies.clear()


def guard_deletions(plan, nodes, scans):
    """Keep ambiguous restorations out of both deletion and move inference."""
    unconfirmed = set()
    for side, scan in scans.items():
        pending = set(scan.get("unpaired", ()))
        unconfirmed.update(pending)
        files = plan["files"][side]
        matched = {k: files[k][4] for k in pending & plan["equal"].keys() if files[k][4]}
        if matched:
            nodes[side].confirm_pairs(matched)
    review = [k for k in plan["deleted"] if k in unconfirmed]
    if review:
        plan["conf"].extend(review)
        plan["deleted"] = [k for k in plan["deleted"] if k not in unconfirmed]


def classify(plan, nodes=None):
    """Keep independent folder pairs out of each other's rename inference."""
    from folder_roots import root_key

    files = plan["files"]
    identities = {root_key(key) for side in PEER for key in files[side]}
    if not identities - {""} and not any(root_key(k) for k in plan["base"]):
        return _classify(plan, nodes)
    groups = {
        name: dict(
            files={side: {} for side in PEER},
            base={},
            ops=[],
            conf=[],
            deleted=[],
            selected=plan.get("selected", ()),
        )
        for name in identities
    }
    for side, values in files.items():
        for key, info in values.items():
            groups[root_key(key)]["files"][side][key] = info
    for key, value in plan["base"].items():
        name = root_key(key)
        if name in groups:
            groups[name]["base"][key] = value
    for field in ("ops", "conf", "deleted"):
        for item in plan[field]:
            key = item[0] if field == "ops" else item
            groups[root_key(key)][field].append(item)
    for sub in groups.values():
        _classify(sub, nodes)
    for field in ("ops", "conf", "deleted", "moves", "removals"):
        plan[field] = [item for name in sorted(groups) for item in groups[name][field]]


def _classify(plan, nodes=None):
    """A move needs one disappeared path and one new path on the same side."""
    files = plan["files"]
    base = plan["base"]
    added = defaultdict(list)
    missing = defaultdict(list)
    by_name = defaultdict(list)
    for key, side in plan["ops"]:
        if key not in files[PEER[side]]:
            added[side, c.comparable(files[side][key])].append(key)
            by_name[side, key.casefold()].append(key)
    for key in plan["deleted"]:
        present = "desktop" if key in files["desktop"] else "laptop"
        missing[PEER[present], c.comparable(files[present][key])].append(key)

    # A potential new path that is already occupied by a different file must
    # never authorize deleting the original while its replacement is unresolved.
    occupied = set()
    for key in [*plan["conf"], *(k for k, _ in plan["ops"])]:
        if all(key in files[s] for s in PEER):
            for side in PEER:
                occupied.add((side, c.comparable(files[side][key])))

    moves, removals, review = [], [], set()
    # A rename on one PC and an edit to its old name on the other PC are a conflict.
    for key in plan["conf"]:
        for side in PEER:
            if key not in files[side]:
                review.update(added.get((side, base.get(key)), ()))
    # If both sides independently renamed the same file, neither name wins.
    if added:
        gone = {
            digest
            for k, digest in base.items()
            if k not in files["desktop"] and k not in files["laptop"]
        }
        for (side, digest), names in added.items():
            if digest in gone and (PEER[side], digest) in added:
                review.update(names)

    for (side, digest), olds in missing.items():
        news = added.get((side, digest), [])
        # Windows treats most case variants as the same path. A changed case
        # with different contents must never become a delete followed by a copy.
        for old in olds:
            review.update(k for k in by_name.get((side, old.casefold()), ()) if k not in news)
        if (side, digest) in occupied:
            review.update(news)
            continue
        if not news:
            removals.extend(k for k in olds if not by_name.get((side, k.casefold())))
            continue
        if len(olds) != 1 or len(news) != 1 or news[0] in review:
            review.update(news)
            continue
        old, new = olds[0], news[0]
        if old.casefold() == new.casefold() and kind(old, new) == "移动":
            review.add(new)
            continue
        moves.append((old, new, side))

    if nodes:
        match_edits(plan, nodes, moves, removals, review)

    # A folded name may have collided with a different group discovered later.
    moves = [move for move in moves if move[1] not in review]
    renamed = {old for old, _, _ in moves}
    excluded = {new for _, new, _ in moves} | review
    plan["ops"] = [entry for entry in plan["ops"] if entry[0] not in excluded]
    plan["deleted"] = [k for k in plan["deleted"] if k not in renamed]
    plan["conf"].extend(sorted(review - set(plan["conf"]), key=str.casefold))
    plan["moves"] = moves
    plan["removals"] = sorted(removals, key=str.casefold)


def apply_changes(session, plan, log, failed, send_update):
    """Run moves locally on the receiving device. Delete only after other work succeeded."""
    moves = plan.get("moves", ())
    deletes = plan.get("removals", ())
    if not (moves or deletes):
        return ""
    db = session.nodes["desktop"]
    files = plan["files"]
    moved = removed = 0
    if not failed:
        for old, new, side in moves:
            checkpoint(session)
            peer = PEER[side]
            try:
                session.note(describe(plan, old, new, side))
                src, dst = files[side][new], files[peer][old]
                if (
                    old in files[side]
                    or new in files[peer]
                    or new in plan["base"]
                    or plan["base"].get(old) not in (dst[0], c.comparable(dst))
                ):
                    raise ValueError("移动记录不一致，请重扫")
                if changed(plan, old, new, side):
                    if session.nodes[side].move_candidates([old], [new]) != {old: [new]}:
                        raise ValueError("改名依据已变化，请重新扫描")
                    received = send_update(old, new, side, src, dst)
                else:
                    session.nodes[side].verify_move(old, new, src)
                    received = session.nodes[peer].move_synced(old, new, dst)
                db.base_move(old, new, plan["base"][old], c.comparable(src))
                confirm_copies(session.nodes, {new: (side, src, received)})
                moved += 1
                log.add(action(plan, old, new, side), old + " → " + new, journal.TO[side])
            except StopRequested:
                raise
            except Exception as exc:
                log.add(action(plan, old, new, side), old + " → " + new, journal.TO[side], "失败")
                if isinstance(exc, ConnectionError):
                    raise
                failed.append(old + " · " + str(exc))
    if deletes and not failed:
        checkpoint(session)
        current = db.base_get()
        if not all(k in plan["deleted"] and current.get(k) == plan["base"].get(k) for k in deletes):
            raise ValueError("待删除文件的同步记录已变化，请重扫")
        _, errors = session._resolve(
            dict(plan, base=current), dict.fromkeys(deletes, "remove"), log
        )
        failed.extend(errors)
        removed = len(deletes) - len(errors)
    return f" · 改名或移动 {moved}/{len(moves)} 项 · 删除 {removed}/{len(deletes)} 项"

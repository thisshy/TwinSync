"""Classify ordinary file operations and apply only the reviewed paths."""

from collections import defaultdict

import core as c
import journal

PEER = {"desktop": "laptop", "laptop": "desktop"}
LABEL = {"desktop": "台式机", "laptop": "笔记本"}


def kind(old, new):
    return "改名" if old.rpartition("/")[0] == new.rpartition("/")[0] else "移动"


def describe(old, new, side):
    return f"{kind(old, new)} · {LABEL[PEER[side]]} · {old} → {new}"


def deletion_list(plan, keys):
    return [
        ("台式机" if key in plan["files"]["desktop"] else "笔记本") + " · " + key for key in keys
    ]


def classify(plan):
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

    # A folded name may have collided with a different group discovered later.
    moves = [move for move in moves if move[1] not in review]
    renamed = {old for old, _, _ in moves}
    excluded = {new for _, new, _ in moves} | review
    plan["ops"] = [entry for entry in plan["ops"] if entry[0] not in excluded]
    plan["deleted"] = [k for k in plan["deleted"] if k not in renamed]
    plan["conf"].extend(sorted(review, key=str.casefold))
    plan["moves"] = moves
    plan["removals"] = sorted(removals, key=str.casefold)


def apply_changes(session, plan, log, failed):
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
            peer = PEER[side]
            try:
                session.note(describe(old, new, side))
                src, dst = files[side][new], files[peer][old]
                if (
                    old in files[side]
                    or new in files[peer]
                    or new in plan["base"]
                    or plan["base"].get(old) not in (dst[0], c.comparable(dst))
                    or c.comparable(src) != c.comparable(dst)
                ):
                    raise ValueError("移动记录不一致，请重扫")
                session.nodes[side].verify_move(old, new, src)
                session.nodes[peer].move_synced(old, new, dst)
                db.base_move(old, new, plan["base"][old], c.comparable(src))
                moved += 1
                log.add(kind(old, new), old + " → " + new, journal.TO[side])
            except Exception as exc:
                log.add(kind(old, new), old + " → " + new, journal.TO[side], "失败")
                if isinstance(exc, ConnectionError):
                    raise
                failed.append(old + " · " + str(exc))
    if deletes and not failed:
        current = db.base_get()
        if not all(k in plan["deleted"] and current.get(k) == plan["base"].get(k) for k in deletes):
            raise ValueError("待删除文件的同步记录已变化，请重扫")
        _, errors = session._resolve(
            dict(plan, base=current), dict.fromkeys(deletes, "remove"), log
        )
        failed.extend(errors)
        removed = len(deletes) - len(errors)
    return f" · 改名或移动 {moved}/{len(moves)} 项 · 删除 {removed}/{len(deletes)} 项"

"""The shared subset of QingLi's calendar, separate from the local planner and settings."""

import hashlib
import re
import uuid
from datetime import date, datetime

from qingli_store import CHANGED, Store, _encode, _guid, require

ANNIVERSARY = "00000000-0000-0000-0000-000000000001"
FIELDS = {"Title", "Category", "Todo", "Start", "End", "AllDay", "Reminder", "Repeat", "Done"}
REPEAT = ("不重复", "每天", "每周", "每月", "每年")


def _date_time(value):
    require(
        isinstance(value, str)
        and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,7})?(?:Z|[+-]\d\d:\d\d)?", value)
    )
    try:
        stamp = datetime.fromisoformat(value)
    except ValueError:
        raise ValueError("日程时间无效") from None
    return stamp.replace(tzinfo=None)


def _validate(kind, value):
    if value is None:
        return
    require(isinstance(value, dict))
    if kind == "anniversary":
        require(value.keys() == {"TogetherSince"})
        day = value["TogetherSince"]
        require(isinstance(day, str))
        try:
            parsed = date.fromisoformat(day)
            require(parsed.isoformat() == day and 1901 <= parsed.year <= 2099)
        except ValueError:
            raise ValueError("纪念日格式无效") from None
        return
    # Refuse unexpected fields rather than transmitting a planner/preferences dump.
    require(value.keys() == FIELDS)
    require(isinstance(value["Title"], str) and value["Title"].strip())
    require(isinstance(value["Category"], str))
    require(type(value["Todo"]) is bool and type(value["AllDay"]) is bool)
    require(type(value["Repeat"]) is int and 0 <= value["Repeat"] < len(REPEAT))
    reminder = value["Reminder"]
    require(reminder is None or (type(reminder) is int and 0 <= reminder <= 1440))
    start, end = _date_time(value["Start"]), _date_time(value["End"])
    require(1901 <= start.year and start <= end and end.year <= 2099)
    done = value["Done"]
    require(isinstance(done, list))
    for item in done:
        _date_time(item)


def heads(entries):
    """Return the remaining revision ids for each item, independent of file order."""
    superseded = {parent for meta in entries.values() for parent in meta["parents"]}
    result = {}
    for rev, meta in entries.items():
        if rev not in superseded:
            result.setdefault(meta["id"], []).append(rev)
    return result


def calendar_index(rows):
    require(isinstance(rows, list))
    entries = {}
    for row in rows:
        require(
            isinstance(row, dict) and row.keys() == {"Id", "Revision", "Parents", "Kind", "Value"}
        )
        uid, rev = _guid(row["Id"]), _guid(row["Revision"])
        kind = row["Kind"]
        require(
            kind in ("agenda", "anniversary") and (kind == "anniversary") == (uid == ANNIVERSARY)
        )
        require(rev not in entries and isinstance(row["Parents"], list))
        parents = [_guid(key) for key in row["Parents"]]
        require(len(set(parents)) == len(parents))
        require(all(p in entries and entries[p]["id"] == uid for p in parents))
        value = row["Value"]
        _validate(kind, value)
        # The preview contains no titles, dates, categories or reminder settings.
        entries[rev] = {
            "kind": kind,
            "id": uid,
            "parents": parents,
            "hash": hashlib.sha256(_encode(value)).hexdigest(),
        }
    require(
        all(len(group) == 1 for group in heads(entries).values()), "本机晴历存在未解决的多个版本"
    )
    return entries


def conflicts(entries):
    return {
        uid: keys
        for uid, keys in heads(entries).items()
        if len({entries[key]["hash"] for key in keys}) > 1
    }


def resolve(entries, logs, choices):
    """Only choose a value when the two heads disagree. Retain both ancestors."""
    require(set(choices) == set(conflicts(entries)), "请逐项选择要保留的版本")
    rows = {row["Revision"].lower(): row for log in logs.values() for row in log}
    owners = {side: {row["Revision"].lower() for row in log} for side, log in logs.items()}
    resolutions = []
    for uid, keys in heads(entries).items():
        if len(keys) == 1:
            continue
        require(len(keys) == 2, CHANGED)
        side = choices.get(uid, "desktop")
        require(side in owners, "请选择有效的保留版本")
        selected = [key for key in keys if key in owners[side]]
        require(len(selected) == 1, CHANGED)
        row = rows[selected[0]]
        resolutions.append(dict(row, Revision=str(uuid.uuid4()), Parents=sorted(keys)))
    return resolutions


def _summary(row):
    value = row["Value"]
    if value is None:
        return "已清除纪念日" if row["Kind"] == "anniversary" else "已删除日程"
    if row["Kind"] == "anniversary":
        return value["TogetherSince"]
    when = value["Start"][:16].replace("T", " ")
    end = value["End"][:16].replace("T", " ")
    title = value["Title"]
    kind = "待办" if value["Todo"] else "日程"
    category = value["Category"] or "未分类"
    reminder = value["Reminder"]
    alarm = (
        "不提醒" if reminder is None else ("准时提醒" if not reminder else f"提前 {reminder} 分钟")
    )
    days = "、".join(d[:10] for d in value["Done"]) or "无"
    span = f"{when} 至 {end}" if when != end else when
    return (
        f"{title}\n{span}"
        + (" · 全天" if value["AllDay"] else "")
        + f"\n{kind} · {category} · {REPEAT[value['Repeat']]} · {alarm}\n完成日期  {days}"
    )


class CalendarStore(Store):
    filename = "calendar-data.json"
    marker = "calendar-schema.json"
    schema = {"format": "qingli-calendar", "version": 1}
    build_index = staticmethod(calendar_index)

    def check_enabled(self):
        # Calendar availability never depends on the cycle feature.
        pass

    def details(self, stamp, ids):
        rows = self.export(stamp)
        require(isinstance(ids, list))
        wanted = {_guid(key) for key in ids}
        active = heads(calendar_index(rows))
        return {
            key: _summary(row)
            for row in rows
            if (key := row["Id"].lower()) in wanted and row["Revision"].lower() in active[key]
        }


def calendar_preview():
    return CalendarStore.local().preview()


def calendar_export(stamp):
    return CalendarStore.local().export(stamp)


def calendar_merge(stamp, additions, expected):
    return CalendarStore.local().merge(stamp, additions, expected)


def calendar_details(stamp, ids):
    return CalendarStore.local().details(stamp, ids)

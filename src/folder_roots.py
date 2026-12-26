"""Per-device folder bindings. Only a registered, validated root can resolve a logical key."""

import hashlib
import json
import os
import re
import stat
import tempfile
import uuid
from pathlib import Path, PureWindowsPath

import core as c

ZHIJI_HOME = Path(r"D:\长期使用\知己")
SIDES = ("desktop", "laptop")
LABEL = {"desktop": "台式机", "laptop": "笔记本"}
# A vertical bar cannot be part of a real desktop filename. Registrations get
# distinct identities, including when a previously removed path is added again.
PREFIX = "外部 | "
PROFILE = "%USERPROFILE%"


def require(ok, message):
    if not ok:
        raise ValueError(message)


def root_key(key):
    head = key.partition("/")[0]
    return head if head.startswith(PREFIX) else ""


def display(key):
    root = root_key(key)
    return ("外部 · " + root[len(PREFIX) :].rsplit(" · ", 1)[0] + key[len(root) :]) if root else key


def key_for(mapping):
    raw = json.dumps(mapping, sort_keys=True, separators=(",", ":")).encode()
    return PREFIX + mapping["name"] + " · " + hashlib.sha256(raw).hexdigest()[:12]


def _parts(value):
    require(isinstance(value, str) and bool(value.strip()), "请填写两端的文件夹路径")
    text = value.strip().replace("/", "\\")
    path = PureWindowsPath(text)
    profile = path.parts and path.parts[0].upper() == PROFILE
    require(
        profile or (path.is_absolute() and re.fullmatch("[a-zA-Z]:", path.drive)),
        "请选择本地磁盘上的绝对路径，例如 D:\\科研资料",
    )
    require(len(path.parts) > 1, "不能同步整个磁盘或用户主目录")
    for name in path.parts[1:]:
        require(
            not re.search(r'[<>:"|?*\x00-\x1f]', name)
            and name not in (".", "..")
            and not name.endswith((".", " "))
            and not (
                os.path.isreserved(name)
                if hasattr(os.path, "isreserved")
                else PureWindowsPath(name).is_reserved()
            )
            and not c.skip(name)
            and not c.SECRET.match(name),
            "路径包含保留名称、排除项或无效字符",
        )
    return path


def mapping(name, desktop, laptop):
    name = name.strip()
    require(
        name and len(name) <= 80 and not re.search(r"[\\/:<>|?*\x00-\x1f]", name),
        "请填写有效的显示名称",
    )
    return dict(
        name=name, desktop=str(_parts(desktop)), laptop=str(_parts(laptop)), id=uuid.uuid4().hex
    )


def expand(value, home):
    path = _parts(value)
    if path.parts[0].upper() == PROFILE:
        return PureWindowsPath(home).joinpath(*path.parts[1:])
    return path


def suggest(value, home, peer_home=None):
    path = _parts(value)
    if path.is_relative_to(home):
        return str(PureWindowsPath(peer_home or PROFILE) / path.relative_to(home))
    return str(path)


def overlaps(a, b):
    return a.is_relative_to(b) or b.is_relative_to(a)


def _safe_root(value):
    folder = Path(expand(value, Path.home()))
    require(not overlaps(folder, ZHIJI_HOME), "知己数据请使用独立入口")
    require(not overlaps(folder, c.ROOT), "已在桌面同步范围内，请直接勾选桌面目录")
    require(
        not folder.is_relative_to(c.HOME) and not folder.is_relative_to(c.STATE),
        "不能添加 TwinSync 自身目录",
    )
    require(not Path.home().is_relative_to(folder), "不能添加整个用户主目录或其上级")
    for var in (
        "SystemRoot",
        "ProgramFiles",
        "ProgramFiles(x86)",
        "ProgramData",
    ):
        if os.environ.get(var):
            require(
                not folder.is_relative_to(Path(os.environ[var])),
                "请选择普通资料目录，不支持系统或应用数据目录",
            )
    local = Path(os.environ["LOCALAPPDATA"])
    require(
        folder not in (Path.home() / "AppData", local, Path(os.environ["APPDATA"]))
        and not folder.is_relative_to(local / "QingLi"),
        "请选择具体的资料目录，晴历数据请使用独立入口",
    )
    for dest in c.CONFIG.get("junctions", {}).get(c.SIDE, {}).values():
        require(not overlaps(folder, Path(dest)), "已在桌面链接的同步范围内")
    require(Path(folder.anchor).is_dir(), "磁盘不可用，请检查盘符或连接")
    current = Path(folder.anchor)
    for part in folder.parts[1:]:
        current = current / part
        try:
            info = current.lstat()
        except FileNotFoundError:
            break
        require(
            stat.S_ISDIR(info.st_mode)
            and not info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT,
            "路径不是普通文件夹，或包含链接、云占位目录",
        )
        require(not c.standalone(current), "请选择普通文件夹，Git 仓库仍由仓库配置管理")
    require(folder.resolve() == folder, "请使用实际的文件夹路径")
    if folder.exists():
        require(
            not folder.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_SYSTEM, "不能添加系统文件夹"
        )
    return folder


def _validate(items):
    names = set()
    paths = {s: [] for s in SIDES}
    for key, entry in items.items():
        require(
            isinstance(entry, dict)
            and entry.keys() == {"id", "name", *SIDES}
            and isinstance(entry["id"], str)
            and re.fullmatch("[a-f0-9]{32}", entry["id"])
            and isinstance(entry["name"], str)
            and key_for(entry) == key,
            "目录配置无效",
        )
        title = entry["name"]
        require(
            title and len(title) <= 80 and not re.search(r"[\\/:<>|?*\x00-\x1f]", title),
            "无效的目录名称",
        )
        require(title.casefold() not in names, "显示名称重复，请修改名称")
        names.add(title.casefold())
        for side in SIDES:
            path = _parts(entry[side])
            if side == c.SIDE:
                path = expand(entry[side], Path.home())
            require(
                not any(overlaps(path, p) for p in paths[side]),
                LABEL[side] + "的路径重复或相互包含",
            )
            paths[side].append(path)


def _state():
    path = c.STATE / "external-folders.json"
    try:
        data = json.loads(path.read_text(encoding="utf8"))
    except FileNotFoundError:
        return {"items": {}, "removed": [], "bound": {}}
    require(
        isinstance(data, dict)
        and isinstance(data.get("items"), dict)
        and isinstance(data.get("removed"), list)
        and isinstance(data.get("bound"), dict),
        "目录配置损坏",
    )
    return data


def _write(data):
    temp = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", dir=c.STATE, encoding="utf8", delete=False) as f:
            temp = Path(f.name)
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, c.STATE / "external-folders.json")
    finally:
        if temp:
            temp.unlink(missing_ok=True)


def external_config():
    data = _state()
    _validate(data["items"])
    return {k: data[k] for k in ("items", "removed")}


def combine(states):
    # Remember removals on both endpoints so a laptop returning from offline
    # cannot bring a removed folder back. A removal never touches user files.
    removed = set()
    items = {}
    for state in states:
        removed.update(state["removed"])
        for key, entry in state["items"].items():
            require(key not in items or entry == items[key], "两端目录配置不一致，请重新选择")
            items[key] = entry
    return {
        "items": {k: v for k, v in items.items() if k not in removed},
        "removed": sorted(removed),
    }


def _identity(path):
    st = path.stat()
    return f"{st.st_dev}:{st.st_ino}:{getattr(st, 'st_birthtime_ns', 0)}"


def external_check(after, required=()):
    _validate(after["items"])
    old = _state()["items"]
    for key, entry in after["items"].items():
        if key not in old:
            p = _safe_root(entry[c.SIDE])
            if key in required:
                require(p.is_dir(), "本机目录已不可用，请重新选择")


def external_save(before, after):
    data = _state()
    require(before == external_config(), "目录配置已更改，请重新打开目录选择")
    require(combine([before, after]) == after, "目录更改已过期，请重新选择")
    external_check(after)
    bound = {k: v for k, v in data["bound"].items() if k in after["items"]}
    for key, entry in after["items"].items():
        if key not in before["items"]:
            p = _safe_root(entry[c.SIDE])
            if p.is_dir():
                bound[key] = _identity(p)
    _write(dict(after, bound=bound))


def reconcile(nodes, initial=None, edited=None):
    states = {s: node.external_config() for s, node in nodes.items()}
    merged = combine(states.values())
    if initial is not None:
        require(
            merged == initial or (len(nodes) == 1 and states[c.SIDE] == initial),
            "两端的目录清单已变化，请刷新后再保存",
        )
        removed = set(merged["removed"]) | (merged["items"].keys() - edited.keys())
        merged = {"items": edited, "removed": sorted(removed)}
    required = list(edited.keys() - initial["items"].keys()) if edited is not None else []
    changed = [s for s in nodes if states[s] != merged]
    for side in changed:
        nodes[side].external_check(merged, required if side == c.SIDE else [])
    # Both operations are idempotent. If the connection drops, the next
    # comparison reconciles the union before any file operation is planned.
    for side in changed:
        nodes[side].external_save(states[side], merged)
    return merged


def resolve(key):
    data = _state()
    item = data["items"].get(key)
    require(item and key_for(item) == key, "自定义目录已移除或更改，请重新扫描")
    root = _safe_root(item[c.SIDE])
    if key in data["bound"]:
        require(
            root.is_dir() and _identity(root) == data["bound"][key],
            display(key) + " 已更换或离线，请核对路径。已停止该目录同步",
        )
    elif root.is_dir():
        data["bound"][key] = _identity(root)
        _write(data)
    return root


def scan_roots(selected, walk, dirs, errors, blocked):
    for root in sorted({root_key(key) for key in selected} - {""}):
        try:
            directory = resolve(root)
            if directory.is_dir():
                if root in selected:
                    dirs.append(root)
                walk(directory, root, False, root in selected)
        except (ValueError, OSError) as exc:
            blocked.append(root)
            errors.append(display(root) + " · " + str(exc))


def scope_info():
    data = external_config()
    return dict(
        desktop=str(c.ROOT),
        calendar=str(Path(os.environ["LOCALAPPDATA"]) / "QingLi" / "Sync"),
        zhiji=str(ZHIJI_HOME / "data"),
        home=str(Path.home()),
        folders=c.folders(),
        config=data,
        present=[
            k
            for k, item in data["items"].items()
            if Path(expand(item[c.SIDE], Path.home())).is_dir()
        ],
    )


def protected(path):
    return (
        path == c.HOME
        or path == c.STATE
        or path == c.ROOT
        or path in (Path.home(), Path.home() / ".codex", Path.home() / "AppData")
    )


def make_directory(key):
    parts = key.split("/")
    require(all(not c.skip(n) and not c.SECRET.match(n) for n in parts[1:]), "路径被排除")
    folder = c.path(c.ROOT, key)
    folder.mkdir(parents=True, exist_ok=True)
    resolve(parts[0])


def child(root, parts):
    path = root
    for part in parts:
        require(
            not re.search(r'[<>:"|?*\x00-\x1f]', part)
            and not c.skip(part)
            and not c.SECRET.match(part),
            "路径被排除",
        )
        path = path / part
        require(not protected(path), "不能操作程序目录")
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        require(
            not info.st_file_attributes
            & (stat.FILE_ATTRIBUTE_REPARSE_POINT | stat.FILE_ATTRIBUTE_SYSTEM),
            "跳过链接、系统文件或云占位文件",
        )
        if stat.S_ISDIR(info.st_mode):
            require(not c.standalone(path), "跳过独立 Git 仓库")
    return path


def pending_children(key, items):
    root = root_key(key)
    base = child(_safe_root(items[root][c.SIDE]), key.split("/")[1:])
    for p in base.iterdir():
        if (
            p.is_dir()
            and not protected(p)
            and not c.skip(p.name)
            and not c.SECRET.match(p.name)
            and not p.lstat().st_file_attributes
            & (stat.FILE_ATTRIBUTE_SYSTEM | stat.FILE_ATTRIBUTE_REPARSE_POINT)
            and not c.standalone(p)
        ):
            yield key + "/" + p.name

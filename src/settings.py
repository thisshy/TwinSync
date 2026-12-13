"""Local-only pairing. The role is selected by the user, never inferred from a hostname."""

import json
import os
import re
from pathlib import Path


def validate(data):
    if not isinstance(data, dict) or data.get("side") not in ("desktop", "laptop"):
        raise ValueError("请选择本机角色")
    host = data.get("peer", "")
    if not isinstance(host, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,252}", host):
        raise ValueError("请填写另一台电脑的 SSH 别名、主机名或 IPv4 地址")
    location = data.get("remote_dir", "")
    if location and (
        not isinstance(location, str)
        or not re.fullmatch(r'[a-zA-Z]:[\\/][^\x00-\x1f"<>|?*]+', location)
        or ".." in Path(location).parts
    ):
        raise ValueError("对端目录需为 Windows 绝对路径，路径相同可留空")
    repos = data.get("repos", {})
    if not isinstance(repos, dict):
        raise ValueError("repos 需要是目录名到仓库地址的映射")
    for folder, url in repos.items():
        if (
            not re.fullmatch(r'[^\\/:*?"<>|\x00-\x1f]+', folder)
            or folder.startswith(".")
            or folder[-1] in ". "
        ):
            raise ValueError("请填写桌面下的一级目录名称")
        if (
            not isinstance(url, str)
            or not re.fullmatch(r"(github|gitlab)\.com/[\w-][\w.-]*/[\w-][\w.-]*", url)
            or url.endswith(".git")
        ):
            raise ValueError(
                "仓库格式应为 github.com/owner/repository 或 gitlab.com/group/repository"
            )
    if len({n.casefold() for n in repos}) != len(repos):
        raise ValueError("仓库目录名重复")
    if data.get("clone_protocol", "ssh") not in ("ssh", "https"):
        raise ValueError("克隆协议仅支持 ssh 或 https")
    if not isinstance(data.get("ignore", []), list) or not all(
        isinstance(s, str) for s in data.get("ignore", [])
    ):
        raise ValueError("ignore 必须是相对路径列表")
    if not isinstance(data.get("allow_private_keys", False), bool):
        raise ValueError("allow_private_keys 应为布尔值")
    return data


def read_config(file):
    if not file.exists():
        return {}
    return validate(json.loads(file.read_text(encoding="utf-8-sig")))


def save_config(file, data):
    validate(data)
    temp = file.with_suffix(".local.tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    os.replace(temp, file)

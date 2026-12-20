"""Manage one optional UU mapping for the lifetime of the GUI."""

import os
import subprocess
import time
import uuid
from pathlib import Path

import core as c
import routes


def peer_name(prefs):
    name = prefs.get("uu_peer", routes.UU_PEER_DEFAULT)
    return name.strip() if isinstance(name, str) else ""


def enabled(prefs):
    return bool(
        routes.selected(prefs) != routes.TS
        and prefs.get("uu_auto", routes.UU_AUTO_DEFAULT)
        and peer_name(prefs)
    )


def invoke(action, target, token, minimize):
    # Static script via stdin. Never interpolate device names into PowerShell.
    shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    script = Path(__file__).with_name("uu_automation.ps1").read_bytes()
    command = (
        "[Console]::InputEncoding=[Text.Encoding]::UTF8;"
        "[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
        "try { & ([scriptblock]::Create([Console]::In.ReadToEnd())) }"
        " catch { [Console]::WriteLine('error');exit 1 }"
    )
    result = subprocess.run(
        [str(shell), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", command],
        input=script,
        capture_output=True,
        creationflags=c.FLAGS,
        timeout=25 if action == "open" else 7,
        env=dict(
            os.environ, TS_UU_ACTION=action, TS_UU_PEER=target,
            TS_UU_TOKEN=token, TS_UU_MIN="1" if minimize else "0",
        ),
    )
    return result.stdout.decode("utf-8-sig", "replace").strip() if not result.returncode else "error"


class Mapping:
    def __init__(self, prefs):
        self.target = peer_name(prefs)
        self.auto = enabled(prefs)
        self.minimize = bool(prefs.get("uu_minimize", True))
        self.token = ""
        self.status = ""

    def open(self, stop):
        if not self.auto or stop.is_set():
            return
        if routes.listeners():
            self.status = "复用现有 UU 端口，退出时保留"
            return
        if stop.is_set():
            return
        self.token = uuid.uuid4().hex
        try:
            result = invoke("open", self.target, self.token, self.minimize)
        except (OSError, ValueError, subprocess.SubprocessError):
            result = "error"
        if result == "controlled":
            self.token = ""
            self.status = "UU 被控中，等待对端回程或使用 Tailscale"
            return
        if result in ("existing", "shared"):
            self.token = ""
            self.status = "已有面板或其他规则，退出时保留"
            return
        if result == "opened":
            deadline = time.monotonic() + 7
            while not stop.is_set() and time.monotonic() < deadline:
                if routes.UU in routes.listeners():
                    self.status = "UU 映射已开启，退出时自动关闭"
                    return
                stop.wait(0.25)
        self.status = "UU 未就绪，请检查登录状态、设备名称和映射规则"

    def close(self):
        token, self.token = self.token, ""
        if token:
            try:
                invoke("close", self.target, token, self.minimize)
            except (OSError, ValueError, subprocess.SubprocessError):
                pass

"""Compare authenticated SSH handshakes. Never launch a worker just to probe a route."""

import json
import re
import subprocess
import threading
import time
from dataclasses import dataclass
from functools import lru_cache
from queue import Empty, Queue

import core as c
import network_info as net

TS, UU, BACK = "tailscale", "uu", "reverse"
PORTS = {UU: 22222, BACK: 22223}
LABELS = {TS: "Tailscale", UU: "UU", BACK: "UU 反向"}
MODES = {"auto": "自动择优", UU: "仅 UU", TS: "仅 Tailscale"}
SHARE_DEFAULT = False
UU_AUTO_DEFAULT = False
UU_PEER_DEFAULT = ""


def preferences():
    try:
        data = json.loads((c.STATE / "preferences.json").read_text(encoding="utf8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def selected(prefs):
    mode = prefs.get("link_mode")
    return mode if isinstance(mode, str) and mode in MODES else "auto"


def peer():
    return c.CONFIG["peer"]


def expected_host():
    return ""


def listeners():
    # Read only loopback listeners. A successful TCP connect alone is never trusted.
    try:
        result = subprocess.run(
            ["netstat.exe", "-ano", "-p", "TCP"],
            capture_output=True,
            timeout=2,
            creationflags=c.FLAGS,
        )
    except (OSError, subprocess.TimeoutExpired):
        return set()
    found = set()
    for line in result.stdout.splitlines():
        fields = line.split()
        if len(fields) >= 4 and fields[2] == b"0.0.0.0:0":
            for name, port in PORTS.items():
                if fields[1] == f"127.0.0.1:{port}".encode():
                    found.add(name)
    return found


@lru_cache(maxsize=8)
def pin(host):
    # Keep the existing SSH profile and its host-key file even when using a mapped port.
    result = subprocess.run(
        ["ssh.exe", "-G", host], capture_output=True, timeout=3, creationflags=c.FLAGS
    )
    settings = dict(
        line.split(None, 1)
        for line in result.stdout.decode("utf8", "replace").splitlines()
        if line.startswith(("hostname ", "hostkeyalias ", "port "))
    )
    alias = settings.get("hostkeyalias") or settings.get("hostname", "")
    if result.returncode or not re.fullmatch(r"[A-Za-z0-9_.:-]+", alias):
        raise ValueError("无法确定对端 SSH 主机身份")
    if "hostkeyalias" not in settings and settings.get("port", "22") != "22":
        alias = f"[{alias}]:{int(settings['port'])}"
    return alias


def ssh_args(path, seconds, *, share=False):
    host = peer()
    opts = [
        "ssh.exe",
        *net.ssh_options(seconds),
        "-o",
        "UpdateHostKeys=no",
        "-o",
        "ForwardAgent=no",
    ]
    if path != TS:
        opts += [
            "-o",
            "HostName=127.0.0.1",
            "-p",
            str(PORTS[path]),
            "-o",
            "HostKeyAlias=" + pin(host),
            "-o",
            "IdentitiesOnly=yes",
            "-o",
            "ProxyCommand=none",
            "-o",
            "ProxyJump=none",
        ]
    if share:
        if path != UU:
            raise ValueError("只允许通过本机 UU 映射建立回程")
        opts += [
            "-N",
            "-o",
            "ExitOnForwardFailure=yes",
            "-R",
            f"127.0.0.1:{PORTS[BACK]}:127.0.0.1:22",
        ]
    else:
        opts += ["-o", "ClearAllForwardings=yes"]
    return [*opts, host]


@dataclass(frozen=True)
class Result:
    path: str
    ms: int = 0
    error: str = ""

    @property
    def label(self):
        return LABELS[self.path] + " · " + (self.error or f"{self.ms} ms")


def check(path, cancel, seconds):
    try:
        args = ssh_args(path, seconds)
        args.insert(1, "-n")
        if cancel.is_set():
            return Result(path, error="已取消")
        start = time.monotonic()
        with subprocess.Popen(
            [*args, "hostname"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=c.FLAGS,
        ) as p:
            while p.poll() is None:
                if cancel.wait(0.02) or time.monotonic() - start >= seconds + 5:
                    p.kill()
                    p.communicate()
                    return Result(path, error="已取消" if cancel.is_set() else "超时")
            out, err = p.communicate()
        elapsed = max(1, round(1000 * (time.monotonic() - start)))
        if p.returncode:
            error = err.decode("utf8", "replace").lower()
            if "permission denied" in error:
                return Result(path, error="密钥未获授权")
            if "host key" in error or "identification has changed" in error:
                return Result(path, error="主机密钥不匹配")
            return Result(path, error="超时" if "timed out" in error else "未连接")
        name = out.decode("utf8", "replace").strip().casefold()
        if not name or (expected_host() and name != expected_host().casefold()):
            return Result(path, error="对端身份不符")
        return Result(path, elapsed)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        return Result(path, error=str(exc)[:56])


def candidates(mode, ports):
    return [
        path
        for path in (UU, BACK, TS)
        if (path == TS and mode != UU) or (path in ports and mode != TS)
    ]


def race(paths, *, full=False, stop=None, retry=False, callback=None):
    # Keep the GUI responsive. For a real connection, stop the losing SSH probes.
    cancelled = threading.Event()
    results = []
    finished = Queue()

    def probe(path):
        try:
            seconds = (32 if retry else 12) if path == TS else (15 if retry else 8)
            result = check(path, cancelled, seconds)
        except Exception as exc:
            result = Result(path, error=str(exc)[:56])
        finished.put(result)

    threads = [threading.Thread(target=probe, args=(path,), daemon=True) for path in paths]
    for thread in threads:
        thread.start()
    try:
        while len(results) < len(paths) and not (stop and stop.is_set()):
            try:
                item = finished.get(timeout=0.08)
            except Empty:
                continue
            results.append(item)
            if callback:
                callback(item)
            if not item.error and not full:
                break
    finally:
        cancelled.set()
        for thread in threads:
            thread.join(timeout=0.25)
    return results


def best(results):
    return min((r for r in results if not r.error), key=lambda r: r.ms, default=None)


def connect(remote, note):
    mode = selected(preferences())
    ports = listeners() if mode != TS else set()
    paths = candidates(mode, ports)
    if not paths:
        raise ConnectionError("请在 UU 远程中开启端口映射，或选择自动择优")
    error = ""
    for attempt in range(2):
        if attempt:
            note("正在重新选择可用线路…")
        if paths == [TS]:
            route = net.probe()
            seconds = net.ssh_timeout(route, retry=bool(attempt))
            path = TS
            label = "Tailscale" + (" · " + route if route else "")
        else:
            results = race(paths, retry=bool(attempt))
            winning = best(results)
            if not winning:
                error = "，".join(r.label for r in results)
                continue
            path, label = winning.path, winning.label
            seconds = net.ssh_timeout(f"直连 {winning.ms} ms", retry=bool(attempt))
        note("连接" + LABELS[path] + " · SSH")
        try:
            return remote(seconds, path=path), label
        except (ConnectionError, TimeoutError) as exc:
            # Retry only before opening a session. Do not replay sync actions.
            error = str(exc)
            if len(paths) > 1:
                paths = [p for p in paths if p != path]
    raise ConnectionError(error or "SSH 连接失败")

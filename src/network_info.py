"""Report the path observed by Tailscale without exposing addresses."""

import re
import subprocess
import time
from collections import deque

import core as c


def ping_args():
    return ["ping", "--c", "2", "--timeout", "2s", c.CONFIG["peer"]]


def route(text):
    result = ""
    for line in text.splitlines():
        hit = re.search(r"\bvia\s+(.+?)\s+in\s+(<?[\d.]+)\s*(ms|s|µs|us)\b", line, re.I)
        if not hit:
            continue
        path, n, unit = hit.groups()
        if re.search(r"derp|relay", path, re.I):
            kind = "中继"
        elif re.search(r"\d+\.\d+\.\d+\.\d+|\[[a-f0-9:]+\]", path, re.I):
            kind = "直连"
        else:
            continue
        if unit.lower() == "s":
            n = f"{float(n.lstrip('<')) * 1000:.0f}"
            unit = "ms"
        result = f"{kind}  {n} {unit}"
    return result


def ssh_timeout(route="", retry=False):
    """Seconds allowed for TCP and SSH handshake. Unknown paths get one slower retry."""
    match = re.search(r"([\d.]+)\s*(ms|s|µs|us)\b", route or "")
    if not match:
        return 32 if retry else 12
    ms = float(match[1]) * {"s": 1000, "ms": 1, "µs": 0.001, "us": 0.001}[match[2]]
    floor = 30 if "中继" in route else 6
    return min(60, max(floor, 6 + int(ms / 40)) + (12 if retry else 0))


def ssh_options(seconds):
    return [
        "-T",
        "-o",
        "BatchMode=yes",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        f"ConnectTimeout={seconds}",
        "-o",
        f"ServerAliveInterval={min(20, max(10, seconds // 2))}",
        "-o",
        f"ServerAliveCountMax={5 if seconds >= 20 else 3}",
    ]


def probe():
    try:
        p = subprocess.run(
            ["tailscale.exe", *ping_args()], capture_output=True, timeout=7, creationflags=c.FLAGS
        )
        return route(p.stdout.decode("utf8", "replace"))
    except (OSError, subprocess.TimeoutExpired):
        return ""


class Rate:
    """Rolling throughput over the last few seconds, excluding resumed bytes."""

    def __init__(self):
        self.samples = deque([(time.monotonic(), 0)])

    def add(self, amount):
        now = time.monotonic()
        total = self.samples[-1][1] + amount
        self.samples.append((now, total))
        while len(self.samples) > 2 and self.samples[1][0] < now - 3:
            self.samples.popleft()
        start, before = self.samples[0]
        return (total - before) / max(0.01, now - start)


def progress_callback(send, total):
    if not send:
        return None
    rate = Rate()
    return lambda position, delta: send(position, total, rate.add(delta))

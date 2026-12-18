"""Use a live Windows loopback proxy for TwinSync's GitHub subprocesses only."""

import os
import re
import socket
import urllib.request


def apply_github_proxy(env, host):
    if not host or os.name != "nt":
        return
    if any(key.lower() in {"https_proxy", "all_proxy"} for key in env):
        return
    try:
        if urllib.request.proxy_bypass_environment(host, urllib.request.getproxies_environment()):
            return
        proxy = urllib.request.getproxies_registry().get("https", "")
        match = re.fullmatch(r"http://(127\.0\.0\.1|localhost|\[::1\]):([0-9]{1,5})/?", proxy, re.I)
        if not match or urllib.request.proxy_bypass_registry(host):
            return
        port = int(match[2])
        if not 0 < port <= 65535:
            return
        # Recheck on each operation, including after the proxy is restarted or disabled.
        with socket.create_connection((match[1].strip("[]"), port), timeout=0.35):
            env["HTTPS_PROXY"] = proxy
    except (OSError, ValueError):
        return

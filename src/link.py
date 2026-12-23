import json
import subprocess
import sys
import threading
from pathlib import Path

import core as c
import routes
from worker import OPS, VERSION, Store


class Local(c.Stream):
    def __getattr__(self, name):
        if name.startswith("cx_"):
            if "_store" not in self.__dict__:
                self._store = Store()
            return getattr(self._store, name)
        return OPS[name]


def worker_command(folder, frozen):
    import base64

    def quote(p):
        return "'" + p.as_posix().replace("'", "''") + "'"

    if frozen:
        script = "& " + quote(folder / "app" / "TwinSyncWorker.exe")
    else:
        script = (
            "& "
            + quote(folder / ".venv" / "Scripts" / "python.exe")
            + " -u "
            + quote(folder / "src" / "worker.py")
        )
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    return "powershell.exe -NoProfile -NonInteractive -EncodedCommand " + encoded


class Remote:
    def __init__(self, seconds=12, path=routes.TS):
        location = c.CONFIG.get("remote_dir") or c.HOME
        cmd = worker_command(Path(location), getattr(sys, "frozen", False))
        ssh = [*routes.ssh_args(path, seconds), cmd]
        self.p = subprocess.Popen(
            ssh,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=c.FLAGS,
        )
        self.error = []

        def collect():
            for s in self.p.stderr:
                self.error.append(s.decode("utf-8", "replace")[:400])

        self.reader = threading.Thread(target=collect, daemon=True)
        self.reader.start()
        deadline = threading.Timer(seconds + 20, self.p.kill)
        deadline.daemon = True
        deadline.start()
        try:
            hi = self.hello()
            if (
                hi["side"] != c.OTHER
                or hi["version"] != VERSION
                or hi["repos"] != c.REPOS
                or hi.get("ignore", []) != c.CONFIG.get("ignore", [])
                or hi.get("allow_private_keys", False) != c.CONFIG.get("allow_private_keys", False)
            ):
                raise RuntimeError("两端版本或配置不匹配")
        except Exception:
            self.stop()
            raise
        finally:
            deadline.cancel()

    def call(self, name, *args):
        chunk = b""
        if name in ("write", "cx_push"):
            chunk = args[0]
            args = []
        self.p.stdin.write(
            json.dumps([name, args, len(chunk)], ensure_ascii=False, separators=(",", ":")).encode()
            + b"\n"
        )
        if chunk:
            self.p.stdin.write(chunk)
        self.p.stdin.flush()
        line = self.p.stdout.readline()
        if not line:
            self.reader.join(timeout=0.2)
            raise ConnectionError(
                routes.ssh_problem("".join(self.error), "连接中断，请检查 SSH 线路和对端 TwinSync")
            )
        val, size = json.loads(line)
        if isinstance(val, dict) and "error" in val and len(val) == 1:
            raise RuntimeError(val["error"])
        if name in ("read", "cx_pull"):
            chunk = self.p.stdout.read(size)
            if len(chunk) != size:
                raise ConnectionError("传输中断，数据块不完整")
            return chunk
        return val

    def __getattr__(self, name):
        return lambda *args: self.call(name, *args)

    def stop(self):
        try:
            self.p.stdin.close()
            self.p.wait(4)
        except Exception:
            self.p.kill()
        finally:
            self.p.stdout.close()
            self.p.stderr.close()


def copy(a, b, key, info, old=None, to_key=None, strict_time=False, progress=None, moved_from=None):
    try:
        a.start(key, info, None, False, strict_time)
        offset = b.start(key if to_key is None else to_key, info, old, True, strict_time) or 0
        if offset:
            a.seek(offset)
            if progress:
                progress(offset, 0)
        remaining = info[1] - offset
        while remaining:
            chunk = a.read()
            if not chunk or len(chunk) > remaining:
                raise ValueError("文件传输不完整，来源可能已变化")
            b.write(chunk)
            remaining -= len(chunk)
            if progress:
                progress(info[1] - remaining, len(chunk))
        if strict_time:
            a.check_source()
        if moved_from:
            a.verify_move(moved_from[0], key, info)
            b.finish(moved_from)
        else:
            b.finish()
    finally:
        try:
            a.close()
        finally:
            b.close()

"""Inspect worktree files and the exact blobs Git would publish, with bounded memory."""

import hashlib
import re
import subprocess

# The longest match is under 128 bytes. Keep enough overlap for any chunk boundary.
_PATTERN = re.compile(
    rb"-----BEGIN [A-Z0-9 -]{0,80}PRIVATE KEY-----|gh[pousr]_[a-zA-Z0-9]{30}|github_pat_[a-zA-Z0-9_]{35}"
)
_BLOCK = 256 * 1024


def inspect(stream, size=None):
    """Hash and scan a file or exactly one length-delimited Git object in one pass."""
    sha = hashlib.sha256()
    tail = b""
    binary = sensitive = False
    while size is None or size:
        chunk = stream.read(_BLOCK if size is None else min(size, _BLOCK))
        if not chunk:
            if size:
                raise ValueError("Git 对象读取不完整，已停止")
            break
        if size is not None:
            size -= len(chunk)
        sha.update(chunk)
        binary |= b"\0" in chunk
        if not sensitive:
            data = tail + chunk
            sensitive = bool(_PATTERN.search(data))
            tail = data[-128:]
    return sha.hexdigest(), sensitive, binary


def blobs(raw):
    """Read --raw --no-abbrev --no-renames -z entries, including merge parent diffs."""
    fields = raw.rstrip("\0").split("\0") if raw else []
    if len(fields) % 2:
        raise ValueError("无法核对 Git 变更")
    for header, path in zip(fields[::2], fields[1::2]):
        _, mode, _, oid, status = header.split()
        if status == "D":
            continue
        if not re.fullmatch("[a-f0-9]{40}|[a-f0-9]{64}", oid) or mode not in ("100644", "100755"):
            raise ValueError("无法核对 Git 文件 · " + path)
        yield path, oid


def verify(root, objects, flags):
    """Ask one local Git process for unique blobs. Never log file data or tokens."""
    if not objects:
        return
    with subprocess.Popen(
        ["git", "--no-replace-objects", "cat-file", "--batch"],
        cwd=root,
        creationflags=flags,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    ) as proc:
        try:
            for oid, path in objects.items():
                raw = oid.encode("ascii")
                proc.stdin.write(raw + b"\n")
                proc.stdin.flush()
                parts = proc.stdout.readline(160).split()
                if len(parts) != 3 or parts[:2] != [raw, b"blob"] or not parts[2].isdigit():
                    raise ValueError("无法核对 Git 对象 · " + path)
                _, sensitive, binary = inspect(proc.stdout, int(parts[2]))
                if proc.stdout.read(1) != b"\n":
                    raise ValueError("Git 对象读取失败 · " + path)
                if sensitive or binary:
                    raise ValueError("含敏感内容或二进制数据，已停止 · " + path)
            proc.stdin.close()
            if proc.wait(timeout=15):
                raise ValueError("未能完成 Git 内容核对")
        finally:
            if proc.poll() is None:
                proc.kill()

"""Resumable, content-verified chat packages. Only incomplete payloads survive a disconnect."""

import hashlib
import os
import re
import stat
import time
import zipfile

import core as c

PART = re.compile(r"chat-([a-f0-9]{64})-([a-f0-9]{64})\.part")
MAX_AGE = 24 * 3600


def member(name):
    # Re-packing an unchanged session must not change the ZIP due to the wall clock.
    info = zipfile.ZipInfo(name, (2000, 1, 1, 0, 0, 0))
    info.compress_type = zipfile.ZIP_DEFLATED
    if hasattr(info, "compress_level"):
        info.compress_level = 2
    return info


def private_file(st):
    return (
        stat.S_ISREG(st.st_mode)
        and st.st_nlink == 1
        and not st.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def prune(folder, replacing=None):
    cutoff = time.time() - MAX_AGE
    for path in folder.iterdir():
        match = PART.fullmatch(path.name)
        if not match:
            continue
        try:
            st = path.lstat()
            if private_file(st) and (
                st.st_mtime < cutoff
                or (replacing and match[1] == replacing[0] and match[2] != replacing[1])
            ):
                path.unlink()
        except OSError:
            continue


def open_part(state, uid, meta):
    size, digest = meta
    if not (isinstance(size, int) and size > 0 and re.fullmatch("[0-9a-f]{64}", digest)):
        raise ValueError("无效的聊天包信息")
    key = hashlib.sha256(uid.encode("ascii")).hexdigest()
    folder = c.path(state, "partial")
    folder.mkdir(exist_ok=True)
    prune(folder, (key, digest))
    path = c.path(folder, f"chat-{key}-{digest}.part")
    try:
        stream = path.open("x+b")
    except FileExistsError:
        if not private_file(path.lstat()):
            raise ValueError("聊天临时文件异常")
        stream = path.open("r+b")
    try:
        st = os.fstat(stream.fileno())
        if not private_file(st):
            raise ValueError("聊天临时文件异常")
        if st.st_size > size:
            stream.truncate(0)
        stream.seek(0, os.SEEK_END)
        return stream
    except BaseException:
        stream.close()
        raise


def prefix(stream, length):
    stream.seek(0)
    digest = hashlib.sha256()
    while length:
        block = stream.read(min(length, 1024 * 1024))
        if not block:
            raise ValueError("聊天包内容不完整")
        length -= len(block)
        digest.update(block)
    return digest.hexdigest()


def begin(source, target, job, meta):
    if job["kind"] != "chat" or not meta[0]:
        target.cx_receive()
        return 0
    offset, digest = target.cx_receive(job["dest_id"], meta)
    if not 0 <= offset <= meta[0]:
        raise ValueError("聊天断点位置无效")
    if offset and not source.cx_seek(offset, digest):
        target.cx_restart()
        return 0
    return offset

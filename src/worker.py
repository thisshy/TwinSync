import json
import sys

import core as c
import retention as retain
from core import Stream
from cx_launch import reopen_codex
from cx_store import Store
from folder_roots import external_check, external_config, external_save, scope_info
from qingli_calendar import calendar_details, calendar_export, calendar_merge, calendar_preview
from qingli_store import qingli_export, qingli_merge, qingli_preview
from zhiji_store import (
    zhiji_details,
    zhiji_export,
    zhiji_index,
    zhiji_mark,
    zhiji_merge,
    zhiji_preview,
)

VERSION = "3.6.0"
OPS = {
    fn.__name__: fn
    for fn in (
        external_config,
        external_check,
        external_save,
        scope_info,
        c.subfolders,
        calendar_details,
        calendar_preview,
        calendar_export,
        calendar_merge,
        qingli_preview,
        qingli_export,
        qingli_merge,
        zhiji_preview,
        zhiji_index,
        zhiji_details,
        zhiji_export,
        zhiji_merge,
        zhiji_mark,
        c.folders,
        c.file_scan,
        c.move_candidates,
        c.base_get,
        c.base_put,
        c.repo_info,
        c.commit_files,
        c.ensure_repo,
        c.is_ancestor,
        c.track_ref,
        c.bundle_out,
        c.bundle_in,
        c.combine,
        c.push,
        c.special_files,
        c.private,
        c.duplicate,
        c.history,
        c.mkdir,
        c.outgoing,
        c.base_move,
        c.verify_move,
        c.move_synced,
        c.base_remove,
        c.check_absent,
        c.remove_synced,
        retain.get_rules,
        retain.set_rules,
        retain.check_item,
        retain.erase_folder,
        retain.forget_path,
    )
}


def hello():
    return dict(
        side=c.SIDE,
        version=VERSION,
        repos=c.REPOS,
        ignore=c.CONFIG.get("ignore", []),
        allow_private_keys=c.CONFIG.get("allow_private_keys", False),
    )


OPS["hello"] = hello
OPS["reopen_codex"] = reopen_codex


def serve():
    src = sys.stdin.buffer
    dst = sys.stdout.buffer
    stream = Stream()
    codex = Store()
    ops = OPS | {
        k: getattr(stream, k)
        for k in (
            "start",
            "seek",
            "check_source",
            "read",
            "write",
            "finish",
            "close",
            "clear_bundle",
        )
    }
    ops.update({name: getattr(codex, name) for name in vars(Store) if name.startswith("cx_")})

    def respond(v, chunk=b""):
        dst.write(
            json.dumps([v, len(chunk)], separators=(",", ":"), ensure_ascii=False).encode() + b"\n"
        )
        if chunk:
            dst.write(chunk)
        dst.flush()

    try:
        guard = c.lock()
    except Exception as e:
        respond({"error": str(e)})
        return
    try:
        while line := src.readline():
            try:
                name, args, size = json.loads(line)
                if size < 0 or size > 2 * 1024 * 1024:
                    break
                if size:
                    args.append(src.read(size))
                out = ops[name](*args)
                if isinstance(out, bytes):
                    respond(None, out)
                else:
                    respond(out)
            except Exception as e:
                respond({"error": str(e)})
    finally:
        stream.close()
        codex.cx_clear()
        guard.close()


if __name__ == "__main__":
    if not c.configure():
        sys.exit("请先在对端完成 TwinSync 配置")
    serve()

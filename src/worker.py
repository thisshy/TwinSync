import json
import sys

import core as c
from core import Stream

VERSION = "1.2.3"
OPS = {
    fn.__name__: fn
    for fn in (
        c.folders,
        c.file_scan,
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


def serve():
    src = sys.stdin.buffer
    dst = sys.stdout.buffer
    stream = Stream()
    ops = OPS | {
        k: getattr(stream, k)
        for k in ("start", "check_source", "read", "write", "finish", "close", "clear_bundle")
    }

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
        guard.close()


if __name__ == "__main__":
    if not c.configure():
        sys.exit("请先在对端完成 TwinSync 配置")
    serve()

import hashlib
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path

from settings import read_config

HOME = Path(sys.executable if getattr(sys, "frozen", False) else __file__).resolve().parents[1]
CONFIG_FILE = HOME / "config.json"
CONFIG = {}
SIDE = "desktop"
OTHER = "laptop"
REPOS = {}


def configure():
    global CONFIG, SIDE, OTHER, REPOS
    CONFIG = read_config(CONFIG_FILE)
    if not CONFIG:
        return False
    SIDE = CONFIG["side"]
    OTHER = "desktop" if SIDE == "laptop" else "laptop"
    REPOS = CONFIG.get("repos", {})
    return True


STATE = HOME / "state"
STATE.mkdir(exist_ok=True)
import winreg

with winreg.OpenKey(
    winreg.HKEY_CURRENT_USER,
    r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders",
) as rk:
    ROOT = Path(os.path.expandvars(winreg.QueryValueEx(rk, "Desktop")[0])).resolve()
TEXT = set(
    "py pyw pyi ps1 psm1 psd1 bat cmd sh bash zsh js mjs cjs jsx ts tsx vue html htm css scss less c cc cpp cxx h hpp cu cuh rs go java kt r jl m lua rb php pl cs fs swift dart sql f f90 f95 tex bib cls sty bst tikz dtx ins md rst txt org json jsonc yaml yml toml ini cfg conf xml properties gradle cmake gitignore gitattributes gitmodules editorconfig dockerignore npmignore lock".split()
)
NAMES = set(
    "readme license makefile dockerfile cmakelists.txt copying notice justfile gemfile requirements.txt".split()
)
SKIP = set(
    ".git .hg .svn .idea .vscode node_modules .venv venv __pycache__ .pytest_cache .mypy_cache .ruff_cache .ipynb_checkpoints .tox .cache .next .nuxt .turbo .angular .gradle .vs .parcel-cache .ssh .gnupg .aws .DS_Store desktop.ini thumbs.db .envdir".lower().split()
)
JUNK = tuple(
    ".lnk .url .tmp .temp .swp .swo .crdownload .part .pyc .pyo .log .aux .blg .fdb_latexmk .fls .synctex.gz .synctex .out .toc .nav .snm .xdv .bcf .run.xml .twinsync-part".split()
)
SECRET = re.compile(
    r"^(\.env(?:\..*)?|.+\.(?:key|pem)|id_(?:rsa|ed25519|ecdsa)|credentials(?:\.json)?|.*(?:私钥|密钥).*)$",
    re.I,
)
MARK = "# >>> TwinSync"
END = "# <<< TwinSync"
FLAGS = subprocess.CREATE_NO_WINDOW


def textpath(p):
    n = p.split("/")[-1].lower()
    return n in NAMES or ("." in n and n.rsplit(".", 1)[1] in TEXT)


def skip(n):
    k = n.lower()
    return (
        k in SKIP
        or k.startswith(("~$", ".~lock.", ".twinsync-"))
        or k.endswith(JUNK)
        or k.endswith("~")
    )


def standalone(folder):
    meta = folder / ".git"
    # Ignore leftover empty .git directories without entering their metadata.
    return (
        meta.is_file()
        or meta.is_symlink()
        or meta.is_junction()
        or (meta.is_dir() and any(meta.iterdir()))
    )


def approved_link(p, key):
    dest = CONFIG.get("junctions", {}).get(SIDE, {}).get(key)
    if not dest or not p.is_junction():
        return None
    expected = Path(dest)
    if not expected.is_absolute() or expected.drive.startswith("\\"):
        return None
    try:
        if p.resolve(strict=True) != expected or expected.resolve(strict=True) != expected:
            return None
        if not expected.is_dir():
            return None
    except (OSError, RuntimeError):
        return None
    return expected


def path(root, rel, links=False):
    parts = rel.split("/")
    if not rel or any(
        i in ("", ".", "..") or i[-1] in " . " or ":" in i or "\\" in i for i in parts
    ):
        raise ValueError("无效路径 " + rel)
    p = root
    for idx, part in enumerate(parts, 1):
        p = p / part
        try:
            st = p.lstat()
        except FileNotFoundError:
            continue
        if st.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            target = approved_link(p, "/".join(parts[:idx])) if links and root == ROOT else None
            if target is None:
                raise ValueError("跳过链接或云占位文件 " + rel)
            p = target
    return p


def comparison_hash(p, sha):
    # A transfer is always verified with the raw hash. Only compare CRLF as LF
    # for decodable text, never for images, compressed data or binary .dat files.
    if not (
        textpath(p.name)
        or p.suffix.lower() in (".dat", ".bbl", ".svg", ".csv", ".tsv")
        or p.name.lower() in ("latexmkrc", ".latexmkrc")
    ):
        return sha
    import codecs

    decoder = codecs.getincrementaldecoder("utf-8")()
    out = hashlib.sha256()
    carry = b""
    try:
        with p.open("rb") as stream:
            while block := stream.read(524288):
                if re.search(rb"[\x00-\x08\x0b\x0e-\x1f\x7f]", block):
                    return sha
                decoder.decode(block)
                block = carry + block
                carry = b"\r" if block.endswith(b"\r") else b""
                if carry:
                    block = block[:-1]
                out.update(block.replace(b"\r\n", b"\n"))
            decoder.decode(b"", final=True)
            out.update(carry)
    except UnicodeDecodeError:
        return sha
    return out.hexdigest()


def comparable(info):
    return info[3] if len(info) > 3 else info[0]


def equivalent(p, info):
    actual = hashfile(p)
    return actual == info[0] or comparison_hash(p, actual) == comparable(info)


def hashfile(p):
    with open(p, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def check(r):
    if r not in REPOS:
        raise ValueError("未配置仓库")
    return path(ROOT, r)


def command(cwd, args, data=b"", timeout=100, ok=(0,)):
    env = dict(
        os.environ,
        GIT_TERMINAL_PROMPT="0",
        GCM_INTERACTIVE="never",
        GIT_OPTIONAL_LOCKS="0",
        GIT_SSH_COMMAND="ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=10",
    )
    cp = subprocess.run(
        args,
        cwd=cwd,
        input=data,
        capture_output=True,
        env=env,
        timeout=timeout,
        creationflags=FLAGS,
    )
    if cp.returncode not in ok:
        msg = (cp.stderr or cp.stdout).decode("utf8", "replace").strip()
        raise RuntimeError(re.sub(r"https://[^/\s]*@", "https://", msg)[:500] or "命令未成功")
    return cp.stdout.decode("utf8", "strict").rstrip("\n")


def git(r, *args, **kw):
    return command(
        check(r), ["git", "--literal-pathspecs", "-c", "core.quotepath=false", *args], **kw
    )


def entries(s):
    return [v for v in s.split("\0") if v]


def origin(r):
    url = git(r, "remote", "get-url", "origin")
    push = git(r, "remote", "get-url", "--push", "--all", "origin")
    target = REPOS[r]
    if url != push or url.removesuffix(".git") not in (
        "https://" + target,
        "git@" + target.replace("/", ":", 1),
    ):
        raise ValueError("远端地址不符合已登记的仓库")
    if git(r, "branch", "--show-current") != "main":
        raise ValueError("当前分支不是 main")
    for name in (
        "MERGE_HEAD",
        "CHERRY_PICK_HEAD",
        "REVERT_HEAD",
        "rebase-merge",
        "rebase-apply",
        "index.lock",
    ):
        if (check(r) / ".git" / name).exists():
            raise ValueError("有未结束的 Git 操作")
    if git(r, "diff", "--cached", "--name-only", "-z"):
        raise ValueError("已暂存的更改请先自行提交")
    return git(r, "rev-parse", "HEAD")


def rules(r):
    f = path(check(r), ".gitignore")
    old = f.read_text(encoding="utf-8-sig") if f.exists() else ""
    if (MARK in old or END in old) and (
        old.count(MARK) != 1 or old.count(END) != 1 or old.index(END) < old.index(MARK)
    ):
        raise ValueError("请检查 .gitignore 的 TwinSync 标记")
    if MARK in old:
        old = old.split(MARK)[0] + old.split(END)[1].lstrip("\n")
    block = (
        [MARK, "*", "!*/"] + ["!*." + s for s in sorted(TEXT)] + ["!" + n for n in sorted(NAMES)]
    )
    block += [
        "!LICENSE",
        "!README",
        "!Makefile",
        "!Dockerfile",
        "!CMakeLists.txt",
        "!COPYING",
        "!NOTICE",
    ]
    block += [
        ".env",
        ".env.*",
        "*.key",
        "*.pem",
        "id_rsa",
        "id_ed25519",
        "*密钥*",
        "*私钥*",
        "credentials.json",
    ]
    block += [n + "/" for n in sorted(SKIP) if n not in ("desktop.ini", "thumbs.db", ".ds_store")]
    block += ["*" + s for s in JUNK] + ["~$*", END]
    new = "\n".join(block) + "\n" + (("\n" + old.lstrip("\n")) if old.strip() else "")
    return new if not f.exists() or new != f.read_text(encoding="utf-8-sig") else ""


def change_list(r):
    root = check(r)
    files = entries(git(r, "diff", "--name-only", "--no-renames", "-z", "HEAD")) + entries(
        git(r, "ls-files", "--others", "--exclude-standard", "-z")
    )
    todo = {}
    sensitive = []
    for x in sorted(set(files)):
        if any(skip(n) for n in x.split("/")) or any(
            n.startswith(".") and n != ".github" for n in x.split("/")[:-1]
        ):
            continue
        if not textpath(x) and not SECRET.match(Path(x).name):
            continue
        p = path(root, x)
        if p == HOME or HOME in p.parents:
            continue
        if SECRET.match(p.name):
            sensitive.append(x)
            continue
        if not textpath(x):
            continue
        if not p.exists():
            todo[x] = "deleted"
            continue
        if not p.is_file():
            continue
        with p.open("rb") as f:
            first = f.read(8192)
            if b"\0" in first:
                continue
            if re.search(
                rb"-----BEGIN [A-Z ]*PRIVATE KEY-----|gh[pousr]_[a-zA-Z0-9]{30,}|github_pat_[a-zA-Z0-9_]{35,}",
                first,
            ):
                sensitive.append(x)
                continue
        todo[x] = hashfile(p)
    return todo, sensitive


def repo_info(r, fetch=False):
    root = check(r)
    if not root.exists():
        return dict(missing=True)
    if not (root / ".git").is_dir():
        raise ValueError("同名目录不是独立 Git 仓库")
    head = origin(r)
    err = ""
    if fetch:
        try:
            git(
                r,
                "fetch",
                "--no-tags",
                "--no-write-fetch-head",
                "origin",
                "refs/heads/main:refs/remotes/origin/main",
                timeout=80,
            )
        except Exception as e:
            err = str(e)
    ref = git(r, "rev-parse", "refs/remotes/origin/main") if not err else None
    files, secrets = change_list(r)
    return dict(head=head, ref=ref, changes=files, secrets=secrets, rules=bool(rules(r)), err=err)


def fingerprint(r):
    try:
        return repo_info(r)
    except Exception as e:
        return dict(error=str(e))


def file_scan(folders):
    result = {}
    errors = []
    dirs = []
    blocked = []
    linked = []
    db = sqlite3.connect(STATE / "hash.sqlite")
    db.execute("create table if not exists cache(k text primary key, stamp text, sha text)")
    db.execute("create table if not exists comparisons(k text primary key, raw text, norm text)")
    excludes = [s.casefold().strip("/") for s in CONFIG.get("ignore", [])]

    def walk(base, rel="", repo=False):
        try:
            items = list(os.scandir(base))
        except OSError as e:
            errors.append(str(e))
            return
        for item in items:
            n = item.name
            key = rel + "/" + n if rel else n
            if (
                not rel
                and n not in folders
                and (item.is_dir(follow_symlinks=False) or "." not in folders)
            ):
                continue
            if (
                skip(n)
                or SECRET.match(n)
                or any(key.casefold() == s or key.casefold().startswith(s + "/") for s in excludes)
            ):
                continue
            try:
                st = item.stat(follow_symlinks=False)
                if st.st_file_attributes & stat.FILE_ATTRIBUTE_SYSTEM:
                    blocked.append(key)
                    continue
                p = Path(item.path)
                if st.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                    target = approved_link(p, key)
                    if target is None:
                        blocked.append(key)
                        continue
                    linked.append(key)
                    p = target
                if st.st_file_attributes & stat.FILE_ATTRIBUTE_DIRECTORY:
                    if n.startswith(".") or p == HOME:
                        blocked.append(key)
                        continue
                    if key not in REPOS and standalone(p):
                        blocked.append(key)
                        continue
                    if key not in REPOS:
                        dirs.append(key)
                    walk(p, key, repo or key in REPOS)
                elif item.is_file(follow_symlinks=False):
                    if repo and textpath(key):
                        continue
                    stamp = f"{st.st_size}:{st.st_mtime_ns}:{st.st_ctime_ns}"
                    row = db.execute(
                        "select sha from cache where k=? and stamp=?", (key, stamp)
                    ).fetchone()
                    sha = row[0] if row else hashfile(p)
                    if not row:
                        db.execute("insert or replace into cache values(?,?,?)", (key, stamp, sha))
                    row = db.execute(
                        "select norm from comparisons where k=? and raw=?", (key, sha)
                    ).fetchone()
                    norm = row[0] if row else comparison_hash(p, sha)
                    if not row:
                        db.execute(
                            "insert or replace into comparisons values(?,?,?)", (key, sha, norm)
                        )
                    result[key] = [sha, st.st_size, st.st_mtime_ns, norm]
            except OSError as e:
                errors.append(str(e))

    try:
        walk(ROOT)
        db.commit()
    finally:
        db.close()
    return dict(files=result, errors=errors, dirs=dirs, blocked=blocked, linked=linked)


def folders():
    return ["."] + [
        p.name
        for p in ROOT.iterdir()
        if p != HOME
        and not p.name.startswith(".")
        and p.is_dir()
        and not skip(p.name)
        and not p.is_junction()
        and not p.is_symlink()
        and (p.name in REPOS or not standalone(p))
    ]


def base_get():
    with closing(sqlite3.connect(STATE / "pairs.sqlite")) as db, db:
        db.execute("create table if not exists pairs(k text primary key, sha text)")
        return dict(db.execute("select k,sha from pairs"))


def base_put(pairs):
    with closing(sqlite3.connect(STATE / "pairs.sqlite")) as db, db:
        db.executemany("insert or replace into pairs values(?,?)", pairs.items())


def diff_files(desktop, laptop, base):
    ops = []
    conf = []
    equal = {}
    deleted = []
    for key in sorted(desktop.keys() | laptop.keys(), key=str.casefold):
        a = comparable(desktop.get(key, [None]))
        b = comparable(laptop.get(key, [None]))
        prev = base.get(key)
        if prev:
            if key in desktop and desktop[key][0] == prev:
                prev = a
            elif key in laptop and laptop[key][0] == prev:
                prev = b
        if a == b:
            equal[key] = a
            continue
        if not a or not b:
            if prev:
                (conf if (a or b) != prev else deleted).append(key)
                continue
            direct = "desktop" if a else "laptop"
        elif prev == a:
            direct = "laptop"
        elif prev == b:
            direct = "desktop"
        else:
            conf.append(key)
            continue
        ops.append((key, direct))
    return ops, conf, equal, deleted


def is_ancestor(r, old, new="HEAD"):
    if not re.fullmatch("[0-9a-f]{40}", old):
        return False
    try:
        git(r, "merge-base", "--is-ancestor", old, new)
        return True
    except RuntimeError:
        return False


def ensure_repo(r):
    root = check(r)
    if root.exists():
        raise ValueError("目标目录已存在")
    url = REPOS[r]
    if not re.fullmatch(r"(?:github|gitlab)\.com/[\w.-]+/[\w.-]+", url):
        raise ValueError("地址错误")
    url = (
        "https://" + url
        if CONFIG.get("clone_protocol") == "https"
        else "git@" + url.replace("/", ":", 1)
    ) + ".git"
    with tempfile.TemporaryDirectory(dir=ROOT, prefix=".twinsync-") as tmp:
        clone = Path(tmp) / "repo"
        command(
            ROOT,
            ["git", "clone", "--branch", "main", "--single-branch", "--", url, str(clone)],
            timeout=300,
        )
        clone.rename(root)
    return origin(r)


def commit_files(r, reviewed, ignore=False, allowed=None):
    origin(r)
    current, hidden = change_list(r)
    if current != reviewed:
        raise ValueError("预览后文件发生变化，请重新扫描")
    names = list(current)
    if allowed:
        if CONFIG.get("allow_private_keys") is not True:
            raise ValueError("未启用敏感文件提交")
        for name, digest in allowed.items():
            f = path(check(r), name)
            if (
                not SECRET.match(f.name)
                or f.suffix.lower() not in (".key", ".pem")
                and not f.name.startswith(".env")
                or hashfile(f) != digest
            ):
                raise ValueError("敏感文件变更")
            names.append(name)
    if ignore and (new := rules(r)):
        f = path(check(r), ".gitignore")
        f.write_text(new, encoding="utf-8", newline="\n")
        if ".gitignore" not in names:
            names.append(".gitignore")
    if not names:
        return origin(r)
    data = b"".join(n.encode() + b"\0" for n in names)
    git(r, "add", "--force", "--pathspec-from-file=-", "--pathspec-file-nul", data=data)
    if git(r, "diff", "--cached", "--name-only", "-z"):
        git(r, "commit", "-m", "同步桌面文档与脚本 · " + time.strftime("%Y-%m-%d %H:%M"))
    return origin(r)


def combine(r, head, ff=False):
    cur = origin(r)
    if not re.fullmatch("[0-9a-f]{40}", head):
        raise ValueError("版本标识无效")
    if is_ancestor(r, head):
        return cur
    if not is_ancestor(r, cur, head):
        if ff:
            raise ValueError("记录已分叉，停止更新")
        try:
            git(r, "merge-tree", "--write-tree", "HEAD", head)
        except RuntimeError as e:
            raise ValueError("合并冲突，保留双方提交 " + str(e)) from e
    protected = {}
    for k in entries(git(r, "diff", "--no-renames", "--name-only", "-z", cur, head)):
        if textpath(k):
            continue
        p = path(check(r), k)
        if not p.is_file():
            continue
        backup = path(STATE / "backups" / time.strftime("%Y%m%d-%H%M%S") / r, k)
        backup.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, backup)
        protected[k] = (p, backup, hashfile(backup))
    git(
        r,
        "merge",
        "--no-overwrite-ignore",
        "--ff-only" if ff else "--ff",
        "--no-edit",
        head,
        timeout=180,
    )
    for k, (p, backup, sha) in protected.items():
        if not p.exists():
            p.parent.mkdir(parents=True, exist_ok=True)
            with p.open("xb") as dst, backup.open("rb") as src:
                shutil.copyfileobj(src, dst)
            shutil.copystat(backup, p)
        elif hashfile(p) != sha:
            # Leave binary conflicts for the file sync plan.
            if git(r, "diff", "--name-only", "-z", "HEAD", "--", k):
                raise ValueError("合并期间文件变化，已备份 " + k)
            with tempfile.NamedTemporaryFile(
                dir=p.parent, prefix=".twinsync-", delete=False
            ) as out:
                tmp = Path(out.name)
            try:
                shutil.copy2(backup, tmp)
                os.replace(tmp, p)
            finally:
                tmp.unlink(missing_ok=True)
    return origin(r)


def bundle_out(r, candidates):
    current = origin(r)
    base = next((c for c in candidates if is_ancestor(r, c)), None)
    if base == current:
        return None
    dest = STATE / "send.bundle"
    dest.unlink(missing_ok=True)
    git(r, "bundle", "create", str(dest), "HEAD", *(["^" + base] if base else []), timeout=300)
    return [hashfile(dest), dest.stat().st_size, dest.stat().st_mtime_ns]


def bundle_in(r, expected):
    origin(r)
    src = STATE / "receive.bundle"
    try:
        git(r, "fetch", "--no-tags", str(src), "HEAD", timeout=300)
        received = git(r, "rev-parse", "FETCH_HEAD")
        if received != expected:
            raise ValueError("传输期间分支已变更")
        return received
    finally:
        src.unlink(missing_ok=True)


def outgoing(r, ref):
    if not is_ancestor(r, ref):
        raise ValueError("远端有新提交，请重新扫描")
    files = entries(git(r, "log", "--format=", "--name-only", "--no-renames", "-z", ref + "..HEAD"))
    return sorted(set(x for x in files if x))


def push(r, ref, allowed):
    head = origin(r)
    if head == ref:
        return head
    changes = outgoing(r, ref)
    invalid = [
        x
        for x in changes
        if x not in allowed and (not textpath(x) or SECRET.match(x.split("/")[-1]))
    ]
    if invalid:
        raise ValueError("提交历史含非文本或受保护文件，暂停推送：" + "、".join(invalid[:4]))
    git(r, "push", "origin", "HEAD:refs/heads/main", timeout=200)
    return head


def track_ref(r, old, new):
    if origin(r) != new:
        raise ValueError("两端版本未对齐")
    if old and is_ancestor(r, old, new):
        git(r, "update-ref", "refs/remotes/origin/main", new, old)


def special_files(r):
    if CONFIG.get("allow_private_keys") is not True or not REPOS[r].startswith("github.com/"):
        return {}
    files = []
    for folder, sub, items in os.walk(check(r)):
        sub[:] = [
            n
            for n in sub
            if not n.startswith(".")
            and not skip(n)
            and not os.path.isjunction(os.path.join(folder, n))
        ]
        for n in items:
            if re.fullmatch(r"(\.env(?:\..*)?|.+\.(?:key|pem))", n, re.I):
                files.append((Path(folder) / n).relative_to(check(r)).as_posix())
    tracked = set(entries(git(r, "ls-files", "-z")))
    changed = set(entries(git(r, "diff", "--name-only", "-z", "HEAD")))
    return {k: hashfile(path(check(r), k)) for k in files if k not in tracked or k in changed}


def private(r):
    if not REPOS[r].startswith("github.com/"):
        return False
    try:
        return (
            command(
                check(r),
                ["gh", "api", "repos/" + REPOS[r].split("/", 1)[1], "--jq", ".visibility"],
                timeout=20,
            )
            == "private"
        )
    except Exception:
        return False


def history(line=""):
    f = STATE / "history.txt"
    if line:
        with f.open("a", encoding="utf8") as out:
            out.write(time.strftime("%Y-%m-%d %H:%M:%S  ") + line + "\n")
    return f.read_text(encoding="utf8")[-25000:] if f.exists() else ""


BACKUP_DAYS = 15
BACKUP_NAME = re.compile(r"([0-9]{8}-[0-9]{6})(?:-([0-9]{19}))?")


def backup_created_ns(name):
    # copy2 preserves the original file's mtime. Use only the snapshot timestamp.
    from datetime import datetime

    match = BACKUP_NAME.fullmatch(name)
    if not match:
        return None
    try:
        local = datetime.strptime(match[1], "%Y%m%d-%H%M%S")
        if match[2]:
            stamp = int(match[2])
            if abs((datetime.fromtimestamp(stamp // 10**9) - local).total_seconds()) > 2:
                return None
            return stamp
        return int(local.timestamp()) * 10**9
    except (ValueError, OverflowError, OSError):
        return None


def prune_backups(now_ns=None):
    cutoff = (time.time_ns() if now_ns is None else now_ns) - BACKUP_DAYS * 86400 * 10**9
    root = STATE / "backups"
    removed = 0

    def report(msg):
        try:
            history(msg)
        except OSError:
            pass

    try:
        if not root.is_dir():
            return 0
        if not root.is_absolute() or root.resolve(strict=True) != root:
            report("备份目录指向其他位置，已跳过清理")
            return 0
        candidates = list(root.iterdir())
    except OSError as exc:
        report("暂时无法检查备份 · " + str(exc))
        return 0
    for item in candidates:
        created = backup_created_ns(item.name)
        if created is None or created >= cutoff:
            continue
        try:
            if (
                not item.is_dir()
                or item.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
            ):
                continue
            target = item.resolve(strict=True)
            if target != item or target.parent != root:
                continue

            # Skip entire snapshots containing junctions, symlinks or cloud placeholders.
            def check_tree(folder):
                with os.scandir(folder) as children:
                    for child in children:
                        if (
                            child.stat(follow_symlinks=False).st_file_attributes
                            & stat.FILE_ATTRIBUTE_REPARSE_POINT
                        ):
                            raise OSError("包含链接或云占位文件")
                        if child.is_dir(follow_symlinks=False):
                            check_tree(child.path)

            check_tree(target)
            if item.resolve(strict=True) != target:
                continue
            shutil.rmtree(target)
            removed += 1
        except OSError as exc:
            report("备份暂未清理 · " + item.name + " · " + str(exc))
    if removed:
        report(f"已清理 {removed} 个超过 {BACKUP_DAYS} 天的备份目录")
    return removed


def lock():
    import msvcrt

    f = (STATE / "sync.lock").open("a+b")
    try:
        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        f.close()
        raise RuntimeError("已有同步任务正在运行")
    prune_backups()
    return f


def file_target(key, output):
    if key is None:
        return STATE / ("receive.bundle" if output else "send.bundle")
    if any(skip(n) or SECRET.match(n) for n in key.split("/")) or any(
        n.startswith(".") for n in key.split("/")[:-1]
    ):
        raise ValueError("路径被排除")
    if key.split("/")[0] in REPOS and textpath(key):
        raise ValueError("该文件应交给 Git 处理")
    return path(ROOT, key, links=True)


def mkdir(key):
    p = path(ROOT, key, links=True)
    if not any(skip(n) for n in key.split("/")):
        p.mkdir(parents=True, exist_ok=True)


class Stream:
    def __init__(self):
        self.io = None
        self.tmp = None

    def start(self, key, info, old=None, write=False, strict_time=False):
        self.strict_time = strict_time
        self.close()
        self.dst = file_target(key, write)
        self.key, self.old, self.info = key, old, info
        if write:
            self.dst.parent.mkdir(parents=True, exist_ok=True)
            self.io = tempfile.NamedTemporaryFile(
                dir=self.dst.parent, prefix=".twinsync-", suffix=".twinsync-part", delete=False
            )
            self.tmp = Path(self.io.name)
            self.digest = hashlib.sha256()
        else:
            self.io = self.dst.open("rb")
            self.check_source()

    def check_source(self):
        st = os.fstat(self.io.fileno())
        if st.st_size != self.info[1]:
            raise ValueError("文件已变化，请重扫")
        if self.strict_time and (
            st.st_mtime_ns != self.info[2] or self.dst.stat().st_mtime_ns != self.info[2]
        ):
            raise ValueError("来源修改时间已变化，请重新扫描")

    def read(self):
        return self.io.read(2 * 1024 * 1024)

    def write(self, chunk):
        self.io.write(chunk)
        self.digest.update(chunk)

    def finish(self):
        n = self.io.tell()
        self.io.close()
        if n != self.info[1] or self.digest.hexdigest() != self.info[0]:
            raise ValueError("内容校验失败，原文件未变")
        if self.key is not None:
            target = file_target(self.key, True)
            if target != self.dst:
                raise ValueError("文件夹链接已变更，请重扫")
            if self.old is not None:
                if self.strict_time and target.stat().st_mtime_ns != self.old[2]:
                    raise ValueError("目标修改时间已变化，跳过覆盖，请重新扫描")
                if not target.is_file() or hashfile(target) != self.old[0]:
                    raise ValueError("目标已修改，跳过覆盖")
                backup = path(
                    STATE
                    / "backups"
                    / (time.strftime("%Y%m%d-%H%M%S") + "-" + str(time.time_ns())),
                    self.key,
                )
                backup.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(target, backup)
                if hashfile(backup) != self.old[0]:
                    raise ValueError("目标已变化")
        os.utime(self.tmp, ns=(self.info[2], self.info[2]))
        if self.key is not None and self.old is None:
            if self.dst.is_file() and equivalent(self.dst, self.info):
                self.tmp.unlink()
            else:
                self.tmp.rename(self.dst)
        else:
            if (
                self.strict_time
                and self.old is not None
                and self.dst.stat().st_mtime_ns != self.old[2]
            ):
                raise ValueError("目标修改时间已变化，跳过覆盖，请重新扫描")
            os.replace(self.tmp, self.dst)
        self.tmp = None

    def close(self):
        if self.io:
            self.io.close()
        if self.tmp:
            self.tmp.unlink(missing_ok=True)
        self.tmp = None
        self.io = None

    def clear_bundle(self):
        (STATE / "send.bundle").unlink(missing_ok=True)


def duplicate(key, alias, info):
    """Create an independent local copy before resolving a keep-both choice."""
    src = file_target(key, False)
    output = file_target(alias, True)
    if output.exists():
        if hashfile(output) == info[0] and hashfile(src) == info[0]:
            return
        raise ValueError("副本名已存在，请重扫")
    stream = Stream()
    try:
        stream.start(alias, info, write=True)
        with src.open("rb") as fh:
            while block := fh.read(2 * 1024 * 1024):
                stream.write(block)
        stream.finish()
    finally:
        stream.close()

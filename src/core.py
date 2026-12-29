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
from contextlib import closing, contextmanager
from pathlib import Path

import folder_roots as roots
import git_guard
from git_proxy import apply_github_proxy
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
    ".git .hg .svn .idea .vscode node_modules .venv venv __pycache__ .pytest_cache .mypy_cache .ruff_cache .ipynb_checkpoints .tox .cache .next .nuxt .turbo .angular .gradle .vs .parcel-cache .ssh .gnupg .aws .codex .DS_Store desktop.ini thumbs.db .envdir".lower().split()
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
    if root == ROOT and roots.root_key(parts[0]):
        root = roots.resolve(parts[0])
        parts = parts[1:]
        return roots.child(root, parts)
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


def command(cwd, args, data=b"", timeout=100, ok=(0,), github_host=None):
    env = dict(
        os.environ,
        GIT_TERMINAL_PROMPT="0",
        GCM_INTERACTIVE="never",
        GIT_OPTIONAL_LOCKS="0",
        GIT_SSH_COMMAND="ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=10",
    )
    apply_github_proxy(env, github_host)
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
    if args and args[0] in ("fetch", "push", "ls-remote") and "origin" in args:
        if REPOS.get(r, "").startswith("github.com/"):
            kw["github_host"] = "github.com"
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


def change_list(r, new_files=None):
    root = check(r)
    modified = entries(git(r, "diff", "--name-only", "--no-renames", "-z", "HEAD"))
    untracked = entries(git(r, "ls-files", "--others", "--exclude-standard", "-z"))
    if new_files is not None:
        new_files.update(untracked)
    files = modified + untracked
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
            digest, protected, binary = git_guard.inspect(f)
        if protected:
            sensitive.append(x)
        elif not binary:
            todo[x] = digest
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
    added = set()
    files, secrets = change_list(r, added)
    return dict(head=head, ref=ref, changes=files, secrets=secrets, rules=bool(rules(r)),
                err=err, added=sorted(added.intersection(files)))


def fingerprint(r):
    try:
        return repo_info(r)
    except Exception as e:
        return dict(error=str(e))


def file_identity(p):
    # File indices belong to a single volume. Use the creation time too, since
    # a deleted index may be reused. DirEntry.stat() omits file IDs on Windows.
    st = p.stat(follow_symlinks=False)
    born = getattr(st, "st_birthtime_ns", 0)
    if (
        not st.st_ino
        or not born
        or st.st_nlink != 1
        or st.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        return ""
    return f"{st.st_dev}:{st.st_ino}:{born}"


def move_candidates(old_keys, new_keys):
    """Consult this device's own scan cache. Never compare IDs across computers."""
    with closing(sqlite3.connect(STATE / "hash.sqlite")) as db:

        def lookup(k):
            return (
                db.execute(
                    "SELECT i.file_id, c.stamp, c.sha FROM cache c LEFT JOIN file_ids i ON c.k=i.k WHERE c.k=?",
                    (k,),
                ).fetchone()
                or db.execute("SELECT file_id, NULL, NULL FROM file_ids WHERE k=?", (k,)).fetchone()
            )

        ids, legacy = {}, {}
        for key in new_keys:
            row = lookup(key)
            if row and row[0]:
                ids.setdefault(row[0], []).append(key)
                legacy.setdefault(row[1:], []).append(key)
        matches = {}
        for key in old_keys:
            row = lookup(key)
            if not row:
                continue
            # Before 2.6 the cache only stored size, timestamps and the raw SHA-256.
            names = legacy.get(row[1:]) if row[0] is None else ids.get(row[0])
            if names:
                matches[key] = names
        return matches


def remember_absences(db, known, files, selected, full):
    """A restored path can have the same digest, timestamps and even the same file ID."""
    # Pre-upgrade file_ids describe the last scan, not necessarily a matched pair.
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='unpaired'"
    ).fetchone():
        if not db.in_transaction:
            db.execute("BEGIN")
        db.execute("CREATE TABLE unpaired(k TEXT PRIMARY KEY)")
        db.execute("INSERT INTO unpaired SELECT k FROM file_ids")
    pending = {r[0] for r in db.execute("SELECT k FROM unpaired")}
    lost = set()
    for key in known.keys() - files.keys() - pending:
        if (
            full
            or ("/" not in key and "." in selected)
            or any(key.startswith(folder + "/") for folder in selected)
        ):
            lost.add(key)
    # An unknown or replaced file must be seen equal on both sides before it
    # can count as the unchanged survivor of a deletion.
    lost.update(k for k, info in files.items() if not info[4] or known.get(k) != info[4])
    db.executemany("INSERT OR IGNORE INTO unpaired VALUES (?)", ((k,) for k in lost - pending))
    return sorted((pending | lost) & files.keys())


def confirm_pairs(identities):
    """Cache verified local identities in batches, including newly published files."""
    with closing(sqlite3.connect(STATE / "hash.sqlite")) as db, db:
        pairs = [(k, identity) for k, identity in identities.items() if identity]
        db.executemany(
            "DELETE FROM cache WHERE k=? AND NOT EXISTS(SELECT 1 FROM file_ids WHERE k=? AND file_id=?)",
            ((k, k, identity) for k, identity in pairs),
        )
        db.executemany("INSERT OR REPLACE INTO file_ids VALUES(?,?)", pairs)
        db.executemany("DELETE FROM unpaired WHERE k=?", ((k,) for k, _ in pairs))


def file_scan(folders, watching=None, full=False):
    from retention import Tracker

    tracker = Tracker(watching or {})
    result = {}
    errors = []
    dirs = []
    blocked = []
    linked = []
    selected = set(folders)
    ancestors = {"/".join(k.split("/")[:i]) for k in selected for i in range(1, k.count("/") + 1)}
    db = sqlite3.connect(STATE / "hash.sqlite")
    db.execute("create table if not exists cache(k text primary key, stamp text, sha text)")
    db.execute("create table if not exists comparisons(k text primary key, raw text, norm text)")
    db.execute("CREATE TABLE IF NOT EXISTS file_ids(k TEXT PRIMARY KEY, file_id TEXT NOT NULL)")
    known_ids = dict(db.execute("SELECT k,file_id FROM file_ids"))
    changed_ids = []
    excludes = [s.casefold().strip("/") for s in CONFIG.get("ignore", [])]

    def walk(base, rel="", repo=False, whole=False):
        try:
            items = list(os.scandir(base))
        except OSError as e:
            errors.append(str(e))
            return
        for item in items:
            n = item.name
            key = rel + "/" + n if rel else n
            include = whole or key in selected
            if (
                not include
                and key not in ancestors
                and (rel or "." not in selected or item.is_dir(follow_symlinks=False))
            ):
                continue
            if (
                skip(n)
                or SECRET.match(n)
                or any(key.casefold() == s or key.casefold().startswith(s + "/") for s in excludes)
            ):
                continue
            try:
                if roots.root_key(key) and roots.protected(Path(item.path)):
                    blocked.append(key)
                    continue
                st = item.stat(follow_symlinks=False)
                if st.st_file_attributes & stat.FILE_ATTRIBUTE_SYSTEM:
                    blocked.append(key)
                    continue
                p = Path(item.path)
                if st.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                    target = None if roots.root_key(key) else approved_link(p, key)
                    if target is None:
                        blocked.append(key)
                        continue
                    linked.append(key)
                    p = target
                if st.st_file_attributes & stat.FILE_ATTRIBUTE_DIRECTORY:
                    if n.startswith(".") or p == HOME or HOME in p.parents:
                        blocked.append(key)
                        continue
                    if key not in REPOS and standalone(p):
                        blocked.append(key)
                        continue
                    if key not in REPOS and include:
                        tracker.check(key, p, True)
                        dirs.append(key)
                    walk(p, key, repo or key in REPOS, include)
                elif item.is_file(follow_symlinks=False):
                    if key in ancestors or (not include and rel):
                        blocked.append(key)
                        continue
                    if repo and textpath(key):
                        continue
                    identity = file_identity(p)
                    tracker.check(key, p, False, identity)
                    if known_ids.get(key) != identity:
                        changed_ids.append((key, identity))
                    stamp = f"{st.st_size}:{st.st_mtime_ns}:{st.st_ctime_ns}"
                    row = db.execute(
                        "select sha from cache where k=? and stamp=?", (key, stamp)
                    ).fetchone()
                    if not identity or known_ids.get(key) != identity:
                        row = None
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
                    result[key] = [sha, st.st_size, st.st_mtime_ns, norm, identity]
            except OSError as e:
                errors.append(str(e))

    try:
        if any(not roots.root_key(k) for k in selected):
            walk(ROOT)
        roots.scan_roots(selected, walk, dirs, errors, blocked)
        unpaired = [] if errors else remember_absences(db, known_ids, result, selected, full)
        if changed_ids and not errors:
            db.executemany("INSERT OR REPLACE INTO file_ids VALUES (?,?)", changed_ids)
        db.commit()
    finally:
        db.close()
    return dict(
        files=result,
        errors=errors,
        dirs=dirs,
        blocked=blocked,
        linked=linked,
        tracked=tracker.found,
        unpaired=unpaired,
    )


def subfolders(key):
    if key == "." or key.split("/")[0] in REPOS:
        return []
    parent = path(ROOT, key)
    if not parent.is_dir() or standalone(parent):
        return []
    out = []
    ignored = {k.strip("/").casefold() for k in CONFIG.get("ignore", [])}
    for child in parent.iterdir():
        k = key + "/" + child.name
        if skip(child.name) or SECRET.match(child.name) or k.casefold() in ignored:
            continue
        try:
            if child.lstat().st_file_attributes & (
                stat.FILE_ATTRIBUTE_SYSTEM | stat.FILE_ATTRIBUTE_REPARSE_POINT
            ):
                continue
            if (
                child != HOME
                and not child.name.startswith(".")
                and child.is_dir()
                and not standalone(child)
            ):
                out.append(k)
        except OSError:
            continue
    return sorted(out, key=str.casefold)


def folders():
    return desktop_folders() + list(roots.external_config()["items"])


def desktop_folders():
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


def base_move(old, new, previous, digest):
    # Keep the pair in one transaction, including renames that only change case.
    with closing(sqlite3.connect(STATE / "pairs.sqlite")) as db, db:
        changed = db.execute(
            "UPDATE pairs SET k=?,sha=? WHERE k=? AND sha=?", (new, digest, old, previous)
        )
        if changed.rowcount != 1:
            raise ValueError("同步记录已变化，请重扫")


def base_remove(key):
    with closing(sqlite3.connect(STATE / "pairs.sqlite")) as db, db:
        db.execute("delete from pairs where k=?", (key,))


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


@contextmanager
def staging_dir(parent):
    """Stage publishable files with the destination's normal Windows inheritance.

    tempfile.mkdtemp uses mode 0700. After a same-volume rename, its restricted
    ACL can leave files created by the elevated SSH worker unreadable to Codex.
    """
    import uuid

    parent = Path(parent).resolve(strict=True)
    stage = parent / (".twinsync-" + uuid.uuid4().hex)
    stage.mkdir()  # Atomic, no exist_ok. Inherit the parent ACL like a regular file.
    try:
        yield stage
    finally:
        if stage.is_symlink() or stage.is_junction() or stage.resolve(strict=True) != stage:
            raise ValueError("临时目录指向其他位置，已停止清理")
        shutil.rmtree(stage, onexc=_retry_readonly_file)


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
    with staging_dir(ROOT) as tmp:
        clone = tmp / "repo"
        command(
            ROOT,
            ["git", "clone", "--branch", "main", "--single-branch", "--", url, str(clone)],
            timeout=300,
            github_host="github.com" if url.startswith("https://github.com/") else None,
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
        if ".gitignore" in hidden:
            raise ValueError("忽略规则中含敏感内容，已停止")
        f = path(check(r), ".gitignore")
        f.write_text(new, encoding="utf-8", newline="\n")
        if ".gitignore" not in names:
            names.append(".gitignore")
    if not names:
        return origin(r)
    data = b"".join(n.encode() + b"\0" for n in names)
    git(r, "add", "--force", "--pathspec-from-file=-", "--pathspec-file-nul", data=data)
    staged = entries(git(r, "diff", "--cached", "--name-only", "--no-renames", "-z"))
    if staged:
        if not set(staged).issubset(names):
            raise ValueError("出现未预览的暂存文件，已停止提交")
        raw = git(r, "diff", "--cached", "--raw", "--no-renames", "--no-abbrev", "-z")
        git_guard.verify(
            check(r), {oid: p for p, oid in git_guard.blobs(raw) if p not in (allowed or {})}, FLAGS
        )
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
    # Git may touch binary files that belong to the separate file sync plan.
    # Hold them only while merging, never as retained snapshots.
    with tempfile.TemporaryDirectory(dir=STATE, prefix=".twinsync-merge-") as tmpdir:
        protected = {}
        for k in entries(git(r, "diff", "--no-renames", "--name-only", "-z", cur, head)):
            if textpath(k):
                continue
            p = path(check(r), k)
            if not p.is_file():
                continue
            original = path(Path(tmpdir), k)
            original.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, original)
            protected[k] = (p, original, hashfile(original))
        git(
            r,
            "merge",
            "--no-overwrite-ignore",
            "--ff-only" if ff else "--ff",
            "--no-edit",
            head,
            timeout=180,
        )
        for k, (p, original, sha) in protected.items():
            if not p.exists():
                p.parent.mkdir(parents=True, exist_ok=True)
                with p.open("xb") as dst, original.open("rb") as src:
                    shutil.copyfileobj(src, dst)
                shutil.copystat(original, p)
            elif hashfile(p) != sha:
                # Leave binary conflicts for the file sync plan.
                if git(r, "diff", "--name-only", "-z", "HEAD", "--", k):
                    raise ValueError("合并期间文件已变化，请重新扫描 " + k)
                with tempfile.NamedTemporaryFile(
                    dir=p.parent, prefix=".twinsync-", delete=False
                ) as out:
                    tmp = Path(out.name)
                try:
                    shutil.copy2(original, tmp)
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
    # Inspect all unpublished versions, including merges and files removed again.
    span = ref + ".." + head
    raw = git(r, "log", "-m", "--format=", "--raw", "--no-renames", "--no-abbrev", "-z", span)
    new = set(git(r, "rev-list", "--objects", "--no-object-names", span).splitlines())
    approved = {p: git(r, "rev-parse", "--verify", head + ":" + p) for p in allowed}
    objects = {}
    for name, oid in git_guard.blobs(raw):
        if oid not in new or approved.get(name) == oid:
            continue
        if not textpath(name) or SECRET.match(Path(name).name):
            raise ValueError("提交历史含非文本或受保护文件，暂停推送 · " + name)
        objects[oid] = name
    git_guard.verify(check(r), objects, FLAGS)
    if origin(r) != head:
        raise ValueError("待推送的版本已变化，请重扫")
    git(r, "push", "origin", head + ":refs/heads/main", timeout=200)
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
                github_host="api.github.com" if not os.getenv("GH_HOST") else None,
            )
            == "private"
        )
    except Exception:
        return False


def history(line=""):
    f = STATE / "history.txt"
    try:
        if line:
            with f.open("a", encoding="utf8") as out:
                out.write(time.strftime("%Y-%m-%d %H:%M:%S  ") + line + "\n")
            return ""
        if f.exists():
            with f.open("rb") as src:
                src.seek(max(0, f.stat().st_size - 100000))
                return src.read().decode("utf8", "replace")[-25000:]
    except OSError:
        pass
    return ""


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


CODEX_BACKUP_DAYS = 14
# Include snapshots archived by releases that used a separate expired list.
CODEX_BACKUP_DIR = "codex-backups"
CODEX_BACKUP_DIRS = (CODEX_BACKUP_DIR, "codex-expired")


def prune_backups(now_ns=None):
    def report(msg):
        try:
            history(msg)
        except OSError:
            pass

    removed = _prune_snapshots(STATE / "backups", BACKUP_DAYS, now_ns, report)
    if removed:
        report(f"已清理 {removed} 个超过 {BACKUP_DAYS} 天的备份目录")
    return removed


def prune_codex_backups(state):
    """Call with the state sync lock held. Only inspect TwinSync snapshot roots."""
    issues = []
    now = time.time_ns()
    for kind in CODEX_BACKUP_DIRS:
        _prune_snapshots(state / kind, CODEX_BACKUP_DAYS, now, issues.append)
    return issues


def _retry_readonly_file(fn, path, error):
    # A copied file may inherit the Windows read-only attribute.
    if not isinstance(error, PermissionError) or fn not in (os.remove, os.unlink):
        raise error
    info = os.lstat(path)
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_nlink != 1
        or info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
        or not info.st_file_attributes & stat.FILE_ATTRIBUTE_READONLY
    ):
        raise error
    os.chmod(path, stat.S_IWRITE)
    fn(path)


def _prune_snapshots(root, days, now_ns, report):
    cutoff = (time.time_ns() if now_ns is None else now_ns) - days * 86400 * 10**9
    removed = 0
    try:
        if not root.is_dir():
            return 0
        if (
            not root.is_absolute()
            or root.resolve(strict=True) != root
            or root.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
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
            if root.name in CODEX_BACKUP_DIRS:
                shutil.rmtree(target, onexc=_retry_readonly_file)
            else:
                shutil.rmtree(target)
            removed += 1
        except OSError as exc:
            report("备份暂未清理 · " + item.name + " · " + str(exc))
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
    for issue in prune_codex_backups(STATE):
        history("Codex · " + issue)
    try:
        partial = path(STATE, "partial")
        if partial.is_dir():
            from cx_transfer import prune

            prune(partial)
            for part in partial.iterdir():
                if (
                    re.fullmatch(r"[0-9a-f]{64}\.part", part.name)
                    and part.lstat().st_mtime < time.time() - 7 * 86400
                ):
                    part.unlink(missing_ok=True)
    except (ValueError, OSError):
        pass
    return f


def file_target(key, output):
    if key and roots.root_key(key) == key:
        raise ValueError("不能将自定义目录根当作文件操作")
    if key is None:
        return STATE / ("receive.bundle" if output else "send.bundle")
    if any(skip(n) or SECRET.match(n) for n in key.split("/")) or any(
        n.startswith(".") for n in key.split("/")[:-1]
    ):
        raise ValueError("路径被排除")
    if key.split("/")[0] in REPOS and textpath(key):
        raise ValueError("该文件应交给 Git 处理")
    if any(
        key.casefold() == k.strip("/").casefold()
        or key.casefold().startswith(k.strip("/").casefold() + "/")
        for k in CONFIG.get("ignore", [])
    ):
        raise ValueError("路径被排除")
    target = path(ROOT, key, links=True)
    if roots.root_key(key):
        return target
    if target == HOME or HOME in target.parents:
        raise ValueError("不能同步程序目录")
    parts = key.split("/")
    for i in range(1, len(parts)):
        parent = "/".join(parts[:i])
        if parent not in REPOS and standalone(path(ROOT, parent, links=True)):
            raise ValueError("路径已变为独立仓库")
    return target


def mkdir(key):
    if roots.root_key(key):
        roots.make_directory(key)
        return
    p = path(ROOT, key, links=True)
    if (
        p == HOME
        or HOME in p.parents
        or any(n.startswith(".") or skip(n) or SECRET.match(n) for n in key.split("/"))
    ):
        raise ValueError("路径被排除")
    p.mkdir(parents=True, exist_ok=True)


RESUME_BYTES = 16 * 1024 * 1024


def check_previous(target, old):
    if not target.is_file() or hashfile(target) != old[0]:
        raise ValueError("目标已修改，跳过操作")


def check_absent(key):
    if not key:
        raise ValueError("缺少要核对的文件名")
    try:
        file_target(key, False).lstat()
    except FileNotFoundError:
        return True
    raise ValueError("缺失文件已重新出现，请重扫")


def _move_paths(old, new, info, receiving):
    if not old or not new or old == new:
        raise ValueError("无效的改名路径")
    here, there = (old, new) if receiving else (new, old)
    source = file_target(here, receiving)
    dest = file_target(there, receiving)
    if old.casefold() == new.casefold():
        if (
            old.rpartition("/")[0] != new.rpartition("/")[0]
            or source.resolve(strict=True).name != source.name
            or not source.samefile(dest)
        ):
            raise ValueError("文件名大小写已变化，请重扫")
    else:
        check_absent(there)
    check_previous(source, info)
    st = source.stat()
    if st.st_size != info[1] or st.st_mtime_ns != info[2]:
        raise ValueError("改名或移动前文件已变化，请重扫")
    return source, dest


def verify_move(old, new, info):
    _move_paths(old, new, info, False)
    return True


def move_synced(old, new, info):
    source, dest = _move_paths(old, new, info, True)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if file_target(new, True) != dest or file_target(old, True) != source:
        raise ValueError("移动路径已变化，请重扫")
    # Windows rename never replaces a different file. No copy or fallback delete.
    source.rename(dest)
    return file_identity(dest)


def remove_synced(key, old):
    if not old or not key:
        raise ValueError("缺少待删除的版本")
    target = file_target(key, True)
    if target.stat().st_mtime_ns != old[2] or (len(old) > 4 and file_identity(target) != old[4]):
        raise ValueError("待删除文件已变化，请重扫")
    check_previous(target, old)
    if (
        file_target(key, True) != target
        or target.stat().st_mtime_ns != old[2]
        or (len(old) > 4 and file_identity(target) != old[4])
    ):
        raise ValueError("文件已变化")
    target.unlink()
    history("已同步删除 · " + key)


def has_legacy_backups(*folders):
    for name in folders:
        try:
            folder = path(STATE, name)
            if folder.is_dir() and any(backup_created_ns(p.name) for p in folder.iterdir()):
                return True
        except (ValueError, OSError):
            continue
    return False


def backup_items():
    root = path(STATE, "backups")
    if not root.is_dir():
        return []
    items = []
    for snap in root.iterdir():
        if (
            not backup_created_ns(snap.name)
            or snap.is_symlink()
            or snap.is_junction()
            or not snap.is_dir()
        ):
            continue
        for directory, dirs, files in os.walk(snap):
            dirs[:] = [
                d
                for d in dirs
                if not (Path(directory) / d).lstat().st_file_attributes
                & stat.FILE_ATTRIBUTE_REPARSE_POINT
            ]
            for name in files:
                p = Path(directory) / name
                if not p.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                    items.append((snap.name, p.relative_to(snap).as_posix(), p.stat().st_size))
    return sorted(items, reverse=True)


def recovery_plan(folder, key):
    if "/" in folder or not backup_created_ns(folder):
        raise ValueError("无效备份")
    src = path(STATE, "backups/" + folder + "/" + key)
    dest = file_target(key, True)

    def meta(p):
        st = p.stat()
        return [hashfile(p), st.st_size, st.st_mtime_ns]

    return meta(src), meta(dest) if dest.exists() else None


def recover(folder, key, expected):
    with lock():
        if recovery_plan(folder, key) != expected:
            raise ValueError("文件已变化，请重新选择")
        source = path(STATE, "backups/" + folder + "/" + key)
        stream = Stream()
        try:
            stream.start(key, *expected, write=True, resume=False)
            with source.open("rb") as inp:
                while chunk := inp.read(2 * 1024 * 1024):
                    stream.write(chunk)
            stream.finish()
        finally:
            stream.close()
        history("已恢复本机备份 · " + key + " · " + folder)


class Stream:
    def __init__(self):
        self.io = None
        self.tmp = None
        self.partial = None

    def start(self, key, info, old=None, write=False, strict_time=False, resume=True):
        self.strict_time = strict_time
        self.close()
        self.dst = file_target(key, write)
        self.key, self.old, self.info = key, old, info
        if write:
            self.dst.parent.mkdir(parents=True, exist_ok=True)
            self.digest = hashlib.sha256()
            if resume and key and info[1] >= RESUME_BYTES:
                name = hashlib.sha256((key + "\0" + info[0]).encode()).hexdigest()
                self.partial = path(STATE, "partial/" + name + ".part")
                self.partial.parent.mkdir(parents=True, exist_ok=True)
                if self.partial.exists() and self.partial.stat().st_nlink != 1:
                    raise ValueError("续传缓存路径异常")
                self.io = self.partial.open("a+b")
                if self.io.tell() > info[1]:
                    self.io.truncate(0)
                self.io.seek(0)
                while chunk := self.io.read(2 * 1024 * 1024):
                    self.digest.update(chunk)
                return self.io.tell()
            self.io = tempfile.NamedTemporaryFile(
                dir=self.dst.parent, prefix=".twinsync-", suffix=".twinsync-part", delete=False
            )
            self.tmp = Path(self.io.name)
            return 0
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

    def seek(self, offset):
        if not 0 <= offset <= self.info[1]:
            raise ValueError("续传位置有误")
        self.io.seek(offset)

    def read(self):
        return self.io.read(2 * 1024 * 1024)

    def write(self, chunk):
        self.io.write(chunk)
        self.digest.update(chunk)

    def publish_move(self, old, previous):
        if (
            not self.key
            or self.old is not None
            or not self.strict_time
            or old.casefold() == self.key.casefold()
        ):
            raise ValueError("更新路径无效，请重扫")
        source, dest = _move_paths(old, self.key, previous, True)
        if dest != self.dst:
            raise ValueError("移动路径已变化，请重扫")
        # Publish without overwriting a late arrival. The previous file stays
        # available until the new path has passed a final on-disk verification.
        incoming = self.tmp.stat()
        self.tmp.rename(dest)
        self.tmp = None
        try:
            if file_target(self.key, True) != dest or hashfile(dest) != self.info[0]:
                raise ValueError("新文件写入校验失败，原文件未变")
            if file_target(old, True) != source or source.stat().st_mtime_ns != previous[2]:
                raise ValueError("旧文件已变化，请重扫")
            check_previous(source, previous)
            source.unlink()
        except Exception:
            if (
                dest.is_file()
                and os.path.samestat(dest.stat(), incoming)
                and hashfile(dest) == self.info[0]
            ):
                dest.unlink()
            raise

    def finish(self, moved_from=None):
        n = self.io.tell()
        self.io.close()
        if n != self.info[1] or self.digest.hexdigest() != self.info[0]:
            if self.partial:
                self.partial.unlink(missing_ok=True)
            raise ValueError("内容校验失败，原文件未变。请重新传输")
        if self.partial:
            with tempfile.NamedTemporaryFile(
                dir=self.dst.parent, prefix=".twinsync-", suffix=".twinsync-part", delete=False
            ) as out:
                self.tmp = Path(out.name)
                with self.partial.open("rb") as inp:
                    shutil.copyfileobj(inp, out, 2 * 1024 * 1024)
            if hashfile(self.tmp) != self.info[0]:
                raise ValueError("写入校验失败")
        if self.key is not None:
            target = file_target(self.key, True)
            if target != self.dst:
                raise ValueError("文件夹链接已变更，请重扫")
            if self.old is not None:
                if self.strict_time and target.stat().st_mtime_ns != self.old[2]:
                    raise ValueError("目标修改时间已变化，跳过覆盖，请重新扫描")
                check_previous(target, self.old)
        os.utime(self.tmp, ns=(self.info[2], self.info[2]))
        if moved_from is not None:
            self.publish_move(*moved_from)
        elif self.key is not None and self.old is None:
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
        if self.partial:
            self.partial.unlink(missing_ok=True)
        return file_identity(self.dst) if self.key is not None else None

    def close(self):
        if self.io:
            self.io.close()
        if self.tmp:
            self.tmp.unlink(missing_ok=True)
        self.tmp = None
        self.io = None
        self.partial = None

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

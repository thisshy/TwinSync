"""QingLi's local revision log. No networking and no caller-selected filenames."""

import ctypes
import hashlib
import json
import os
import stat
import tempfile
import time
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

LIMIT = 8 * 1024 * 1024
FORMAT = {"format": "qingli-cycle", "version": 1}
INVALID = "晴历数据格式异常，已停止合并"
CHANGED = "晴历记录已变化，请重新检查"
NOT_READY = "请先升级并启动晴历"


def require(condition, message=INVALID):
    if not condition:
        raise ValueError(message)


def _unique(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs))
    return obj


def _read(path):
    with path.open("rb") as stream:
        data = stream.read(LIMIT + 1)
    require(len(data) <= LIMIT, "晴历数据超过大小限制")
    try:
        return json.loads(data.decode("utf-8-sig"), object_pairs_hook=_unique)
    except (ValueError, RecursionError):
        raise ValueError(INVALID) from None


def _date(value):
    require(isinstance(value, str) and 19 <= len(value) <= 33 and value[10] == "T")
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        raise ValueError(INVALID) from None
    require(dt.time() == datetime.min.time())
    return dt.date()


def _guid(value):
    require(isinstance(value, str) and len(value) == 36)
    try:
        guid = uuid.UUID(value)
    except ValueError:
        raise ValueError(INVALID) from None
    require(guid.int and str(guid) == value.lower())
    return str(guid)


def _encode(value):
    data = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    require(len(data) <= LIMIT, "晴历数据超过大小限制")
    return data


def index(rows):
    """Require a complete, parent-first log before trusting even a single revision."""
    require(isinstance(rows, list))
    owners, hashes = {}, {}
    for row in rows:
        require(
            isinstance(row, dict)
            and row.keys() == {"Revision", "Id", "Parents", "Value", "Estimate"}
        )
        key, uid = _guid(row["Revision"]), _guid(row["Id"])
        parents = row["Parents"]
        require(key not in owners and isinstance(parents, list))
        require(all(owners.get(_guid(p)) == uid for p in parents))
        require(len(set(parents)) == len(parents))
        value = row["Value"]
        if value is not None:
            require(isinstance(value, dict) and value.keys() == {"Id", "Start", "End"})
            require(_guid(value["Id"]) == uid)
            start = _date(value["Start"])
            require(1901 <= start.year <= 2099)
            if value["End"] is not None:
                end = _date(value["End"])
                require(start <= end and end.year <= 2099)
        forecast = row["Estimate"]
        if forecast is not None:
            require(isinstance(forecast, dict) and forecast.keys() == {"Issued", "Expected"})
            _date(forecast["Issued"])
            _date(forecast["Expected"])
        owners[key] = uid
        hashes[key] = hashlib.sha256(_encode(row)).hexdigest()
    return hashes


def stamp_for(hashes):
    return hashlib.sha256(_encode(hashes)).hexdigest()


def _safe(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    require(
        not (getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)
        and not stat.S_ISLNK(info.st_mode),
        "晴历路径包含链接，已停止操作",
    )


@contextmanager
def _exclusive(path):
    """Same local lock as QingLi's FileMode.OpenOrCreate + FileShare.None."""
    _safe(path)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    open_file = kernel.CreateFileW
    open_file.argtypes = [
        ctypes.c_wchar_p,
        ctypes.c_uint,
        ctypes.c_uint,
        ctypes.c_void_p,
        ctypes.c_uint,
        ctypes.c_uint,
        ctypes.c_void_p,
    ]
    open_file.restype = ctypes.c_void_p
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    deadline = time.monotonic() + 3
    while True:
        handle = open_file(str(path), 0xC0000000, 0, None, 4, 0x00200080, None)
        if handle != ctypes.c_void_p(-1).value:
            break
        error = ctypes.get_last_error()
        if error not in (32, 33) or time.monotonic() >= deadline:
            raise OSError("晴历正在保存或目录不可写，请稍后再试")
        time.sleep(0.05)
    try:
        yield
    finally:
        kernel.CloseHandle(handle)


class Store:
    filename = "cycle-data.json"
    marker = "schema.json"
    schema = FORMAT
    build_index = staticmethod(index)

    @classmethod
    def local(cls):
        return cls(Path(os.environ["LOCALAPPDATA"]) / "QingLi")

    def __init__(self, root):
        self.root = root
        self.folder = root / "Sync"
        self.file = self.folder / self.filename

    def check_enabled(self):
        options = self.root / "cycle-options.json"
        _safe(options)
        prefs = _read(options) if options.is_file() else {}
        require(
            isinstance(prefs, dict) and prefs.get("Enabled") is True, "请先在晴历中启用周期记录"
        )

    def _load(self):
        schema = self.folder / self.marker
        for path in (self.root, self.folder, schema, self.file):
            _safe(path)
        require(schema.is_file(), NOT_READY)
        marker = _read(schema)
        require(
            isinstance(marker, dict)
            and type(marker.get("version")) is int
            and marker == self.schema,
            "晴历数据版本不兼容，请检查两端版本",
        )
        self.check_enabled()
        rows = _read(self.file) if self.file.exists() else []
        return rows, self.build_index(rows)

    def preview(self):
        try:
            _, hashes = self._load()
            return {"entries": hashes, "stamp": stamp_for(hashes)}
        except ValueError as exc:
            return {"issue": str(exc)}
        except OSError:
            return {"issue": "暂时无法读取晴历，请稍后重试"}

    def export(self, stamp):
        rows, hashes = self._load()
        require(stamp_for(hashes) == stamp, CHANGED)
        return rows

    def merge(self, stamp, additions, expected):
        # Never hold this lock across the network or replace a newer local save.
        require(isinstance(additions, list) and additions)
        _safe(self.root)
        with _exclusive(self.root / "cycle-write.lock"):
            rows = self.export(stamp)
            merged = rows + additions
            hashes = self.build_index(merged)
            require(stamp_for(hashes) == expected, CHANGED)
            self.save_locked(_encode(merged))
        return expected

    def save_locked(self, payload):
        """Atomically install a checked journal, with cycle-write.lock already held."""
        tmp = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=self.root, prefix="qingli-ts-", delete=False
            ) as out:
                tmp = Path(out.name)
                out.write(payload)
                out.flush()
                os.fsync(out.fileno())
            os.replace(tmp, self.file)
        finally:
            if tmp:
                tmp.unlink(missing_ok=True)


def qingli_preview():
    return Store.local().preview()


def qingli_export(stamp):
    return Store.local().export(stamp)


def qingli_merge(stamp, additions, expected):
    return Store.local().merge(stamp, additions, expected)

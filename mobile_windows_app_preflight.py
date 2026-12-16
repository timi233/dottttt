"""Read one selected App row under a disposable, Windows-only storage fence.

Not a deployment API: no writer discovery or permit, connection/URI handout,
workspace creation, pairing, transaction attachment, or runtime launch.
"""
from contextlib import ExitStack, closing
import ctypes as C
from ctypes import wintypes as W
from dataclasses import dataclass
import os
from pathlib import Path
import re
import sqlite3

from assistant_store import existing_thread_stamp
from mobile_windows_private_acl import (
    _DIRECTORY, _INVALID_HANDLE, _REPARSE, _Native, _bind, _local_shape,
    _private_sddl,
)


_APP = "assistant.sqlite"
_ROLLBACK = b"SQLite format 3\0"
_SIDECARS = ("-journal", "-wal", "-shm")
_THREAD = re.compile(r"[a-f0-9]{32}")
_COLUMNS = ((0, "id", "TEXT", 0, None, 1, 0),
            (1, "title", "TEXT", 1, None, 0, 0),
            (2, "created_at", "TEXT", 1, None, 0, 0))


@dataclass(frozen=True, slots=True)
class SelectedAppStorage:
    """Metadata observation only. Never a grant, writer proof or permit."""
    stamp: bytes
    title: str


class _FileId(C.Structure):
    _fields_ = [("volume", C.c_uint64), ("file", C.c_ubyte * 16)]


class _AppNative(_Native):
    def __init__(self):
        super().__init__()
        k = C.WinDLL("kernel32", use_last_error=True)
        self._final = _bind(k, "GetFinalPathNameByHandleW", W.DWORD, W.HANDLE,
                            W.LPWSTR, W.DWORD, W.DWORD)
        self._id = _bind(k, "GetFileInformationByHandleEx", W.BOOL, W.HANDLE,
                         C.c_int, C.c_void_p, W.DWORD)
        self._read = _bind(k, "ReadFile", W.BOOL, W.HANDLE, C.c_void_p, W.DWORD,
                           C.POINTER(W.DWORD), C.c_void_p)

    def open_directory(self, path, *, read_acl):
        # A metadata-only desired access is insufficient to rely on sharing.
        # FILE_LIST_DIRECTORY participates in sharing; no directory listing
        # is performed. Read attributes and (only if needed) its descriptor.
        handle = self._open(path, 0x81 | (0x20000 if read_acl else 0), 3, None, 3,
                            0x02000000 | 0x00200000, None)
        if handle in (None, _INVALID_HANDLE):
            raise C.WinError(C.get_last_error())
        return handle

    def open_app(self, path):
        # GENERIC_READ | READ_CONTROL; read/write sharing, never delete sharing.
        handle = self._open(path, 0x80020000, 3, None, 3, 0x00200000, None)
        if handle in (None, _INVALID_HANDLE):
            raise C.WinError(C.get_last_error())
        return handle

    def final(self, handle):
        buf = C.create_unicode_buffer(512)
        size = self._final(handle, buf, len(buf), 0)  # normalized, DOS volume
        if not 0 < size < len(buf):
            raise ValueError("uncanonical native file")
        return buf.value

    def identity(self, handle):
        result = _FileId()
        if not self._id(handle, 18, C.byref(result), C.sizeof(result)):  # FileIdInfo
            raise C.WinError(C.get_last_error())
        file = bytes(result.file)
        if not result.volume or not any(file):
            raise ValueError("no stable file identity")
        return result.volume, file

    def header(self, handle):
        # Only fresh, dedicated read handles reach here (initial offset zero).
        buf = C.create_string_buffer(100)
        count = W.DWORD()
        if not self._read(handle, buf, len(buf), C.byref(count), None):
            raise C.WinError(C.get_last_error())
        return buf.raw[:count.value]


def _reviewed_path(api, handle, path, *, directory):
    attr, links = api.info(handle)
    if (attr & _REPARSE or bool(attr & _DIRECTORY) != directory
            or not directory and links != 1 or api.final(handle) != "\\\\?\\" + path):
        raise ValueError("unreviewed native path")


def _absent_app_sidecars(api, path):
    for suffix in _SIDECARS:
        try:
            handle = api.open(path + suffix)
        except FileNotFoundError as exc:
            if getattr(exc, "winerror", None) != 2:
                raise
        else:
            api.close(handle)
            raise ValueError("App rollback state is not clean")


def _clean_header(header):
    # Read/write version 1/1 excludes persisted WAL before SQLite may create
    # -wal/-shm. It cannot attest the active writer's connection-local mode.
    return len(header) == 100 and header[:16] == _ROLLBACK and header[18:20] == b"\1\1"


def _take_selected(path, thread, recheck):
    # No replacement path, user URI parameters, SQL arguments, or DB handle
    # escape. Mode=ro is separate from and stronger than just query_only.
    recheck()
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True,
                                 timeout=0, isolation_level=None)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        if (db.execute("PRAGMA database_list").fetchall() != [(0, "main", str(path))]
                or db.execute("PRAGMA trusted_schema").fetchone() != (0,)
                or db.execute("PRAGMA query_only").fetchone() != (1,)
                or db.execute("PRAGMA journal_mode").fetchone() != ("delete",)
                or db.execute("PRAGMA main.table_list('assistant_threads')").fetchall()
                   != [("main", "assistant_threads", "table", 3, 0, 0)]
                or tuple(db.execute("PRAGMA main.table_xinfo('assistant_threads')")) != _COLUMNS):
            return None
        recheck()
        rows = db.execute("""SELECT rowid, created_at, title FROM main.assistant_threads
                             WHERE id=? COLLATE BINARY AND length(title) BETWEEN 1 AND 256
                             AND length(created_at) BETWEEN 1 AND 64 LIMIT 2""", (thread,)).fetchall()
        if len(rows) != 1:
            return None
        rowid, created, title = rows[0]
        stamp = existing_thread_stamp(thread, rowid, created)
        if (stamp is None or not created or "\0" in created or type(title) is not str
                or not title or "\0" in title or len(title) > 256 or len(created) > 64):
            return None
        recheck()
        db.rollback()
    recheck()
    return SelectedAppStorage(stamp, title)


def _windows_take(path, thread, api):
    raw = str(path)
    drive, parts = _local_shape(raw)
    if parts[-1] != _APP or len(parts) < 2 or not api.fixed_ntfs(drive):
        return None
    user = api.user_sid()
    parent = str(path.parent)
    with ExitStack() as stack:
        # Keep entire reviewed ancestry and App handle until SQL close + final
        # recheck. Review a previously prepared private directory; never grant
        # or repair permissions, create files or normalize caller's spelling.
        name = drive
        for index in range(len(parts)):
            dedicated = index == len(parts) - 1
            handle = api.open_directory(name, read_acl=dedicated)
            stack.callback(api.close, handle)
            _reviewed_path(api, handle, name, directory=True)
            if not dedicated:
                name += ("" if index == 0 else "\\") + parts[index]
        directory = handle
        if name != parent:
            return None
        app = api.open_app(raw)
        stack.callback(api.close, app)
        _reviewed_path(api, app, raw, directory=False)
        parent_id, app_id = api.identity(directory), api.identity(app)
        if parent_id[0] != app_id[0] or parent_id == app_id:
            return None

        def recheck():
            _reviewed_path(api, directory, parent, directory=True)
            _reviewed_path(api, app, raw, directory=False)
            if (api.identity(directory) != parent_id or api.identity(app) != app_id
                    or not _private_sddl(api.sddl(directory), user, directory=True)
                    or not _private_sddl(api.sddl(app), user, directory=False)):
                raise ValueError("changed private App custody")
            _absent_app_sidecars(api, raw)
            fresh = api.open_app(raw)
            try:
                _reviewed_path(api, fresh, raw, directory=False)
                if api.identity(fresh) != app_id or not _clean_header(api.header(fresh)):
                    raise ValueError("changed or unsupported App")
            finally:
                api.close(fresh)
            _absent_app_sidecars(api, raw)

        return _take_selected(path, thread, recheck)


def preflight_selected_windows_app(*, enabled=False, confirmed=False, app_path=None, thread=None):
    """Internal candidate: sample only a native selected row in an existing App.

    No read from stock paths or on unsupported platforms by default. The
    trusted caller must already have chosen the path and thread locally.
    Success is not a durable fence, and says nothing about who owns
    Workbench's separate .service-lock or a writer's journal mode.
    """
    if (enabled is not True or confirmed is not True or os.name != "nt"
            or type(app_path) is not type(Path()) or type(thread) is not str
            or _THREAD.fullmatch(thread) is None):
        return None
    try:
        return _windows_take(app_path, thread, _AppNative())
    except (OSError, ValueError, TypeError, sqlite3.Error):
        return None

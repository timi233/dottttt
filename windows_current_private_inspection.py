"""Read the currently selected Windows private directory once, without a grant.

No launch, restart proof, migration, phone, callbacks, or path argument.
This never claims today's files are identical to previously owned files.
"""
from contextlib import ExitStack, closing, contextmanager
import ctypes as C
from ctypes import wintypes as W
from dataclasses import dataclass, field
from itertools import islice
import os
import re
import sqlite3
from time import monotonic_ns

from mobile_windows_app_preflight import _AppNative, _clean_header, _reviewed_path
from mobile_windows_private_acl import _INVALID_HANDLE, _bind, _local_shape, _private_sddl
from mobile_windows_private_workspace import (
    _APP, _LEASE, _SLOT, _checked_close, _held_vendor, _joined, _local_vendor,
)


_MAX_FILE = 16 * 1024 * 1024
_MAX_TIME = 2_000_000_000
_MAX_THREADS = 32
_MAX_MESSAGES = 64
_ID = re.compile(r"[0-9a-f]{32}\Z")
_MARKER = "private_workspace_marker"
_THREADS = "assistant_threads"
_MESSAGES = "assistant_messages"
_SHAPES = {
    _MARKER: (("version", "INTEGER", 0, 1), ("marker", "BLOB", 1, 0), ("role", "TEXT", 1, 0)),
    _THREADS: (("id", "TEXT", 0, 1), ("title", "TEXT", 1, 0), ("created_at", "TEXT", 1, 0)),
    _MESSAGES: (("id", "TEXT", 0, 1), ("thread_id", "TEXT", 1, 0), ("role", "TEXT", 1, 0),
                ("text", "TEXT", 1, 0), ("created_at", "TEXT", 1, 0)),
}


@dataclass(frozen=True, slots=True)
class CurrentThread:
    id: str
    title: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class CurrentMessage:
    id: str
    text: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class CurrentCatalog:
    threads: tuple[CurrentThread, ...] = field(repr=False)


@dataclass(frozen=True, slots=True)
class CurrentConversation:
    thread: CurrentThread = field(repr=False)
    messages: tuple[CurrentMessage, ...] = field(repr=False)


class _ReadNative(_AppNative):
    def __init__(self):
        super().__init__()
        self._size = _bind(C.WinDLL("kernel32", use_last_error=True), "GetFileSizeEx",
                           W.BOOL, W.HANDLE, C.POINTER(C.c_int64))

    def pin_reader(self, path):
        # True GENERIC_READ participates in sharing. SHARE_READ only:
        # existing write/delete handles conflict and fresh ones cannot open.
        h = self._open(path, 0x80020000, 1, None, 3, 0x00200000, None)
        if h in (None, _INVALID_HANDLE):
            raise C.WinError(C.get_last_error())
        return h

    def size(self, handle):
        size = C.c_int64()
        if not self._size(handle, C.byref(size)):
            raise C.WinError(C.get_last_error())
        return size.value


def _header_ok(size, header):
    if not _clean_header(header):
        return False
    page = int.from_bytes(header[16:18], "big")
    page = 65536 if page == 1 else page
    return (512 <= page <= 65536 and not page & (page - 1)
            and page <= size <= _MAX_FILE and size % page == 0)


@contextmanager
def _hold_current(parent, api, deadline):
    slot = parent / _SLOT
    paths = slot, slot / _APP, slot / _LEASE
    _local_shape(str(paths[-1]))
    with ExitStack() as held:
        sid, volume, review_parent = held.enter_context(_held_vendor(api, parent, checked_close=True))
        entries = []
        for i, path in enumerate(paths):
            directory = i == 0
            h = api.open_directory(str(path), read_acl=True) if directory else api.pin_reader(str(path))
            held.callback(_checked_close, api, h)
            _reviewed_path(api, h, str(path), directory=directory)
            identity = api.identity(h)
            if identity[0] != volume or not _private_sddl(api.sddl(h), sid, directory=directory):
                raise ValueError("unreviewed current workspace")
            entries.append((path, h, directory, identity))
        if len({identity for _, _, _, identity in entries}) != 3:
            raise ValueError("ambiguous current workspace identities")

        def verify():
            if monotonic_ns() >= deadline:
                raise TimeoutError("current read deadline")
            review_parent()
            for path, h, directory, identity in entries:
                _reviewed_path(api, h, str(path), directory=directory)
                if (api.identity(h) != identity
                        or not _private_sddl(api.sddl(h), sid, directory=directory)):
                    raise ValueError("changed current workspace")
            with os.scandir(slot) as children:
                names = tuple(item.name for item in islice(children, 3))
            if len(names) != 2 or set(names) != {_APP, _LEASE}:
                raise ValueError("unreviewed current workspace entries")
            if monotonic_ns() >= deadline:
                raise TimeoutError("current read deadline")

        verify()
        for _, h, _, _ in entries[1:]:
            if not _header_ok(api.size(h), api.header(h)):
                raise ValueError("unreviewed rollback header or size")
        verify()
        yield paths[1], paths[2], verify
        verify()


def _authorizer(action, p1, p2, schema, source):
    if source is None:
        if action == sqlite3.SQLITE_SELECT:
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_TRANSACTION and p1 in ("BEGIN", "ROLLBACK"):
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_PRAGMA and p1 in ("table_list", "table_xinfo"):
            if (schema == "main" and p2 in _SHAPES) or (schema == "lease" and p2 == _MARKER):
                return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_FUNCTION and p2 in ("length", "typeof"):
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_READ and ((schema, p1) == ("lease", _MARKER)
                                              or schema == "main" and p1 in _SHAPES):
            allowed = {c for c, _, _, _ in _SHAPES[p1]} | {"rowid"}
            if isinstance(p2, str) and p2.lower() in allowed:
                return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def _shape(db, schema, table):
    # Literal calls only, after the verification connection is query-only.
    want = _SHAPES[table]
    actual = db.execute(f"PRAGMA {schema}.table_list('{table}')").fetchall()
    if actual != [(schema, table, "table", len(want), 0, 0)]:
        raise ValueError("unreviewed current schema")
    columns = db.execute(f"PRAGMA {schema}.table_xinfo('{table}')").fetchall()
    if columns != [(i, name, kind, required, None, key, 0)
                   for i, (name, kind, required, key) in enumerate(want)]:
        raise ValueError("unreviewed current columns")


def _validate_text(text, maximum, *, title=False):
    if type(text) is not str or not text.strip() or "\0" in text or len(text.encode("utf-8")) > maximum:
        raise ValueError("unsafe current display value")
    permitted_whitespace = "" if title else "\r\n\t"
    if any((ord(ch) < 32 or ord(ch) == 127) and ch not in permitted_whitespace for ch in text):
        raise ValueError("unsafe current display controls")
    if title and (len(text) > 160 or any(ch in text for ch in "\x85\u2028\u2029")):
        raise ValueError("unsafe current title")
    return text


def _thread(row):
    key, title = row
    if type(key) is not str or _ID.fullmatch(key) is None:
        raise ValueError("unknown current thread identity")
    return CurrentThread(key, _validate_text(title, 640, title=True))


def _read_snapshot(app, lease, verify, deadline, conversation_id):
    verify()
    # No immutable/read-uncommitted, hot-recovery, or SQLite write probe.
    # Both connection paths have prechecked rollback headers and held
    # native no-write handles. No SQL before this boundary.
    with closing(sqlite3.connect(app.as_uri() + "?mode=ro", uri=True,
                                 timeout=0, isolation_level=None)) as db:
        db.set_progress_handler(lambda: int(monotonic_ns() >= deadline), 250)
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA temp_store=MEMORY")  # No temporary disk writes while reading.
        _joined(db, app, lease, "ro")
        if (db.execute("PRAGMA query_only").fetchone() != (1,)
                or db.execute("PRAGMA trusted_schema").fetchone() != (0,)
                or db.execute("PRAGMA temp_store").fetchone() != (2,)):
            raise ValueError("unsafe SQLite scope")
        db.set_authorizer(_authorizer)
        verify()
        db.execute("BEGIN")
        pair = []
        for schema, role in (("main", "app"), ("lease", "lease")):
            _shape(db, schema, _MARKER)
            rows = db.execute(f"""SELECT version, CASE WHEN typeof(marker)='blob' AND length(marker)=16
                               THEN marker END, role COLLATE BINARY=? FROM {schema}.private_workspace_marker LIMIT 2""",
                              (role,)).fetchall()
            if (len(rows) != 1 or rows[0][0] != 1 or type(rows[0][1]) is not bytes or rows[0][2] != 1):
                raise ValueError("unreviewed current pair")
            pair.append(rows[0][1])
        if pair[0] != pair[1]:
            raise ValueError("unreviewed current pair")
        _shape(db, "main", _THREADS)
        _shape(db, "main", _MESSAGES)
        verify()
        thread_projection = """SELECT CASE WHEN length(CAST(id AS BLOB))=32 THEN id END,
            CASE WHEN length(CAST(title AS BLOB)) BETWEEN 1 AND 640 THEN title END FROM main.assistant_threads"""
        if conversation_id is None:
            rows = db.execute(thread_projection + " ORDER BY rowid LIMIT ?", (_MAX_THREADS + 1,)).fetchall()
            if len(rows) > _MAX_THREADS:
                raise ValueError("current catalog exceeds read limit")
            snapshot = CurrentCatalog(tuple(map(_thread, rows)))
        else:
            row = db.execute(thread_projection + " WHERE id=? COLLATE BINARY LIMIT 2",
                             (conversation_id,)).fetchall()
            if len(row) != 1:
                raise ValueError("selected current conversation not found")
            selected = _thread(row[0])
            values = db.execute("""SELECT CASE WHEN length(CAST(id AS BLOB))=32 THEN id END, role COLLATE BINARY='user',
                       CASE WHEN length(CAST(text AS BLOB)) BETWEEN 1 AND 8192 THEN text END
                       FROM main.assistant_messages WHERE thread_id=? COLLATE BINARY ORDER BY rowid LIMIT ?""",
                                (selected.id, _MAX_MESSAGES + 1)).fetchall()
            if len(values) > _MAX_MESSAGES:
                raise ValueError("current conversation exceeds read limit")
            messages = []
            for mid, user, text in values:
                if type(mid) is not str or _ID.fullmatch(mid) is None or user != 1:
                    raise ValueError("unsafe current message")
                messages.append(CurrentMessage(mid, _validate_text(text, 8192)))
            snapshot = CurrentConversation(selected, tuple(messages))
        verify()
        db.rollback()
    verify()
    return snapshot


def inspect_current_windows_private_workspace(*, confirmed=False, conversation_id=None):
    """Opt-in short internal operation with no receipt until guards close.

    Each SQLite file is capped at 16 MiB on disk, including page overhead.
    Older or larger files outside the reviewed format are not opened.
    """
    if (confirmed is not True or os.name != "nt"
            or conversation_id is not None
            and (type(conversation_id) is not str or _ID.fullmatch(conversation_id) is None)):
        return None
    deadline = monotonic_ns() + _MAX_TIME
    try:
        with _hold_current(_local_vendor(), _ReadNative(), deadline) as (app, lease, verify):
            result = _read_snapshot(app, lease, verify, deadline, conversation_id)
        return result if monotonic_ns() < deadline else None
    except (OSError, ValueError, sqlite3.Error):
        return None

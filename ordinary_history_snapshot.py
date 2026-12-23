"""Read-only archive projection for a stock, private Unix desktop selection.

The view provides already-rendered data, not an arbitrary thread argument.
The UI and the live AssistantStore must independently agree. Only title and
visible user/assistant text leave this module. No model/backup/HTTP API.
"""
from dataclasses import dataclass
import re
import sqlite3
import sys
from threading import current_thread, main_thread

from assistant_store import existing_thread_stamp
from ordinary_native_text_owner import NativeTextOwner

_MAX_ROWS, _MAX_TITLE, _MAX_TEXT, _MAX_BYTES = 500, 160, 16000, 1 << 20
_REFUSED = "无法核对完整的当前文字会话。请返回原会话，等待加载完成后重试。"


@dataclass(frozen=True, slots=True, eq=False, repr=False)
class HistorySnapshot:
    title: str
    messages: tuple


def _refuse():
    raise ValueError(_REFUSED)


def _bounded(text, limit):
    return type(text) is str and 0 < len(text) <= limit and text.strip() and "\0" not in text


def _view(reader):
    try:
        v = reader()
    except Exception:
        raise ValueError(_REFUSED) from None
    if type(v) is not tuple or len(v) != 4:
        _refuse()
    thread, epoch, title, rows = v
    if (type(thread) is not str or re.fullmatch(r"[0-9a-f]{32}", thread) is None
            or type(epoch) is not int or not 0 <= epoch < 2**63 or not _bounded(title, _MAX_TITLE)
            or type(rows) is not tuple or not 0 < len(rows) <= _MAX_ROWS):
        _refuse()
    total = len(title.encode("utf-8"))
    for row in rows:
        if (type(row) is not tuple or len(row) != 2 or type(row[0]) is not str or
                row[0] not in ("user", "assistant") or not _bounded(row[1], _MAX_TEXT)):
            _refuse()
        total += len(row[1].encode("utf-8"))
        if total > _MAX_BYTES:
            _refuse()
    return v


class NativeHistorySnapshotSource:
    """One held preview at a time. No public path or thread id lookup."""
    def __init__(self, owner, *, selected):
        if (sys.platform != "linux" or current_thread() is not main_thread() or type(owner) is not NativeTextOwner
                or not owner._profile() or not callable(selected)):
            _refuse()
        self._owner, self._selected = owner, selected
        self._held = self._identity = None

    def _read(self):
        if (current_thread() is not main_thread() or self._owner is None or not self._owner._profile()):
            _refuse()
        v = _view(self._selected)
        thread, epoch, title, visible = v
        # The exact already-open AssistantStore's lock, setter-restored zero busy
        # timeout, pre-SQLite lifetime/pin gate. Never reopen by pathname.
        with self._owner._short_store():
            db = self._owner._store._db
            if db.in_transaction:
                _refuse()
            # Older SQLite versions may materialize a CAST while computing the
            # byte length. Bound SQLite's own allocations, not just Python rows.
            category = sqlite3.SQLITE_LIMIT_LENGTH
            old_limit = db.getlimit(category)
            db.setlimit(category, min(old_limit, _MAX_BYTES + 65536))
            try:
                db.execute("BEGIN")
                row = db.execute("""SELECT rowid,
                    CASE WHEN typeof(created_at)='text' AND length(CAST(created_at AS BLOB)) BETWEEN 1 AND 64
                         THEN created_at END,
                    CASE WHEN typeof(title)='text' AND length(CAST(title AS BLOB)) BETWEEN 1 AND ?
                         THEN title END
                    FROM assistant_threads WHERE id=?""", (_MAX_TITLE*4,thread)).fetchone()
                if row is None or row[2] != title or (stamp := existing_thread_stamp(thread,row[0],row[1])) is None:
                    _refuse()
                # Reject non-text/uncertain tasks before reading any body.
                # A *completed* one-shot native turn is visible ordinary text;
                # neither its operation id nor its binding is queried.
                if db.execute("""SELECT 1 WHERE
                    EXISTS (SELECT 1 FROM assistant_turn_operations WHERE thread_id=? AND state IS NOT 'complete')
                    OR EXISTS (SELECT 1 FROM assistant_local_proposals WHERE thread_id=?)
                    OR EXISTS (SELECT 1 FROM workbench_chat_task_links WHERE assistant_thread_id=?)""",
                              (thread,thread,thread)).fetchone() is not None:
                    _refuse()
                # Limit in SQL first; never materialize an unbounded body (not
                # even an omitted system message). Only content rows are copied.
                sizes = db.execute("""SELECT rowid, CASE role WHEN 'user' THEN 1 WHEN 'assistant' THEN 2
                                      WHEN 'system' THEN 0 ELSE -1 END,
                                      CASE WHEN role IN ('user','assistant') AND typeof(text)='text'
                                           THEN length(CAST(text AS BLOB)) ELSE 0 END
                                      FROM assistant_messages WHERE thread_id=? ORDER BY rowid LIMIT ?""",
                                   (thread,_MAX_ROWS+1)).fetchall()
                if len(sizes) > _MAX_ROWS or any(k < 0 or (k and not 0 < n <= _MAX_TEXT*4) for _,k,n in sizes):
                    _refuse()
                ids = tuple(r for r,k,_ in sizes if k)
                if len(ids) != len(visible) or sum(n for _,_,n in sizes) + len(title.encode("utf-8")) > _MAX_BYTES:
                    _refuse()
                rows = tuple(tuple(r) for r in db.execute(
                    """SELECT role,text FROM assistant_messages WHERE thread_id=? AND role IN ('user','assistant')
                       ORDER BY rowid LIMIT ?""", (thread,_MAX_ROWS)))
                if rows != visible:
                    _refuse()
            finally:
                try:
                    if db.in_transaction:
                        db.rollback()  # Only our own read transaction.
                finally:
                    db.setlimit(category, old_limit)
        if not self._owner._profile() or _view(self._selected) != v:
            _refuse()
        return (thread, epoch, stamp, ids), title, rows

    def capture(self):
        if current_thread() is not main_thread():
            _refuse()
        self._held = self._identity = None
        try:
            identity, title, rows = self._read()
        except (ValueError, RuntimeError, OSError, sqlite3.Error, UnicodeError, TypeError):
            raise ValueError(_REFUSED) from None
        self._identity = identity
        self._held = HistorySnapshot(title, rows)
        return self._held

    def current(self, snapshot):
        if current_thread() is not main_thread() or self._held is None or snapshot is not self._held:
            return False
        try:
            identity, title, rows = self._read()
            if identity == self._identity and title == snapshot.title and rows == snapshot.messages:
                return True
        except (ValueError, RuntimeError, OSError, sqlite3.Error, UnicodeError, TypeError):
            pass
        self._identity = self._held = None  # Do not revive a failed preview.
        return False

    def close(self):
        self._owner = self._selected = self._identity = self._held = None

"""Failure-only, content-free observation of the first already-admitted browser turn."""
from threading import Lock
import sqlite3


class AdmissionOutcome:
    def __init__(self, *, lost_reply=False):
        self._prefix = ("Lost receipt admission" if lost_reply else "First keyboard admission")
        self._lock = Lock()
        self._entered = self._failed = False
        self._result = None

    def observe(self, call, *args, **kwargs):
        with self._lock:
            self._entered = True
        try:
            value = call(*args, **kwargs)
        except BaseException as exc:
            # No SQLite message, SQL, filename, identifiers, or payload.
            code = getattr(exc, "sqlite_errorcode", None) if isinstance(exc, sqlite3.Error) else None
            base = (code & 0xff) if type(code) is int else None
            label = {sqlite3.SQLITE_BUSY: "SQLITE_BUSY", sqlite3.SQLITE_LOCKED: "SQLITE_LOCKED",
                     sqlite3.SQLITE_IOERR: "SQLITE_IOERR"}.get(
                         base, "other SQLite error" if isinstance(exc, sqlite3.Error) else "non-SQLite error")
            self._finish(label)
            raise
        else:
            self._finish("begin_turn returned")
            return value

    def _finish(self, label):
        with self._lock:
            self._result = label
            late = self._failed
        if late:
            print(self._prefix + " after failed assertion: " + label, flush=True)

    def after_failure(self):
        with self._lock:
            self._failed = True
            return self._result or ("pending; not waiting" if self._entered else "not entered")

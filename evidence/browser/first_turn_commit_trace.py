"""Failure-only, content-free observation of the first already-admitted browser turn."""
from threading import Lock
import sqlite3


class AdmissionOutcome:
    def __init__(self, *, lost_reply=False, clock_ns=None):
        self._prefix = ("Lost receipt admission" if lost_reply else "First keyboard admission")
        self._lock = Lock()
        self._entered = self._failed = False
        self._result = None
        # Opt-in for the keyboard lost-receipt fixture only. Four timestamps
        # for the original callbacks, never request data or absolute times in logs.
        self._clock = clock_ns
        self._dispatch_ns = self._enter_ns = self._exit_ns = self._failure_ns = None

    def on_dispatch(self):
        if self._clock is not None:
            with self._lock:
                if self._dispatch_ns is None:
                    self._dispatch_ns = self._clock()

    def _intervals(self):
        # Called under _lock on failure only. Omit phases not yet observed;
        # durations describe the fixture boundaries, not transaction internals.
        pairs = (("dispatch-to-assertion", self._dispatch_ns, self._failure_ns),
                 ("dispatch-to-entry", self._dispatch_ns, self._enter_ns),
                 ("entry-to-assertion", self._enter_ns, self._failure_ns),
                 ("entry-to-exit", self._enter_ns, self._exit_ns),
                 ("assertion-to-exit", self._failure_ns, self._exit_ns))
        return "".join(f"; {name}={(end-start)//1_000_000}ms"
                       for name, start, end in pairs
                       if start is not None and end is not None and start <= end)

    def observe(self, call, *args, **kwargs):
        with self._lock:
            self._entered = True
            if self._clock is not None:
                self._enter_ns = self._clock()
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
            if self._clock is not None:
                self._exit_ns = self._clock()
            self._result = label
            late = self._failed
            if late and self._clock is not None:
                label += self._intervals()
        if late:
            print(self._prefix + " after failed assertion: " + label, flush=True)

    def after_failure(self):
        with self._lock:
            if not self._failed and self._clock is not None:
                self._failure_ns = self._clock()
            self._failed = True
            status = self._result or ("pending; not waiting" if self._entered else "not entered")
            return status + (self._intervals() if self._clock is not None else "")

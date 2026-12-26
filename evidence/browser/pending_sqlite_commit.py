"""Bounded failure-only timing of one existing synthetic HTTP worker's actual COMMIT."""
import sqlite3
import sys
from threading import Lock
from time import monotonic_ns

from evidence.browser.workbench_seed_trace import _new_outcome


class PendingCommit:
    def __init__(self, label):
        if label not in ("create", "explicit link"):
            raise ValueError("unknown test operation")
        self.label = label
        self.guard = Lock()
        self.started = self.ended = None
        self.claimed = self.failed = False
        self.state = "operation not entered"

    def observe(self, connection, operation, *args, **kwargs):
        with self.guard:
            selected = not self.claimed
            self.claimed = True
        if not selected:
            return operation(*args, **kwargs)
        # Do not remove or replace someone else's profiler. Observe only this
        # worker and this real Connection.commit; never inspect SQL or arguments.
        if sys.getprofile() is not None:
            with self.guard:
                self.state = "observer unavailable"
            return operation(*args, **kwargs)
        with self.guard:
            self.state = "before commit"

        def profile(frame, event, method):
            if (event not in ("c_call", "c_return", "c_exception")
                    or getattr(method, "__self__", None) is not connection
                    or getattr(method, "__name__", None) != "commit"):
                return
            with self.guard:
                if event == "c_call":
                    self.started, self.state = monotonic_ns(), "inside commit; cause unknown"
                else:
                    self.ended = monotonic_ns()
                    self.state = "commit returned" if event == "c_return" else "commit raised"

        sys.setprofile(profile)
        try:
            return operation(*args, **kwargs)
        except sqlite3.Error as error:
            with self.guard:
                if self.state == "commit raised":
                    self.state = "commit raised " + _new_outcome(error)
            raise
        finally:
            sys.setprofile(None)
            with self.guard:
                if self.state == "before commit":
                    self.state = "operation exited before commit"
                report = self._snapshot() if self.failed else None
            if report:
                print(self.label + " after failed gate: " + report, flush=True)

    def _snapshot(self):
        if self.started is None:
            return self.state
        elapsed = ((self.ended if self.ended is not None else monotonic_ns()) - self.started) // 1000000
        return f"{self.state}, commit_ms={elapsed}"

    def after_failure(self):
        with self.guard:
            self.failed = True
            return self._snapshot()

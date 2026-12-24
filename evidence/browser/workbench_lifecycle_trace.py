"""Observe only one already-authorized fixture task's actual lifecycle.

No additional reads/writes/sleeps or retries. A None access result can mean
local lock acquisition, expired/stopped access, or SQLite contention; never
label that result as a proven lock holder or a failed disk commit.
"""
from contextlib import contextmanager
from threading import Lock, local
from time import monotonic
from unittest.mock import patch

from server import Workbench


class WorkbenchLifecycleTrace:
    def __init__(self, workbench, key):
        self.workbench, self.key = workbench, key
        self._guard = Lock()
        self._scope = local()
        self._phases = {}
        self._attempts = {"entered": 0, "none": 0, "true": 0, "false": 0, "raised": 0}
        self._active = self._last = None
        self._failed = self._late = False

    def _note(self, label, when=None):
        with self._guard:
            self._phases.setdefault(label, monotonic() if when is None else when)

    def snapshot(self, *, failed=False):
        with self._guard:
            self._failed |= failed
            now = monotonic()
            start = self._phases.get("start-enter")
            phases = ("not observed" if start is None else
                      ", ".join(f"{label}={round((when-start)*1000)}ms"
                                for label, when in sorted(self._phases.items(), key=lambda pair: pair[1])))
            active = ("none" if self._active is None else
                      f"{round((now-self._active)*1000)}ms")
            last = ("none" if self._last is None else
                    f"{round(self._last*1000)}ms")
            return (f"exact task phases [{phases}]; terminal store access counts {self._attempts!r}; "
                    f"access in flight={active}; last returned access duration={last}")

    def _settlement_finished(self, label):
        self._note(label)
        with self._guard:
            late = self._failed and not self._late
            self._late |= late
        if late:
            # Original call alone may naturally return during fixture cleanup.
            # This doesn't wait for it, re-read the task, or retry anything.
            print("Exact Workbench settlement after failed assertion: " + self.snapshot(), flush=True)

    @contextmanager
    def observe(self):
        start, claim, process, settle, access = (
            Workbench.start, Workbench._claim, Workbench._process,
            Workbench._settle_terminal, Workbench._short_worker_db_access)

        def started(work, key):
            if work is not self.workbench or key != self.key:
                return start(work, key)
            self._note("start-enter")
            result = start(work, key)
            self._note("start-return")
            return result

        def claimed(work):
            began = monotonic()
            result = claim(work)
            # No claim attribution based on timing, an earlier queue row, or
            # a guessed ID. Only the real selected task returned by the worker.
            if work is self.workbench and result and result[0] == self.key:
                self._note("claim-enter", began)
                self._note("claim-return")
            return result

        def processed(work, key, scope):
            if work is not self.workbench or key != self.key:
                return process(work, key, scope)
            self._note("process-enter")
            try:
                result = process(work, key, scope)
            except BaseException:
                self._note("process-raised")
                raise
            self._note("process-return")
            return result

        def settled(work, key, *args, **kwargs):
            if work is not self.workbench or key != self.key:
                return settle(work, key, *args, **kwargs)
            self._note("settle-enter")
            self._scope.terminal = True
            try:
                result = settle(work, key, *args, **kwargs)
            except BaseException:
                self._settlement_finished("settle-raised")
                raise
            else:
                self._settlement_finished("settle-confirmed" if result is True else "settle-unconfirmed")
                return result
            finally:
                self._scope.terminal = False

        def accessed(work, run, *args, **kwargs):
            if (work is not self.workbench or not getattr(self._scope, "terminal", False)
                    or getattr(run, "__name__", "") != "store"):
                return access(work, run, *args, **kwargs)
            began = monotonic()
            with self._guard:
                self._attempts["entered"] += 1
                self._active = began
            label = "raised"
            try:
                result = access(work, run, *args, **kwargs)
                label = "true" if result is True else "false" if result is False else "none"
                return result
            finally:
                with self._guard:
                    self._attempts[label] += 1
                    self._active = None
                    self._last = monotonic() - began

        with (patch.object(Workbench, "start", started), patch.object(Workbench, "_claim", claimed),
              patch.object(Workbench, "_process", processed), patch.object(Workbench, "_settle_terminal", settled),
              patch.object(Workbench, "_short_worker_db_access", accessed)):
            yield self

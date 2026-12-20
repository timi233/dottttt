"""In-process ownership boundary for ordinary loopback request storage borrows.

The thread owning the stores first stops admission and waits for admitted
borrows to leave. This does not cancel operations, close sockets or stores,
authorize anything, or stop background workers. A pending result requires
the caller to keep custody and surface that shutdown is still in progress.
The ordinary launcher does not enable this lifecycle yet.
"""
from contextlib import contextmanager
from enum import Enum
from threading import Condition, TIMEOUT_MAX, current_thread


class OrdinaryStorageClosing(RuntimeError):
    """New borrow refused before access to any store."""


class OrdinaryDrainResult(Enum):
    DRAINED = "drained"
    CUSTODY_RETAINED = "custody_retained"


class OrdinaryRequestDrain:
    """One lifetime, one shutdown owner, no admissions once draining starts."""
    def __init__(self):
        self._owner = current_thread()
        self._changed = Condition()
        self._sealed = False
        self._borrowed = 0

    @contextmanager
    def borrow(self):
        """Enter before touching storage; leave even if a handler raises."""
        with self._changed:
            if self._sealed:
                raise OrdinaryStorageClosing("ordinary request storage is closing")
            self._borrowed += 1
        try:
            yield
        finally:
            with self._changed:
                self._borrowed -= 1
                if not self._borrowed:
                    self._changed.notify_all()

    def seal_and_wait(self, *, timeout):
        """Seal once and observe drain within the caller's explicit budget.

        A later observation may see those same borrows finish. It cannot
        reopen admission or ask a handler to repeat work. Close storage
        only after DRAINED and the independent worker/scheduler teardown.
        """
        if current_thread() is not self._owner:
            raise RuntimeError("ordinary request drain requires the storage owner thread")
        if type(timeout) not in (int, float) or not 0 <= timeout <= TIMEOUT_MAX:
            raise ValueError("ordinary request drain requires a finite nonnegative timeout")
        with self._changed:
            self._sealed = True
            done = self._changed.wait_for(lambda: not self._borrowed, timeout=timeout)
        return OrdinaryDrainResult.DRAINED if done else OrdinaryDrainResult.CUSTODY_RETAINED

"""Isolated native readiness handoff. No server, DB calls, grants or product hook.

The trusted owner would mint a fresh opaque object only after prebinding, retire
it before releasing custody, and close this slot on any store/lease change.
Its identity is a lifetime marker, NOT evidence of a private workspace. The UI
must advance selection on every change (including deselection) before reuse.
"""
from dataclasses import dataclass
from enum import Enum
import re
from threading import Lock, current_thread
from time import monotonic_ns


class Observation(Enum):
    UNAVAILABLE = "unavailable"
    PENDING = "pending"
    LOCAL_ROW_ONLY = "local_row_only"


@dataclass(frozen=True, eq=False, repr=False, slots=True)
class Sample:
    thread_id: str
    selection_generation: int
    deadline_ns: int


class ReadinessSlot:
    """One request or unread observation; poll never waits for a sample.

    Only the owner may take/finish, outside ordinary HTTP processing. The
    handoff cannot interrupt a DB call; decline unless an independent bounded
    read is possible. Never hold the slot lock during a read or callback.
    """

    def __init__(self, *, prebound_lifetime=None):
        self._lock = Lock()
        self._owner = current_thread()
        self._lifetime = prebound_lifetime if type(prebound_lifetime) is object else None
        self._generation = -1
        self._target = self._thread_id = None
        self._clear()

    def _clear(self):
        self._ticket = self._sample = self._result = None

    def _retire(self):
        self._lifetime = self._target = self._thread_id = None
        self._clear()

    def close(self):
        with self._lock:
            self._retire()

    def _live(self):
        if self._lifetime is None or not self._owner.is_alive():
            self._retire()
            return False
        if self._sample is not None and monotonic_ns() >= self._sample.deadline_ns:
            self._clear()
        return True

    def select(self, thread_id, generation):
        """Return an opaque selection handle, not the reusable row ID."""
        with self._lock:
            if not self._live() or type(generation) is not int or generation <= self._generation:
                return None
            self._clear()
            self._generation = generation
            self._target = self._thread_id = None
            if type(thread_id) is str and re.fullmatch("[a-f0-9]{32}", thread_id):
                self._thread_id, self._target = thread_id, object()
            return self._target

    def request(self, target, *, confirmed_thread_id=None):
        with self._lock:
            if (not self._live() or target is None or target is not self._target or self._ticket is not None
                    or type(confirmed_thread_id) is not str or confirmed_thread_id != self._thread_id):
                return None
            self._ticket = object()
            self._sample = Sample(self._thread_id, self._generation, monotonic_ns() + 1_000_000_000)
            self._result = None  # queued, not yet claimed
            return self._ticket

    def cancel(self, ticket):
        with self._lock:
            if ticket is not None and ticket is self._ticket:
                self._clear()

    def _same_owner(self, lifetime):
        if current_thread() is not self._owner or not self._live():
            return False
        if lifetime is not self._lifetime:
            self._retire()
            return False
        return True

    def take(self, lifetime, *, can_read_within_budget=False):
        """Claim at most one item; a busy owner refuses rather than defers."""
        with self._lock:
            if not self._same_owner(lifetime) or self._sample is None or self._result is not None:
                return None
            if can_read_within_budget is not True:
                self._result = Observation.UNAVAILABLE
                return None
            self._result = Observation.PENDING
            return self._sample

    def finish(self, lifetime, sample, *, row_observed=False):
        with self._lock:
            if (not self._same_owner(lifetime) or sample is not self._sample
                    or self._result is not Observation.PENDING):
                return False
            self._result = Observation.LOCAL_ROW_ONLY if row_observed is True else Observation.UNAVAILABLE
            return True

    def poll(self, target, ticket):
        """Consume a fixed local diagnostic once, never an authorization."""
        with self._lock:
            if (not self._live() or target is None or target is not self._target
                    or ticket is None or ticket is not self._ticket):
                return Observation.UNAVAILABLE
            if self._result is None or self._result is Observation.PENDING:
                return Observation.PENDING
            result = self._result
            self._clear()
            return result

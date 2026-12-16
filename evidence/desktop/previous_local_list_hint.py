"""One past local list hint. Not a readiness check or permission.

Opt-in, not wired. A trusted native owner supplies an already-returned local
AssistantStore.threads() row from this exact store; never request/browser
data. The owner retires the instance before releasing the store. The caller
must replace Selection on every selection change (including A -> B -> A).
Neither operation reopens, waits on, or interrogates the workspace.
"""
from dataclasses import dataclass
from enum import Enum
import re
from threading import Event, current_thread
from time import monotonic_ns
from weakref import ref

from assistant_store import AssistantStore


_THREAD = re.compile(r"[0-9a-f]{32}")
_MAX_AGE_NS = 5_000_000_000


class ListHint(Enum):
    UNKNOWN = "unknown"
    PREVIOUS_LOCAL_LIST = "previous_local_list"


@dataclass(frozen=True, eq=False, repr=False, slots=True)
class Selection:
    thread_id: str


@dataclass(frozen=True, eq=False, repr=False, slots=True)
class _Receipt:
    launch: object
    selection: Selection
    captured_ns: int


class LocalListHints:
    """Store and owner identity only fence stale hints, not storage custody."""

    def __init__(self, *, store):
        if type(store) is not AssistantStore:
            raise ValueError("expected the exact local AssistantStore")
        self._store = ref(store)
        self._owner = current_thread()
        self._retired = Event()
        self._launch = object()

    def close(self):
        self._retired.set()

    def capture(self, *, store, selection, listed_row):
        # Constant-size projection; never keep the list, title, or row dict.
        # This contract cannot attest that an arbitrary dict really came from
        # SQLite. Only the trusted native producer may call it.
        if (current_thread() is not self._owner or self._retired.is_set()
                or store is not self._store() or store is None or type(selection) is not Selection
                or type(selection.thread_id) is not str or len(selection.thread_id) != 32
                or not _THREAD.fullmatch(selection.thread_id) or type(listed_row) is not dict
                or len(listed_row) != 3 or any(type(key) is not str for key in listed_row)
                or type(listed_row.get("id")) is not str or listed_row["id"] != selection.thread_id):
            return None
        return _Receipt(self._launch, selection, monotonic_ns())

    def hint(self, *, store, selection, receipt, confirmed_thread_id=None):
        """Pure metadata result. PREVIOUS_LOCAL_LIST is never current readiness."""
        if (store is None or store is not self._store() or type(receipt) is not _Receipt
                or receipt.launch is not self._launch or type(selection) is not Selection
                or receipt.selection is not selection or type(confirmed_thread_id) is not str
                or confirmed_thread_id != selection.thread_id
                or not 0 <= monotonic_ns() - receipt.captured_ns < _MAX_AGE_NS
                or not self._owner.is_alive() or self._retired.is_set()):
            return ListHint.UNKNOWN
        return ListHint.PREVIOUS_LOCAL_LIST

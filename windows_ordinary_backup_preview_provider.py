"""Dormant single-flight bridge between a local catalog flow and passive readers."""
from dataclasses import dataclass
from threading import Lock, get_ident
from time import monotonic

from windows_ordinary_backup import _BACKUP_NAME, _COPY_SECONDS
from windows_ordinary_backup_chat_catalog import (
    _confirmed_catalog_row, catalog_selected_backup, project_catalog_selection,
)
from windows_ordinary_backup_chat_flow import BackupChatFlow, _page_matches


class _Mailbox:
    """Only the worker and the owner share this. No I/O or UI under the lock."""

    def __init__(self):
        self.lock = Lock()
        self.retired = False
        self.value = None

    def read(self, owner, reader, args):
        with self.lock:
            if self.retired or get_ident() == owner:
                return  # An inline executor must never run an OS read on Tk.
        try:
            result = reader(*args, confirmed=True)
        except Exception:
            result = None
        with self.lock:
            if not self.retired:
                self.value = result
        # Do not retain sensitive rows in the returned Future.

    def take_or_drop(self, *, drop):
        with self.lock:
            value = None if drop else self.value
            self.retired, self.value = True, None
            return value


@dataclass
class _Request:
    reader: object
    args: tuple
    done: object
    leaf: str | None
    deadline: float


class BackupPreviewProvider:
    """Owner-thread methods. Borrow a dedicated, nonblocking local executor.

    One submitted Future plus at most one *unsubmitted* latest consented
    request while a retired read drains. Never adds callbacks to the Future
    and never asks the worker to touch Tk. No executor is created or closed.
    """

    def __init__(self, scheduler, executor, *, catalog_reader=catalog_selected_backup,
                 chat_reader=project_catalog_selection, clock=monotonic):
        self._clock = clock
        self._scheduler, self._executor = scheduler, executor
        self._catalog_reader, self._chat_reader = catalog_reader, chat_reader
        self._owner = get_ident()
        self._future = self._mailbox = self._active = self._waiting = None
        self._timer = self._tick_id = self._catalog = None
        self._closed = False

    def _on_owner(self):
        if get_ident() != self._owner:
            raise RuntimeError("backup preview operation not on owner thread")

    def retire(self, *, closed):
        self._on_owner()
        self._closed |= closed
        self._catalog = self._active = self._waiting = None
        self._tick_id = None
        if self._timer is not None:
            self._scheduler.after_cancel(self._timer)
            self._timer = None
        if self._future is not None:
            self._mailbox.take_or_drop(drop=True)
            self._future.cancel()  # Cannot interrupt an already-running native read.
            if self._closed or self._future.done():
                self._future = self._mailbox = None

    def _deadline(self):
        # A fresh selection may have to wait for one retired read to drain.
        # This is a display/dispatch cutoff, never permission to extend a
        # native read's independent deadline or forcibly stop that read.
        return self._clock() + 2 * _COPY_SECONDS + 1

    def read_catalog(self, leaf, *, confirmed, done):
        self._on_owner()
        if self._closed:
            return
        if confirmed is not True or type(leaf) is not str or not _BACKUP_NAME.fullmatch(leaf):
            done(None)
            return
        self._catalog = None
        self._queue(_Request(self._catalog_reader, (leaf,), done, leaf, self._deadline()))

    def read_chat(self, catalog, thread_id, *, confirmed, done):
        self._on_owner()
        if self._closed:
            return
        if catalog is not self._catalog or _confirmed_catalog_row(catalog, thread_id, confirmed) is None:
            done(None)
            return
        self._queue(_Request(self._chat_reader, (catalog, thread_id), done, None, self._deadline()))

    def _queue(self, request):
        if self._active is not None or self._waiting is not None:
            request.done(None)
            return
        if self._future is not None:  # Retired, but it may still own file handles.
            self._waiting = request
        else:
            self._launch(request)
        if self._future is not None:
            self._arm()

    def _launch(self, request):
        mailbox = _Mailbox()
        try:
            future = self._executor.submit(mailbox.read, self._owner, request.reader, request.args)
        except Exception:
            mailbox.take_or_drop(drop=True)
            request.done(None)
            return
        self._future, self._mailbox, self._active = future, mailbox, request

    def _arm(self):
        if self._timer is None:
            token = self._tick_id = object()
            self._timer = self._scheduler.after(25, lambda: self._poll(token))

    def _poll(self, token):
        self._on_owner()
        if self._closed or self._tick_id is not token:
            return
        self._timer = self._tick_id = None
        current = self._active or self._waiting
        if current is not None and self._clock() >= current.deadline:
            self.retire(closed=False)
            current.done(None)
            return
        if not self._future.done():
            self._arm()
            return
        request, mailbox, future = self._active, self._mailbox, self._future
        self._active = self._mailbox = self._future = None
        result = mailbox.take_or_drop(drop=request is None or future.cancelled()
                                      or future.exception() is not None)
        if request is not None:
            if request.leaf is not None:
                self._catalog = result if _page_matches(request.leaf, result) else None
                result = self._catalog
            request.done(result)
        elif self._waiting is not None:
            waiting, self._waiting = self._waiting, None
            self._queue(waiting)


def create_standalone_preview(parent, executor, *, catalog_reader=catalog_selected_backup,
                              chat_reader=project_catalog_selection):
    """Caller supplies and owns a local executor. No read happens on creation."""
    provider = BackupPreviewProvider(parent, executor, catalog_reader=catalog_reader, chat_reader=chat_reader)
    return BackupChatFlow(parent, read_catalog=provider.read_catalog, read_chat=provider.read_chat,
                          retire_reads=provider.retire)

"""One approved, standalone Tk preview lifetime; no default entry or native reader."""
from concurrent.futures import ThreadPoolExecutor
from threading import Lock, current_thread, get_ident

from windows_ordinary_backup import _BACKUP_NAME
from windows_ordinary_backup_chat_flow import BackupChatFlow
from windows_ordinary_backup_preview_provider import BackupPreviewProvider


class _ReadPool:
    """Exactly one dedicated stdlib executor. Its optional worker sees no Tk objects."""

    def __init__(self):
        self._lock = Lock()
        self._attempted = self._closed = False
        self._worker = None
        # A ThreadPoolExecutor creates no worker until its first submit.
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="backup-preview",
                                        initializer=self._record_worker)

    def _record_worker(self):
        with self._lock:
            self._worker = current_thread()

    def submit(self, fn, *args):
        # All submissions and close() are serial on the Tk owner thread.
        with self._lock:
            if self._closed:
                raise RuntimeError("preview session is closed")
            # Set before submit: a worker which has not yet run its initializer
            # must not be mistaken for a session which never submitted.
            self._attempted = True
        return self._pool.submit(fn, *args)

    def close(self):
        self._pool.shutdown(wait=False, cancel_futures=True)
        with self._lock:
            self._closed = True

    def closed_and_stopped(self):
        # Pure observation, including from outside Tk. No join/wait/pumping.
        with self._lock:
            return (self._closed and (not self._attempted or
                    (self._worker is not None and not self._worker.is_alive())))


class BackupPreviewSession:
    """Trusted local owner supplies one explicit leaf and passive bounded readers.

    Keep this session until closed_and_stopped() becomes true. Closing is a Tk
    thread action, not permission to end an active OS read or reopen a backup.
    """

    def __init__(self, parent, leaf, *, confirmed, catalog_reader, chat_reader):
        if (confirmed is not True or type(leaf) is not str or not _BACKUP_NAME.fullmatch(leaf)
                or not callable(catalog_reader) or not callable(chat_reader)):
            raise ValueError("one explicitly confirmed local backup and two readers required")
        self._owner = get_ident()
        self._flow = None
        self._pool = pool = _ReadPool()
        try:
            provider = BackupPreviewProvider(parent, pool, catalog_reader=catalog_reader,
                                             chat_reader=chat_reader)

            def retire(*, closed):
                try:
                    provider.retire(closed=closed)
                finally:
                    if closed:
                        self._flow = None
                        pool.close()  # Never join from the Tk destruction callback.

            self._flow = BackupChatFlow(parent, read_catalog=provider.read_catalog,
                                        read_chat=provider.read_chat, retire_reads=retire)
            self._flow.offer(leaf)  # Still no read until a user presses the catalog button.
        except BaseException:
            try:
                if self._flow is not None:
                    self._flow.close()
            finally:
                pool.close()
            raise

    def present(self):
        """Bring an existing, explicitly reopened preview to the front; never re-read."""
        if get_ident() != self._owner:
            raise RuntimeError("preview window belongs to its owner thread")
        if self._flow is None:
            return False
        self._flow.window.deiconify()
        self._flow.window.lift()
        return True

    def close(self):
        if get_ident() != self._owner:
            raise RuntimeError("preview window must close on its owner thread")
        if self._flow is not None:
            self._flow.close()

    def closed_and_stopped(self):
        return self._pool.closed_and_stopped()

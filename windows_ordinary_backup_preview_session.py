"""One approved, standalone Tk preview lifetime; no default entry or native reader."""
import atexit
from concurrent.futures import Future
from queue import Empty, SimpleQueue
from threading import Lock, Thread, get_ident

from windows_ordinary_backup import _BACKUP_NAME
from windows_ordinary_backup_chat_flow import BackupChatFlow
from windows_ordinary_backup_preview_provider import BackupPreviewProvider


class _PreviewWorker(Thread):
    """One identifiable thread. Only the passive read payload crosses into it."""

    def __init__(self):
        super().__init__(name="backup-preview", daemon=True)
        self.jobs = SimpleQueue()
        self._exiting = False

    def stop(self):
        # The existing running job may own native handles. Only cancel queued jobs.
        while True:
            try:
                job = self.jobs.get_nowait()
            except Empty:
                break
            if job is not None:
                job[0].cancel()
        self.jobs.put(None)

    def _shutdown_at_exit(self):
        self._exiting = True
        self.stop()
        if self.ident is not None:
            self.join()  # Interpreter exit only, never called by Tk.

    @staticmethod
    def _execute(job):
        future, fn, args = job
        if future.set_running_or_notify_cancel():
            try:
                result = fn(*args)
            except BaseException as exc:
                future.set_exception(exc)
            else:
                future.set_result(result)

    def run(self):
        # Match the executor's graceful interpreter exit without involving Tk.
        try:
            while (job := self.jobs.get()) is not None:
                self._execute(job)
                del job
        finally:
            if not self._exiting:
                atexit.unregister(self._shutdown_at_exit)


class _ReadPool:
    def __init__(self):
        self._lock = Lock()
        self._closed = False
        self._worker = None

    def submit(self, fn, *args):
        # Submit and close are serialized by the owner. Publish the exact Thread
        # before start, and enqueue no read until start succeeds. A refused start
        # cannot leave an orphan job for a later explicit selection.
        with self._lock:
            if self._closed:
                raise RuntimeError("preview session is closed")
            if self._worker is None:
                worker = self._worker = _PreviewWorker()
                atexit.register(worker._shutdown_at_exit)
                try:
                    worker.start()
                except BaseException:
                    worker.stop()
                    if worker.is_alive():
                        self._closed = True  # Uncertain start: retire, never reuse.
                    else:
                        atexit.unregister(worker._shutdown_at_exit)
                        self._worker = None
                    raise
            future = Future()
            self._worker.jobs.put((future, fn, args))
            return future

    def close(self):
        with self._lock:
            if not self._closed:
                self._closed = True
                if self._worker is not None:
                    self._worker.stop()

    def closed_and_stopped(self):
        with self._lock:
            return self._closed and (self._worker is None or not self._worker.is_alive())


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

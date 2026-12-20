"""Source-only fresh storage/listener composition. Never imported by the product."""
import sqlite3
from threading import Event, Thread

from evidence.desktop.ordinary_shutdown_review import OrdinaryShutdownReview
from server import AssistantAPI, Handler, ThreadingHTTPServer


class FreshOrdinaryShutdownReview(OrdinaryShutdownReview):
    """Bind first; give this listener the exact stores from one fresh scope."""

    def __init__(self, fixture_storage, port=0, *, before_reply=None):
        if not callable(fixture_storage):
            raise TypeError("an explicit disposable fixture storage factory is required")
        super().__init__(None, before_reply=before_reply)
        self._fixture_storage = fixture_storage
        self._requested_port = port
        self.bound_listener = None

    def _serve(self):
        # Reuse the ordinary exclusive bind, with no new or external routes.
        with ThreadingHTTPServer(("127.0.0.1", self._requested_port), Handler) as httpd:
            self.bound_listener = httpd
            # No second serve() or second opening of the final databases.
            # The scope retains the exact live native directory/leaf custody.
            # No clean-reopen observation: it does not certify running workers.
            with self._fixture_storage() as (work, assistant, actions):
                if work.worker.ident is not None or not work.owner.in_transaction:
                    raise RuntimeError("expected one unstarted ordinary worker and held lease")
                httpd.workbench = work
                httpd.assistant = AssistantAPI(assistant, actions=actions)
                stop = Event()

                def reminders():
                    while not stop.is_set():
                        try:
                            assistant.tick()
                        except sqlite3.Error:
                            pass
                        stop.wait(1)

                scheduler = Thread(target=reminders, name="fresh-shutdown-review-reminders", daemon=True)
                try:
                    work.worker.start()
                    scheduler.start()
                    self._ready_on_owner(httpd)
                    httpd.serve_forever()  # Per-instance guard cannot return before requests drain.
                finally:
                    stop.set()
                    work.stop.set()
                    work.wake.set()
                    if scheduler.ident is not None:
                        scheduler.join()
                    if work.worker.ident is not None:
                        work.worker.join()
            # All five stores and native scope have now exited. The original
            # HTTP server closes its listener before we can report CLOSED.

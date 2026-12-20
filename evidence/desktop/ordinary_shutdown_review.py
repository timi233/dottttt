"""Disposable source review adapter; the installer and ordinary service never import it."""
from queue import Queue
from threading import Event, Thread

from ordinary_request_drain import OrdinaryDrainResult, OrdinaryRequestDrain, OrdinaryStorageClosing
from ordinary_shutdown_ui import OrdinaryShutdownSignal, OrdinaryShutdownState as State
from server import Handler, ThreadingHTTPServer, serve


class _ShutdownRequested(Exception):
    pass


class OrdinaryShutdownReview:
    """Reuse the actual ordinary owner's teardown without editing frozen server.py."""

    def __init__(self, db, *, before_reply=None, after_socket_close=None):
        self._db = db
        self._before_reply, self._after_socket_close = before_reply, after_socket_close
        self._requested, self._ready = Event(), Queue(maxsize=1)
        self.thread = Thread(target=self._own, name="ordinary-shutdown-review")
        self.signal = self.server = None
        self._drained = False

    def start(self):
        self.thread.start()
        port = self._ready.get(timeout=8)
        if port is None:
            raise RuntimeError("disposable ordinary shutdown owner did not start")
        return port

    def request_close(self):
        # Also safe from outer cleanup: never call server.shutdown, close or
        # join here. An admitted request may still depend on the stores.
        self._requested.set()
        if self.signal is not None:
            self.signal.request()

    def _serve(self):
        serve(self._db, 0, on_ready=self._ready_on_owner)

    def _own(self):
        try:
            self._serve()
        except Exception:
            if self.server is None:
                self._ready.put(None)
            else:
                self.signal.request()
                self.signal.report(State.NOT_CONFIRMED)
        else:
            if self.server is None:
                self._ready.put(None)
                return
            self.signal.request()
            # The actual server returns only after joining its background
            # workers and closing the stores, lease, and listener.
            self.signal.report(State.CLOSED if self._drained else State.NOT_CONFIRMED)

    def _ready_on_owner(self, httpd):
        if (type(httpd) is not ThreadingHTTPServer or httpd.RequestHandlerClass is not Handler
                or httpd.server_address != ("127.0.0.1", httpd.server_port)
                or httpd.workbench.model is not None):
            raise RuntimeError("expected the real ordinary offline listener")
        signal, drain = OrdinaryShutdownSignal(), OrdinaryRequestDrain()
        signal._bind_loopback_port(httpd.server_port)
        original_serve, original_actions = httpd.serve_forever, httpd.service_actions
        original_close = httpd.server_close
        before_reply, after_socket_close = self._before_reply, self._after_socket_close

        class ReviewHandler(Handler):
            def serve(handler):
                try:
                    with drain.borrow():
                        if signal.state() is State.RUNNING:
                            return super().serve()
                except OrdinaryStorageClosing:
                    pass
                handler.close_connection = True

            # The fixed ordinary Handler binds these aliases in its class
            # body; replacing serve alone would leave requests untracked.
            do_GET = do_POST = serve

            def reply(handler, status, body, *args, **kwargs):
                if before_reply is not None:
                    before_reply(handler, status)
                return super().reply(status, body, *args, **kwargs)

        def observe_exit():
            original_actions()
            if signal.wait_requested(timeout=0):
                raise _ShutdownRequested()

        def serve_owned(*args, **kwargs):
            try:
                original_serve(*args, **kwargs)
            except _ShutdownRequested:
                pass  # Only this instance's owner requests the normal unwind.
            finally:
                signal.request()
                while drain.seal_and_wait(timeout=.05) is OrdinaryDrainResult.CUSTODY_RETAINED:
                    signal.report(State.CUSTODY_RETAINED)
                self._drained = True

        def close_owned_socket():
            original_close()
            after_socket_close()

        # Per-instance composition only. The standard handler class, packaged
        # service, listener constructor, and reverse teardown stack are intact.
        httpd.RequestHandlerClass = ReviewHandler
        httpd.service_actions, httpd.serve_forever = observe_exit, serve_owned
        if after_socket_close is not None:
            httpd.server_close = close_owned_socket
        self.signal = signal
        if self._requested.is_set():
            signal.request()
        self.server = httpd
        self._ready.put(httpd.server_port)

"""Opt-in Windows fresh ordinary owner; not imported by any launcher or bundle.

No alternate path, model/provider, watcher, mobile or outbound configuration.
The ordinary installed backend and the cross-platform server remain unchanged.
"""
import os
from queue import Queue
import sqlite3
from threading import Event, Lock, Thread

from ordinary_request_drain import OrdinaryDrainResult, OrdinaryRequestDrain, OrdinaryStorageClosing
from ordinary_shutdown_ui import OrdinaryShutdownSignal, OrdinaryShutdownState as State
from server import AssistantAPI, Handler, ThreadingHTTPServer
from windows_ordinary_fresh_storage import _open_new_ordinary_storage


class _RetireOrdinaryLoop(Exception):
    pass


class _OwnedOrdinaryHandler(Handler):
    def serve(self):
        try:
            with self.server._request_drain.borrow():
                if self.server._shutdown.state() is State.RUNNING:
                    return super().serve()
        except OrdinaryStorageClosing:
            pass
        self.close_connection = True  # No request or storage work was begun.

    # Handler binds the method aliases in its class body. Rebind both.
    do_GET = do_POST = serve


class _FreshOrdinaryListener(ThreadingHTTPServer):
    def __init__(self, port, shutdown):
        self._shutdown = shutdown
        self._request_drain = OrdinaryRequestDrain()
        super().__init__(("127.0.0.1", port), _OwnedOrdinaryHandler)

    def service_actions(self):
        super().service_actions()
        if self._shutdown.wait_requested(timeout=0):
            raise _RetireOrdinaryLoop()

    def _serve_and_drain(self):
        try:
            self.serve_forever()
        except _RetireOrdinaryLoop:
            pass
        finally:
            # Including a listener failure after readiness: the admitted
            # request still owns its borrow even if the loop cannot continue.
            self._shutdown.request()
            while self._request_drain.seal_and_wait(timeout=.05) is OrdinaryDrainResult.CUSTODY_RETAINED:
                self._shutdown.report(State.CUSTODY_RETAINED)


class WindowsFreshOrdinaryRuntime:
    """One trusted, explicitly selected Windows fresh service lifetime."""

    def __init__(self, *, confirmed=False, port=0):
        if confirmed is not True or os.name != "nt":
            raise ValueError("explicit Windows fresh workspace creation required")
        if type(port) is not int or not 0 <= port <= 65535:
            raise ValueError("expected an ordinary loopback port")
        self._port = port
        self._ready = Queue(maxsize=1)
        self._publication = Lock()
        self._retire = Event()
        self._signal = None
        self._thread = Thread(target=self._own, name="owned-fresh-ordinary-runtime")

    @property
    def signal(self):
        with self._publication:
            return self._signal

    def start(self):
        self._thread.start()
        port = self._ready.get()
        if port is None:
            raise RuntimeError("the fresh ordinary service did not become ready")
        return port

    def request_close(self):
        # This is the caller/UI action. It never joins, closes or cancels.
        with self._publication:
            if self._retire.is_set():
                return False
            self._retire.set()
            return True if self._signal is None else self._signal.request()

    @staticmethod
    def _run_reminders(assistant, stop):
        while not stop.is_set():
            try:
                assistant.tick()
            except sqlite3.Error:
                pass
            stop.wait(1)

    def _own(self):
        signal = OrdinaryShutdownSignal()
        published = False
        try:
            if self._retire.is_set():
                return
            with _FreshOrdinaryListener(self._port, signal) as httpd:
                signal._bind_loopback_port(httpd.server_port)
                if self._retire.is_set():
                    return
                # Only now create storage. Existing conventional data is
                # refused by the fixed provider; there is no legacy fallback.
                with _open_new_ordinary_storage(confirmed=True) as (work, assistant, actions):
                    if self._retire.is_set():
                        return
                    if work.worker.ident is not None or not work.owner.in_transaction:
                        raise RuntimeError("ordinary worker or storage lease not in its initial state")
                    httpd.workbench = work
                    httpd.assistant = AssistantAPI(assistant, actions=actions)
                    stop, activation = Event(), Event()

                    def run_after_publication(action, *args):
                        # Starting a Python thread can block. No close-facing lock
                        # covers start, and an uncommitted startup admits neither
                        # a Workbench claim nor an AssistantStore reminder tick.
                        activation.wait()
                        if published and signal.state() is State.RUNNING:
                            action(*args)

                    # The provider's deferred worker has never started. Keep
                    # the same target and the Workbench's normal join ownership.
                    work.worker = Thread(target=run_after_publication, args=(work._run,),
                                         name=work.worker.name, daemon=True)
                    scheduler = Thread(target=run_after_publication,
                                       args=(self._run_reminders, assistant, stop),
                                       name="owned-fresh-ordinary-reminders", daemon=True)
                    try:
                        if self._retire.is_set():
                            return
                        work.worker.start()
                        if self._retire.is_set():
                            return
                        scheduler.start()
                        with self._publication:
                            if self._retire.is_set():
                                return
                            self._signal = signal
                            published = True
                            self._ready.put_nowait(httpd.server_port)
                            activation.set()
                        httpd._serve_and_drain()
                    finally:
                        stop.set()
                        work.stop.set()
                        work.wake.set()
                        # Release any parked threads on retire/start failure,
                        # then join before handing the stores back to the owner.
                        activation.set()
                        if scheduler.ident is not None:
                            scheduler.join()
                        if work.worker.ident is not None:
                            work.worker.join()
        except BaseException:
            if published:
                signal.request()
                signal.report(State.NOT_CONFIRMED)
        else:
            if published:
                # The protected context has released all SQLite and native
                # handles, then the listener. Not a restart/ownership grant.
                signal.report(State.CLOSED)
        finally:
            if not published:
                self._ready.put_nowait(None)

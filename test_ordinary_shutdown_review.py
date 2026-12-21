"""Actual ordinary HTTP, SQLite, and optional native Tk on disposable data only."""
from contextlib import closing, contextmanager
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event, Thread, current_thread, enumerate as threads
from time import monotonic, sleep
from types import SimpleNamespace
import unittest
from weakref import ref

from assistant_desktop import AssistantAPI
from evidence.desktop.ordinary_shutdown_review import OrdinaryShutdownReview
from ordinary_shutdown_ui import OrdinaryShutdownSignal, OrdinaryShutdownState as State
from server import Handler
import windows_launcher as launcher


class OrdinaryShutdownReviewTests(unittest.TestCase):
    @staticmethod
    def database(folder):
        db = Path(folder) / "only-synthetic.sqlite"
        return db, db.with_name(db.name + ".service-lock")

    @contextmanager
    def accepted_request(self, *, create=False):
        with TemporaryDirectory(prefix="dot-ordinary-exit-") as folder:
            db, lease = self.database(folder)
            entered, release = Event(), Event()
            outputs, errors = [], []
            url = "/api/assistant/threads" if create else "/api/assistant"
            title = "退出前已接收的合成会话"
            payload = {"title": title} if create else None

            def hold_one(handler, status):
                if handler.path == url and status == 200 and not entered.is_set():
                    entered.set()
                    if not release.wait(8):
                        raise AssertionError("fixture did not release the accepted read")

            def request(port):
                try:
                    outputs.append(AssistantAPI(port).request(url, payload))
                except Exception as exc:
                    errors.append(exc)

            backend = OrdinaryShutdownReview(db, before_reply=hold_one)
            before, client = set(threads()), None
            try:
                port = backend.start()
                reminders = [t for t in threads() if t not in before and t.name == "local-reminders"]
                self.assertEqual(len(reminders), 1)
                self.assertIsNot(backend.server.RequestHandlerClass, Handler)
                self.assertTrue(issubclass(backend.server.RequestHandlerClass, Handler))
                client = Thread(target=request, args=(port,))
                client.start()
                self.assertTrue(entered.wait(4))
                yield SimpleNamespace(backend=backend, port=port, signal=backend.signal,
                                      lease=lease, release=release)
            finally:
                release.set()
                backend.request_close()
                if client is not None:
                    client.join(8)
                backend.thread.join(8)
            self.assertFalse(client.is_alive() or backend.thread.is_alive())
            self.assertFalse(reminders[0].is_alive())
            self.assertEqual(errors, [])
            self.assertIs(backend.signal.state(), State.CLOSED)
            self.assert_released(backend, lease)
            if create:
                (receipt,) = outputs
                self.assertEqual(receipt["title"], title)
                with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=0)) as reopened:
                    self.assertEqual(reopened.execute("SELECT id,title FROM assistant_threads").fetchall(),
                                     [(receipt["id"], title)])
            else:
                self.assertEqual([(result["threads"], result["model_enabled"]) for result in outputs], [([], False)])

    def assert_released(self, backend, lease):
        httpd = backend.server
        self.assertEqual(httpd.socket.fileno(), -1)
        self.assertFalse(httpd.workbench.worker.is_alive())
        for connection in (httpd.assistant.store._db, httpd.workbench.db,
                           httpd.workbench.core._db, httpd.workbench.owner):
            with self.assertRaises(sqlite3.ProgrammingError):
                _ = connection.in_transaction
        with closing(sqlite3.connect(lease.as_uri() + "?mode=rw", uri=True, timeout=0)) as rival:
            rival.execute("BEGIN IMMEDIATE")
            rival.rollback()

    def assert_lease_held(self, lease):
        with closing(sqlite3.connect(lease.as_uri() + "?mode=rw", uri=True, timeout=0)) as rival:
            with self.assertRaises(sqlite3.OperationalError) as blocked:
                rival.execute("BEGIN IMMEDIATE")
            self.assertEqual(blocked.exception.sqlite_errorcode, sqlite3.SQLITE_BUSY)

    def await_custody(self, fixture):
        fixture.backend.request_close()
        fixture.backend.request_close()
        deadline = monotonic() + 4
        while fixture.signal.state() is State.WAITING and monotonic() < deadline:
            sleep(.01)
        self.assertIs(fixture.signal.state(), State.CUSTODY_RETAINED)
        self.assertTrue(fixture.backend.thread.is_alive())
        self.assertFalse(fixture.release.is_set())
        self.assert_lease_held(fixture.lease)

    def test_repeated_outer_exit_retains_real_service_until_accepted_response(self):
        with self.accepted_request() as fixture:
            self.await_custody(fixture)

    def test_accepted_creation_keeps_exact_receipt_and_only_one_saved_conversation(self):
        with self.accepted_request(create=True) as fixture:
            self.await_custody(fixture)

    def test_post_socket_close_fault_is_not_a_success_receipt(self):
        with TemporaryDirectory(prefix="dot-ordinary-exit-") as folder:
            db, lease = self.database(folder)
            fault_thread = []

            def fault():
                fault_thread.append(current_thread())
                raise OSError("synthetic final close fault")

            backend = OrdinaryShutdownReview(db, after_socket_close=fault)
            try:
                backend.start()
            finally:
                backend.request_close()
                backend.thread.join(8)
            self.assertFalse(backend.thread.is_alive())
            self.assertEqual(fault_thread, [backend.thread])
            self.assertIs(backend.signal.state(), State.NOT_CONFIRMED)
            self.assert_released(backend, lease)

    def test_gui_seam_rejects_unbound_wrong_or_nonordinary_context_before_tk(self):
        signal = OrdinaryShutdownSignal()
        with self.assertRaises(ValueError):
            launcher.run_gui(1234, _ordinary_shutdown=signal)
        signal._bind_loopback_port(1234)
        for port, other in ((4321, {}), (1234, {"phone_setup_context": object()}),
                            (1234, {"model_setup": object()}), (1234, {"web": True})):
            with self.assertRaises(ValueError):
                launcher.run_gui(port, _ordinary_shutdown=signal, **other)
        signal.request()
        with self.assertRaises(ValueError):
            launcher.run_gui(1234, _ordinary_shutdown=signal)

    def test_native_tk_hide_to_service_then_explicit_service_exit(self):
        try:
            import tkinter as tk
        except ImportError:
            self.skipTest("native Tk unavailable")
        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest("native Tk display unavailable")
        failed, observed = [], []
        with self.accepted_request() as fixture:
            deadline = monotonic() + 5

            def use_service_window():
                try:
                    root.tk.call(root.protocol("WM_DELETE_WINDOW"))
                    self.assertEqual(root.state(), "withdrawn")
                    service = next(w for w in root.winfo_children()
                                   if isinstance(w, tk.Toplevel) and w.title() == launcher.CONTROL_TITLE)
                    self.assertIs(fixture.signal.state(), State.RUNNING)
                    service.update_idletasks()
                    observed.append("hidden-with-service-live")
                    root.tk.call(service.protocol("WM_DELETE_WINDOW"))
                    root.tk.call(service.protocol("WM_DELETE_WINDOW"))
                    root.after(20, observe_pending)
                except Exception as exc:
                    failed.append(exc)
                    root.quit()

            def observe_pending():
                try:
                    self.assertLess(monotonic(), deadline)
                    if fixture.signal.state() is State.WAITING:
                        root.after(20, observe_pending)
                        return
                    self.assertIs(fixture.signal.state(), State.CUSTODY_RETAINED)
                    dialogs = [w for parent in (root, *root.winfo_children()) for w in parent.winfo_children()
                               if isinstance(w, tk.Toplevel) and w.title() == "退出本机服务"]
                    self.assertEqual(len(dialogs), 1)
                    root.tk.call(dialogs[0].protocol("WM_DELETE_WINDOW"))
                    self.assertTrue(dialogs[0].winfo_exists())
                    self.assert_lease_held(fixture.lease)
                    observed.append("waited-for-admitted-request")
                    fixture.release.set()
                except Exception as exc:
                    failed.append(exc)
                    root.quit()

            def deadline_hit():
                failed.append(AssertionError("guarded native GUI did not finish within fixture deadline"))
                fixture.release.set()
                root.quit()

            native_root = ref(root)
            try:
                root.after(0, use_service_window)
                root.after(6500, deadline_hit)
                launcher.run_gui(fixture.port, root=root, _ordinary_shutdown=fixture.signal)
                if failed:
                    raise failed[0]
                self.assertEqual(observed, ["hidden-with-service-live", "waited-for-admitted-request"])
                self.assertIs(fixture.signal.state(), State.CLOSED)
            finally:
                # A recurring callback captures itself and this Tk root in
                # Python cells. Destroying the window only clears Tcl commands;
                # break the cycle here, on the same thread that created Tk.
                try:
                    try:
                        live = root.winfo_exists()
                    except tk.TclError:
                        live = False  # run_gui already destroyed this root.
                    if live:
                        launcher._clear_owned_timers(root)
                        root.destroy()
                finally:
                    observe_pending = None
                    root = None
            self.assertIsNone(native_root(), "the shutdown fixture retained its Tcl owner")

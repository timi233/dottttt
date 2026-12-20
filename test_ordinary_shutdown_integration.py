"""Opt-in end-to-end ordinary shutdown, using real local HTTP and SQLite only."""
from contextlib import closing, contextmanager
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic, sleep
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI
from ordinary_shutdown_ui import OrdinaryShutdownState as State
import server
import windows_launcher as launcher


class OrdinaryShutdownIntegration(unittest.TestCase):
    @contextmanager
    def begin_with_accepted_read(self):
        with TemporaryDirectory() as name:
            db = Path(name) / "only-synthetic.sqlite"
            lease = db.with_name(db.name + ".service-lock")
            backend = launcher.Backend(db, 0, _ordinary_shutdown=True)
            entered, release = Event(), Event()
            outputs, errors, reminders = [], [], []
            reply, start = server.Handler.reply, Thread.start

            def accept_one(handler, status, body, *args, **kwargs):
                if handler.path == "/api/assistant" and not entered.is_set():
                    entered.set()
                    if not release.wait(8):
                        raise AssertionError("fixture held the ordinary response past its own limit")
                return reply(handler, status, body, *args, **kwargs)

            def find_reminder_thread(worker):
                if worker.name == "local-reminders":
                    reminders.append(worker)
                return start(worker)

            def normal_client(port):
                try:
                    outputs.append(AssistantAPI(port).request("/api/assistant"))
                except Exception as error:
                    errors.append(error)

            with (patch.object(server.Handler, "reply", new=accept_one),
                  patch.object(Thread, "start", new=find_reminder_thread),
                  patch.object(server, "ask_model", side_effect=AssertionError("no model")) as model):
                port = backend.start()
                worker = Thread(target=normal_client, args=(port,))
                worker.start()
                try:
                    self.assertTrue(entered.wait(4))
                    yield SimpleNamespace(
                        backend=backend, port=port, signal=backend.ordinary_shutdown_signal,
                        lease=lease, release=release,
                    )
                finally:
                    release.set()
                    backend.close()
                    worker.join(8)
                    backend._thread.join(8)
                model.assert_not_called()
            self.assertFalse(worker.is_alive() or backend._thread.is_alive())
            self.assertEqual(errors, [])
            self.assertEqual([(row["threads"], row["model_enabled"]) for row in outputs], [([], False)])
            self.assertIs(backend.ordinary_shutdown_signal.state(), State.CLOSED)
            self.assertFalse(backend._server.workbench.worker.is_alive())
            self.assertEqual(len(reminders), 1)
            self.assertFalse(reminders[0].is_alive())
            with self.assertRaisesRegex(sqlite3.ProgrammingError, "closed"):
                _ = backend._server.workbench.db.in_transaction
            with closing(sqlite3.connect(lease.as_uri() + "?mode=rw", uri=True, timeout=0)) as rival:
                rival.execute("BEGIN IMMEDIATE")
                rival.rollback()

    def assert_lease_still_held(self, fixture):
        with closing(sqlite3.connect(fixture.lease.as_uri() + "?mode=rw", uri=True, timeout=0)) as probe:
            with self.assertRaises(sqlite3.OperationalError) as blocked:
                probe.execute("BEGIN IMMEDIATE")
            self.assertEqual(blocked.exception.sqlite_errorcode, sqlite3.SQLITE_BUSY)

    def test_real_backend_outer_close_is_nonblocking_and_does_not_force_storage_release(self):
        with self.begin_with_accepted_read() as fixture:
            self.assertIsNone(fixture.backend.phone_setup_context("synthetic-preview"))
            fixture.backend.close()
            fixture.backend.close()
            deadline = monotonic() + 4
            while fixture.signal.state() is State.WAITING and monotonic() < deadline:
                sleep(0.01)
            self.assertIs(fixture.signal.state(), State.CUSTODY_RETAINED)
            self.assertFalse(fixture.signal.request())
            self.assertTrue(fixture.backend._thread.is_alive())
            self.assert_lease_still_held(fixture)

    def test_candidate_cannot_be_combined_with_a_model(self):
        with self.assertRaisesRegex(ValueError, "ordinary offline backend"):
            launcher.Backend(Path("unopened.sqlite"), 0, model="synthetic fixture", _ordinary_shutdown=True)

    def test_native_tk_hide_then_explicit_exit_keeps_real_backend_owned_while_pending(self):
        try:
            import tkinter as tk
        except ImportError:
            self.skipTest("native Tk unavailable")
        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest("native Tk display unavailable")
        failed, observed = [], []
        with self.begin_with_accepted_read() as fixture:
            deadline = monotonic() + 5

            def show_service_then_exit():
                try:
                    root.tk.call(root.protocol("WM_DELETE_WINDOW"))
                    self.assertEqual(root.state(), "withdrawn")
                    service = next(w for w in root.winfo_children()
                                   if isinstance(w, tk.Toplevel) and w.title() == launcher.CONTROL_TITLE)
                    self.assertIs(fixture.signal.state(), State.RUNNING)
                    service.update_idletasks()  # Map before choosing the dialog's visible parent.
                    observed.append("hidden-with-service-live")
                    root.tk.call(service.protocol("WM_DELETE_WINDOW"))
                    root.tk.call(service.protocol("WM_DELETE_WINDOW"))
                    root.after(20, observe_pending)
                except Exception as error:
                    failed.append(error)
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
                    self.assert_lease_still_held(fixture)
                    observed.append("waited-for-admitted-request")
                    fixture.release.set()
                except Exception as error:
                    failed.append(error)
                    root.quit()

            def stop_failed_fixture():
                failed.append(AssertionError("Tk did not finish its guarded shutdown"))
                fixture.release.set()
                root.quit()

            root.after(0, show_service_then_exit)
            root.after(6500, stop_failed_fixture)
            try:
                launcher.run_gui(fixture.port, root=root, _ordinary_shutdown=fixture.signal)
            finally:
                fixture.release.set()
            if failed:
                raise failed[0]
            self.assertEqual(observed, ["hidden-with-service-live", "waited-for-admitted-request"])
            self.assertIs(fixture.signal.state(), State.CLOSED)


if __name__ == "__main__":
    unittest.main()

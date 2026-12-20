"""Pure ownership tests plus display-backed Tk tests; not activated launcher."""
from contextlib import closing, contextmanager
from pathlib import Path
from queue import Queue
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event, Thread, current_thread
from time import monotonic, sleep
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from ordinary_shutdown_ui import OrdinaryShutdownDialog, OrdinaryShutdownSignal, OrdinaryShutdownState as State


@contextmanager
def synthetic_lease_owner():
    """A real, disposable SQLite lease owned outside the view thread."""
    with TemporaryDirectory() as name:
        lease = Path(name) / "synthetic.sqlite.service-lock"
        signals = Queue()
        received, pending, retained, release, completed = (Event() for _ in range(5))
        errors = []

        def service():
            try:
                signal = OrdinaryShutdownSignal()
                with closing(sqlite3.connect(lease)) as lock:
                    lock.execute("BEGIN IMMEDIATE")
                    signals.put(signal)
                    if not signal.wait_requested(timeout=6):
                        raise AssertionError("test never requested ordinary shutdown")
                    received.set()
                    if not pending.wait(6):
                        raise AssertionError("test never made retention observable")
                    signal.report(State.CUSTODY_RETAINED)
                    retained.set()
                    if not release.wait(6):
                        raise AssertionError("test did not release the originally accepted work")
                    lock.rollback()
                completed.set()
                signal.report(State.CLOSED)
            except Exception as error:
                errors.append(error)

        owner = Thread(target=service)
        owner.start()
        try:
            yield SimpleNamespace(signal=signals.get(timeout=4), lease=lease, owner=owner, received=received,
                                  pending=pending, retained=retained, release=release, completed=completed)
        finally:
            pending.set()
            release.set()
            owner.join(8)
        if owner.is_alive() or errors:
            raise AssertionError("synthetic lease owner did not finish") from (errors[0] if errors else None)


def assert_lease(test, path, *, busy):
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=0)) as probe:
        if busy:
            with test.assertRaises(sqlite3.OperationalError) as blocked:
                probe.execute("BEGIN IMMEDIATE")
            test.assertEqual(blocked.exception.sqlite_errorcode, sqlite3.SQLITE_BUSY)
        else:
            probe.execute("BEGIN IMMEDIATE")
            probe.rollback()


class OrdinaryShutdownSignalTests(unittest.TestCase):
    def test_one_request_and_only_owner_reports_terminal_state(self):
        signal = OrdinaryShutdownSignal()
        received = Queue()

        def gui_side():
            results = [signal.request(), signal.request()]
            try:
                signal.report(State.CLOSED)
            except RuntimeError:
                results.append("not owner")
            received.put(results)

        with self.assertRaises(RuntimeError):
            signal.report(State.CLOSED)
        with self.assertRaises(ValueError):
            signal.wait_requested(timeout=float("inf"))
        worker = Thread(target=gui_side)
        worker.start()
        worker.join(4)
        self.assertFalse(worker.is_alive())
        self.assertEqual(received.get_nowait(), [True, False, "not owner"])
        self.assertTrue(signal.wait_requested(timeout=0))
        self.assertIs(signal.state(), State.WAITING)
        signal.report(State.CUSTODY_RETAINED)
        self.assertFalse(signal.request())
        self.assertIs(signal.state(), State.CUSTODY_RETAINED)
        signal.report(State.NOT_CONFIRMED)
        self.assertIs(signal.state(), State.NOT_CONFIRMED)
        self.assertTrue(signal.report(State.CLOSED))
        self.assertFalse(signal.report(State.CUSTODY_RETAINED))
        self.assertFalse(signal.request())
        self.assertIs(signal.state(), State.CLOSED)

    def test_view_waits_for_real_sqlite_release_even_without_a_display(self):
        with synthetic_lease_owner() as fixture:
            parent = SimpleNamespace(after=Mock(return_value="pending-tk-timer"))
            callbacks = []
            view = OrdinaryShutdownDialog(parent, fixture.signal,
                                         lambda: callbacks.append(fixture.completed.is_set()))
            detail, window = Mock(), Mock()
            window.grab_current.return_value = window
            view._window, view._detail = window, detail
            self.assertTrue(fixture.signal.request())
            self.assertTrue(fixture.received.wait(4))
            view._poll()
            self.assertIn("不需要重新提交", detail.configure.call_args.kwargs["text"])
            parent.after.assert_called_once_with(100, view._poll)
            fixture.pending.set()
            self.assertTrue(fixture.retained.wait(4))
            view._poll()
            self.assertIn("仍保留工作区", detail.configure.call_args.kwargs["text"])
            window.destroy.assert_not_called()
            self.assertEqual(callbacks, [])
            assert_lease(self, fixture.lease, busy=True)
            fixture.release.set()
            fixture.owner.join(4)
            self.assertFalse(fixture.owner.is_alive())
            view._poll()
            view._poll()  # A stale callback after destruction cannot close again.
            window.destroy.assert_called_once_with()
            self.assertEqual(callbacks, [True])
            assert_lease(self, fixture.lease, busy=False)


class OrdinaryShutdownNativeTkTests(unittest.TestCase):
    def setUp(self):
        try:
            import tkinter as tk
        except ImportError:
            self.skipTest("native Tk not installed")
        self.tk = tk
        try:
            self.root = tk.Tk()
        except tk.TclError:
            self.skipTest("real Tk display unavailable")
        self.addCleanup(self.root.destroy)
        self.root.geometry("500x320")
        self.root.update()

    def pump(self, predicate):
        deadline = monotonic() + 4
        while monotonic() < deadline:
            self.root.update()
            if predicate():
                return
            sleep(0.012)
        self.fail("Tk did not display the expected synthetic lifecycle state")

    def test_retained_background_sqlite_owner_does_not_freeze_gui_or_repeat_close(self):
        with synthetic_lease_owner() as fixture:
            callbacks, ticks = [], []
            view = OrdinaryShutdownDialog(self.root, fixture.signal,
                                         lambda: callbacks.append((current_thread(), fixture.completed.is_set())))
            self.assertTrue(view.request_close())
            self.pump(lambda: view._window.winfo_viewable() and fixture.received.is_set())
            win = view._window
            self.assertIn("不需要重新提交", view._detail.cget("text"))
            self.assertIs(self.root.grab_current(), win)
            self.assertFalse(view.request_close())
            self.root.tk.call(win.protocol("WM_DELETE_WINDOW"))
            win.event_generate("<Escape>")
            self.assertTrue(win.winfo_exists())
            self.assertEqual(callbacks, [])
            self.root.after(0, ticks.append, "alive")
            fixture.pending.set()
            self.pump(lambda: ticks and "仍保留工作区" in view._detail.cget("text"))
            self.assertTrue(fixture.owner.is_alive())
            assert_lease(self, fixture.lease, busy=True)
            fixture.release.set()
            self.pump(lambda: bool(callbacks))
            self.assertEqual(callbacks, [(current_thread(), True)])
            self.assertFalse(win.winfo_exists())
            self.assertIsNone(self.root.grab_current())
            self.assertFalse(view.request_close())
            assert_lease(self, fixture.lease, busy=False)

    def test_existing_dialog_grab_prevents_any_shutdown_request(self):
        existing = self.tk.Toplevel(self.root)
        self.root.update()
        existing.grab_set()
        signal = OrdinaryShutdownSignal()
        view = OrdinaryShutdownDialog(self.root, signal, lambda: self.fail("extra exit"))
        self.assertFalse(view.request_close())
        self.assertIs(self.root.grab_current(), existing)
        self.assertIs(signal.state(), State.RUNNING)
        self.assertIsNone(view._window)
        existing.destroy()

    def test_lost_pending_window_does_not_call_teardown_or_leave_timer(self):
        signal = OrdinaryShutdownSignal()
        finished = []
        view = OrdinaryShutdownDialog(self.root, signal, lambda: finished.append(True))
        self.assertTrue(view.request_close())
        signal.report(State.NOT_CONFIRMED)
        self.pump(lambda: "不会强制关闭" in view._detail.cget("text"))
        token = view._timer
        self.assertIsNotNone(token)
        view._window.destroy()  # External view loss, not an exit receipt.
        self.root.update()
        self.assertNotIn(token, self.root.tk.splitlist(self.root.tk.call("after", "info")))
        self.assertIsNone(view._window)
        signal.report(State.CLOSED)
        self.root.update()
        self.assertEqual(finished, [])
        self.assertFalse(view.request_close())


if __name__ == "__main__":
    unittest.main()

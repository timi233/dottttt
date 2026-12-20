"""Fresh-workspace handoff against a disposable profile, real loopback and SQLite."""
from contextlib import closing, contextmanager
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory, gettempdir
from threading import Event, Thread, current_thread, enumerate as threads
from time import monotonic, sleep
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from assistant_desktop import AssistantAPI
from evidence.desktop.fresh_ordinary_shutdown_review import FreshOrdinaryShutdownReview
from evidence.desktop import test_windows_ordinary_fresh_storage as sibling
import mobile_windows_private_workspace as native
from ordinary_shutdown_ui import OrdinaryShutdownState as State
from server import Handler, ThreadingHTTPServer
import windows_launcher
import windows_ordinary_fresh_storage as storage


class FreshOrdinaryShutdownHandoff(unittest.TestCase):
    _portable_anchor = sibling.FreshOrdinaryLifetime._portable_anchor

    def setUp(self):
        on_windows = os.name == "nt"
        if on_windows and (os.environ.get("GITHUB_ACTIONS") != "true" or not os.environ.get("RUNNER_TEMP")
                           or Path(gettempdir()).resolve() != Path(os.environ["RUNNER_TEMP"]).resolve()):
            self.skipTest("native storage composition requires disposable Windows runner temp")
        tmp = Path(self.enterContext(TemporaryDirectory(prefix="ordinary-fresh-listener-"))).resolve(strict=True)
        self.assertEqual(tmp.parent, Path(gettempdir()).resolve(strict=True))
        self.profile = tmp / "profile"
        self.vendor, self.data = self.profile / "Dottttt", self.profile / "Dottttt" / "data"
        if on_windows:
            self.actual = native._NativeCreation()
            self.sid = self.actual.user_sid()
            self.actual.create_directory(str(self.profile), self.sid)
            self.enterContext(patch.object(native, "_known_local_data", return_value=str(self.profile)))
            self.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": str(self.profile)}))
        else:
            self.actual = sibling._PortableOperations()
            self.sid = sibling._SID
            self.profile.mkdir(mode=0o700)
            self.enterContext(patch.object(storage, "os", SimpleNamespace(name="nt", getpid=os.getpid)))
            self.enterContext(patch.object(storage, "_local_vendor", return_value=self.vendor))
            self.enterContext(patch.object(storage, "_local_shape"))
            self.enterContext(patch.object(storage, "_held_creation_parent", new=self._portable_anchor))
            self.enterContext(patch.object(storage, "_held_vendor", new=self._portable_anchor))
            self.addCleanup(lambda: self.assertEqual(self.actual.paths, {}))
        self.api = Mock(wraps=self.actual)
        self.enterContext(patch.object(storage, "_NativeCreation", return_value=self.api))
        self.opened, self.handles, self.watched, self.closed_watched = [], {}, {}, []
        connect = sqlite3.connect

        def capture_connect(path, *args, **kwargs):
            connection = connect(path, *args, **kwargs)
            if current_thread().name == "ordinary-shutdown-review":
                self.opened.append((Path(path), connection))
            return connection

        def capture_open(original):
            def open_path(path, *args, **kwargs):
                handle = original(path, *args, **kwargs)
                self.handles[handle] = Path(path)
                return handle
            return open_path

        def capture_close(handle):
            path = self.handles.pop(handle, None)
            if handle in self.watched:
                stopped = self._guarded_close_evidence()
                self.closed_watched.append((path, stopped, current_thread()))
            return self.actual.close(handle)

        for action in ("create_file", "open_app", "open_directory"):
            getattr(self.api, action).side_effect = capture_open(getattr(self.actual, action))
        self.api.close.side_effect = capture_close
        self.enterContext(patch.object(sqlite3, "connect", side_effect=capture_connect))

    def fixture_storage(self):
        # Fail before construction if either the fixed native KnownFolder
        # check or the portable stand-in resolves anything but this fixture.
        self.assertEqual(storage._local_vendor(), self.vendor)
        return storage._open_new_ordinary_storage(confirmed=True)

    @staticmethod
    def connection_closed(connection):
        try:
            _ = connection.in_transaction
        except sqlite3.ProgrammingError:
            return True
        return False

    def _guarded_close_evidence(self):
        return (all(self.connection_closed(connection) for _, connection in self.opened)
                and not self.reminders.is_alive() and not self.work.worker.is_alive()
                and self.review.signal.state() is not State.CLOSED
                and self.review.server.socket.fileno() >= 0)

    @contextmanager
    def accepted_creation_at_writer(self):
        entered, release = Event(), Event()
        original, errors, published = [], [], []
        expected = "已接收后退出的合成会话"
        path = "/api/assistant/threads"

        class PausedWriter:
            # Observe a normal request's first real response write. This holds
            # the writer by a test event, not by abusing a network peer.
            def __init__(self, delegate):
                self._delegate = delegate

            def write(self, data):
                if not entered.is_set():
                    entered.set()
                    if not release.wait(8):
                        raise AssertionError("synthetic response writer was not released")
                return self._delegate.write(data)

            def __getattr__(self, name):
                return getattr(self._delegate, name)

        def before_reply(handler, status):
            if handler.path == path and status == 200:
                handler.wfile = PausedWriter(handler.wfile)

        fixture = self.review = FreshOrdinaryShutdownReview(self.fixture_storage, before_reply=before_reply)

        def at_publish(staged, final):
            listener = fixture.bound_listener
            assert listener is not None and listener.socket is listener._listening_socket
            assert listener.socket.getsockname() == ("127.0.0.1", listener.server_port)
            assert fixture.signal is None and not self.data.exists()
            assert len(self.opened) == 5
            assert all(Path(staged) == p.parent and self.connection_closed(c) for p, c in self.opened)
            published.append((listener, current_thread()))
            self.actual.publish(staged, final)

        def request(port):
            try:
                original.append(AssistantAPI(port).request(path, {"title": expected}))
            except Exception as exc:
                errors.append(exc)

        self.api.publish.side_effect = at_publish
        before, client = set(threads()), None
        try:
            port = fixture.start()
            self.assertEqual(published, [(fixture.server, fixture.thread)])
            (self.reminders,) = tuple(t for t in threads() if t not in before
                                      and t.name == "fresh-shutdown-review-reminders")
            self.work = work = fixture.server.workbench
            api = fixture.server.assistant
            self.assertEqual([conn for _, conn in self.opened[5:]],
                             [work.owner, work.core._db, work.db, api.store._db, api.actions.db])
            self.assertTrue(all(p.parent == self.data for p, _ in self.opened[5:]))
            self.assertIsNone(api.model)
            self.assertTrue(self.reminders.is_alive() and work.worker.is_alive())
            selected = {self.data, self.data / native._APP, self.data / native._LEASE}
            self.watched = {h: name for h, name in self.handles.items() if name in selected}
            self.assertEqual(len(self.watched), 3)
            self.assertEqual(set(self.watched.values()), selected)
            client = Thread(target=request, args=(port,))
            client.start()
            self.assertTrue(entered.wait(4))
            yield fixture, release
        finally:
            release.set()
            fixture.request_close()
            if client is not None:
                client.join(8)
            fixture.thread.join(8)
        self.assertFalse(client.is_alive() or fixture.thread.is_alive())
        self.assertEqual(errors, [])
        (receipt,) = original
        self.assertEqual(receipt["title"], expected)
        self.assertIs(fixture.signal.state(), State.CLOSED)
        self.assertEqual(fixture.server.socket.fileno(), -1)
        self.assertEqual(self.closed_watched,
                         [(name, True, fixture.thread) for name in
                          (self.data / native._APP, self.data / native._LEASE, self.data)])
        self.assertEqual(self.handles, {})
        with closing(sqlite3.connect((self.data / native._APP).as_uri() + "?mode=ro", uri=True)) as check:
            self.assertEqual(check.execute("SELECT id,title FROM assistant_threads").fetchall(),
                             [(receipt["id"], expected)])
        with closing(sqlite3.connect((self.data / native._LEASE).as_uri() + "?mode=rw",
                                     uri=True, isolation_level=None, timeout=0)) as rival:
            rival.execute("BEGIN IMMEDIATE")
            rival.rollback()

    def assert_pending_writer(self, fixture, release):
        self.assertIs(fixture.signal.state(), State.CUSTODY_RETAINED)
        self.assertTrue(fixture.thread.is_alive() and not release.is_set())
        self.assertTrue(self.reminders.is_alive() and self.work.worker.is_alive())
        self.assertEqual(self.closed_watched, [])
        self.assertTrue(all(self.handles.get(handle) == path for handle, path in self.watched.items()))
        with closing(sqlite3.connect((self.data / native._LEASE).as_uri() + "?mode=rw",
                                     uri=True, isolation_level=None, timeout=0)) as rival:
            with self.assertRaises(sqlite3.OperationalError) as occupied:
                rival.execute("BEGIN IMMEDIATE")
            self.assertEqual(occupied.exception.sqlite_errorcode, sqlite3.SQLITE_BUSY)

    def test_exact_fresh_owner_never_reports_closed_while_one_response_writer_is_pending(self):
        with self.accepted_creation_at_writer() as (fixture, release):
            fixture.request_close()
            fixture.request_close()
            deadline = monotonic() + 4
            while fixture.signal.state() is State.WAITING and monotonic() < deadline:
                sleep(.01)
            self.assert_pending_writer(fixture, release)

    def test_occupied_listener_refuses_before_creating_vendor_or_sqlite(self):
        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as already:
            fixture = FreshOrdinaryShutdownReview(self.fixture_storage, port=already.server_port)
            try:
                with self.assertRaisesRegex(RuntimeError, "did not start"):
                    fixture.start()
            finally:
                fixture.request_close()
                fixture.thread.join(8)
            self.assertFalse(fixture.thread.is_alive())
            self.assertIsNone(fixture.bound_listener)
            self.assertEqual(already.socket.getsockname(), ("127.0.0.1", already.server_port))
            self.assertFalse(self.vendor.exists())
            self.api.create_directory.assert_not_called()
            self.assertEqual(self.opened, [])

    def test_existing_legacy_database_is_not_adopted_by_the_new_listener(self):
        self.actual.create_directory(str(self.vendor), self.sid)
        self.actual.create_directory(str(self.data), self.sid)
        original = self.data / native._APP
        prior = b"disposable legacy entry must not be opened"
        original.write_bytes(prior)
        fixture = FreshOrdinaryShutdownReview(self.fixture_storage)
        try:
            with self.assertRaisesRegex(RuntimeError, "did not start"):
                fixture.start()
        finally:
            fixture.request_close()
            fixture.thread.join(8)
        self.assertFalse(fixture.thread.is_alive())
        self.assertIsNotNone(fixture.bound_listener)
        self.assertEqual(fixture.bound_listener.socket.fileno(), -1)
        self.assertIsNone(fixture.signal)
        self.assertEqual(self.opened, [])
        self.api.open_app.assert_not_called()
        self.api.publish.assert_not_called()
        self.assertEqual(list(self.data.iterdir()), [original])
        self.assertEqual(original.read_bytes(), prior)

    def test_native_tk_explicit_exit_keeps_fresh_storage_until_the_writer_releases(self):
        try:
            import tkinter as tk
        except ImportError:
            self.skipTest("native Tk unavailable")
        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest("native Tk display unavailable")
        errors, observed = [], []
        with self.accepted_creation_at_writer() as (fixture, release):
            expires = monotonic() + 5

            def check_waiting():
                try:
                    self.assertLess(monotonic(), expires)
                    if fixture.signal.state() is State.WAITING:
                        root.after(20, check_waiting)
                        return
                    self.assert_pending_writer(fixture, release)
                    (dialog,) = [w for w in root.winfo_children()
                                 if isinstance(w, tk.Toplevel) and w.title() == "退出本机服务"]
                    labels = [label.cget("text") for frame in dialog.winfo_children()
                              for label in frame.winfo_children() if label.winfo_class() == "TLabel"]
                    if "还有操作没结束，本机服务仍保留工作区。请保持这个窗口打开。" not in labels:
                        root.after(20, check_waiting)
                        return
                    observed.append("retained")
                    release.set()
                except Exception as exc:
                    errors.append(exc)
                    root.quit()

            def explicit_exit():
                try:
                    menu = root.nametowidget(root.cget("menu"))
                    (cascade,) = [i for i in range(menu.index("end") + 1)
                                  if menu.type(i) == "cascade" and menu.entrycget(i, "label") == "本机服务"]
                    service = root.nametowidget(menu.entrycget(cascade, "menu"))
                    (exit_command,) = [i for i in range(service.index("end") + 1)
                                       if service.type(i) == "command"
                                       and service.entrycget(i, "label") == "退出本机服务"]
                    service.invoke(exit_command)
                    service.invoke(exit_command)
                    root.after(20, check_waiting)
                except Exception as exc:
                    errors.append(exc)
                    root.quit()

            def deadline_hit():
                errors.append(AssertionError("fresh native GUI fixture did not exit"))
                release.set()
                root.quit()

            root.after(0, explicit_exit)
            root.after(6500, deadline_hit)
            windows_launcher.run_gui(fixture.server.server_port, root=root, _ordinary_shutdown=fixture.signal)
            if errors:
                raise errors[0]
            self.assertEqual(observed, ["retained"])
            self.assertIs(fixture.signal.state(), State.CLOSED)

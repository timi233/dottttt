"""Fresh-workspace handoff against a disposable profile, real loopback and SQLite."""
from contextlib import closing, contextmanager, suppress
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory, gettempdir
from threading import Event, Thread, current_thread, enumerate as threads
import threading
from time import monotonic, sleep
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from weakref import ref

from assistant_desktop import AssistantAPI
from evidence.desktop.fresh_ordinary_shutdown_review import FreshOrdinaryShutdownReview
from evidence.desktop import test_windows_ordinary_fresh_storage as sibling
import mobile_windows_private_workspace as native
from ordinary_shutdown_ui import OrdinaryShutdownState as State
from server import AssistantStore, Handler, ThreadingHTTPServer, Workbench
import windows_launcher
import windows_ordinary_fresh_storage as storage
import windows_ordinary_owned_runtime as runtime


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
            if current_thread().name == "owned-fresh-ordinary-runtime":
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

    def fixture_storage(self, *, _owner_retired=None):
        # Fail before construction if either the fixed native KnownFolder
        # check or the portable stand-in resolves anything but this fixture.
        self.assertEqual(storage._local_vendor(), self.vendor)
        return storage._open_new_ordinary_storage(confirmed=True, _owner_retired=_owner_retired)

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
                                      and t.name == "owned-fresh-ordinary-reminders")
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

    def test_published_helpers_first_scheduled_after_close_stay_owned_until_writer_releases(self):
        # The listener may already accept and commit a request before either
        # helper gets CPU to inspect RUNNING. Control that ordering, not the
        # actual request drain, shutdown receipt, SQLite lease or 4/8s budgets.
        names = ("local-assistant", "owned-fresh-ordinary-reminders")
        checking = {name: Event() for name in names}
        checked = {name: Event() for name in names}
        resume = Event()
        state = runtime.OrdinaryShutdownSignal.state

        def delayed_state(signal):
            name = current_thread().name
            if name not in checking:
                return state(signal)
            checking[name].set()
            if not resume.wait(8):
                raise AssertionError("delayed helper was not released")
            result = state(signal)
            checked[name].set()
            return result

        with (patch.object(runtime.OrdinaryShutdownSignal, "state", delayed_state),
              patch.object(Workbench, "_run") as work,
              patch.object(runtime.WindowsFreshOrdinaryRuntime, "_run_reminders") as tick):
            with self.accepted_creation_at_writer() as (fixture, release):
                try:
                    self.assertTrue(all(event.wait(4) for event in checking.values()))
                    self.assertTrue(fixture.request_close())
                    self.assertFalse(fixture.request_close())
                    deadline = monotonic() + 4
                    while fixture.signal.state() is State.WAITING and monotonic() < deadline:
                        sleep(.01)
                    self.assertIs(fixture.signal.state(), State.CUSTODY_RETAINED)
                    resume.set()
                    self.assertTrue(all(event.wait(4) for event in checked.values()))
                    # Give a buggy target the chance to return, without ever
                    # releasing the admitted response or joining indefinitely.
                    self.reminders.join(.1)
                    self.work.worker.join(.1)
                    self.assert_pending_writer(fixture, release)
                finally:
                    resume.set()
            work.assert_not_called()
            tick.assert_not_called()

    def test_observation_does_not_request_close_or_claim_a_pending_writer_exited(self):
        with self.accepted_creation_at_writer() as (fixture, release):
            owner = fixture._runtime
            self.assertFalse(owner.closed_and_stopped())
            self.assertIs(fixture.signal.state(), State.RUNNING)
            self.assertTrue(fixture.request_close())
            deadline = monotonic() + 4
            while fixture.signal.state() is State.WAITING and monotonic() < deadline:
                sleep(.01)
            self.assertFalse(owner.closed_and_stopped())
            self.assert_pending_writer(fixture, release)
        self.assertTrue(owner.closed_and_stopped())
        self.assertTrue(owner.closed_and_stopped())  # observation, not consumable ownership

    def test_clean_receipt_without_actual_owner_thread_exit_is_not_terminal(self):
        fixture = FreshOrdinaryShutdownReview(self.fixture_storage)
        owner = fixture._runtime
        self.assertFalse(owner.closed_and_stopped())  # never-started thread is not success
        cleanup_finished, allow_exit = Event(), Event()
        run = Thread.run

        def suspend_after_target(thread):
            run(thread)
            if thread is fixture.thread:
                cleanup_finished.set()
                allow_exit.wait(8)

        with patch.object(Thread, "run", suspend_after_target):
            try:
                fixture.start()
                self.assertTrue(fixture.request_close())
                self.assertTrue(cleanup_finished.wait(5))
                self.assertIs(fixture.signal.state(), State.CLOSED)
                self.assertTrue(fixture.thread.is_alive())
                self.assertFalse(owner.closed_and_stopped())
            finally:
                allow_exit.set()
                fixture.request_close()
                fixture.thread.join(8)
        self.assertTrue(owner.closed_and_stopped())

    def test_owner_failure_after_closed_receipt_is_not_clean_exit(self):
        report = runtime.OrdinaryShutdownSignal.report
        def fail_after_report(signal, state):
            result = report(signal, state)
            if state is State.CLOSED:
                raise OSError("synthetic failure after reporting closed")
            return result

        with patch.object(threading, "excepthook") as fault, \
             patch.object(runtime.OrdinaryShutdownSignal, "report", fail_after_report):
            fixture = FreshOrdinaryShutdownReview(self.fixture_storage)
            try:
                fixture.start()
            finally:
                fixture.request_close()
                fixture.thread.join(8)
        self.assertFalse(fixture.thread.is_alive())
        fault.assert_called_once()
        self.assertIs(fault.call_args.args[0].exc_type, OSError)
        self.assertIs(fixture.signal.state(), State.CLOSED)
        self.assertFalse(fixture._runtime.closed_and_stopped())

    def test_close_before_ready_reports_no_service_and_does_not_admit_a_worker(self):
        entered, continue_startup = Event(), Event()
        workers, replies = [], []

        @contextmanager
        def staged_scope(*, _owner_retired):
            with self.fixture_storage(_owner_retired=_owner_retired) as stores:
                workers.append(stores[0].worker)
                entered.set()
                if not continue_startup.wait(5):
                    raise AssertionError("synthetic startup was not released")
                yield stores

        fixture = FreshOrdinaryShutdownReview(staged_scope)

        def start():
            try:
                replies.append(fixture.start())
            except RuntimeError as exc:
                replies.append(str(exc))

        controller = Thread(target=start)
        controller.start()
        try:
            self.assertTrue(entered.wait(4))
            self.assertTrue(self.data.is_dir())
            self.assertIsNone(fixture.signal)
            self.assertTrue(fixture.request_close())
            self.assertFalse(fixture.request_close())
            self.assertIsNone(fixture.signal)
            self.assertEqual(replies, [])
        finally:
            continue_startup.set()
            controller.join(8)
            if fixture.thread.ident is not None:
                fixture.thread.join(8)
        self.assertFalse(controller.is_alive() or fixture.thread.is_alive())
        self.assertEqual(replies, ["the fresh ordinary service did not become ready"])
        self.assertIsNone(fixture.signal)
        self.assertEqual(fixture.bound_listener.socket.fileno(), -1)
        (worker,) = workers
        self.assertIsNone(worker.ident)
        self.assertEqual(len(self.opened), 10)
        self.assertTrue(all(self.connection_closed(connection) for _, connection in self.opened))
        self.assertEqual(self.handles, {})

    def _retire_at_completed_header(self, *, after_move):
        # Pause on each side of the one no-replace move, before first live SQL.
        # Observe the actual files/SQLite/listener; only block an observation.
        entered, release = Event(), Event()
        snapshot, attempts = [], []
        complete = storage._complete_primary
        fixture = FreshOrdinaryShutdownReview(self.fixture_storage)

        def files(folder):
            info = folder.stat()
            pair = []
            for name in (native._APP, native._LEASE):
                path = folder / name
                entry = path.stat()
                pair.append((name, entry.st_dev, entry.st_ino, path.read_bytes()))
            return (info.st_dev, info.st_ino), tuple(pair)

        def observe_header(api, path, expect):
            complete(api, path, expect)
            if (path.parent == self.data) == after_move:
                snapshot.append((path.parent, files(path.parent)))
                entered.set()
                if not release.wait(8):
                    raise AssertionError("test checkpoint did not resume")

        def start():
            try:
                attempts.append(fixture.start())
            except RuntimeError as exc:
                attempts.append(str(exc))

        with patch.object(storage, "_complete_primary", observe_header):
            controller = Thread(target=start)
            controller.start()
            try:
                self.assertTrue(entered.wait(5))
                self.assertEqual(len(self.opened), 5)
                self.assertTrue(all(self.connection_closed(c) for _, c in self.opened))
                listener = fixture.bound_listener.socket
                self.assertEqual(listener.getsockname(), ("127.0.0.1", fixture.bound_listener.server_port))
                self.assertIsNone(fixture.signal)
                self.assertTrue(fixture.request_close())
                self.assertFalse(fixture.request_close())
            finally:
                release.set()
                controller.join(8)
                if fixture.thread.ident is not None:
                    fixture.thread.join(8)
        self.assertFalse(controller.is_alive() or fixture.thread.is_alive())
        self.assertEqual(attempts, ["the fresh ordinary service did not become ready"])
        self.assertIsNone(fixture.signal)
        self.assertFalse(fixture._runtime.closed_and_stopped())
        self.assertEqual(listener.fileno(), -1)
        self.assertEqual(self.handles, {})
        self.assertEqual(self.api.publish.call_count, int(after_move))
        self.assertEqual(len(self.opened), 5, "retirement must not reopen the published SQLite pair")
        self.assertTrue(all(self.connection_closed(c) for _, c in self.opened))
        (folder, original), = snapshot
        self.assertEqual(set(self.vendor.iterdir()), {folder})
        self.assertEqual(self.data.exists(), after_move)
        self.assertEqual(files(folder), original)
        self.assertEqual({p.name for p in folder.iterdir()}, {native._APP, native._LEASE})

    def test_retire_before_publish_keeps_staged_pair_off_conventional_path(self):
        self._retire_at_completed_header(after_move=False)

    def test_retire_after_publish_keeps_exact_pair_without_starting_live_sqlite(self):
        self._retire_at_completed_header(after_move=True)

    def _race_background_start(self, paused_name, *, retire):
        in_start, continue_start, close_done = Event(), Event(), Event()
        started, did_work, reply, closed = [], [], [], []
        fixture = FreshOrdinaryShutdownReview(self.fixture_storage)
        start_thread = Thread.start
        run_work, tick = Workbench._run, AssistantStore.tick

        def pause_start(thread):
            if current_thread() is fixture.thread and thread.name == paused_name:
                # The real target thread exists before its caller may publish.
                # Close must remain nonblocking even if that start hasn't returned.
                start_thread(thread)
                started.append(thread)
                in_start.set()
                if not continue_start.wait(8):
                    raise AssertionError("synthetic Thread.start was not released")
                if not retire:
                    raise RuntimeError("synthetic Thread.start failed after spawn")
            else:
                start_thread(thread)
                if current_thread() is fixture.thread:
                    started.append(thread)

        def observe_work(work):
            did_work.append("work")
            return run_work(work)

        def observe_tick(store, *args, **kwargs):
            did_work.append("tick")
            return tick(store, *args, **kwargs)

        def start():
            try:
                reply.append(fixture.start())
            except RuntimeError as exc:
                reply.append(str(exc))

        def close():
            closed.extend((fixture.request_close(), fixture.request_close()))
            close_done.set()

        opener, closer = Thread(target=start), Thread(target=close)
        with patch.object(Thread, "start", new=pause_start), \
                patch.object(Workbench, "_run", new=observe_work), \
                patch.object(AssistantStore, "tick", new=observe_tick):
            opener.start()
            try:
                self.assertTrue(in_start.wait(4))
                self.assertTrue(self.data.is_dir())  # Publication of files is not service readiness.
                self.assertIsNone(fixture.signal)
                self.assertEqual(reply, [])
                with closing(sqlite3.connect((self.data / native._LEASE).as_uri() + "?mode=rw",
                                             uri=True, isolation_level=None, timeout=0)) as rival:
                    with self.assertRaises(sqlite3.OperationalError) as occupied:
                        rival.execute("BEGIN IMMEDIATE")
                    self.assertEqual(occupied.exception.sqlite_errorcode, sqlite3.SQLITE_BUSY)
                if retire:
                    closer.start()
                    self.assertTrue(close_done.wait(1), "close waited on background Thread.start")
                    self.assertEqual(closed, [True, False])
                    self.assertEqual(reply, [], "start claimed readiness before guarded unwind")
            finally:
                continue_start.set()
                opener.join(8)
                if closer.ident is not None:
                    closer.join(8)
                if fixture.signal is not None:
                    fixture.request_close()
                fixture.thread.join(8)
        self.assertFalse(opener.is_alive() or closer.is_alive() or fixture.thread.is_alive())
        self.assertEqual(reply, ["the fresh ordinary service did not become ready"])
        self.assertIsNone(fixture.signal)
        self.assertEqual(fixture.bound_listener.socket.fileno(), -1)
        self.assertFalse(any(thread.is_alive() for thread in started))
        expected = ["local-assistant"]
        if paused_name == "owned-fresh-ordinary-reminders":
            expected.append(paused_name)
        self.assertEqual([thread.name for thread in started], expected)
        self.assertEqual(did_work, [], "unpublished startup entered a background storage path")
        self.assertEqual(len(self.opened), 10)
        self.assertTrue(all(self.connection_closed(connection) for _, connection in self.opened))
        self.assertEqual(self.handles, {})
        with closing(sqlite3.connect((self.data / native._LEASE).as_uri() + "?mode=rw",
                                     uri=True, isolation_level=None, timeout=0)) as rival:
            rival.execute("BEGIN IMMEDIATE")
            rival.rollback()

    def test_close_during_worker_start_never_admits_work_or_starts_scheduler(self):
        self._race_background_start("local-assistant", retire=True)

    def test_close_during_reminder_start_never_admits_work_or_reminders(self):
        self._race_background_start("owned-fresh-ordinary-reminders", retire=True)

    def test_start_failure_after_reminder_spawn_never_admits_work_or_reminders(self):
        self._race_background_start("owned-fresh-ordinary-reminders", retire=False)

    def test_provider_close_fault_does_not_publish_closed(self):
        finished = []

        @contextmanager
        def uncertain_close(*, _owner_retired):
            with self.fixture_storage(_owner_retired=_owner_retired) as stores:
                yield stores
            finished.append(current_thread())
            raise OSError("synthetic protected-scope close receipt failure")

        fixture = FreshOrdinaryShutdownReview(uncertain_close)
        try:
            fixture.start()
        finally:
            fixture.request_close()
            fixture.thread.join(8)
        self.assertFalse(fixture.thread.is_alive())
        self.assertEqual(finished, [fixture.thread])
        self.assertIs(fixture.signal.state(), State.NOT_CONFIRMED)
        self.assertFalse(fixture._runtime.closed_and_stopped())
        self.assertEqual(fixture.bound_listener.socket.fileno(), -1)
        self.assertTrue(all(self.connection_closed(connection) for _, connection in self.opened))
        self.assertEqual(self.handles, {})

    def test_runtime_requires_literal_windows_opt_in_and_has_no_database_argument(self):
        with patch.object(runtime, "_FreshOrdinaryListener", side_effect=AssertionError("must not bind")):
            for value in (False, None, 1, "yes"):
                with self.assertRaises(ValueError):
                    runtime.WindowsFreshOrdinaryRuntime(confirmed=value)
            if os.name != "nt":
                with self.assertRaises(ValueError):
                    runtime.WindowsFreshOrdinaryRuntime(confirmed=True)
            with self.assertRaises(TypeError):
                runtime.WindowsFreshOrdinaryRuntime(confirmed=True, db=self.data)

    def test_occupied_listener_refuses_before_creating_vendor_or_sqlite(self):
        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as already:
            fixture = FreshOrdinaryShutdownReview(self.fixture_storage, port=already.server_port)
            try:
                with self.assertRaisesRegex(RuntimeError, "did not become ready"):
                    fixture.start()
            finally:
                fixture.request_close()
                fixture.thread.join(8)
            self.assertFalse(fixture.thread.is_alive())
            self.assertIsNone(fixture.bound_listener)
            self.assertFalse(fixture._runtime.closed_and_stopped())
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
            with self.assertRaisesRegex(RuntimeError, "did not become ready"):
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
        released = self._exercise_native_tk_explicit_exit()
        self.assertIsNone(released(), "the destroyed Tk root must be released on its owner thread")

    def _exercise_native_tk_explicit_exit(self):
        try:
            import tkinter as tk
        except ImportError:
            self.skipTest("native Tk unavailable")
        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest("native Tk display unavailable")
        released = ref(root)
        try:
            errors, observed = [], []
            with self.accepted_creation_at_writer() as (fixture, release):
                expires = monotonic() + 5

                # Pass the retry explicitly to Tk. A closure referring to its
                # own name would retain root until cyclic GC on an arbitrary
                # thread, even after run_gui destroys the Tcl widgets.
                def check_waiting(retry):
                    try:
                        self.assertLess(monotonic(), expires)
                        if fixture.signal.state() is State.WAITING:
                            root.after(20, retry, retry)
                            return
                        self.assert_pending_writer(fixture, release)
                        (dialog,) = [w for w in root.winfo_children()
                                     if isinstance(w, tk.Toplevel) and w.title() == "退出本机服务"]
                        labels = [label.cget("text") for frame in dialog.winfo_children()
                                  for label in frame.winfo_children() if label.winfo_class() == "TLabel"]
                        if "还有操作没结束，本机服务仍保留工作区。请保持这个窗口打开。" not in labels:
                            root.after(20, retry, retry)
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
                        root.after(20, check_waiting, check_waiting)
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
        finally:
            # run_gui already destroys the root if it starts; a failed
            # fixture setup must also dispose of it on this Tk thread.
            with suppress(tk.TclError):
                root.destroy()
        return released

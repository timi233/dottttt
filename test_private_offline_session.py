"""Bounded internal command tests on real, isolated SQLite owner threads."""
from contextlib import closing, contextmanager
import dis
import os
from pathlib import Path
from queue import Queue
import socket
import sqlite3
import ssl
import sys
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread, current_thread
from time import monotonic, monotonic_ns, sleep
import unittest
from unittest.mock import patch

import mobile_windows_private_workspace as creation
import private_offline_session as m
import server
import test_mobile_windows_owned_sqlite_scope as storage
import test_windows_private_first_open_storage as first
import test_windows_private_workspace_creation as provision


# Only frozen test-code labels, never a traceback, SQL text or runtime locals.
# The owner may have moved on by the time the already-failed assertion samples it.
_RUN_CODE = m._PrivateOfflineSession._run.__code__
_WB_SCHEMA = m.Workbench._initialize_schema.__code__
_OWNER_STAGES = {cls.__init__.__code__: label for cls, label in (
    (m.Workbench, "workbench constructor"), (server.Inbox, "inbox constructor"),
    (m.AssistantStore, "assistant constructor"))}
_OWNER_STAGES.update({
    _WB_SCHEMA: "workbench schema", server.Inbox._initialize_schema.__code__: "inbox schema",
    m.AssistantStore._initialize_schema.__code__: "assistant schema",
    m.Workbench.close.__code__: "workbench close", m.AssistantStore.close.__code__: "assistant close",
})


def _statement_labels():
    # Match only constant SQL in this reviewed function's bytecode. No source
    # or statement/arguments from the running database are ever read or logged.
    # Older Python or an unmapped CALL line simply falls back to "workbench schema".
    result = {}
    for ins in dis.get_instructions(_WB_SCHEMA):
        pos = getattr(ins, "positions", None)
        if ins.opname != "LOAD_CONST" or type(ins.argval) is not str or not pos:
            continue
        sql = ins.argval.lstrip()
        for prefix, label in (
                ("PRAGMA foreign_keys=ON", "foreign-key setup"),
                ("SELECT MAX(rowid)", "batch watermark"),
                ("CREATE TABLE IF NOT EXISTS ", "table creation"),
                ("CREATE INDEX IF NOT EXISTS ", "index creation"),
                ("CREATE TRIGGER IF NOT EXISTS ", "trigger creation"),
                ("UPDATE workbench_tasks ", "interrupted-task update")):
            if sql.startswith(prefix) and pos.lineno is not None:
                result[pos.lineno] = "workbench schema / " + label
                break
    # Use a fixed source-site ordinal, never the runtime SQL or its arguments.
    for ordinal, line in enumerate(sorted(line for line, value in result.items()
                                          if value == "workbench schema / table creation"), 1):
        result[line] += " #" + str(ordinal)
    return result


_WB_STATEMENTS = _statement_labels()


def _native_owner_sample(session):
    unavailable = "owner sample unavailable"
    if type(session) is not m._PrivateOfflineSession:
        return unavailable
    worker = session._thread
    if type(worker) is not Thread or not worker.is_alive() or worker.ident is None:
        return unavailable
    frame = None
    try:
        # _current_frames has no per-worker API. Drop its temporary map at
        # once; only follow the exact, still-live owned thread. No f_locals.
        frame = sys._current_frames().get(worker.ident)
        label = None
        for _ in range(48):
            if frame is None:
                break
            code = frame.f_code
            if code is _RUN_CODE:
                return (label or "owner transition") if worker.is_alive() else unavailable
            if label is None:
                label = _OWNER_STAGES.get(code)
                if code is _WB_SCHEMA:
                    label = _WB_STATEMENTS.get(frame.f_lineno, label)
            frame = frame.f_back
        return unavailable
    except Exception:
        return unavailable
    finally:
        del frame


@contextmanager
def _workbench_schema_span():
    """Test-only phase timestamps. No hooks on SQLite, files, or product deadlines."""
    origin = monotonic_ns()
    spans, lock = {}, Lock()
    original = m.Workbench._initialize_schema

    def timed(work):
        owner = current_thread()
        with lock:
            spans[owner] = (monotonic_ns(), None)
        try:
            return original(work)
        finally:
            with lock:
                spans[owner] = (spans[owner][0], monotonic_ns())

    def detail(session):
        sample = _native_owner_sample(session)
        with lock:
            span = spans.get(session._thread)
            at = monotonic_ns()
        if span is None:
            return sample + "; owned Workbench schema entry not observed"
        enter, leave = span
        # Wall time, including OS scheduling. Neither a lock identity nor
        # the amount of time spent at the source line sampled after expiry.
        ms = 1_000_000
        return (f"{sample}; before owned Workbench schema={(enter-origin)//ms}ms; "
                f"within owned schema={((at if leave is None else leave)-enter)//ms}ms; "
                + ("exit not observed" if leave is None else "exit observed"))

    with patch.object(m.Workbench, "_initialize_schema", timed):
        yield detail


def _wait(call, timeout=6):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        value = call()
        if value:
            return value
        sleep(.005)
    raise AssertionError("no exact owner receipt within fixture deadline")


def _assistant_close_fault(close, observe):
    def finish(store):
        try:
            observe(store)
        finally:
            # A failed observation is not an excuse to leave SQLite open.
            close(store)
        raise RuntimeError("synthetic post-close unwind")

    return finish


class _Cases:
    def _deny_outside(self):
        for target, name in ((socket, "socket"), (socket, "getaddrinfo"), (socket, "create_connection"),
                             (ssl, "SSLContext"), (server, "ask_model"), (server, "serve"),
                             (server, "ThreadingHTTPServer"), (server, "MarkdownActions")):
            self.enterContext(patch.object(target, name, side_effect=AssertionError("outside lane")))

    def _retire(self, session):
        session.close()
        _wait(lambda: session.status() in
              (m.SessionState.CLOSED, m.SessionState.UNAVAILABLE, m.SessionState.UNCERTAIN))
        session._thread.join(2)
        self.assertFalse(session._thread.is_alive())

    def _start(self, *, stage=None):
        session = self._new_session()
        self.addCleanup(self._retire, session)
        observed = _wait(lambda: session.status() if session.status() is not m.SessionState.STARTING else None)
        detail = stage(session) if observed is not m.SessionState.READY and stage is not None else None
        self.assertIs(observed, m.SessionState.READY, detail)
        self.assertIsNot(session._thread, current_thread())
        return session

    def _command(self, session, issued, expected):
        self.assertIs(type(issued), m.Ticket)
        result = _wait(lambda: session.poll(issued))
        self.assertIs(result.ticket, issued)
        self.assertIs(result.outcome, expected)
        self.assertIsNone(session.poll(issued))
        return result.value

    def _round_trip(self, *, stage=None):
        session = self._start(stage=stage)
        first = self._command(session, session.create_conversation("同名"), m.ReplyOutcome.CREATED)
        other = self._command(session, session.create_conversation("同名"), m.ReplyOutcome.CREATED)
        self.assertNotEqual(first.id, other.id)
        raw = "  前后空格\r\n    内容\t  "
        seen = self._command(session, session.save_message(first.id, raw), m.ReplyOutcome.SAVED)
        self.assertEqual((seen.conversation_id, seen.text), (first.id, raw))
        recap = self._command(session, session.read_conversation(first.id), m.ReplyOutcome.READ)
        self.assertEqual((recap.id, recap.title, recap.messages), (first.id, first.title, (seen,)))
        recap = self._command(session, session.read_conversation(other.id), m.ReplyOutcome.READ)
        self.assertEqual(recap.messages, ())
        self.assertIsNone(self._command(session, session.read_conversation("f" * 32), m.ReplyOutcome.REJECTED))
        self.assertIsNone(self._command(session, session.save_message("f" * 32, raw), m.ReplyOutcome.REJECTED))
        self.assertNotIn(raw.strip(), repr(seen))
        self._retire(session)
        self.assertIs(session.status(), m.SessionState.CLOSED)
        self.assertIsNone(session.save_message(first.id, "禁止重发"))
        return first, seen


class CommandContract(unittest.TestCase):
    def test_sampler_does_not_attribute_a_different_live_worker(self):
        release = Event()
        other = Thread(target=release.wait, daemon=True)
        session = object.__new__(m._PrivateOfflineSession)
        session._thread = other
        other.start()
        try:
            self.assertEqual(_native_owner_sample(session), "owner sample unavailable")
        finally:
            release.set()
            other.join(2)
        self.assertFalse(other.is_alive())

    def test_literal_opt_in_and_fixed_target_only(self):
        with patch.object(m, "_PrivateOfflineSession", side_effect=AssertionError("started")):
            for token in (False, None, 1, "created_local_only"):
                with self.assertRaises(ValueError):
                    m.start_private_offline(confirmed=token)
            with self.assertRaises(TypeError):
                m.start_private_offline(confirmed=True, path=Path("untrusted"))
            if os.name != "nt":
                with self.assertRaises(ValueError):
                    m.start_private_offline(confirmed=True)

    def test_payload_validation_preserves_exact_text_and_rejects_wrong_boundary(self):
        raw = "\t 前后\r\n "
        self.assertIs(m._text(raw), raw)
        for value in ("", " \n", "a\0b", "\ud800", "汉" * 2731, b"bytes"):
            with self.assertRaises(ValueError):
                m._text(value)
        for value in ("a\nb", "x\u2028y", "a" * 161):
            with self.assertRaises(ValueError):
                m._text(value, title=True)
        for value in ("../../db", "A" * 32, Path("anything")):
            with self.assertRaises(ValueError):
                m._id(value)


@unittest.skipUnless(os.name == "posix", "portable no-socket owner/storage fixture")
class PortableCommands(_Cases, unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(TemporaryDirectory(prefix="private-cmd-"))).resolve()
        self.slot = home / creation._SLOT
        self.app = self.slot / creation._APP
        self.lease = self.slot / creation._LEASE
        self.events = []
        self.before_scope = self.during_review = lambda: None
        ordinary = home / "data"
        ordinary.mkdir()
        old = ordinary / creation._APP
        old.write_bytes(b"regular profile is not read or written")
        self.addCleanup(lambda: self.assertEqual(old.read_bytes(), b"regular profile is not read or written"))
        self.enterContext(patch.object(m, "_new_private_workspace_owner", self._posix_scope))
        self._deny_outside()

    @contextmanager
    def _posix_scope(self, *, confirmed):
        self.assertIs(confirmed, True)
        self.before_scope()
        self.slot.mkdir(mode=0o700)
        for file in (self.app, self.lease):
            with file.open("xb"):
                pass
        with storage._anchors(self.slot) as (_, review):
            creation._initialize_pair(self.app, self.lease, review)
            owner = current_thread()

            def current():
                self.assertIs(current_thread(), owner)
                self.during_review()
                review()

            claim = creation._PrivateWorkspaceFirstOpen(self.app, review, current)
            self.events.append("pinned")
            try:
                yield claim
            finally:
                claim.retire()
                with closing(sqlite3.connect(self.lease.as_uri() + "?mode=rw", uri=True, timeout=0)) as lease:
                    lease.execute("BEGIN IMMEDIATE")
                    lease.rollback()
                self.events.append("released")

    def _new_session(self):
        # Only Windows discovery/creation is replaced. Same actual worker,
        # Workbench lease, AssistantStore SQLite and command lifecycle.
        return m._PrivateOfflineSession(confirmed=True)

    def _check_sample_during_schema(self, cls, attr, expected):
        original = cls._initialize_schema
        entered, release = Event(), Event()

        def held(owner):
            db = getattr(owner, attr)
            def trace(_statement):
                if not entered.is_set():
                    entered.set()
                    release.wait(5)
            db.set_trace_callback(trace)
            try:
                return original(owner)
            finally:
                db.set_trace_callback(None)

        # Positive controls block a reviewed real SQLite schema operation on
        # the actual owner (synthetic disposable directory), without touching
        # the native case's time budget or installing a hook in that case.
        with patch.object(cls, "_initialize_schema", held):
            session = self._new_session()
            self.addCleanup(self._retire, session)
            try:
                self.assertTrue(entered.wait(3))
                self.assertEqual(_native_owner_sample(session), expected)
            finally:
                release.set()
            self._retire(session)
            self.assertEqual(_native_owner_sample(session), "owner sample unavailable")

    def test_owned_sample_in_workbench_schema(self):
        expected = ("workbench schema / foreign-key setup"
                    if "workbench schema / foreign-key setup" in _WB_STATEMENTS.values()
                    else "workbench schema")
        self._check_sample_during_schema(m.Workbench, "db", expected)

    def test_workbench_schema_phase_sample_uses_only_exact_owner(self):
        entered, release = Event(), Event()
        original = m.Workbench._initialize_schema

        def controlled(work):
            def trace(statement):
                if statement.startswith("CREATE TABLE IF NOT EXISTS workbench_tasks("):
                    entered.set()
                    release.wait(3)
            work.db.set_trace_callback(trace)
            try:
                return original(work)
            finally:
                work.db.set_trace_callback(None)

        with patch.object(m.Workbench, "_initialize_schema", controlled), _workbench_schema_span() as detail:
            session = self._new_session()
            self.addCleanup(self._retire, session)
            try:
                self.assertTrue(entered.wait(2))
                note = detail(session)
                self.assertIn("before owned Workbench schema=", note)
                self.assertIn("within owned schema=", note)
                self.assertIn("exit not observed", note)
                if "workbench schema / table creation #1" in _WB_STATEMENTS.values():
                    self.assertIn("workbench schema / table creation #1;", note)
                other = object.__new__(m._PrivateOfflineSession)
                other._thread = current_thread()
                self.assertEqual(detail(other), "owner sample unavailable; owned Workbench schema entry not observed")
            finally:
                release.set()
            _wait(lambda: session.status() is m.SessionState.READY)
            self.assertIn("exit observed", detail(session))
            self._retire(session)

    def test_owned_sample_in_inbox_schema(self):
        self._check_sample_during_schema(server.Inbox, "_db", "inbox schema")

    def test_owned_sample_in_assistant_schema(self):
        self._check_sample_during_schema(m.AssistantStore, "_db", "assistant schema")

    def test_offline_create_and_exact_scope_readback(self):
        first, seen = self._round_trip()
        self.assertEqual(self.events, ["pinned", "released"])
        with closing(sqlite3.connect(self.app.as_uri() + "?mode=ro", uri=True, timeout=0)) as db:
            self.assertEqual(db.execute("SELECT id,thread_id,role,text FROM assistant_messages").fetchall(),
                             [(seen.id, first.id, "user", seen.text)])

    def test_offline_conversation_leaves_ordinary_queued_work_untouched(self):
        initialize = m.Workbench._initialize_schema
        captured = []

        def seed_queue(work):
            initialize(work)
            scope = "synthetic-offline-control"
            key = work.core.begin_text(work.scope(scope), "synthetic ordinary queue control")
            work.db.execute("INSERT INTO workbench_tasks(id,thread) VALUES(?,?)", (key, scope))
            captured.append((work, key))

        with patch.object(m.Workbench, "_initialize_schema", seed_queue):
            session = self._start()
            self._command(session, session.create_conversation("离线对照"), m.ReplyOutcome.CREATED)
            self._retire(session)
        self.assertIs(session.status(), m.SessionState.CLOSED)
        (work, key), = captured
        with closing(sqlite3.connect(self.app.as_uri() + "?mode=ro", uri=True, timeout=0)) as db:
            self.assertEqual(db.execute("""SELECT b.state,w.outcome,w.result,w.error
                FROM batches b JOIN workbench_tasks w ON w.id=b.id WHERE b.id=?""", (key,)).fetchall(),
                [("queued", None, None, None)])
        # Thread.ident remains non-None after a thread exits; checking is
        # deterministic even if the scheduler never let a started worker claim.
        self.assertIsNone(work.worker.ident)
        self.assertEqual(self.events, ["pinned", "released"])

    def test_startup_expiry_at_exact_deadline_retires_without_opening_workbench(self):
        entered, release = Event(), Event()

        def barrier():
            entered.set()
            self.assertTrue(release.wait(5))

        self.before_scope = barrier
        start = monotonic_ns()
        clock = [start]
        with patch.object(m, "monotonic_ns", side_effect=lambda: clock[0]), patch.object(m, "Workbench") as work:
            session = self._new_session()
            self.addCleanup(self._retire, session)
            try:
                self.assertTrue(entered.wait(3))
                clock[0] = start + m._START_NS - 1
                self.assertIs(session.status(), m.SessionState.STARTING)
                clock[0] += 1
                self.assertIs(session.status(), m.SessionState.RETIRING)
                self.assertIsNone(session.create_conversation("不会排队"))
            finally:
                release.set()
            self._retire(session)
            self.assertIs(session.status(), m.SessionState.CLOSED)
            work.assert_not_called()

    def test_cancel_during_creation_not_ready_or_opened_and_retirement_waits(self):
        inside, release = Event(), Event()

        def held():
            inside.set()
            self.assertTrue(release.wait(5))

        self.before_scope = held
        with patch.object(m, "Workbench") as work:
            session = self._new_session()
            self.addCleanup(self._retire, session)
            try:
                self.assertTrue(inside.wait(3))
                self.assertIs(session.status(), m.SessionState.STARTING)
                self.assertIsNone(session.create_conversation("尚未准备"))
                session.close()
                self.assertIs(session.status(), m.SessionState.RETIRING)
            finally:
                release.set()
            self._retire(session)
            self.assertIs(session.status(), m.SessionState.CLOSED)
            work.assert_not_called()

    def test_late_mutation_is_never_replayed_write_lane_retires_and_readback_available(self):
        session = self._start()
        first = self._command(session, session.create_conversation("提交"), m.ReplyOutcome.CREATED)
        original = m.AssistantStore.append
        committed, release = Event(), Event()
        calls = []

        def stall_after_commit(store, key, role, text):
            row = original(store, key, role, text)
            calls.append(row["id"])
            committed.set()
            self.assertTrue(release.wait(5))
            return row

        clock = [monotonic_ns()]
        with patch.object(m.AssistantStore, "append", stall_after_commit), \
                patch.object(m, "monotonic_ns", side_effect=lambda: clock[0]):
            ticket = session.save_message(first.id, "这是唯一一次落盘")
            try:
                self.assertTrue(committed.wait(3))
                self.assertIsNone(session.save_message(first.id, "队列溢出"))
                self.assertIsNone(session.poll(m.Ticket()))
                clock[0] += m._COMMAND_NS
                verdict = _wait(lambda: session.poll(ticket))
                self.assertIs(verdict.outcome, m.ReplyOutcome.UNCERTAIN)
                self.assertIsNone(verdict.value)
            finally:
                release.set()
            read_ticket = _wait(lambda: session.read_conversation(first.id))
            actual = self._command(session, read_ticket, m.ReplyOutcome.READ)
        self.assertEqual([item.text for item in actual.messages], ["这是唯一一次落盘"])
        self.assertEqual(calls, [actual.messages[0].id])
        self.assertIsNone(session.poll(ticket))
        self.assertIsNone(session.save_message(first.id, "禁止重试"))
        self.assertIsNone(session.create_conversation("不能在不确定后继续写"))

    def test_expiry_while_definitely_queued_never_reaches_workbench(self):
        session = self._start()
        clock = [monotonic_ns()]
        with patch.object(m, "monotonic_ns", side_effect=lambda: clock[0]):
            # Keep the worker from taking the mailbox until the controller
            # observes expiry. The same condition guards both transitions.
            with session._cv, patch.object(m.AssistantStore, "new_thread") as create:
                ticket = session.create_conversation("过期排队")
                clock[0] += m._COMMAND_NS
                self.assertIsNone(self._command(session, ticket, m.ReplyOutcome.EXPIRED))
                self.assertIsNone(session._pending)
                create.assert_not_called()
            valid = self._command(session, session.create_conversation("之后可正常新建"), m.ReplyOutcome.CREATED)
            self.assertEqual(valid.title, "之后可正常新建")

    def test_poll_during_stalled_pre_admission_expires_without_sealing_writes(self):
        session = self._start()
        first = self._command(session, session.create_conversation("到期"), m.ReplyOutcome.CREATED)
        entered, release = Event(), Event()
        clock = [monotonic_ns()]

        def stall_before_admission():
            if not entered.is_set():
                entered.set()
                self.assertTrue(release.wait(5))

        self.during_review = stall_before_admission
        with patch.object(m, "monotonic_ns", side_effect=lambda: clock[0]), \
                patch.object(m.AssistantStore, "append") as append:
            ticket = session.save_message(first.id, "不能过期后写入")
            try:
                self.assertTrue(entered.wait(2))
                clock[0] += m._COMMAND_NS
                self.assertIsNone(self._command(session, ticket, m.ReplyOutcome.EXPIRED))
            finally:
                release.set()
            _wait(lambda: session._active is None)
            append.assert_not_called()
        saved = self._command(session, session.save_message(first.id, "新请求可以正常保存"), m.ReplyOutcome.SAVED)
        self.assertEqual(saved.text, "新请求可以正常保存")

    def test_close_after_admission_hides_receipt_but_does_not_cancel_commit(self):
        session = self._start()
        thread = self._command(session, session.create_conversation("关闭"), m.ReplyOutcome.CREATED)
        admitted, release = Event(), Event()
        original = m.AssistantStore.append
        close_work, close_assistant = m.Workbench.close, m.AssistantStore.close
        writes, closed = [], []

        def wait_to_commit(store, key, role, text):
            admitted.set()
            self.assertTrue(release.wait(5))
            row = original(store, key, role, text)
            writes.append(row["id"])
            return row

        def work_close(work):
            owned = (work.owner, work.db, work.core._db)
            close_work(work)
            for db in owned:
                with self.assertRaises(sqlite3.ProgrammingError):
                    _ = db.in_transaction
            closed.append("workbench and lease")

        def store_close(store):
            close_assistant(store)
            with self.assertRaises(sqlite3.ProgrammingError):
                _ = store._db.in_transaction
            closed.append("assistant")

        with patch.object(m.AssistantStore, "append", wait_to_commit), \
                patch.object(m.AssistantStore, "close", store_close), patch.object(m.Workbench, "close", work_close):
            ticket = session.save_message(thread.id, "退出后只提交一次")
            try:
                self.assertTrue(admitted.wait(3))
                self.assertIsNone(session.poll(ticket))
                session.close()
                self.assertIs(session.status(), m.SessionState.RETIRING)
                self.assertIsNone(session.poll(ticket))
            finally:
                release.set()
            self._retire(session)
        self.assertIs(session.status(), m.SessionState.CLOSED)
        self.assertIsNone(session.poll(ticket))
        self.assertIsNone(session._reply)
        self.assertEqual(closed, ["assistant", "workbench and lease"])
        self.assertEqual(self.events, ["pinned", "released"])
        self.assertEqual(len(writes), 1)
        with closing(sqlite3.connect(self.app.as_uri() + "?mode=ro", uri=True, timeout=0)) as app:
            self.assertEqual(app.execute("SELECT id,thread_id,role,text FROM assistant_messages").fetchall(),
                             [(writes[0], thread.id, "user", "退出后只提交一次")])

    def test_failed_close_observer_releases_the_actual_sqlite_connection(self):
        session = self._start()
        row = self._command(session, session.create_conversation("仅验证清理"), m.ReplyOutcome.CREATED)
        captured = []

        def fail_observation(store):
            captured.append((current_thread(), store._db))
            raise AssertionError("synthetic failed close observation")

        with patch.object(m.AssistantStore, "close", _assistant_close_fault(m.AssistantStore.close, fail_observation)):
            self._retire(session)
        self.assertIs(session.status(), m.SessionState.UNCERTAIN)
        ((owner, db),) = captured
        self.assertIs(owner, session._thread)
        with self.assertRaises(sqlite3.ProgrammingError):
            _ = db.in_transaction
        self.assertEqual(self.events, ["pinned", "released"])
        with closing(sqlite3.connect(self.app.as_uri() + "?mode=ro", uri=True, timeout=0)) as reopened:
            self.assertEqual(reopened.execute("SELECT id FROM assistant_threads").fetchall(), [(row.id,)])

    def test_session_bounds_records_and_prohibits_history_outside_this_generation(self):
        session = self._start()
        with patch.object(m, "_MAX_THREADS", 1), patch.object(m, "_MAX_MESSAGES", 1):
            first = self._command(session, session.create_conversation("有界"), m.ReplyOutcome.CREATED)
            self.assertIsNone(self._command(session, session.create_conversation("不创建"), m.ReplyOutcome.REJECTED))
            saved = self._command(session, session.save_message(first.id, "一次"), m.ReplyOutcome.SAVED)
            self.assertIsNone(self._command(session, session.save_message(first.id, "不写"), m.ReplyOutcome.REJECTED))
            self.assertEqual(self._command(session, session.read_conversation(first.id),
                                            m.ReplyOutcome.READ).messages, (saved,))

    def test_controller_is_unique_and_cancel_before_admission_does_not_execute(self):
        first = self._start()
        conversation = self._command(first, first.create_conversation("取消"), m.ReplyOutcome.CREATED)
        blocked, release = Event(), Event()
        entered = False

        def barrier():
            nonlocal entered
            if not entered:
                entered = True
                blocked.set()
                self.assertTrue(release.wait(5))

        self.during_review = barrier
        refused = Queue()

        def other():
            try:
                first.status()
            except RuntimeError:
                refused.put(True)

        stranger = Thread(target=other, daemon=True)
        stranger.start()
        stranger.join(2)
        self.assertEqual(refused.get_nowait(), True)
        with patch.object(m.AssistantStore, "append") as append:
            ticket = first.save_message(conversation.id, "执行前关闭")
            try:
                self.assertTrue(blocked.wait(3))
                first.close()
                self.assertIsNone(first.poll(ticket))
                self.assertIs(first.status(), m.SessionState.RETIRING)
            finally:
                release.set()
            self._retire(first)
            self.assertIs(first.status(), m.SessionState.CLOSED)
            append.assert_not_called()


@unittest.skipUnless(os.name == "nt", "requires actual fixed NTFS")
class NativeCommands(_Cases, unittest.TestCase):
    _no_delete = first.NativeSameCallStorage._no_delete

    def setUp(self):
        provision.NativeWindowsFreshCreation.setUp(self)
        self.app, self.lease = self.slot / creation._APP, self.slot / creation._LEASE
        self._deny_outside()

    def _new_session(self):
        return m.start_private_offline(confirmed=True)

    def test_real_no_network_api_first_success_and_exact_reopen_denial(self):
        with _workbench_schema_span() as detail:
            self._round_trip(stage=detail)
        self._no_delete(False)
        old = {p.name: p.read_bytes() for p in self.slot.iterdir()}
        repeat = self._new_session()
        self.addCleanup(self._retire, repeat)
        _wait(lambda: repeat.status() is m.SessionState.UNAVAILABLE)
        self.assertIsNone(repeat.create_conversation("不会接管"))
        self.assertEqual({p.name: p.read_bytes() for p in self.slot.iterdir()}, old)

    def test_actual_native_holds_linger_through_assistant_close_and_cleanup_fault_is_not_clean(self):
        # Record only fixed startup stages. In particular, a five-second
        # retirement before READY is not evidence about shutdown or the close fault.
        stages = ["fresh workspace creation and first-open review"]

        def trace_init(cls, entering, completed):
            init = cls.__init__

            def initialize(obj, *args, **kwargs):
                stages.append(entering)
                init(obj, *args, **kwargs)
                stages.append(completed)

            return patch.object(cls, "__init__", initialize)

        with trace_init(m.Workbench, "workbench initialization", "workbench initialized"), \
                trace_init(m.AssistantStore, "assistant initialization", "assistant initialized; awaiting readiness"):
            session = self._start(stage=lambda s: "last startup marker: " + stages[-1]
                                  + "; owner sample: " + _native_owner_sample(s))
        self._command(session, session.create_conversation("会退役"), m.ReplyOutcome.CREATED)

        guards = []

        def observe(store):
            self._no_delete(True)
            guards.append((current_thread(), store._db))

        # Only inject during the shutdown being tested, never failed startup.
        with patch.object(m.AssistantStore, "close", _assistant_close_fault(m.AssistantStore.close, observe)):
            self._retire(session)
        self.assertIs(session.status(), m.SessionState.UNCERTAIN)
        ((owner, db),) = guards
        self.assertIs(owner, session._thread)
        with self.assertRaises(sqlite3.ProgrammingError):
            _ = db.in_transaction
        self._no_delete(False)

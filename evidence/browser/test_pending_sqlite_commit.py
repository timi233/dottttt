from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, redirect_stdout
from io import StringIO
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from threading import Event, get_ident
from time import monotonic, sleep
from unittest import TestCase
from unittest.mock import patch

from test_proposal_http import request
from test_task_alerts import running_httpd

from evidence.browser.pending_sqlite_commit import PendingCommit, service_peer_snapshot


class PendingCommitTests(TestCase):
    def test_actual_blocking_reader_produces_busy_only_at_commit_and_rolls_back(self):
        db = Path(self.enterContext(TemporaryDirectory())) / "private.sqlite"
        writer = self.enterContext(closing(sqlite3.connect(db, timeout=0)))
        reader = self.enterContext(closing(sqlite3.connect(db, timeout=0)))
        writer.execute("CREATE TABLE records(payload TEXT)")
        reader.execute("BEGIN")
        reader.execute("SELECT * FROM records").fetchall()
        def blocked():
            with writer:
                writer.execute("INSERT INTO records VALUES ('sensitive synthetic value')")
                # An explicit method call, identical to the product sites.
                writer.commit()
        observed = PendingCommit("create")
        self.assertEqual(observed.after_failure(), "operation not entered")
        with redirect_stdout(StringIO()) as output, self.assertRaises(sqlite3.OperationalError) as err:
            observed.observe(writer, blocked)
        self.assertEqual(err.exception.sqlite_errorcode & 255, sqlite3.SQLITE_BUSY)
        self.assertRegex(observed.after_failure(), r"^commit raised SQLITE_BUSY, commit_ms=\d+$")
        self.assertRegex(output.getvalue(), r"^create after failed gate: commit raised SQLITE_BUSY, commit_ms=\d+\n"
                        r"create after failed gate timing: commit worker CPU_us=\d+; cause unknown\n$")
        self.assertEqual(reader.execute("SELECT COUNT(*) FROM records").fetchone(), (0,))

    def test_real_create_wait_is_unknown_until_same_request_returns(self):
        path = Path(self.enterContext(TemporaryDirectory())) / "synthetic.sqlite"
        with running_httpd(path) as service, closing(sqlite3.connect(path)) as reader:
            store, probe = service.assistant.store, PendingCommit("create")
            original = store.new_thread
            reader.execute("BEGIN")
            reader.execute("SELECT id FROM assistant_threads").fetchall()
            def observed(*args):
                return probe.observe(store._db, original, *args)
            with (ThreadPoolExecutor(max_workers=1) as pool,
                  patch.object(store, "new_thread", observed), redirect_stdout(StringIO()) as output):
                create = pool.submit(request, service.server_port, "/api/assistant/threads",
                                     {"title": "Private fixture title"})
                try:
                    limit = monotonic() + 2
                    while not probe.after_failure().startswith("inside commit;") and monotonic() < limit:
                        sleep(.005)
                    self.assertRegex(probe.after_failure(), r"^inside commit; cause unknown, commit_ms=[0-9]+$")
                    self.assertFalse(create.done())
                    self.assertEqual(probe.cpu_snapshot(), "commit worker CPU sample unavailable; cause unknown")
                finally:
                    reader.rollback()
                status, reply = create.result(3)
            self.assertEqual(status, 200)
            self.assertRegex(output.getvalue(), r"^create after failed gate: commit returned, commit_ms=[0-9]+\n"
                             r"create after failed gate timing: commit worker CPU_us=[0-9]+; cause unknown\n$")
            self.assertRegex(probe.cpu_snapshot(), r"^commit worker CPU_us=[0-9]+; cause unknown$")
            self.assertEqual(reader.execute("SELECT id FROM assistant_threads").fetchall(), [(reply["id"],)])

    def test_same_service_sample_distinguishes_actual_shared_reader_and_foreign_peer(self):
        path = Path(self.enterContext(TemporaryDirectory()))
        with running_httpd(path / "first.sqlite") as service, running_httpd(path / "second.sqlite") as foreign:
            store, probe = service.assistant.store, PendingCommit("create")
            own_entered, own_release = Event(), Event()
            foreign_entered, foreign_release = Event(), Event()
            create_workers = []
            old_create = store.new_thread

            def create_observed(*args):
                create_workers.append(get_ident())
                return probe.observe(store._db, old_create, *args)

            def tasks_with_real_reader(workbench, entered, release):
                # Other physical connection in rollback-journal mode. Keep
                # a genuine read transaction during the real GET dispatch.
                # Both stores keep their unmodified journal/durability settings.
                with workbench.lock:
                    self.assertEqual(workbench.db.execute("PRAGMA journal_mode").fetchone()[0], "delete")
                    workbench.db.execute("BEGIN")
                    try:
                        workbench.db.execute("SELECT id FROM workbench_tasks").fetchall()
                        entered.set()
                        if not release.wait(5):
                            raise AssertionError("test did not release reader")
                    finally:
                        workbench.db.rollback()
                    return {"tasks": []}

            def local_reader():
                return tasks_with_real_reader(service.workbench, own_entered, own_release)

            def foreign_reader():
                return tasks_with_real_reader(foreign.workbench, foreign_entered, foreign_release)

            with (ThreadPoolExecutor(max_workers=3) as pool,
                  patch.object(service.workbench, "tasks", local_reader),
                  patch.object(foreign.workbench, "tasks", foreign_reader),
                  patch.object(store, "new_thread", create_observed), redirect_stdout(StringIO()) as output):
                # This unrelated service's GET remains pending even after
                # our local request has returned; it must never be counted.
                other = pool.submit(request, foreign.server_port, "/api/tasks")
                local = pool.submit(request, service.server_port, "/api/tasks")
                try:
                    self.assertTrue(foreign_entered.wait(2))
                    self.assertTrue(own_entered.wait(2))
                    create = pool.submit(request, service.server_port, "/api/assistant/threads",
                                         {"title": "Sensitive synthetic title"})
                    limit = monotonic() + 2
                    while not probe.snapshot().startswith("inside commit;") and monotonic() < limit:
                        sleep(.005)
                    self.assertRegex(probe.snapshot(), r"^inside commit; cause unknown, commit_ms=[0-9]+$")
                    self.assertFalse(create.done())
                    self.assertEqual(len(create_workers), 1)
                    sample = service_peer_snapshot(service, exclude_ident=create_workers[0])
                    self.assertIn("GET:tasks", sample)
                    self.assertIn("local_reader", sample)
                    self.assertNotIn("foreign_reader", sample)
                    self.assertNotIn("POST:other-local", sample)
                    self.assertIn("queue=", sample)
                    self.assertIn("reminder=", sample)
                    self.assertIn("not lock ownership", sample)
                    self.assertLessEqual(len(sample), 3600)
                    for secret in (str(path), str(service.server_port), str(foreign.server_port),
                                   "Sensitive synthetic title", "/api/tasks"):
                        self.assertNotIn(secret, sample)
                    own_release.set()
                    self.assertEqual(local.result(3), (200, {"tasks": []}))
                    status, row = create.result(3)
                    self.assertEqual(status, 200)
                    self.assertRegex(probe.snapshot(), r"^commit returned, commit_ms=[0-9]+$")
                    self.assertFalse(other.done())
                    self.assertIn("no active same-service peer dispatch", service_peer_snapshot(service))
                    self.assertEqual(store.threads(), [row])
                    # A successful snapshot never marks/logs a failed gate.
                    self.assertEqual(output.getvalue(), "")
                finally:
                    own_release.set()
                    foreign_release.set()
                self.assertEqual(other.result(3), (200, {"tasks": []}))

    def test_ignores_another_connection_and_does_not_replace_existing_profiler(self):
        db = self.enterContext(closing(sqlite3.connect(":memory:")))
        other = self.enterContext(closing(sqlite3.connect(":memory:")))
        observed = PendingCommit("explicit link")
        self.assertIsNone(observed.observe(db, other.commit))
        self.assertEqual(observed.after_failure(), "operation exited before commit")
        observed = PendingCommit("create")
        profile = lambda *args: None
        original = sys.getprofile()
        try:
            sys.setprofile(profile)
            marker = object()
            self.assertIs(observed.observe(db, lambda: marker), marker)
            self.assertIs(sys.getprofile(), profile)
        finally:
            sys.setprofile(original)
        self.assertEqual(observed.after_failure(), "observer unavailable")

    def test_cpu_sample_only_reads_exact_commit_worker_and_never_substitutes_caller(self):
        # Clock values are controlled, but the observed COMMIT is real on
        # this separate worker/connection. A foreign connection's COMMIT
        # must not start or end the selected CPU sample.
        probe = PendingCommit("create")
        entered, release = Event(), Event()
        sampled_threads = []

        def worker_cpu():
            sampled_threads.append(get_ident())
            return (1000, 42000)[len(sampled_threads) - 1]

        def worker():
            with closing(sqlite3.connect(":memory:")) as db, closing(sqlite3.connect(":memory:")) as other:
                def run():
                    other.commit()
                    entered.set()
                    self.assertTrue(release.wait(3))
                    db.execute("CREATE TABLE synthetic(id INTEGER)")
                    db.commit()
                    other.commit()
                probe.observe(db, run)
                return get_ident()

        with (patch("evidence.browser.pending_sqlite_commit.time.thread_time_ns", worker_cpu),
              ThreadPoolExecutor(max_workers=1) as pool, redirect_stdout(StringIO()) as output):
            future = pool.submit(worker)
            try:
                self.assertTrue(entered.wait(2))
                self.assertEqual(probe.cpu_snapshot(), "commit worker CPU sample unavailable; cause unknown")
                self.assertEqual(sampled_threads, [])
                self.assertEqual(probe.after_failure(), "before commit")
            finally:
                release.set()
            worker_id = future.result(3)
        self.assertEqual(sampled_threads, [worker_id, worker_id])
        self.assertNotEqual(worker_id, get_ident())
        self.assertEqual(probe.cpu_snapshot(), "commit worker CPU_us=41; cause unknown")
        self.assertIn("create after failed gate timing: commit worker CPU_us=41; cause unknown", output.getvalue())

    def test_cpu_clock_unavailable_does_not_change_commit_or_passing_log(self):
        with closing(sqlite3.connect(":memory:")) as db, redirect_stdout(StringIO()) as output:
            db.execute("CREATE TABLE synthetic(id INTEGER)")
            db.execute("INSERT INTO synthetic VALUES(1)")
            observed = PendingCommit("create")
            with patch("evidence.browser.pending_sqlite_commit.time.thread_time_ns", side_effect=OSError):
                self.assertIsNone(observed.observe(db, db.commit))
            self.assertFalse(db.in_transaction)
            self.assertEqual(db.execute("SELECT id FROM synthetic").fetchall(), [(1,)])
            self.assertRegex(observed.snapshot(), r"^commit returned, commit_ms=\d+$")
            self.assertEqual(observed.cpu_snapshot(), "commit worker CPU sample unavailable; cause unknown")
        self.assertEqual(output.getvalue(), "")

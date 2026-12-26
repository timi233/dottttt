from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, redirect_stdout
from io import StringIO
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest import TestCase
from unittest.mock import patch

from test_proposal_http import request
from test_task_alerts import running_httpd

from evidence.browser.pending_sqlite_commit import PendingCommit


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
        self.assertRegex(output.getvalue(), r"^create after failed gate: commit raised SQLITE_BUSY, commit_ms=\d+\n$")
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
                finally:
                    reader.rollback()
                status, reply = create.result(3)
            self.assertEqual(status, 200)
            self.assertRegex(output.getvalue(), r"^create after failed gate: commit returned, commit_ms=[0-9]+\n$")
            self.assertEqual(reader.execute("SELECT id FROM assistant_threads").fetchall(), [(reply["id"],)])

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

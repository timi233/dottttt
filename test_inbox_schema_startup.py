"""Ordinary first application schema, not proof of NTFS file identity or phone access."""
from contextlib import closing
from pathlib import Path
import sqlite3
import subprocess
import sys
import textwrap
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_store import AssistantStore
from inbox import Inbox
from server import Workbench


SCHEMA = "SELECT type,name,tbl_name,sql FROM sqlite_schema ORDER BY name"


class InboxSchemaStartup(unittest.TestCase):
    def setUp(self):
        self.db = Path(self.enterContext(TemporaryDirectory())).resolve() / "assistant.sqlite"
        self.connect = sqlite3.connect

    def _deny_late_inbox_table(self):
        lease = self.db.with_name(self.db.name + ".service-lock")
        opened, attempts, owner_states = [], [], []

        def connect(path, *args, **kwargs):
            db = self.connect(path, *args, **kwargs)
            opened.append((Path(path), db))
            if Path(path) == self.db:
                def authorize(action, name, column, schema, trigger):
                    if action == sqlite3.SQLITE_CREATE_TABLE and schema == "main":
                        attempts.append(name)
                        if name in ("batches", "outbox"):
                            # A second genuine connection tests exclusion on the lease;
                            # an open SQLite transaction alone would not establish it.
                            with closing(self.connect(lease.as_uri() + "?mode=rw", uri=True,
                                                      isolation_level=None, timeout=0)) as rival:
                                try:
                                    rival.execute("BEGIN IMMEDIATE")
                                except sqlite3.OperationalError as error:
                                    owner_states.append((name, error.sqlite_errorcode))
                                else:
                                    rival.rollback()
                                    owner_states.append((name, sqlite3.SQLITE_OK))
                        if name == "outbox":
                            return sqlite3.SQLITE_DENY
                    return sqlite3.SQLITE_OK
                db.set_authorizer(authorize)
            return db

        with patch("sqlite3.connect", new=connect), self.assertRaises(sqlite3.DatabaseError) as failed:
            Workbench(self.db, _defer_worker=True)
        self.assertEqual(failed.exception.sqlite_errorcode, sqlite3.SQLITE_AUTH)
        self.assertEqual([path for path, _ in opened], [lease, self.db])
        self.assertEqual(attempts[0], "batches")
        self.assertIn("files", attempts)
        self.assertEqual(attempts[-1], "outbox")
        self.assertEqual(owner_states, [("batches", sqlite3.SQLITE_BUSY), ("outbox", sqlite3.SQLITE_BUSY)])
        for _, db in opened:
            with self.assertRaises(sqlite3.ProgrammingError):
                _ = db.in_transaction
        with closing(self.connect(lease.as_uri() + "?mode=rw", uri=True, timeout=0)) as other:
            other.execute("BEGIN IMMEDIATE")
            other.rollback()

    def test_empty_ordinary_first_schema_rollback_and_explicit_normal_restart(self):
        self.assertFalse(self.db.exists())
        self._deny_late_inbox_table()
        with closing(self.connect(self.db.as_uri() + "?mode=ro", uri=True)) as disk:
            self.assertEqual(disk.execute(SCHEMA).fetchall(), [])
        with closing(Workbench(self.db, _defer_worker=True)) as work, closing(AssistantStore(self.db)) as store:
            self.assertTrue(work.owner.in_transaction)
            task = work.core.begin_text(("local", "new", "chat", "one", "owner"), "one synthetic note")
            self.assertEqual([j["batch_id"] for j in work.core.jobs()], [task])
            thread = store.new_thread("synthetic first launch")
        with closing(Workbench(self.db, _defer_worker=True)) as work, closing(AssistantStore(self.db)) as store:
            self.assertEqual([j["batch_id"] for j in work.core.jobs()], [task])
            self.assertIn(thread["id"], [item["id"] for item in store.threads()])

    def test_process_death_during_ordinary_first_schema_leaves_no_partial_tables(self):
        # Exit a disposable child without __exit__, close, rollback, or GC.
        # The independent later connection performs normal SQLite recovery.
        child = textwrap.dedent("""
            import os, sqlite3, sys
            from pathlib import Path
            from unittest.mock import patch
            from server import Workbench
            path = Path(sys.argv[1])
            original = sqlite3.connect
            def connect(name, *args, **kwargs):
                db = original(name, *args, **kwargs)
                if Path(name) == path:
                    def at_late_table(action, name, column, schema, trigger):
                        if action == sqlite3.SQLITE_CREATE_TABLE and schema == 'main' and name == 'outbox':
                            os._exit(73)
                        return sqlite3.SQLITE_OK
                    db.set_authorizer(at_late_table)
                return db
            with patch("sqlite3.connect", new=connect):
                Workbench(path, _defer_worker=True)
        """)
        child_run = subprocess.run([sys.executable, "-E", "-S", "-B", "-c", child, str(self.db)],
                                   cwd=Path(__file__).resolve().parent,
                                   capture_output=True, timeout=30)
        self.assertEqual(child_run.returncode, 73, child_run.stderr)
        with closing(self.connect(self.db.as_uri() + "?mode=rw", uri=True, timeout=0)) as disk:
            self.assertEqual(disk.execute(SCHEMA).fetchall(), [])
        with closing(Workbench(self.db, _defer_worker=True)) as recovered:
            self.assertTrue(recovered.owner.in_transaction)
            self.assertEqual(recovered.core.jobs(), [])

    def test_denied_upgrade_preserves_legacy_schema_and_saved_rows(self):
        with closing(self.connect(self.db, isolation_level=None)) as old:
            old.execute("PRAGMA journal_mode=WAL")
            old.execute("""CREATE TABLE batches(id TEXT PRIMARY KEY, scope TEXT NOT NULL,
                instruction TEXT NOT NULL, expected INTEGER, state TEXT NOT NULL)""")
            old.execute("INSERT INTO batches VALUES('existing','test','saved',1,'collecting')")
            schema = old.execute(SCHEMA).fetchall()
            rows = old.execute("SELECT * FROM batches").fetchall()
        self._deny_late_inbox_table()
        with closing(self.connect(self.db.as_uri() + "?mode=ro", uri=True)) as disk:
            self.assertEqual(disk.execute(SCHEMA).fetchall(), schema)
            self.assertEqual(disk.execute("SELECT * FROM batches").fetchall(), rows)
        with closing(Inbox(self.db)) as fresh:
            self.assertEqual([tuple(r) for r in fresh._db.execute("SELECT * FROM batches")], rows)

    def test_warm_schema_does_not_take_a_write_reservation(self):
        with closing(self.connect(self.db, isolation_level=None)) as writer:
            self.assertEqual(writer.execute("PRAGMA journal_mode=WAL").fetchone(), ("wal",))
            with closing(Inbox(self.db)) as initial:
                initial.begin_text(("local", "test", "chat", "warm", "owner"), "saved")
            writer.execute("BEGIN IMMEDIATE")
            def no_wait(*args, **kwargs):
                return self.connect(*args, **{**kwargs, "timeout": 0})
            with patch("sqlite3.connect", new=no_wait), closing(Inbox(self.db)) as warm:
                self.assertEqual([job["instruction"] for job in warm.jobs()], ["saved"])
            writer.rollback()


if __name__ == "__main__":
    unittest.main()

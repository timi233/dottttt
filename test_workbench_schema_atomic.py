"""Real rollback-journal startup boundaries, including the idle connector case.

No model traffic, database settings or startup deadlines are changed. Observe
commits from a separate SQLite connection binding only the disposable fixture.
"""
import base64
from contextlib import closing
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import textwrap
from unittest import TestCase
from unittest.mock import patch

from feishu_intake import FeishuIntake
from server import Workbench
from test_feishu_bridge import ROUTE, fetch_fixture

SCHEMA = "SELECT type,name,tbl_name,sql FROM sqlite_schema ORDER BY name"


class ObservedConnection(sqlite3.Connection):
    def execute(self, sql, parameters=()):
        result = super().execute(sql, parameters)
        sample = getattr(self, "fixture_sample", None)
        if sample is not None:
            sample()
        return result


class WorkbenchAtomicSchema(TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())).resolve() / "assistant.sqlite"
        self.connect = sqlite3.connect
        self.intake = self.enterContext(FeishuIntake(self.path, ROUTE, fetch_fixture))
        self.uri = self.path.as_uri() + "?mode=ro"

    def read_schema(self):
        with closing(self.connect(self.uri, uri=True, isolation_level=None)) as other:
            return other.execute(SCHEMA).fetchall()

    def test_first_workbench_schema_has_one_externally_visible_commit(self):
        def connect(*args, **kwargs):
            return self.connect(*args, **kwargs, factory=ObservedConnection)

        original = Workbench._initialize_schema
        versions, schemas = [], []
        connection_settings = []

        def observed(work):
            with closing(self.connect(self.uri, uri=True, isolation_level=None, timeout=0)) as observer:
                connection_settings.append(work.db.execute("PRAGMA synchronous").fetchone()[0])
                connection_settings.append(work.db.execute("PRAGMA journal_mode").fetchone()[0])

                def sample():
                    versions.append(observer.execute("PRAGMA data_version").fetchone()[0])
                    schemas.append(observer.execute(SCHEMA).fetchall())

                sample()
                work.db.fixture_sample = sample
                try:
                    original(work)
                finally:
                    del work.db.fixture_sample
                sample()
                connection_settings.append(work.db.execute("PRAGMA synchronous").fetchone()[0])
                connection_settings.append(work.db.execute("PRAGMA journal_mode").fetchone()[0])

        with patch("sqlite3.connect", connect), patch.object(Workbench, "_initialize_schema", observed):
            with closing(Workbench(self.path, _defer_worker=True)) as startup:
                self.assertFalse(startup.db.in_transaction)
                self.assertTrue(startup.owner.in_transaction)
                self.assertEqual(startup._boot_batch_watermark, 0)
        self.assertEqual(self.intake.inbox.jobs(), [])
        self.assertEqual(connection_settings[1], "delete")
        self.assertEqual(connection_settings[:2], connection_settings[2:])
        self.assertGreater(len(versions), 10)  # all original DDL statements gone through real SQLite
        # A real independent observer can't see a partially initialized schema.
        self.assertEqual(len(set(versions)), 2, f"observed committed schema transitions: {len(set(versions))-1}")
        self.assertTrue(all(schema == schemas[0] for schema in schemas[:-1]))
        self.assertNotEqual(schemas[0], schemas[-1])
        names = {row[1] for row in schemas[-1]}
        self.assertIn("workbench_terminal_alert", names)
        self.assertIn("workbench_word_pairs", names)
        self.assertIn("assistant_task_alerts", names)

    def test_denied_late_trigger_leaves_original_connector_schema_and_releases_owner(self):
        old = self.read_schema()
        original = Workbench._initialize_schema
        attempted = []

        def denied(work):
            def authorize(action, name, table, schema, trigger):
                if action == sqlite3.SQLITE_CREATE_TRIGGER:
                    attempted.append(name)
                    if name == "workbench_terminal_alert":
                        return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK
            work.db.set_authorizer(authorize)
            return original(work)

        with patch.object(Workbench, "_initialize_schema", denied), self.assertRaises(sqlite3.DatabaseError) as error:
            Workbench(self.path, _defer_worker=True)
        self.assertEqual(error.exception.sqlite_errorcode, sqlite3.SQLITE_AUTH)
        self.assertEqual(attempted, ["workbench_terminal_alert"])
        self.assertEqual(self.read_schema(), old)
        self.assertEqual(self.intake.inbox.jobs(), [])
        with closing(Workbench(self.path, _defer_worker=True)) as restarted:
            names = [row[0] for row in restarted.db.execute("SELECT name FROM sqlite_schema")]
            self.assertIn("workbench_terminal_alert", names)
            self.assertTrue(restarted.owner.in_transaction)

    def test_failure_in_interrupted_task_update_rolls_back_schema_upgrade_and_keeps_old_task(self):
        with closing(Workbench(self.path, _defer_worker=True)) as setup:
            task = setup.new({"instruction": "Synthetic interrupted task", "expected": 1})["batch_id"]
            setup.upload(task, {"filename": "original.txt", "event_id": "one",
                                "data": base64.b64encode(b"synthetic line").decode("ascii")})
            setup.db.execute("UPDATE workbench_tasks SET outcome='running' WHERE id=?", (task,))
            # Represent a workspace awaiting the trigger/table additions.
            setup.db.execute("DROP TRIGGER workbench_terminal_alert")
            setup.db.execute("DROP TABLE workbench_word_pairs")
        old = self.read_schema()
        original = Workbench._initialize_schema

        def denied(work):
            def authorize(action, table, column, schema, trigger):
                if action == sqlite3.SQLITE_UPDATE and table == "workbench_tasks" and column == "outcome":
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK
            work.db.set_authorizer(authorize)
            return original(work)

        with patch.object(Workbench, "_initialize_schema", denied), self.assertRaises(sqlite3.DatabaseError) as error:
            Workbench(self.path, _defer_worker=True)
        self.assertEqual(error.exception.sqlite_errorcode, sqlite3.SQLITE_AUTH)
        self.assertEqual(self.read_schema(), old)
        with closing(self.connect(self.uri, uri=True)) as reader:
            self.assertEqual(reader.execute("SELECT outcome FROM workbench_tasks WHERE id=?", (task,)).fetchone(),
                             ("running",))
            self.assertEqual(reader.execute("SELECT COUNT(*) FROM assistant_task_alerts").fetchone(), (0,))
        for _ in range(2):
            with closing(Workbench(self.path, _defer_worker=True)) as recovered:
                self.assertEqual(recovered.db.execute("SELECT outcome FROM workbench_tasks WHERE id=?",
                                                      (task,)).fetchone()[0], "failed")
                self.assertEqual([tuple(row) for row in recovered.db.execute(
                    "SELECT task_id,outcome FROM assistant_task_alerts")], [(task, "failed")])

    def test_child_crash_at_late_trigger_does_not_publish_partial_workbench_schema(self):
        old = self.read_schema()
        child = textwrap.dedent("""
            import os, sqlite3, sys
            from unittest.mock import patch
            from server import Workbench
            original = Workbench._initialize_schema
            def instrument(work):
                def at_trigger(action, name, table, schema, trigger):
                    if action == sqlite3.SQLITE_CREATE_TRIGGER and name == "workbench_terminal_alert":
                        os._exit(73)
                    return sqlite3.SQLITE_OK
                work.db.set_authorizer(at_trigger)
                original(work)
            with patch.object(Workbench, "_initialize_schema", instrument):
                Workbench(sys.argv[1], _defer_worker=True)
        """)
        result = subprocess.run([sys.executable, "-E", "-S", "-B", "-c", child, str(self.path)],
                                cwd=Path(__file__).resolve().parent, capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 73, result.stderr)
        # Read-write SQLite opening in the disposable fixture only performs
        # the normal hot-journal recovery after abrupt loss of the owner.
        with closing(self.connect(self.path, isolation_level=None)) as recovered:
            self.assertEqual(recovered.execute(SCHEMA).fetchall(), old)
        with closing(Workbench(self.path, _defer_worker=True)) as opened:
            self.assertTrue(opened.owner.in_transaction)
            self.assertEqual(opened.core.jobs(), [])

"""Isolated, synthetic post-failure checks for ordinary offline CLI startup."""
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import test_ordinary_memory_receipt_browser as fixture


class ColdEvidence(unittest.TestCase):
    def test_closed_catalog_only_reports_fixed_sentinels(self):
        with TemporaryDirectory() as t:
            work = Path(t).resolve()
            path = work / "ordinary.sqlite"
            with closing(sqlite3.connect(path)) as con:
                con.executescript(
                    "CREATE TABLE outbox(v); CREATE TABLE workbench_tasks(v);"
                    "CREATE TRIGGER workbench_terminal_alert AFTER INSERT ON outbox BEGIN SELECT 1; END;"
                    "CREATE VIEW assistant_drafts AS SELECT 'synthetic marker';"
                    "CREATE TABLE local_markdown_actions(v);"
                )
            before = path.read_bytes()
            result = fixture._closed_schema_evidence(work, fixture._dir_identity(work), SimpleNamespace(returncode=0))
            self.assertEqual("inbox/workbench/terminal/assistant/actions=11101", result)
            self.assertEqual({path}, set(work.iterdir()))
            self.assertEqual(before, path.read_bytes())

    def test_no_sqlite_access_to_live_unowned_or_sidecar_profile(self):
        with TemporaryDirectory() as t:
            work = Path(t).resolve()
            db = work / "ordinary.sqlite"
            db.write_bytes(b"synthetic")
            permitted = fixture._dir_identity(work)
            self.assertIsNotNone(permitted)
            with patch.object(sqlite3, "connect", side_effect=AssertionError("unexpected DB access")):
                for owner, code, reason in (
                        (permitted, None, "child not reaped"),
                        (None, 0, "fresh empty workspace not proved"),
                        ((-1, -1), 0, "directory identity changed or unavailable")):
                    with self.subTest(owner=owner, code=code):
                        self.assertEqual(f"not-inspected ({reason})", fixture._closed_schema_evidence(
                            work, owner, SimpleNamespace(returncode=code)))
                for suffix in ("-journal", "-wal", "-shm"):
                    sidecar = db.with_name(db.name + suffix)
                    sidecar.touch()
                    self.assertEqual("sidecar-present/not-inspected", fixture._closed_schema_evidence(
                        work, permitted, SimpleNamespace(returncode=0)))
                    self.assertTrue(sidecar.exists())
                    sidecar.unlink()

    def test_absent_empty_or_invalid_catalog_is_not_a_startup_phase(self):
        with TemporaryDirectory() as t:
            work = Path(t).resolve()
            owner = fixture._dir_identity(work)
            child = SimpleNamespace(returncode=0)
            db = work / "ordinary.sqlite"

            def check():
                return fixture._closed_schema_evidence(work, owner, child)

            with patch.object(sqlite3, "connect", side_effect=AssertionError("unexpected DB access")):
                self.assertEqual("not-present", check())
                db.touch()
                self.assertEqual("empty database file/not-inspected", check())
            db.write_bytes(b"not a database; synthetic private value")
            self.assertEqual("not-inspected (catalog query unavailable)", check())

    def test_warm_and_preexisting_never_acquire_cold_evidence(self):
        with TemporaryDirectory() as t:
            work = Path(t).resolve()
            # Force the existing readiness failure without waiting in this unit test.
            # Actual CLI deadline/termination controls are tested separately.
            child = SimpleNamespace(poll=lambda: None, terminate=lambda: None, wait=lambda timeout: 0, returncode=0)
            for run, preexisting in ((2, False), (1, True)):
                with self.subTest(run=run):
                    fixture._FRESH_DIRS[work] = fixture._dir_identity(work)
                    if preexisting:
                        (work / "ordinary.sqlite").touch()
                    with patch.object(fixture.subprocess, "Popen", return_value=child) as start, \
                         patch.object(fixture, "monotonic", side_effect=[0.0, 13.0]), \
                         patch.object(sqlite3, "connect", side_effect=AssertionError("unexpected DB access")):
                        with self.assertRaisesRegex(AssertionError, r"exit=None\); cold catalog: not-inspected \(fresh empty workspace not proved\)$"):
                            with fixture.ordinary_app(work, run):
                                self.fail("must not start")
                        self.assertEqual(1, start.call_count)
                        self.assertNotIn(work, fixture._FRESH_DIRS)
                    fixture._FRESH_DIRS.pop(work, None)

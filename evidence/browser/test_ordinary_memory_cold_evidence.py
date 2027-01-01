"""Isolated, synthetic post-failure checks for ordinary offline CLI startup."""
from contextlib import closing
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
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

    def test_original_child_output_is_bounded_redacted_and_requires_reap(self):
        with TemporaryDirectory() as t:
            work = Path(t).resolve()
            capture = work / "stdout"
            for payload, expected in (
                    (b"", "empty"), (b"secret-dir:43219", "other output"),
                    (b"Local Assistant: http://127.0.0.1:43219/  [offline]\r\n", "offline marker present at reap"),
                    (b"Local Assistant: http://127.0.0.1:43219/  [local-model]\n", "other output"),
                    (b"Local Assistant: http://127.0.0.1:99999/  [offline]\n", "other output"),
                    (b"x" * 4097, "not inspected (type or size)")):
                with self.subTest(expected=expected), capture.open("w+b") as output:
                    # Actual child inherits the original output handle.
                    child = subprocess.Popen([sys.executable, "-B", "-c",
                        "import sys; sys.stdout.buffer.write(bytes.fromhex(sys.argv[1]))", payload.hex()],
                        stdout=output, stderr=subprocess.STDOUT)
                    self.assertEqual(child.wait(timeout=5), 0)
                    with patch.object(Path, "open", side_effect=AssertionError("must not reopen path")):
                        self.assertEqual(fixture._reaped_output_evidence(output, child), expected)
            self.assertEqual(fixture._reaped_output_evidence(None, SimpleNamespace(returncode=None)), "not reaped")

    def test_real_offline_marker_at_reap_never_turns_missed_observation_into_success(self):
        with TemporaryDirectory() as t:
            work = Path(t).resolve()
            ticks = []
            def clock():
                if not ticks:
                    ticks.append(True)
                    return 0
                # Arrange the boundary, not a real timeout: the child has printed
                # READY but the parent has not observed it inside its poll loop.
                limit = monotonic() + 12
                while monotonic() < limit:
                    if fixture.READY.search((work / "offline-app-1.log").read_bytes()):
                        return 13
                    sleep(.025)
                self.fail("control child never produced its real ready marker")
            with patch.object(fixture, "monotonic", side_effect=clock), \
                 patch.object(sqlite3, "connect", side_effect=AssertionError("unregistered database inspection")):
                with self.assertRaisesRegex(AssertionError, r"output=offline marker present at reap; fixture=unregistered"):
                    with fixture.ordinary_app(work, 1):
                        self.fail("never grant late readiness")
            # Unmodified clock: the same actual CLI may start normally without
            # any diagnostic capture deciding success or a duplicate request.
            with fixture.ordinary_app(work, 2) as port:
                self.assertEqual(fixture.DesktopClient(port).request(fixture.BASE)["memory"], [])

    def test_unregistered_noncanonical_and_preexisting_remain_ineligible(self):
        with TemporaryDirectory() as t:
            work = Path(t).resolve()
            plain, reason = fixture._dir_registration(work)
            self.assertIsNotNone(plain)
            self.assertEqual(reason, "registered")
            self.assertEqual(fixture._dir_registration(work / ".." / work.name),
                             (None, "noncanonical directory: resolved parent differs"))
            self.assertEqual(fixture._dir_registration(work / "absent"), (None, "directory metadata unavailable"))
            self.assertEqual(fixture._dir_identity(work / ".." / work.name), None)

            self.assertEqual(fixture._dir_registration(Path(".")), (None, "noncanonical directory: relative path"))

    def test_aliased_names_never_grant_catalog_access(self):
        with TemporaryDirectory() as t:
            work = Path(t).resolve()
            alias, target = work / "alias", work / "target"
            target.mkdir()
            (target / "narrow").mkdir()
            try:
                alias.symlink_to(target, target_is_directory=True)
            except (OSError, NotImplementedError):
                self.skipTest("directory symlinks unavailable on this runner")
            for path, reason in ((alias, "resolved name differs"), (alias / "narrow", "resolved parent differs")):
                with self.subTest(reason=reason):
                    owner, detail = fixture._dir_registration(path)
                    self.assertIsNone(owner)
                    self.assertEqual("noncanonical directory: " + reason, detail)
                    # Neither a new filesystem lookup nor a catalog read is
                    # permissible on this rejected fixture, even after reap.
                    with patch.object(Path, "lstat", side_effect=AssertionError("unexpected filesystem access")), \
                         patch.object(sqlite3, "connect", side_effect=AssertionError("unexpected DB access")):
                        self.assertEqual("not-inspected (fresh empty workspace not proved)",
                                         fixture._closed_schema_evidence(path, owner, SimpleNamespace(returncode=0)))

    def test_warm_and_preexisting_never_acquire_cold_evidence(self):
        with TemporaryDirectory() as t:
            work = Path(t).resolve()
            # Force the existing readiness failure without waiting in this unit test.
            # Actual CLI deadline/termination controls are tested separately.
            child = SimpleNamespace(poll=lambda: None, terminate=lambda: None, wait=lambda timeout: 0, returncode=0)
            for run, preexisting in ((2, False), (1, True)):
                with self.subTest(run=run):
                    fixture._FRESH_DIRS[work] = fixture._dir_registration(work)
                    if preexisting:
                        (work / "ordinary.sqlite").touch()
                    with patch.object(fixture.subprocess, "Popen", return_value=child) as start, \
                         patch.object(fixture, "monotonic", side_effect=[0.0, 13.0]), \
                         patch.object(sqlite3, "connect", side_effect=AssertionError("unexpected DB access")):
                        reason = "database already existed" if preexisting else "restart"
                        with self.assertRaisesRegex(AssertionError, rf"output=empty; fixture={reason} \(exit=None\); cold catalog: not-inspected \(fresh empty workspace not proved\)$"):
                            with fixture.ordinary_app(work, run):
                                self.fail("must not start")
                        self.assertEqual(1, start.call_count)
                        self.assertNotIn(work, fixture._FRESH_DIRS)
                    fixture._FRESH_DIRS.pop(work, None)

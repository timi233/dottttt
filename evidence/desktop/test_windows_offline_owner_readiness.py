"""Post-start, same-owner local readiness evidence; no product hook or socket."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
import os
import sqlite3
from threading import Event, current_thread
import unittest
from unittest.mock import patch

from assistant_store import existing_thread_stamp
from evidence.desktop import test_windows_offline_backend_prebinding as prebinding
import mobile_desktop_readiness_slot as slot_module
from mobile_desktop_readiness_slot import Observation, ReadinessSlot


@unittest.skipUnless(os.name in ("nt", "posix"), "Windows NTFS or portable fixture")
class OfflineOwnerReadiness(prebinding._OfflineBackendFixture, unittest.TestCase):
    def _scenario(self, disposition):
        self._seed("prepared")
        report = []

        def after_ready(httpd, paths, opened):
            owner = current_thread()
            work, store = httpd.workbench, httpd.assistant.store
            bound = self._bound_connections(httpd, opened)
            lease, work_db, inbox_db, db = bound
            inside_sql, changed, finished = Event(), Event(), Event()
            pending = Event()
            lifetime = object()
            slot = ReadinessSlot(prebound_lifetime=lifetime)
            selected = self.selected if disposition != "missing" else "f" * 32
            self.assertTrue(disposition != "missing" or selected != self.selected)

            def submit():
                self.assertIsNot(current_thread(), owner)
                target = slot.select(selected, 1)
                ticket = slot.request(target, confirmed_thread_id=selected)
                self.assertIsNotNone(ticket)
                pending.set()
                self.assertIs(slot.poll(target, ticket), Observation.PENDING)
                self.assertTrue(inside_sql.wait(3), "private sample was never taken")
                if disposition == "aba":
                    slot.select("0" * 32, 2)
                    slot.select(selected, 3)
                if disposition == "close":
                    slot.close()
                if disposition == "expire":
                    sample_clock.return_value = 1_000_000_000
                changed.set()
                self.assertTrue(finished.wait(3), "private sample never returned")
                result = slot.poll(target, ticket)
                self.assertIs(slot.poll(target, ticket), Observation.UNAVAILABLE)
                return result

            def check_custody():
                self.assertIs(current_thread(), owner)
                self.assertIs(httpd.workbench, work)
                self.assertIs(httpd.assistant.store, store)
                for expected, actual in zip(bound, (work.owner, work.db, work.core._db, store._db)):
                    self.assertIs(actual, expected)
                self.assertTrue(work.worker.is_alive() and not work.stop.is_set())
                self.assertTrue(lease.in_transaction)
                self.assertTrue(all(not conn.in_transaction for conn in (work_db, inbox_db, db)))
                paths()

            with ExitStack() as fixture:
                fixture.callback(slot.close)
                # The test may park only the disposable empty background
                # workers. It does not benchmark locks/NTFS or establish
                # latency of the ordinary app's SQLite configuration.
                for lock in (work.lock, store._lock):
                    self.assertTrue(lock.acquire(timeout=2), "scratch owner is busy")
                    fixture.callback(lock.release)
                check_custody()
                for conn, path in zip(bound, (self.lease, self.app, self.app, self.app)):
                    self.assertTrue(prebinding._main(conn, path))
                db.execute("PRAGMA busy_timeout=0")  # Scratch-only; no persisted settings.
                before = tuple(conn.total_changes for conn in bound)
                ran = []

                def authorize(action, table, column, schema, source):
                    if (current_thread() is owner and source is None and (
                        action == sqlite3.SQLITE_SELECT or action == sqlite3.SQLITE_READ
                        and schema == "main" and table == "assistant_threads"
                        and type(column) is str and column.lower() in ("rowid", "created_at", "id")
                    )):
                        return sqlite3.SQLITE_OK
                    self.effects.append("unexpected SQL")
                    return sqlite3.SQLITE_DENY

                db.set_authorizer(authorize)
                fixture.callback(db.set_authorizer, None)
                db.set_trace_callback(lambda _query: ran.append(1))  # Never record SQL or ID.
                fixture.callback(db.set_trace_callback, None)
                # A deterministic sample clock tests the 1 s boundary even on
                # slow CI; every thread wait has a separate finite timeout.
                sample_clock = fixture.enter_context(patch.object(slot_module, "monotonic_ns", return_value=0))
                client = fixture.enter_context(ThreadPoolExecutor(max_workers=1))
                reply = client.submit(submit)
                try:
                    self.assertTrue(pending.wait(3), "no post-start selection submitted")
                    check_custody()
                    sample = slot.take(lifetime, can_read_within_budget=True)
                    self.assertIsNotNone(sample)
                    self.assertEqual((sample.thread_id, sample.selection_generation), (selected, 1))
                    self.assertIsNone(slot.take(lifetime, can_read_within_budget=True))
                    with closing(db.execute(prebinding._ROW, (sample.thread_id,))) as cursor:
                        # Induce the negative after the exact SQL started,
                        # before the row is fetched and finish is attempted.
                        inside_sql.set()
                        self.assertTrue(changed.wait(3))
                        rows = cursor.fetchall()
                    self.assertEqual(len(rows), int(disposition != "missing"))
                    observed = len(rows) == 1 and existing_thread_stamp(sample.thread_id, *rows[0]) == self.stamp
                    self.assertIs(observed, disposition != "missing")
                    check_custody()
                    replace = disposition == "replace"
                    accepted = slot.finish(object() if replace else lifetime, sample, row_observed=observed)
                    self.assertIs(accepted, disposition in ("current", "missing"))
                    self.assertFalse(slot.finish(lifetime, sample, row_observed=True))
                    self.assertEqual(ran, [1])
                    self.assertEqual(tuple(conn.total_changes for conn in bound), before)
                finally:
                    finished.set()
                expected = Observation.LOCAL_ROW_ONLY if disposition == "current" else Observation.UNAVAILABLE
                report.append((slot, reply.result(timeout=3), expected))

        result, timeline = self._run_backend(probe=True, after_ready=after_ready)
        self.assertEqual(result, 8765)
        self.assertEqual(timeline[:5], ["capture attempted", "pinned", "constructed HTTP double", "lease", "app"])
        self.assertEqual(timeline[-5:], ["post-start slot", "retired post-start slot", "network-double-done",
                                         "closed HTTP double", "stores closed under guards"])
        self.assertEqual(len(report), 1)
        slot, actual, expected = report[0]
        self.assertIs(actual, expected)
        self.assertIsNone(slot.select(self.selected, 4))

    def test_exact_local_row(self):
        self._scenario("current")

    def test_missing_does_not_become_ready(self):
        self._scenario("missing")

    def test_selection_aba_refuses_already_started_read(self):
        self._scenario("aba")

    def test_expiry_refuses_already_started_read(self):
        self._scenario("expire")

    def test_close_refuses_already_started_read(self):
        self._scenario("close")

    def test_replaced_lifetime_refuses_already_started_read(self):
        self._scenario("replace")


if __name__ == "__main__":
    unittest.main()

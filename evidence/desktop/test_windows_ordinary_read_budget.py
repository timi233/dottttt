"""Reject synchronous sampling on the ordinary store's real busy-wait path.

This fixture deliberately attempts a too-slow read to demonstrate the limit.
No production thread may run this probe; the slot only fences publication.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
import os
import sqlite3
from threading import Event, current_thread
from time import monotonic_ns
import unittest

from evidence.desktop import test_windows_offline_backend_prebinding as prebinding
from mobile_desktop_readiness_slot import Observation, ReadinessSlot


@unittest.skipUnless(os.name in ("nt", "posix"), "Windows NTFS or portable fixture")
class OrdinaryReadBudgetNegative(prebinding._OfflineBackendFixture, unittest.TestCase):
    def test_real_busy_wait_survives_slot_expiry_and_interrupt(self):
        self._seed("prepared")
        # One independent contender, only on the disposable fixture. It
        # reserves an exclusive SQLite lock, never writes either file.
        contender = self.enterContext(closing(sqlite3.connect(
            self.app, timeout=0, isolation_level=None, check_same_thread=False)))
        report = []

        def after_ready(httpd, paths, opened):
            owner = current_thread()
            work, store = httpd.workbench, httpd.assistant.store
            lease, *_middle, db = self._bound_connections(httpd, opened)
            lifetime = object()
            submitted, stepped, returned = Event(), Event(), Event()
            slot = ReadinessSlot(prebound_lifetime=lifetime)
            deadline = None

            def client():
                self.assertIsNot(current_thread(), owner)
                contender.execute("BEGIN EXCLUSIVE")
                try:
                    selection = slot.select(self.selected, 1)
                    ticket = slot.request(selection, confirmed_thread_id=self.selected)
                    self.assertIsNotNone(ticket)
                    submitted.set()
                    self.assertTrue(stepped.wait(3), "read did not enter the SQLite VM")
                    self.assertIsNotNone(deadline)
                    while (left := (deadline - monotonic_ns()) / 1_000_000_000) > 0:
                        self.assertFalse(returned.wait(left), "ordinary read did not wait for the lock")
                    self.assertIs(slot.poll(selection, ticket), Observation.UNAVAILABLE)
                    self.assertFalse(returned.is_set())
                    # CPython allows this one cross-thread method. Even with
                    # cooperative cancellation the ordinary busy handler can
                    # still hold the backend stack beyond the slot deadline.
                    db.interrupt()
                    self.assertFalse(returned.wait(0.2), "interrupt broke the real busy wait")
                finally:
                    contender.rollback()

            with ExitStack() as fixture:
                # Real Backend and Workbench; quiesce only the detached
                # scratch workers. No production timeout or callback changes.
                for lock in (work.lock, store._lock):
                    self.assertTrue(lock.acquire(timeout=2))
                    fixture.callback(lock.release)
                self.assertTrue(lease.in_transaction and not db.in_transaction)
                paths()
                self.assertTrue(prebinding._main(db, self.app))
                self.assertEqual(tuple(db.execute("PRAGMA busy_timeout").fetchone()), (20_000,))
                baseline = db.total_changes
                # Prepare this precise VM before contention, so trace is
                # reached without schema preparation waiting on the lock.
                with closing(db.execute(prebinding._ROW, (self.selected,))) as warm:
                    self.assertEqual(len(warm.fetchall()), 1)
                db.set_trace_callback(lambda _sql: stepped.set())
                fixture.callback(db.set_trace_callback, None)
                # A progress callback would reject after expiry if SQLite
                # called it during this wait; it cannot bound the busy handler.
                db.set_progress_handler(lambda: int(deadline is not None and monotonic_ns() >= deadline), 1)
                fixture.callback(db.set_progress_handler, None, 0)
                fixture.callback(slot.close)
                pool = fixture.enter_context(ThreadPoolExecutor(max_workers=1))
                outcome = pool.submit(client)
                self.assertTrue(submitted.wait(3))
                # Only this proof deliberately overclaims budget to exercise
                # the failure mode. Product admission MUST NOT do this.
                sample = slot.take(lifetime, can_read_within_budget=True)
                self.assertIsNotNone(sample)
                deadline = sample.deadline_ns
                try:
                    with closing(db.execute(prebinding._ROW, (sample.thread_id,))) as cursor:
                        cursor.fetchall()
                except sqlite3.OperationalError as error:
                    self.assertIn(error.sqlite_errorcode, (sqlite3.SQLITE_INTERRUPT, sqlite3.SQLITE_BUSY))
                finally:
                    returned.set()
                outcome.result(timeout=3)
                self.assertGreaterEqual(monotonic_ns(), deadline)
                self.assertFalse(slot.finish(lifetime, sample, row_observed=True))
                self.assertEqual(db.total_changes, baseline)
                self.assertTrue(lease.in_transaction)
                paths()
                report.append(True)

        result, timeline = self._run_backend(probe=True, after_ready=after_ready)
        self.assertEqual(result, 8765)
        self.assertEqual(timeline[-5:], ["post-start slot", "retired post-start slot", "network-double-done",
                                         "closed HTTP double", "stores closed under guards"])
        self.assertEqual(report, [True])


if __name__ == "__main__":
    unittest.main()

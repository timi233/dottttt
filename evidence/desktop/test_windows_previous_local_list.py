"""A previously-listed hint needs no new SQL even in the real busy window."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from dataclasses import FrozenInstanceError, fields
import os
import sqlite3
from threading import current_thread
import unittest
from unittest.mock import patch

from assistant_store import AssistantStore
from evidence.desktop import test_windows_offline_backend_prebinding as prebinding
from evidence.desktop.previous_local_list_hint import ListHint, LocalListHints, Selection, _MAX_AGE_NS


@unittest.skipUnless(os.name in ("nt", "posix"), "Windows NTFS or portable fixture")
class OfflinePreviousLocalList(prebinding._OfflineBackendFixture, unittest.TestCase):
    def _run(self, after_ready):
        result, timeline = self._run_backend(probe=True, after_ready=after_ready)
        self.assertEqual(result, 8765)
        self.assertEqual(timeline[-5:], ["post-start slot", "retired post-start slot", "network-double-done",
                                         "closed HTTP double", "stores closed under guards"])

    def test_past_local_hint_does_not_sample_the_locked_original_store(self):
        self._seed("prepared")
        contender = self.enterContext(closing(sqlite3.connect(
            self.app, timeout=0, isolation_level=None, check_same_thread=False)))
        report = []

        def after_ready(httpd, paths, opened):
            owner = current_thread()
            work, store = httpd.workbench, httpd.assistant.store
            bound = self._bound_connections(httpd, opened)
            selection = Selection(self.selected)
            hints = LocalListHints(store=store)
            with ExitStack() as fixture:
                fixture.callback(hints.close)
                # Same original Workbench lease and exact app connection. The
                # real desktop's usual list has already finished, not a second
                # readiness query. Park only the disposable fixture workers.
                for lock in (work.lock, store._lock):
                    self.assertTrue(lock.acquire(timeout=2))
                    fixture.callback(lock.release)
                paths()
                before = tuple(db.total_changes for db in bound)
                self.assertEqual(tuple(store._db.execute("PRAGMA busy_timeout").fetchone()), (20_000,))
                listed = store.threads()
                self.assertEqual([row["id"] for row in listed], [selection.thread_id])
                capture = hints.capture(store=store, selection=selection, listed_row=listed[0])
                self.assertIsNotNone(capture)
                self.assertEqual({field.name for field in fields(capture)}, {"launch", "selection", "captured_ns"})
                with self.assertRaises(FrozenInstanceError):
                    capture.captured_ns += 1
                # Losing/mutating original list data cannot modify the receipt.
                listed[0].clear()
                listed.clear()

                def read_hint():
                    self.assertIsNot(current_thread(), owner)
                    # Keep the real SQLite app DB exclusive for the entire
                    # metadata operation. No production setting is changed.
                    contender.execute("BEGIN EXCLUSIVE")
                    try:
                        self.assertIsNone(hints.capture(store=store, selection=selection,
                                                       listed_row=dict(id=self.selected, title="", created_at="")))
                        return hints.hint(store=store, selection=selection, receipt=capture,
                                          confirmed_thread_id=self.selected)
                    finally:
                        contender.rollback()

                with patch.object(AssistantStore, "_tx", side_effect=self._deny), ThreadPoolExecutor(1) as pool:
                    actual = pool.submit(read_hint).result(timeout=2)
                self.assertIs(actual, ListHint.PREVIOUS_LOCAL_LIST)
                self.assertEqual(tuple(db.total_changes for db in bound), before)
                self.assertTrue(bound[0].in_transaction)
                paths()
                report.append(actual)

        self._run(after_ready)
        self.assertEqual(report, [ListHint.PREVIOUS_LOCAL_LIST])

    def test_same_id_and_same_database_do_not_adopt_old_receipt(self):
        self._seed("prepared")
        records = []
        selection = Selection(self.selected)

        def after_ready(httpd, paths, opened):
            store = httpd.assistant.store
            bound = self._bound_connections(httpd, opened)
            hints = LocalListHints(store=store)
            listed = store.threads()[0]
            self.assertTrue(bound[0].in_transaction)
            paths()
            receipt = hints.capture(store=store, selection=selection, listed_row=listed)
            self.assertIsNotNone(receipt)

            def query(source=hints, selected=selection, mark=receipt, confirmed=self.selected, target=store):
                return source.hint(store=target, selection=selected, receipt=mark, confirmed_thread_id=confirmed)

            try:
                self.assertIs(query(), ListHint.PREVIOUS_LOCAL_LIST)
                self.assertIs(query(confirmed=None), ListHint.UNKNOWN)
                self.assertIs(query(selected=Selection(self.selected)), ListHint.UNKNOWN)
                self.assertIs(query(source=LocalListHints(store=store)), ListHint.UNKNOWN)
                self.assertIsNone(hints.capture(store=store, selection=selection,
                                                listed_row={**listed, "id": "x" * 32}))
                with patch("evidence.desktop.previous_local_list_hint.monotonic_ns", return_value=receipt.captured_ns + _MAX_AGE_NS):
                    self.assertIs(query(), ListHint.UNKNOWN)
                if records:
                    old_hints, old_store, old_receipt = records[0]
                    self.assertIsNot(store, old_store)
                    self.assertIs(query(mark=old_receipt), ListHint.UNKNOWN)
                    self.assertIs(query(source=old_hints, mark=old_receipt), ListHint.UNKNOWN)
                    self.assertIs(query(source=old_hints, mark=old_receipt, target=old_store), ListHint.UNKNOWN)
                records.append((hints, store, receipt))
            finally:
                hints.close()
            self.assertIs(query(), ListHint.UNKNOWN)

        self._run(after_ready)
        self._run(after_ready)
        self.assertEqual(len(records), 2)


if __name__ == "__main__":
    unittest.main()

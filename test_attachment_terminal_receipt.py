"""The last, metadata-only receipt write can meet a normal local writer.
No inference, external service, customer files or auto resend.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import os
import sqlite3
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic, sleep
import unittest
from unittest.mock import patch

import attachment_model_owner as owners
from assistant_store import AssistantStore
from server import Workbench
import test_attachment_model_owner as factory

DOCS = (("dial.txt", b"Calibration dial orientation: upright.\n"),)
QUESTION = "What torque is registered for the calibration dial?"


class TerminalReceiptTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "owned.sqlite"
        self.enterContext(patch("server.ask_model", side_effect=AssertionError("no inference")))
        store = self.enterContext(closing(AssistantStore(str(self.path))))
        self.wb = Workbench(self.path)
        self.addCleanup(self.wb.close)
        thread = store.new_thread("Calibration fixtures")["id"]
        self.task = factory.OwnerTests.batch(self, thread, DOCS)
        selection = owners.DesktopSelection(thread, self.task, 1, "test-only", 42117, "initial")
        self.owner = owners.AttachmentModelOwner(self.wb, lambda: selection)
        review = self.owner.begin()
        self.permit = self.owner.allow(review, confirmed=True)
        proof = self.owner.prepare(self.permit, factory.build)
        self.assertTrue(proof.claim_send(proof.request.intent))

    def receipt(self):
        return self.wb.db.execute(f"SELECT status FROM {owners._TABLE} WHERE task=?", (self.task,)).fetchone()[0]

    def test_main_thread_never_waits_to_retry_a_terminal_receipt(self):
        with closing(sqlite3.connect(self.path)) as other:
            other.execute("BEGIN IMMEDIATE")
            statements = []
            self.wb.db.set_trace_callback(statements.append)
            try:
                self.assertFalse(self.owner.finish(self.permit, "received"))
            finally:
                self.wb.db.set_trace_callback(None)
            self.assertEqual(statements.count("BEGIN IMMEDIATE"), 1)
            self.assertEqual(self.receipt(), "attempted")

    def test_worker_never_replays_an_update_after_a_commit_failure(self):
        # A read transaction permits BEGIN IMMEDIATE and UPDATE but not COMMIT
        # in the stock rollback journal. Never replay or claim success on error.
        self.assertNotEqual(self.wb.db.execute("PRAGMA journal_mode").fetchone()[0], "wal")
        with closing(sqlite3.connect(self.path)) as other:
            other.execute("BEGIN")
            other.execute(f"SELECT * FROM {owners._TABLE}").fetchall()
            statements = []
            self.wb.db.set_trace_callback(statements.append)
            try:
                with ThreadPoolExecutor(1) as ex:
                    self.assertFalse(ex.submit(self.owner.finish, self.permit, "received").result(timeout=1))
            finally:
                self.wb.db.set_trace_callback(None)
            self.assertEqual(statements.count("BEGIN IMMEDIATE"), 1)
            self.assertEqual(len([s for s in statements if s.startswith("UPDATE ")]), 1)
            self.assertEqual(statements.count("COMMIT"), 1)
            self.assertEqual(self.receipt(), "attempted")
        self.assertFalse(self.owner.finish(self.permit, "received"))
        self.assertEqual(self.receipt(), "attempted")

    def test_long_writer_leaves_truthful_attempt_and_no_write_after_it_unlocks(self):
        with closing(sqlite3.connect(self.path)) as other:
            other.execute("BEGIN IMMEDIATE")
            start = monotonic()
            with ThreadPoolExecutor(1) as ex:
                self.assertFalse(ex.submit(self.owner.finish, self.permit, "received").result(timeout=1))
            self.assertLess(monotonic() - start, .9)
            self.assertEqual(self.receipt(), "attempted")
        self.assertEqual(self.owner.begin().prior_status, "attempted")
        self.assertEqual(self.wb.db.execute("PRAGMA busy_timeout").fetchone()[0], 20000)


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY") and
                     os.getenv("DOT_TEST_REVIEW_PARENT_NETNS_FD"),
                     "requires private X11 and loopback")
class NativeReceiptTests(unittest.TestCase):
    def test_short_parallel_writer_does_not_lose_result_on_desktop_or_restart(self):
        # Stock launcher + real file picker, consent button, fixed loopback HTTP
        # responder and exact-task receipt. The only injected fault is another
        # connection holding SQLite's normal write reservation at finish.
        from evidence.desktop import test_product_attachment_mixed_ordinary_unix as native
        h = native.ProductAttachmentMixedOrdinaryUnix()
        self.addCleanup(h.doCleanups)
        self.enterContext(patch.object(native, "Q", QUESTION))
        self.enterContext(patch.object(native, "proposed", lambda: {"status":"missing","claims":[]}))
        h.setUp()
        h.stage_files(tuple((n, body, []) for n, body in DOCS))
        original = owners.AttachmentModelOwner.finish
        count = []
        def contended(owner, permit, outcome):
            begun, attempted = Event(), Event()
            failures = []
            def writer():
                try:
                    with closing(sqlite3.connect(h.db)) as db:
                        db.execute("BEGIN IMMEDIATE")
                        begun.set()
                        if not attempted.wait(2):
                            raise AssertionError("finish did not try to start a transaction")
                        sleep(.055)
                        db.commit()
                except Exception as exc:
                    failures.append(exc)
                    begun.set()
            def trace(sql):
                if sql == "BEGIN IMMEDIATE":
                    count.append(sql)
                    attempted.set()
            worker = Thread(target=writer)
            worker.start()
            self.assertTrue(begun.wait(2))
            with owner._wb.lock:
                owner._wb.db.set_trace_callback(trace)
            try:
                return original(owner, permit, outcome)
            finally:
                with owner._wb.lock:
                    owner._wb.db.set_trace_callback(None)
                worker.join(3)
                self.assertFalse(worker.is_alive())
                self.assertEqual(failures, [])

        def live(app):
            entry = app._product_attachment_entry
            if entry.reader is None:
                return False
            label = entry.reader.get("1.0", "end-1c")
            if "本次已结束" not in label:
                return False
            self.assertIn("未找到足够依据", label)
            self.assertEqual(h.attempts(), [(h.task, "received")])
            self.assertEqual(len(h.posts()), 1)
            return True

        with patch.object(owners.AttachmentModelOwner, "finish", contended):
            h.drive(h.new, h.attach, h.send_task, h.history, h.open_card, h.approve, live)
        self.assertGreaterEqual(len(count), 2)

        def resumed(app):
            if not app.chat_id:
                return False
            return h.history(app)

        def old(app):
            entry = app._product_attachment_entry
            if entry.reader is None:
                return False
            body = entry.reader.get("1.0","end-1c")
            self.assertIn("已收到过", body)
            self.assertIn("不会重新发送", body)
            self.assertEqual(len(h.posts()), 1)
            self.assertEqual(h.attempts(), [(h.task, "received")])
            return True

        h.drive(resumed, h.open_card, old)

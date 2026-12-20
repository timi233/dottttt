"""Dormant product primitive; ordinary integration below is a test adaptor only."""
from contextlib import closing
from pathlib import Path
from queue import Queue
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event, Thread
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI
from ordinary_request_drain import OrdinaryDrainResult, OrdinaryRequestDrain, OrdinaryStorageClosing
import server
from windows_launcher import Backend


class OrdinaryRequestDrainTests(unittest.TestCase):
    def test_pending_keeps_admission_sealed_until_same_borrow_leaves(self):
        gate = OrdinaryRequestDrain()
        with gate.borrow():
            self.assertIs(gate.seal_and_wait(timeout=0), OrdinaryDrainResult.CUSTODY_RETAINED)
            with self.assertRaises(OrdinaryStorageClosing):
                with gate.borrow():
                    self.fail("a new operation entered custody while draining")
        self.assertIs(gate.seal_and_wait(timeout=0), OrdinaryDrainResult.DRAINED)
        with self.assertRaises(OrdinaryStorageClosing):
            with gate.borrow():
                self.fail("drained storage reopened")

    def test_exception_releases_borrow_and_invalid_deadlines_do_not_start_close(self):
        gate = OrdinaryRequestDrain()
        for invalid in (False, None, -0.1, float("nan"), float("inf"), 10**100):
            with self.assertRaises(ValueError):
                gate.seal_and_wait(timeout=invalid)
        with self.assertRaisesRegex(LookupError, "synthetic handler"):
            with gate.borrow():
                raise LookupError("synthetic handler")
        self.assertIs(gate.seal_and_wait(timeout=0), OrdinaryDrainResult.DRAINED)

    def test_only_the_storage_owner_can_seal(self):
        gate = OrdinaryRequestDrain()
        outcomes = Queue()

        def not_owner():
            try:
                gate.seal_and_wait(timeout=0)
            except Exception as error:
                outcomes.put(type(error))

        worker = Thread(target=not_owner)
        worker.start()
        worker.join(4)
        self.assertFalse(worker.is_alive())
        self.assertIs(outcomes.get_nowait(), RuntimeError)
        with gate.borrow():
            pass
        self.assertIs(gate.seal_and_wait(timeout=0), OrdinaryDrainResult.DRAINED)

    def test_one_normal_http_response_keeps_ordinary_sqlite_owned_until_released(self):
        # The test adaptor borrows across one normal response without changing
        # the shipping service or granting the request any additional access.
        with TemporaryDirectory() as root:
            db = Path(root) / "synthetic.sqlite"
            backend = Backend(db, 0)
            real_server = server.ThreadingHTTPServer
            reply, receive = server.Handler.reply, server.Handler.do_GET
            receipt_entered, allow_reply, receipt_done = (Event() for _ in range(3))
            drain_reports, documents = Queue(), Queue()
            errors = []

            class AdmittedServer(real_server):
                def serve_forever(self, *args, **kwargs):
                    self.request_custody = OrdinaryRequestDrain()
                    super().serve_forever(*args, **kwargs)
                    drain_reports.put(self.request_custody.seal_and_wait(timeout=0.03))
                    # Model future ownership retained after the explicit result.
                    # Test coordination only: never close under an active borrow.
                    if not receipt_done.wait(8):
                        raise AssertionError("test did not release its synthetically paused response")
                    drained = self.request_custody.seal_and_wait(timeout=0)
                    if drained is not OrdinaryDrainResult.DRAINED:
                        raise AssertionError("owning thread still has a storage borrower")
                    drain_reports.put(drained)

            def guarded(handler):
                try:
                    with handler.server.request_custody.borrow():
                        return receive(handler)
                finally:
                    receipt_done.set()

            def hold_response(handler, status, body, *args, **kwargs):
                if handler.path == "/api/assistant":
                    receipt_entered.set()
                    if not allow_reply.wait(8):
                        raise AssertionError("test did not release its synthetically paused response")
                return reply(handler, status, body, *args, **kwargs)

            def run(call):
                try:
                    call()
                except Exception as error:
                    errors.append(error)

            with (patch.object(server, "ThreadingHTTPServer", AdmittedServer),
                  patch.object(server.Handler, "do_GET", new=guarded),
                  patch.object(server.Handler, "reply", new=hold_response),
                  patch.object(server, "ask_model", side_effect=AssertionError("no model")) as model):
                client = shutdown = None
                try:
                    port = backend.start()
                    client = Thread(target=run, args=(lambda: documents.put(
                        AssistantAPI(port).request("/api/assistant")),))
                    client.start()
                    self.assertTrue(receipt_entered.wait(4))
                    shutdown = Thread(target=run, args=(backend.close,))
                    shutdown.start()
                    self.assertIs(drain_reports.get(timeout=4), OrdinaryDrainResult.CUSTODY_RETAINED)
                    self.assertTrue(shutdown.is_alive())
                    self.assertFalse(receipt_done.is_set())
                    lease_path = db.with_name(db.name + ".service-lock")
                    with closing(sqlite3.connect(lease_path.as_uri() + "?mode=rw", uri=True, timeout=0)) as rival:
                        with self.assertRaises(sqlite3.OperationalError) as busy:
                            rival.execute("BEGIN IMMEDIATE")
                        self.assertEqual(busy.exception.sqlite_errorcode, sqlite3.SQLITE_BUSY)
                finally:
                    allow_reply.set()
                    if client is not None:
                        client.join(8)
                    if shutdown is not None:
                        shutdown.join(8)
                    else:
                        backend.close()

            model.assert_not_called()
            self.assertEqual(errors, [])
            self.assertFalse(client.is_alive() or shutdown.is_alive() or backend._thread.is_alive())
            self.assertFalse(backend._server.workbench.worker.is_alive())
            self.assertIs(drain_reports.get_nowait(), OrdinaryDrainResult.DRAINED)
            response = documents.get_nowait()
            self.assertEqual((response["threads"], response["model_enabled"]), ([], False))
            with self.assertRaisesRegex(sqlite3.ProgrammingError, "closed"):
                _ = backend._server.workbench.db.in_transaction
            with closing(sqlite3.connect(lease_path.as_uri() + "?mode=rw", uri=True, timeout=0)) as rival:
                rival.execute("BEGIN IMMEDIATE")
                rival.rollback()


if __name__ == "__main__":
    unittest.main()

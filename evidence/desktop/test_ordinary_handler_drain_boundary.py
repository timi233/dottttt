"""Locate the ordinary handler-drain boundary, without enabling fresh custody.

At 46c115f, server.serve binds at 2027, runs the loop at 2101 and closes
stores at 2104–2127. Backend.close at windows_launcher.py:124–133 stops
the loop but Python's daemon request handlers are not joined by close.
An integrated provider needs a drain between loop exit and store/native
release, with no new authority or route. Keep Known Folder + LOCALAPPDATA
matching intact; this is a temporary ordinary SQLite service, not Windows
native custody, a launcher change, or an installed test.
"""
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event, Thread
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI
import server
from windows_launcher import Backend


class OrdinaryHandlerDrainBoundary(unittest.TestCase):
    def test_accepted_read_drains_before_store_close_only_with_a_drain_owner(self):
        for drain in (False, True):
            with self.subTest(drain_at_service_loop_boundary=drain), TemporaryDirectory() as root:
                self._observe(Path(root) / "ordinary.sqlite", drain)

    def _observe(self, db, drain):
        backend = Backend(db, 0)
        paused, allow_reply, finished, stopped, closed = (Event() for _ in range(5))
        outputs, errors = [], []
        real_server = server.ThreadingHTTPServer
        handle, finish = server.AssistantAPI.handle, server.Handler.finish

        class ObserveLoop(real_server):
            def serve_forever(self, *args, **kwargs):
                super().serve_forever(*args, **kwargs)
                stopped.set()
                # Test-only model of explicitly owning one admitted handler.
                if drain and not finished.wait(8):
                    raise AssertionError("fixture did not finish its ordinary GET")

        def hold_after_read(service, method, path, *args, **kwargs):
            result = handle(service, method, path, *args, **kwargs)
            if service is backend._server.assistant and (method, path) == ("GET", "/api/assistant"):
                # This legitimate read has already exited its SQLite work.
                paused.set()
                if not allow_reply.wait(8):
                    raise AssertionError("fixture did not release its ordinary response")
            return result

        def observe_finish(handler):
            try:
                return finish(handler)
            finally:
                if handler.server is backend._server and getattr(handler, "path", None) == "/api/assistant":
                    finished.set()

        def client(port):
            try:
                outputs.append(AssistantAPI(port).request("/api/assistant"))
            except Exception as error:
                errors.append(error)

        def shutdown():
            try:
                backend.close()
            except Exception as error:
                errors.append(error)
            finally:
                closed.set()

        with (patch.object(server, "ThreadingHTTPServer", ObserveLoop),
              patch.object(server.AssistantAPI, "handle", new=hold_after_read),
              patch.object(server.Handler, "finish", new=observe_finish),
              patch.object(server, "ask_model", side_effect=AssertionError("no model")) as model):
            reader = closer = None
            try:
                port = backend.start()
                reader = Thread(target=client, args=(port,))
                reader.start()
                self.assertTrue(paused.wait(4))
                closer = Thread(target=shutdown)
                closer.start()
                self.assertTrue(stopped.wait(5))
                if drain:
                    self.assertFalse(closed.is_set())
                    self.assertFalse(finished.is_set())
                    self.assertFalse(backend._server.workbench.db.in_transaction)
                else:
                    self.assertTrue(closed.wait(5))
                    self.assertFalse(finished.is_set())
                    with self.assertRaisesRegex(sqlite3.ProgrammingError, "closed"):
                        _ = backend._server.workbench.db.in_transaction
            finally:
                allow_reply.set()
                if reader is not None:
                    reader.join(8)
                if closer is not None:
                    closer.join(8)
                else:
                    backend.close()

        model.assert_not_called()
        self.assertTrue(finished.is_set())
        self.assertTrue(closed.is_set())
        self.assertFalse(reader.is_alive() or closer.is_alive() or backend._thread.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual([(row["threads"], row["model_enabled"]) for row in outputs], [([], False)])


if __name__ == "__main__":
    unittest.main()

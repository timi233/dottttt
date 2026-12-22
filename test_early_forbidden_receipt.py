"""One denied request, one complete receipt, no dispatch or replay."""
from contextlib import closing
from email.message import Message
from http.client import HTTPConnection, HTTPResponse
from threading import Event, Thread
from unittest import TestCase
from unittest.mock import Mock, patch

from server import Handler, ThreadingHTTPServer


class EarlyForbiddenReceipt(TestCase):
    def test_complete_status_before_the_separate_small_body_is_sent(self):
        sent_body, returned = Event(), Event()
        discarded = []
        class Observe(Handler):
            def _finish_early_forbidden(handler):
                reader = handler.rfile
                class CountOnly:
                    def read1(self, size):
                        part = reader.read1(size)
                        discarded.append(len(part))
                        return part
                try:
                    if sent_body.wait(3):
                        handler.rfile = CountOnly()
                        super()._finish_early_forbidden()
                finally:
                    handler.rfile = reader
                    returned.set()

        with ThreadingHTTPServer(("127.0.0.1", 0), Observe) as service:
            work = service.workbench = Mock(spec=[])
            worker = Thread(target=service.handle_request, daemon=True)
            worker.start()
            try:
                with closing(HTTPConnection("127.0.0.1", service.server_port, timeout=3)) as client:
                    # Normal length-delimited POST, intentionally no browser Origin.
                    # Hold the body to establish that the server decides and sends
                    # the original refusal before trying to receive it.
                    body = b'{"cell":"A3"}'
                    client.putrequest("POST", "/api/tasks/" + "a" * 32 + "/sources/0/cell")
                    client.putheader("Content-Type", "application/json")
                    client.putheader("Content-Length", str(len(body)))
                    client.endheaders()
                    # Own the connection until the same socket's final body
                    # is sent; the normal HTTP/1.0 getresponse closes its writer.
                    with closing(HTTPResponse(client.sock)) as response:
                        response.begin()
                        self.assertEqual(response.status, 403)
                        self.assertIsNone(response.getheader("Access-Control-Allow-Origin"))
                        self.assertIn(b"error", response.read())
                        client.sock.sendall(body)
                        sent_body.set()
                self.assertTrue(returned.wait(3))
                self.assertEqual(sum(discarded), len(body))
                self.assertEqual(work.mock_calls, [])
            finally:
                sent_body.set()
                worker.join(3)
            self.assertFalse(worker.is_alive())

    def test_receipt_drain_is_byte_and_deadline_bounded(self):
        handler = object.__new__(Handler)
        handler.headers = Message()
        handler.headers["Content-Length"] = "14"
        handler.connection = Mock()
        handler.wfile, handler.rfile = Mock(), Mock()
        handler.rfile.read1.side_effect = [b"a", b"bc"]
        with patch("server.monotonic", side_effect=[10, 10, 10.08, 10.21]):
            handler._finish_early_forbidden()
        self.assertEqual([c.args for c in handler.rfile.read1.call_args_list], [(14,), (13,)])
        self.assertEqual(handler.connection.shutdown.call_count, 1)
        self.assertEqual(handler.wfile.flush.call_count, 1)

    def test_no_drain_for_unknown_or_out_of_scope_body(self):
        for lengths, coding in (([], []), (["8192"], []), (["12", "12"], []),
                                (["12"], ["chunked"]), (["0"], [])):
            with self.subTest(lengths=lengths, coding=coding):
                handler = object.__new__(Handler)
                handler.headers = Message()
                for length in lengths:
                    handler.headers["Content-Length"] = length
                for value in coding:
                    handler.headers["Transfer-Encoding"] = value
                handler.connection, handler.wfile, handler.rfile = Mock(), Mock(), Mock()
                handler._finish_early_forbidden()
                self.assertEqual(handler.rfile.mock_calls + handler.wfile.mock_calls, [])
                self.assertEqual(handler.connection.mock_calls, [])

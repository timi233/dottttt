"""Real loopback HTTP tests using only an in-process synthetic provider."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler
import json
from threading import Event, Lock, Thread
from time import monotonic
from types import MappingProxyType
import unittest
from unittest.mock import patch

from assistant_api import MODEL_ERROR, OFFLINE
from mobile_loopback_text_provider import LocalMobileTextUnavailable, LoopbackMobileTextProvider
from mobile_model_call import MobileModelCallBoundary
from mobile_model_context import MobileModelContext
from server import ThreadingHTTPServer


_USER = "你好，不要改变这段文字。"
_ANSWER = "这是本地合成回答。"
_STOP = {"finish_reason": "stop", "message": {"role": "assistant", "content": _ANSWER}}


def _context(*texts):
    return MobileModelContext(tuple(MappingProxyType({"role": "user", "text": t}) for t in texts))


def _json(doc):
    return json.dumps(doc, ensure_ascii=False).encode("utf-8")


def _emit(handler, body, *, status=200, media="application/json; charset=utf-8",
          declared_length=None, location=None):
    handler.send_response(status)
    handler.send_header("Content-Type", media)
    handler.send_header("Content-Length", str(len(body) if declared_length is None else declared_length))
    handler.send_header("Connection", "close")
    if location is not None:
        handler.send_header("Location", location)
    handler.end_headers()
    handler.wfile.write(body)


def _good(handler):
    _emit(handler, _json({"choices": [_STOP]}))


class _SyntheticServer(ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False

    def handle_error(self, request, client_address):
        # The fixtures deliberately interrupt some local responses.
        self.fixture_errors += 1


@contextmanager
def _server(respond):
    calls = []
    lock = Lock()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def do_POST(self):
            try:
                self.connection.settimeout(4)
                raw = self.rfile.read(int(self.headers["Content-Length"]))
                with lock:
                    calls.append((self.path, dict(self.headers), json.loads(raw)))
                respond(self)
            except (OSError, TimeoutError):
                pass  # Synthetic client deliberately cancels some replies.

    with _SyntheticServer(("127.0.0.1", 0), Handler) as server:
        server.fixture_errors = 0
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        try:
            yield server.server_address[1], calls
        finally:
            server.shutdown()
            thread.join(3)
            if thread.is_alive() or server.fixture_errors:
                raise AssertionError("synthetic loopback fixture did not close cleanly")


class MobileLoopbackTextProviderTests(unittest.TestCase):
    def test_single_prompt_wire_shape_and_complete_plain_reply(self):
        with _server(_good) as (port, calls):
            adapter = LoopbackMobileTextProvider("synthetic-model", port, enabled=True)
            self.assertEqual(adapter(_context(" " + _USER + " ")), _ANSWER)
            self.assertEqual(len(calls), 1)
            path, headers, payload = calls[0]
            self.assertEqual(path, "/v1/chat/completions")
            self.assertEqual(headers["Host"], f"127.0.0.1:{port}")
            self.assertEqual(headers["Connection"], "close")
            self.assertFalse({k.lower() for k in headers} &
                             {"authorization", "cookie", "proxy-authorization"})
            self.assertEqual(set(payload), {"model", "stream", "max_tokens", "messages"})
            self.assertEqual(payload["model"], "synthetic-model")
            self.assertIs(payload["stream"], False)
            self.assertEqual(payload["max_tokens"], 1536)
            self.assertEqual(len(payload["messages"]), 2)
            self.assertEqual(payload["messages"][0]["role"], "system")
            self.assertEqual(payload["messages"][1], {"role": "user", "content": " " + _USER + " "})

    def test_default_off_and_non_exact_private_context_never_connect(self):
        with _server(_good) as (port, calls):
            for adapter in (LoopbackMobileTextProvider("fixture", port),
                            LoopbackMobileTextProvider("fixture", port, enabled=1)):
                with self.assertRaisesRegex(LocalMobileTextUnavailable, "^disabled$"):
                    adapter(_context(_USER))
            live = LoopbackMobileTextProvider("fixture", port, enabled=True)
            wrong = [None, _context(), _context("older user", _USER), _context("\0"),
                     _context("x" * 8_001), _context("\ud800"),
                     MobileModelContext((MappingProxyType({"role": "assistant", "text": _USER}),)),
                     MobileModelContext(({"role": "user", "text": _USER},)),
                     MobileModelContext((MappingProxyType({"role": "user", "text": _USER,
                                                           "memory": "private"}),)),
                     MobileModelContext((MappingProxyType({"role": "user", "text": _USER,
                                                           "attachment": "private"}),))]
            for invalid in wrong:
                with self.subTest(context_type=type(invalid)):
                    with self.assertRaisesRegex(LocalMobileTextUnavailable, "^invalid_context$"):
                        live(invalid)
            self.assertEqual(calls, [])

    def test_improper_local_runtime_config_is_not_a_url_or_credential(self):
        for bad in ("http://127.0.0.1:8000", "8000", True, 0, 65_536):
            with self.subTest(port=bad):
                with self.assertRaisesRegex(ValueError, "port"):
                    LoopbackMobileTextProvider("fixture", bad, enabled=True)
        for bad in ("", "\n", "\ud800", "x" * 129):
            with self.assertRaisesRegex(ValueError, "model name"):
                LoopbackMobileTextProvider(bad)
        for bad in (0, 61, float("nan"), float("inf"), True):
            with self.assertRaisesRegex(ValueError, "timeout"):
                LoopbackMobileTextProvider("fixture", timeout_seconds=bad)

    def test_offline_http_errors_and_redirects_are_never_text_or_retried(self):
        # A bound-but-not-listening port may stall rather than refuse on Darwin.
        # Exercise the actual refusal mapping deterministically; below, real
        # loopback sockets still cover HTTP errors/redirects, and a separate
        # real-wire test exercises the exact deadline for a stalled model.
        with patch("http.client.HTTPConnection.connect", autospec=True,
                   side_effect=ConnectionRefusedError) as dial:
            unavailable = LoopbackMobileTextProvider("fixture", 11434, enabled=True)
            with self.assertRaisesRegex(LocalMobileTextUnavailable, "^unavailable$"):
                unavailable(_context(_USER))
            self.assertEqual(1, dial.call_count)
            self.assertEqual(("127.0.0.1", 11434),
                             (dial.call_args.args[0].host, dial.call_args.args[0].port))

        for status in (302, 503):
            with self.subTest(status=status):
                with _server(lambda h: _emit(h, b"{}", status=status,
                                             location="/must-not-follow")) as (port, calls):
                    with self.assertRaisesRegex(LocalMobileTextUnavailable, "^unavailable$"):
                        LoopbackMobileTextProvider("fixture", port, enabled=True)(_context(_USER))
                    self.assertEqual(len(calls), 1)

    def test_non_reply_tools_sentinels_truncated_and_over_limit_are_rejected(self):
        def doc(*, reason="stop", **message_parts):
            choice = {"finish_reason": reason,
                      "message": {"role": "assistant", "content": _ANSWER, **message_parts}}
            return _json({"choices": [choice]})

        bodies = [
            b"not JSON", b'{"choices":[]}', b'{"choices":[],"choices":[]}', b'{"choices":NaN}',
            _json({"choices": [_STOP, _STOP]}), _json({"choices": [_STOP], "error": "not a reply"}),
            doc(reason="length"), doc(reason=None), doc(role="tool"), doc(content=None),
            doc(content=[]), doc(content=""), doc(content=" \t\r\n"), doc(content="\0"),
            doc(content=OFFLINE), doc(content=MODEL_ERROR),
            doc(tool_calls=[{"type": "function"}]), doc(function_call={}),
            doc(refusal="not available"), doc(audio={}),
            doc(content="a" * 16_001), doc(content="界" * 11_000),
        ]
        eligible = _json({"choices": [_STOP]})
        responses = [(body, {}) for body in bodies] + [
            (eligible, {"media": "text/event-stream"}),
            (eligible, {"declared_length": 128 * 1024 + 1}),
            (eligible, {"declared_length": len(eligible) + 17}),
        ]
        queued = iter(responses)

        def reply(handler):
            body, options = next(queued)
            _emit(handler, body, **options)

        with _server(reply) as (port, calls):
            adapter = LoopbackMobileTextProvider("fixture", port, enabled=True)
            for index in range(len(responses)):
                with self.subTest(response=index):
                    with self.assertRaisesRegex(LocalMobileTextUnavailable, "^no_reply$"):
                        adapter(_context(_USER))
            self.assertEqual(len(calls), len(responses))

    def test_explicit_chunked_framing_can_only_return_one_complete_reply(self):
        data = _json({"choices": [_STOP]})

        def chunk(part):
            return f"{len(part):x}\r\n".encode() + part + b"\r\n"

        prefix = chunk(data[:31]) + chunk(data[31:])
        endings = [
            prefix + b"0\r\n\r\n",            # valid complete reply
            prefix + b"0\r\n",                 # missing terminal CRLF
            prefix + b"0\r\nMalformed: extra\r\n\r\n",  # trailers are unsupported
            prefix + b"+0\r\n\r\n",            # false zero-chunk size
            prefix + b"0;extra=1\r\n\r\n",     # extensions are unsupported
            prefix + b"20001\r\n",             # too large, never read that payload
            prefix + b"2\r\nx",                # cut-off chunk body
            prefix + b"1\r\nxX\n0\r\n\r\n",   # bad delimiter after body
            chunk(b" ") * 1025 + prefix + b"0\r\n\r\n",  # too many chunks
        ]
        remaining = iter(endings)

        def reply(handler):
            handler.send_response(200)
            handler.send_header("Content-Type", "application/json")
            handler.send_header("Transfer-Encoding", "chunked")
            handler.send_header("Connection", "close")
            handler.end_headers()
            handler.wfile.write(next(remaining))

        with _server(reply) as (port, calls):
            adapter = LoopbackMobileTextProvider("fixture", port, enabled=True)
            self.assertEqual(adapter(_context(_USER)), _ANSWER)
            for index in range(1, len(endings)):
                with self.subTest(bad_chunk=index):
                    with self.assertRaisesRegex(LocalMobileTextUnavailable, "^no_reply$"):
                        adapter(_context(_USER))
            self.assertEqual(len(calls), len(endings))

    def test_wall_clock_timeout_closes_a_locally_stalled_body_and_releases_slot(self):
        began, stop = Event(), Event()

        def stalled(handler):
            raw = _json({"choices": [_STOP]})
            handler.send_response(200)
            handler.send_header("Content-Type", "application/json")
            handler.send_header("Content-Length", str(len(raw)))
            handler.send_header("Connection", "close")
            handler.end_headers()
            handler.wfile.write(raw[:1])
            began.set()
            # Progress is frequent, so only the absolute watchdog will stop
            # this response within one budget.
            for _ in range(160):
                if stop.wait(0.024):
                    return
                handler.wfile.write(b" ")

        def respond(handler):
            stalled(handler) if not began.is_set() else _good(handler)

        with _server(respond) as (port, calls):
            try:
                adapter = LoopbackMobileTextProvider("fixture", port, enabled=True, timeout_seconds=0.6)
                before = monotonic()
                with self.assertRaisesRegex(LocalMobileTextUnavailable, "^timeout$"):
                    adapter(_context(_USER))
                self.assertTrue(began.is_set())
                self.assertLess(monotonic() - before, 3.5)
                self.assertEqual(adapter(_context(_USER)), _ANSWER)
                self.assertEqual(len(calls), 2)
            finally:
                stop.set()

    def test_only_one_in_flight_without_wait_queue_or_retry(self):
        began, release = Event(), Event()

        def respond(handler):
            began.set()
            if release.wait(4):
                _good(handler)

        with _server(respond) as (port, calls):
            adapter = LoopbackMobileTextProvider("fixture", port, enabled=True, timeout_seconds=5)
            outcome = []

            def first():
                try:
                    outcome.append(adapter(_context(_USER)))
                except Exception as error:
                    outcome.append(error)

            thread = Thread(target=first)
            thread.start()
            try:
                self.assertTrue(began.wait(3))
                with self.assertRaisesRegex(LocalMobileTextUnavailable, "^busy$"):
                    adapter(_context("不能另开一条"))
                self.assertEqual(len(calls), 1)
            finally:
                release.set()
                thread.join(6)
            self.assertFalse(thread.is_alive())
            self.assertEqual(outcome, [_ANSWER])

    def test_existing_call_boundary_will_not_save_adapter_errors_as_drafts(self):
        with _server(lambda h: _emit(h, b"{}", status=500)) as (port, calls):
            token = b"a" * 32
            boundary = MobileModelCallBoundary(
                authority_gate=Lock(), live_authority=lambda: token, enabled=True,
                local_provider=LoopbackMobileTextProvider("fixture", port, enabled=True),
            )
            self.assertIsNone(boundary.run(_context(_USER), expected_authority=token,
                                           deadline=monotonic() + 5))
            self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()

"""Compose real private mobile consent, SQLite and a synthetic loopback model.

This uses only an ephemeral 127.0.0.1 listener and a fresh temporary workspace.
It never mounts mobile routes, contacts a configured model, or uses real data.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread
import unittest
from uuid import uuid4

from assistant_store import AssistantStore
from mobile_grants import MobileGrantStore
from mobile_loopback_text_provider import LoopbackMobileTextProvider
from mobile_model_coordinator import (
    MobileModelCoordinator, TrustedMobileCompletedReplyRequest, TrustedMobileModelRequest,
)
from mobile_model_live_consent import MobileModelLiveConsent
from mobile_readonly_protocol import TrustedMobileEndpoint
from mobile_sessions import MobileSessionStore


_ANSWER = "这是隔离回环模型的合成回复。"
_PRIVATE = ("全局记忆不得发送", "同会话上一条用户记录不得发送",
            "同会话上一条助手回复不得发送", "其他会话正文不得发送")


@contextmanager
def _synthetic_provider(respond, *, answer=None):
    requests = []
    gate = Lock()

    def captured():
        with gate:
            return tuple(requests)

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_args):
            pass

        def do_POST(self):
            self.connection.settimeout(4)
            raw = self.rfile.read(int(self.headers["Content-Length"]))
            request = json.loads(raw)
            with gate:
                requests.append((self.path, request))
            status = respond(request)
            body = ({"choices": [{"finish_reason": "stop",
                                  "message": {"role": "assistant",
                                              "content": _ANSWER if answer is None else answer(request)}}]}
                    if status == 200 else {"error": "synthetic provider not available"})
            encoded = json.dumps(body, ensure_ascii=False).encode("utf-8")
            try:
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(encoded)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(encoded)
            except OSError:
                # A timed-out synthetic client may already have closed its socket.
                pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        worker.start()
        try:
            yield server.server_address[1], captured
        finally:
            server.shutdown()
            worker.join(5)
            if worker.is_alive():
                raise AssertionError("synthetic provider did not stop")


class MobileLocalProviderComposedTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory(prefix="dot-local-provider-smoke-")))
        self.app = AssistantStore(root / "assistant.sqlite")
        self.addCleanup(self.app.close)
        self.session_path = root / "mobile.sqlite"
        self.sessions = self._sessions()
        self.grants = MobileGrantStore(self.sessions)
        self.endpoint = TrustedMobileEndpoint("https://127.0.0.1:46133")
        self.guard = self._guard(self.grants)
        self.gate = Lock()
        self.thread = self.app.new_thread("合成权限定向会话")["id"]
        self.other = self.app.new_thread("另一个会话")["id"]
        self.app.save_memory(_PRIVATE[0])
        self.app.append(self.thread, "user", _PRIVATE[1])
        self.app.append(self.thread, "assistant", _PRIVATE[2])
        self.app.append(self.other, "user", _PRIVATE[3])

    def _sessions(self):
        return MobileSessionStore(self.session_path, "local-provider-composed-fixture",
                                  now=lambda: 1700000000)

    def _guard(self, grants):
        return MobileModelLiveConsent(grants, endpoint=self.endpoint, enabled=True,
                                      binding_key=bytes(range(32)))

    def _pair(self):
        claim = self.sessions.claim_invite(self.sessions.new_invite())
        self.assertTrue(self.sessions.approve_pair(self.sessions.pending_pair().pair_id,
                                                   claim.comparison_code))
        device = self.sessions.redeem_claim(claim.claim_secret)
        self.assertTrue(self.grants.replace(device.device_id, thread_ids=frozenset({self.thread})))
        proof = self.guard.grant_send(device.device_id, self.thread, confirmed=True)
        with self.guard.submission(received_on=self.endpoint, origin=self.endpoint.origin,
                session_secret=device.session_secret, csrf_secret=device.csrf_secret,
                thread_id=self.thread, consent_reference=proof.reference) as authority:
            self.assertIsNotNone(authority)
        return device, proof, authority

    def _service(self, port, authority):
        @contextmanager
        def authorize(request):
            if request.thread_id != self.thread:
                yield None
                return
            with self.guard.revalidate(authority) as live:
                yield live.origin_binding if live is not None else None

        return MobileModelCoordinator(
            self.app, authority_gate=self.gate, authorize=authorize,
            local_provider=LoopbackMobileTextProvider("synthetic", port, enabled=True,
                                                       timeout_seconds=12),
            enabled=True,
        )

    def _messages(self, thread_id):
        with self.app._tx():
            return [tuple(row) for row in self.app._db.execute(
                "SELECT role,text FROM assistant_messages WHERE thread_id=? ORDER BY rowid",
                (thread_id,),
            )]

    def test_exact_device_and_thread_send_one_current_text_and_replay_only_receipt(self):
        device, proof, allowed = self._pair()
        _, _, wrong_device = self._pair()
        text = "只发送这条批准的文字。\n下一行也必须保留。"
        request = TrustedMobileModelRequest(self.thread, str(uuid4()), text, allowed.origin_binding)
        read = TrustedMobileCompletedReplyRequest(self.thread, request.operation_id, text,
                                                    allowed.origin_binding)
        with _synthetic_provider(lambda _: 200) as (port, captured):
            service = self._service(port, allowed)
            other_phone = self._service(port, wrong_device)
            wrong_thread = TrustedMobileModelRequest(self.other, str(uuid4()), text,
                                                      allowed.origin_binding)
            self.assertIsNone(service.submit(wrong_thread))
            self.assertIsNone(other_phone.submit(request))
            self.assertEqual(captured(), ())

            complete = {"state": "complete", "attempts": 1, "retryable": False}
            self.assertEqual(service.submit(request), complete)
            self.assertEqual(service.status(request), complete)
            self.assertEqual(service.read_completed_reply(read, expected_attempts=1), _ANSWER)
            self.assertEqual(service.submit(request), complete)
            self.assertIsNone(other_phone.status(request))
            self.assertIsNone(other_phone.read_completed_reply(read, expected_attempts=1))
            altered = TrustedMobileModelRequest(self.thread, request.operation_id, "改写的请求",
                                                allowed.origin_binding)
            self.assertIsNone(service.submit(altered))

            (path, payload), = captured()
            self.assertEqual(path, "/v1/chat/completions")
            self.assertEqual(set(payload), {"model", "stream", "max_tokens", "messages"})
            roles = payload["messages"]
            self.assertEqual(roles[0]["role"], "system")
            self.assertEqual(roles[1:], [{"role": "user", "content": text}])
            wire = json.dumps(payload, ensure_ascii=False)
            for unused in (*_PRIVATE, device.device_id, self.thread, self.other,
                           device.session_secret, device.csrf_secret, proof.reference):
                self.assertNotIn(unused, wire)

        self.assertEqual(self._messages(self.thread),
                         [("user", _PRIVATE[1]), ("assistant", _PRIVATE[2]),
                          ("user", text), ("assistant", _ANSWER)])
        self.assertEqual(self._messages(self.other), [("user", _PRIVATE[3])])

    def test_http_503_keeps_only_user_text_and_does_not_report_success_or_retry(self):
        _, _, allowed = self._pair()
        text = "合成服务错误不会被保存为回复"
        request = TrustedMobileModelRequest(self.thread, str(uuid4()), text, allowed.origin_binding)
        read = TrustedMobileCompletedReplyRequest(self.thread, request.operation_id, text,
                                                    allowed.origin_binding)
        with _synthetic_provider(lambda _: 503) as (port, captured):
            service = self._service(port, allowed)
            self.assertIsNone(service.submit(request))
            running = {"state": "running", "attempts": 1, "retryable": False}
            self.assertEqual(service.status(request), running)
            self.assertEqual(service.submit(request), running)
            self.assertIsNone(service.read_completed_reply(read, expected_attempts=1))

            # Inspect the durable boundary at the exact recorded lease time,
            # without sleeping or making time move for authorization.
            status = self.app.turn_status(self.thread, request.operation_id)
            lease = datetime.fromisoformat(status["lease_until"])
            with self.gate, self.guard.revalidate(allowed) as still_allowed:
                self.assertIsNotNone(still_allowed)
                self.assertEqual(self.app.mobile_model_turn_ack(
                    self.thread, request.operation_id, origin_binding=still_allowed.origin_binding,
                    now=lease), {"state": "unknown", "attempts": 1, "retryable": True})
            self.assertEqual(len(captured()), 1)

        self.assertEqual(self._messages(self.thread),
                         [("user", _PRIVATE[1]), ("assistant", _PRIVATE[2]), ("user", text)])

    def test_native_revoke_during_http_response_drops_late_success_without_waiting(self):
        device, _, allowed = self._pair()
        authority_other_connection = self._guard(MobileGrantStore(self._sessions()))
        started, release = Event(), Event()
        text = "撤销时只应保留这条已接受的问题"
        request = TrustedMobileModelRequest(self.thread, str(uuid4()), text, allowed.origin_binding)
        read = TrustedMobileCompletedReplyRequest(self.thread, request.operation_id, text,
                                                    allowed.origin_binding)

        def respond(_):
            started.set()
            return 200 if release.wait(9) else 503

        with _synthetic_provider(respond) as (port, captured):
            service = self._service(port, allowed)
            with ThreadPoolExecutor(max_workers=2) as pool:
                in_flight = pool.submit(service.submit, request)
                try:
                    self.assertTrue(started.wait(5))
                    revoked = pool.submit(authority_other_connection.revoke_send,
                                           device.device_id, self.thread)
                    self.assertTrue(revoked.result(timeout=3))
                    self.assertFalse(in_flight.done())
                    self.assertIsNone(service.status(request))
                finally:
                    release.set()
                self.assertIsNone(in_flight.result(timeout=5))
            self.assertIsNone(service.read_completed_reply(read, expected_attempts=1))
            self.assertIsNone(service.submit(request))
            self.assertEqual(len(captured()), 1)

        self.assertEqual(self._messages(self.thread),
                         [("user", _PRIVATE[1]), ("assistant", _PRIVATE[2]), ("user", text)])


if __name__ == "__main__":
    unittest.main()

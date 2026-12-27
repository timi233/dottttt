"""Real loopback TLS with synthetic owners; never call a model or connect a phone."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest import TestCase, skipUnless
from unittest.mock import patch
from uuid import uuid4

from mobile_first_party_host import (
    HISTORY_BOOTSTRAP_HEADER, HISTORY_BOOTSTRAP_ROUTE, HISTORY_READ_HEADER, HISTORY_READ_ROUTE,
    open_first_party_mobile_host,
)
from mobile_loopback_text_provider import LoopbackMobileTextProvider
import test_mobile_first_party_history_host as wire


@skipUnless(wire.OPENSSL, "synthetic first-party TLS requires OpenSSL")
class HistoryViewEgress(TestCase):
    setUp = wire.NativeHistoryHostTest.setUp
    post = wire.NativeHistoryHostTest.post
    pair = wire.NativeHistoryHostTest.pair

    def prepare(self):
        self.app.begin_turn(self.thread, str(uuid4()), "桌面上亲自确认的合成记录", _fixed_offline=True)
        host = self.enterContext(open_first_party_mobile_host(
            enabled=True, assistant=self.app, workbench=self.workbench, thread_id=self.thread,
            cert_file=self.cert, key_file=self.key, verify_private_directory=lambda _: True,
            local_model=LoopbackMobileTextProvider("unused", 1, enabled=True), enable_history_view=True))
        phone, cookie = self.pair(host)
        controls = host.history_controls
        self.assertTrue(controls.grant(phone, confirmed=True, _shown=controls.snapshot(phone)))
        status, info, _ = self.post(host, HISTORY_BOOTSTRAP_ROUTE, {}, cookie=cookie,
                                   extra={HISTORY_BOOTSTRAP_HEADER: "v1"})
        self.assertEqual(status, 200)
        return host, phone, cookie, info["history_proof"]

    def test_revocation_after_materialization_before_actual_tls_egress(self):
        host, phone, cookie, proof = self.prepare()
        ready, release = Event(), Event()
        original = host._server._emit
        def gated(sock, target, reply, body):
            if target == HISTORY_READ_ROUTE and reply.status == 200:
                ready.set()
                if not release.wait(3):
                    raise AssertionError("test egress handoff timed out")
            return original(sock, target, reply, body)
        with patch.object(host._server, "_emit", gated), ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(self.post, host, HISTORY_READ_ROUTE, {}, cookie=cookie, extra={HISTORY_READ_HEADER:proof})
            try:
                self.assertTrue(ready.wait(2))
                port = host.history_controls
                self.assertTrue(port.revoke(phone, confirmed=True, _shown=port.snapshot(phone)))
                self.assertTrue(port.grant(phone, confirmed=True, _shown=port.snapshot(phone)))
            finally:
                release.set()
            self.assertEqual(future.result(timeout=4), (403, {"status":"denied"}, None))

    def test_source_change_withdraws_bootstrap_and_content_then_owner_can_revoke(self):
        host, phone, cookie, proof = self.prepare()
        with self.app._tx(True):
            self.app._db.execute("UPDATE assistant_messages SET text=? WHERE thread_id=? AND role='user'",
                                 ("修改后的合成记录未获确认", self.thread))
        for path, header, value in [(HISTORY_READ_ROUTE,HISTORY_READ_HEADER,proof),
                                    (HISTORY_BOOTSTRAP_ROUTE,HISTORY_BOOTSTRAP_HEADER,"v1")]:
            self.assertEqual(self.post(host,path,{},cookie=cookie,extra={header:value}),
                             (403, {"status":"denied"}, None))
        view = host.history_controls.snapshot(phone)
        self.assertEqual((view.state, view.messages), ("shared", ()))
        self.assertTrue(host.history_controls.revoke(phone, confirmed=True, _shown=view))

    def test_extra_proof_incorrect_origin_and_unexpected_body_do_not_read(self):
        host, _, cookie, proof = self.prepare()
        for data, extra in [({}, {HISTORY_READ_HEADER:proof,HISTORY_BOOTSTRAP_HEADER:"v1"}),
                            ({"thread_id":self.thread}, {HISTORY_READ_HEADER:proof}),
                            ({}, {HISTORY_READ_HEADER:proof, "Origin":"https://invalid.example"})]:
            self.assertEqual(self.post(host,HISTORY_READ_ROUTE,data,cookie=cookie,extra=extra),
                             (403, {"status":"denied"}, None))

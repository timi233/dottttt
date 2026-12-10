"""Actual on-disk mobile authorization + turn coordinator with an in-process fixture."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock
from uuid import uuid4
import unittest

from assistant_store import AssistantStore
from mobile_grants import MobileGrantStore
from mobile_model_coordinator import MobileModelCoordinator, TrustedMobileModelRequest
from mobile_model_live_consent import MobileModelLiveConsent
from mobile_readonly_protocol import TrustedMobileEndpoint
from mobile_sessions import MobileSessionStore


class MobileModelComposedTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.assistant = AssistantStore(str(root / "assistant.sqlite"))
        self.addCleanup(self.assistant.close)
        self.session_path = root / "mobile.sqlite"
        self.sessions = self._sessions()
        self.grants = MobileGrantStore(self.sessions)
        self.endpoint = TrustedMobileEndpoint("https://127.0.0.1:43210")
        self.guard = self._guard(self.grants)
        self.thread = self.assistant.new_thread("合成续聊")["id"]
        self.other = self.assistant.new_thread("不共享的合成对话")["id"]
        self.assistant.save_memory("不得进入手机模型的合成记忆")
        self.assistant.append(self.other, "user", "另一会话的合成信息")
        self.gate = Lock()

    def _sessions(self):
        return MobileSessionStore(self.session_path, "composed-model-fixture", now=lambda: 1700000000)

    def _guard(self, grants):
        return MobileModelLiveConsent(grants, endpoint=self.endpoint, binding_key=bytes(range(32)), enabled=True)

    def _pair(self):
        claim = self.sessions.claim_invite(self.sessions.new_invite())
        self.assertTrue(self.sessions.approve_pair(self.sessions.pending_pair().pair_id, claim.comparison_code))
        device = self.sessions.redeem_claim(claim.claim_secret)
        self.assertTrue(self.grants.replace(device.device_id, thread_ids=frozenset({self.thread})))
        return device

    def _authority(self, device, receipt):
        with self.guard.submission(received_on=self.endpoint, origin=self.endpoint.origin,
                session_secret=device.session_secret, csrf_secret=device.csrf_secret,
                thread_id=self.thread, consent_reference=receipt.reference) as authority:
            return authority

    def _coordinator(self, authority, provider):
        @contextmanager
        def authorize(request):
            if authority is None or request.thread_id != authority._thread_id:
                yield None
                return
            with self.guard.revalidate(authority) as live:
                yield live.origin_binding if live is not None else None

        return MobileModelCoordinator(self.assistant, authority_gate=self.gate, authorize=authorize,
                                      local_provider=provider, enabled=True)

    def _messages(self):
        with self.assistant._tx():
            return [tuple(row) for row in self.assistant._db.execute(
                "SELECT role,text FROM assistant_messages WHERE thread_id=? ORDER BY rowid", (self.thread,))]

    def test_two_real_paired_grants_do_not_share_prompt_or_receipt(self):
        a, b = self._pair(), self._pair()
        ra = self.guard.grant_send(a.device_id, self.thread, confirmed=True)
        rb = self.guard.grant_send(b.device_id, self.thread, confirmed=True)
        aa, bb = self._authority(a, ra), self._authority(b, rb)
        self.assertIsNone(self._authority(b, ra))
        seen = []

        def fixture_provider(context):
            self.assertFalse(self.gate.locked())
            seen.append((tuple(map(dict, context.history)), context.memory))
            return "合成回复"

        op = TrustedMobileModelRequest(self.thread, str(uuid4()), "合成问题", aa.origin_binding)
        first = self._coordinator(aa, fixture_provider)
        second = self._coordinator(bb, fixture_provider)
        self.assertIsNone(second.submit(op))
        self.assertIsNone(second.status(op))
        receipt = first.submit(op)
        self.assertEqual(receipt, {"state": "complete", "attempts": 1, "retryable": False})
        self.assertEqual(first.status(op), receipt)
        self.assertEqual(first.submit(op), receipt)
        self.assertIsNone(second.status(op))
        self.assertEqual(seen, [(({"role": "user", "text": "合成问题"},), ())])
        self.assertEqual(self._messages(), [("user", "合成问题"), ("assistant", "合成回复")])

    def test_actual_other_connection_revoke_does_not_wait_or_publish(self):
        dev = self._pair()
        original = self.guard.grant_send(dev.device_id, self.thread, confirmed=True)
        auth = self._authority(dev, original)
        started, release = Event(), Event()

        def blocked_provider(_):
            self.assertFalse(self.gate.locked())
            started.set()
            self.assertTrue(release.wait(4))
            return "撤销后不应写入的合成回复"

        op = TrustedMobileModelRequest(self.thread, str(uuid4()), "实际入库的合成问题", auth.origin_binding)
        first = self._coordinator(auth, blocked_provider)
        other = self._guard(MobileGrantStore(self._sessions()))
        with ThreadPoolExecutor(max_workers=2) as pool:
            running = pool.submit(first.submit, op)
            try:
                self.assertTrue(started.wait(3))
                self.assertTrue(pool.submit(other.revoke_send, dev.device_id, self.thread).result(timeout=2))
                refreshed = other.grant_send(dev.device_id, self.thread, confirmed=True)
                self.assertIsNotNone(refreshed)
                self.assertNotEqual(refreshed.reference, original.reference)
                self.assertIsNone(self._authority(dev, original))
                self.assertIsNone(first.status(op))
            finally:
                release.set()
            self.assertIsNone(running.result(timeout=3))
        self.assertEqual(self._messages(), [("user", "实际入库的合成问题")])
        self.assertIsNone(self._coordinator(self._authority(dev, refreshed), blocked_provider).status(op))


if __name__ == "__main__":
    unittest.main()

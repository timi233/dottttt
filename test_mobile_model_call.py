from hashlib import sha256
from queue import Queue
from threading import Event, Lock, RLock, Thread
from types import MappingProxyType
import unittest
from uuid import uuid4

from assistant_store import AssistantStore
from mobile_model_call import InternalMobileModelDraft, MobileModelCallBoundary
from mobile_model_context import (
    MAX_PRIOR, MobileModelContext, TrustedTurnSelection, read_mobile_model_context,
)


TOKEN = b"t" * 32
NEW_TOKEN = b"n" * 32


def context(text="合成问题：继续刚才的会话。"):
    return MobileModelContext((MappingProxyType({"role": "user", "text": text}),))


class MobileModelCallTests(unittest.TestCase):
    def setUp(self):
        self.mutex = Lock()
        self.current = TOKEN
        self.now = 10
        self.probed = []
        self.called = []

    def probe(self):
        self.assertTrue(self.mutex.locked())
        self.probed.append(self.current)
        return self.current

    def provider(self, model_input):
        self.assertFalse(self.mutex.locked())
        self.called.append(model_input)
        return "合成答复 🐸\n"

    def boundary(self, **settings):
        config = {"authority_gate": self.mutex, "live_authority": self.probe,
                  "local_provider": self.provider, "clock": lambda: self.now}
        return MobileModelCallBoundary(**{**config, **settings})

    def run_attempt(self, boundary, value=None, *, token=TOKEN, deadline=20):
        return boundary.run(context() if value is None else value,
                            expected_authority=token, deadline=deadline)

    def test_default_off_and_context_authority_and_deadline_are_strict(self):
        self.assertIsNone(self.run_attempt(self.boundary()))
        self.assertIsNone(self.run_attempt(self.boundary(enabled=1)))
        enabled = self.boundary(enabled=True)
        for item in ({"history": context().history}, MobileModelContext(()),
                     MobileModelContext([*context().history]),
                     MobileModelContext((dict(context().history[0]),)),
                     MobileModelContext((MappingProxyType({"role": "assistant", "text": "x"}),)),
                     MobileModelContext((MappingProxyType({"role": "user", "text": "x",
                                                          "tools": ["no"]}),)),
                     context(" "), context("bad\0text"), context("\ud800"), context("x" * 8001),
                     MobileModelContext(context().history * (MAX_PRIOR + 2)),
                     MobileModelContext(context("晨" * 5900).history * 3)):
            self.assertIsNone(self.run_attempt(enabled, item))
        for duration in (-1, 0, 10, True, float("inf"), float("nan"), 10**1000, "20"):
            self.assertIsNone(self.run_attempt(enabled, deadline=duration))
        for token in ("t" * 32, b"too short", bytearray(TOKEN), None):
            self.assertIsNone(self.run_attempt(enabled, token=token))
        self.assertIsNone(self.run_attempt(enabled, token=NEW_TOKEN))
        self.assertEqual(self.called, [])
        self.assertEqual(self.probed, [TOKEN])

    def test_valid_context_is_copied_and_only_bounded_internal_text_returned(self):
        underlying = {"role": "user", "text": "初始合成题"}
        original = MobileModelContext((MappingProxyType(underlying),))
        def provider(sealed):
            self.assertFalse(self.mutex.locked())
            underlying["text"] = "已改变，不能替换已经校验的快照"
            self.assertEqual(sealed.memory, ())
            self.assertEqual(tuple(map(dict, sealed.history)), ({"role": "user", "text": "初始合成题"},))
            with self.assertRaises(TypeError):
                sealed.history[0]["text"] = "不能写入"
            return "答复不暴露内部授权。"
        result = self.run_attempt(self.boundary(enabled=True, local_provider=provider), original)
        self.assertIs(type(result), InternalMobileModelDraft)
        self.assertEqual(result.text, "答复不暴露内部授权。")
        self.assertNotIn(result.text, repr(result))
        self.assertEqual(self.probed, [TOKEN, TOKEN])
        self.assertFalse(self.mutex.locked())

    def test_real_store_context_is_consumed_without_a_receipt_or_extra_turn(self):
        store = AssistantStore(":memory:")
        self.addCleanup(store.close)
        store.save_memory("未经选取的合成记忆")
        thread = store.new_thread("固定合成对话")["id"]
        op, prompt = str(uuid4()), "实际存储的合成文本"
        store.begin_turn(thread, op, prompt)
        attempt = store.claim_turn(thread, op)
        selection = TrustedTurnSelection(thread, op, attempt["attempt_id"],
                                         sha256(prompt.encode("utf-8")).hexdigest())
        before = store._db.total_changes
        scoped = read_mobile_model_context(store, selection, enabled=True)
        self.assertIsNotNone(scoped)
        result = self.run_attempt(self.boundary(enabled=True), scoped)
        self.assertIs(type(result), InternalMobileModelDraft)
        self.assertEqual(tuple(map(dict, self.called[0].history)), ({"role": "user", "text": prompt},))
        self.assertEqual(store.turn_status(thread, op)["state"], "running")
        self.assertIsNone(store.turn_status(thread, op)["assistant_message"])
        self.assertEqual(store._db.total_changes, before)

    def test_reentrant_or_busy_authority_gate_never_launches_provider(self):
        with self.assertRaises(TypeError):
            self.boundary(authority_gate=RLock(), enabled=True)
        with self.assertRaises(TypeError):
            self.boundary(local_provider=object(), enabled=True)
        enabled = self.boundary(enabled=True)
        with self.mutex:
            self.assertIsNone(self.run_attempt(enabled))
            self.assertTrue(self.mutex.locked())
        self.assertEqual(self.called, [])
        self.assertEqual(self.probed, [])

    def test_authority_revocation_and_regrant_can_finish_during_blocked_provider(self):
        entered, resume, revocation_finished = Event(), Event(), Event()
        answer = Queue()
        def provider(sealed):
            self.assertFalse(self.mutex.locked())
            entered.set()
            if not resume.wait(timeout=2):
                raise RuntimeError("fixture did not release blocked provider")
            return "旧授权生成的合成回复不得返回"
        boundary = self.boundary(local_provider=provider, enabled=True)
        model = Thread(target=lambda: answer.put(self.run_attempt(boundary)), daemon=True)
        def revoke_and_regrant():
            with self.mutex:
                self.current = None
                self.current = NEW_TOKEN
                revocation_finished.set()
        owner = Thread(target=revoke_and_regrant, daemon=True)
        model.start()
        try:
            self.assertTrue(entered.wait(2), "provider failed to enter")
            owner.start()
            self.assertTrue(revocation_finished.wait(2), "model must not block owner revocation")
            self.assertTrue(answer.empty(), "provider must still be blocked")
        finally:
            resume.set()
            model.join(2)
            if owner.ident is not None:
                owner.join(2)
        self.assertFalse(model.is_alive())
        self.assertFalse(owner.is_alive())
        self.assertIsNone(answer.get(timeout=2))
        self.assertEqual(self.probed, [TOKEN, NEW_TOKEN])
        self.assertFalse(self.mutex.locked())

    def test_late_result_and_clock_rollback_do_not_escape(self):
        def late(_):
            self.now = 20   # Exact deadline; it is already expired.
            return "不能返回已过期回复"
        self.assertIsNone(self.run_attempt(self.boundary(enabled=True, local_provider=late)))
        self.assertEqual(self.probed, [TOKEN])  # No authority callback after deadline.
        self.now = 10
        def rollback(_):
            self.now = 9    # A misconfigured trusted clock fails closed.
            return "不能返回时钟回退后的结果"
        self.assertIsNone(self.run_attempt(self.boundary(enabled=True, local_provider=rollback)))
        self.assertFalse(self.mutex.locked())

    def test_invalid_provider_response_and_exceptions_are_uniform_denials(self):
        for reply in (b"bytes", {"reply": "unknown shape"}, None, "\t\n", "bt\0",
                      "\ud800", "a" * 16001, "花" * 12000):
            boundary = self.boundary(enabled=True, local_provider=lambda message: reply)
            self.assertIsNone(self.run_attempt(boundary))
            self.assertFalse(self.mutex.locked())
        def private_error(_=None):
            raise RuntimeError("private synthetic text must not escape")
        self.assertIsNone(self.run_attempt(self.boundary(enabled=True, local_provider=private_error)))
        self.assertIsNone(self.run_attempt(self.boundary(enabled=True, live_authority=private_error)))
        self.assertFalse(self.mutex.locked())

    def test_nonliteral_authority_proof_does_not_dispatch(self):
        for answer in (True, 1, bytearray(TOKEN), b"t" * 31, None):
            self.assertIsNone(self.run_attempt(self.boundary(enabled=True,
                                                             live_authority=lambda: answer)))
        self.assertEqual(self.called, [])
        self.assertFalse(self.mutex.locked())


if __name__ == "__main__":
    unittest.main()

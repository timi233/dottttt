"""Synthetic local owner probe, actual workbench, SQLite, coordinator and loopback provider."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock
from time import monotonic
import unittest
from unittest.mock import patch
from uuid import uuid4

from assistant_api import AssistantAPI
from assistant_store import AssistantStore
from mobile_loopback_text_provider import LoopbackMobileTextProvider
from mobile_outbound_turn import TrustedOutboundLease, TrustedOutboundScope, open_desktop_outbound_turns
from server import Workbench
from test_mobile_local_provider_composed import _ANSWER, _PRIVATE, _synthetic_provider


class DesktopOutboundTurnTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.db = root / "assistant.sqlite"
        self.bench = Workbench(self.db)
        self.addCleanup(self.bench.close)
        self.app = AssistantStore(self.db)
        self.addCleanup(self.app.close)
        self.thread = self.app.new_thread("合成本机会话")["id"]
        self.other = self.app.new_thread("非共享会话")["id"]
        self.api = AssistantAPI(self.app)
        self.path = "/api/assistant/threads/" + self.thread
        self.gate = Lock()
        self.response = lambda _: 200
        port, self.calls = self.enterContext(_synthetic_provider(lambda req: self.response(req)))
        self.provider = LoopbackMobileTextProvider("synthetic", port, enabled=True, timeout_seconds=8)
        self.scope = TrustedOutboundScope("deployment", "desktop", "workspace", "device",
            "browser", self.thread, "generation", self.app, self.bench, self.provider)
        self.turn = dict(operation_id=str(uuid4()), prompt="只发本次合成文本 " + uuid4().hex)
        now = monotonic()
        self.lease = TrustedOutboundLease(self.scope, **self.turn, started=now, expires=now + 10,
                                          send_allowed=True, original_reply_allowed=True)
        self.current = None
        self.probes = 0
        self.client = self.open(self.scope)

    @contextmanager
    def retain(self):
        self.assertTrue(self.gate.locked())
        self.probes += 1
        yield self.current

    def open(self, scope):
        return open_desktop_outbound_turns(enabled=True, scope=scope, authority_gate=self.gate,
                                           retain_current=self.retain)

    def messages(self, api=None):
        data = (api or self.api).handle("GET", self.path)
        return [(m["role"], m["text"]) for m in data["messages"]]

    def denied(self, client, turn):
        self.assertIsNone(client.status(**turn))
        self.assertIsNone(client.original_reply(**turn))
        self.assertIsNone(client.submit(**turn))

    def test_off_by_default_and_both_existing_local_owners_must_match(self):
        self.assertIsNone(open_desktop_outbound_turns())
        self.assertIsNone(open_desktop_outbound_turns(enabled=1, scope=object()))
        foreign = AssistantStore(self.db.parent / "other.sqlite")
        self.addCleanup(foreign.close)
        for change in (dict(assistant=foreign), dict(thread_id=uuid4().hex), dict(session=""),
                       dict(deployment="https://example.invalid"), dict(generation=True),
                       dict(local_model=LoopbackMobileTextProvider("disabled")), dict(local_model=lambda _: "x")):
            with self.subTest(change=list(change)), self.assertRaises(ValueError):
                self.open(replace(self.scope, **change))
        self.assertEqual(self.probes, 0)
        self.assertEqual(self.calls(), ())
        self.assertEqual(self.messages(), [])

    def test_wrong_lease_owner_permissions_identity_time_or_delivery_no_side_effects(self):
        now = monotonic()
        cases = [None, True, object(), replace(self.lease, send_allowed=1),
                 replace(self.lease, original_reply_allowed=False), replace(self.lease, started=float("nan")),
                 replace(self.lease, expires=now), replace(self.lease, started=now + 10, expires=now + 11),
                 replace(self.lease, expires=self.lease.started + 11), replace(self.lease, prompt="篡改"),
                 replace(self.lease, operation_id=str(uuid4()))]
        for field in ("deployment", "desktop", "workspace", "device", "session", "thread_id", "generation"):
            cases.append(replace(self.lease, scope=replace(self.scope, **{field: uuid4().hex})))
        # Even a reconstructed scope with every label equal is not this local owner reference.
        cases.append(replace(self.lease, scope=replace(self.scope)))
        for self.current in cases:
            self.denied(self.client, self.turn)
        self.current = self.lease
        with self.gate:
            self.denied(self.client, self.turn)
        for prompt in (" ", "x" * 8001, "a\0b", "\ud800"):
            self.current = replace(self.lease, prompt=prompt)
            self.denied(self.client, dict(self.turn, prompt=prompt))
        self.assertEqual(self.calls(), ())
        self.assertEqual(self.messages(), [])

    def test_exact_turn_visible_in_desktop_and_reopen_duplicate_is_read_only(self):
        self.app.save_memory(_PRIVATE[0])
        self.app.append(self.thread, "user", _PRIVATE[1])
        self.app.append(self.thread, "assistant", _PRIVATE[2])
        self.app.append(self.other, "user", _PRIVATE[3])
        before = self.messages()
        self.current = self.lease
        self.assertIsNone(self.client.original_reply(**self.turn))
        self.assertIsNone(self.client.status(**self.turn))
        self.assertEqual(self.calls(), ())
        self.assertEqual(self.messages(), before)
        self.assertEqual(self.client.submit(**self.turn), "complete")
        self.assertEqual(self.client.submit(**self.turn), "complete")
        self.assertEqual(self.client.status(**self.turn), "complete")
        self.assertEqual(self.client.original_reply(**self.turn), _ANSWER)
        expected = before + [("user", self.turn["prompt"]), ("assistant", _ANSWER)]
        self.assertEqual(self.messages(), expected)
        self.current = replace(self.lease, prompt="同编号新内容")
        self.denied(self.client, dict(self.turn, prompt=self.current.prompt))
        self.current = replace(self.lease, scope=replace(self.scope, generation="new"))
        self.denied(self.client, self.turn)
        self.denied(self.open(self.current.scope), self.turn)
        self.current = self.lease
        self.denied(self.open(self.scope), self.turn)
        self.assertEqual(len(self.calls()), 1)
        path, body = self.calls()[0]
        self.assertEqual(path, "/v1/chat/completions")
        self.assertEqual(body["messages"][1:], [{"role": "user", "content": self.turn["prompt"]}])
        for hidden in (*_PRIVATE, self.thread, self.turn["operation_id"]):
            self.assertNotIn(hidden, str(body))
        self.assertNotIn(self.turn["prompt"], repr(self.lease))
        self.assertNotIn(self.thread, repr(self.scope))
        # A separately opened owner sees the exact desktop records after the
        # original store closes; it does not inherit any mobile privilege.
        self.app.close()
        reopened = AssistantStore(self.db)
        self.addCleanup(reopened.close)
        self.assertEqual(self.messages(AssistantAPI(reopened)), expected)
        self.current = replace(self.lease, scope=replace(self.scope, assistant=reopened))
        self.denied(self.open(self.current.scope), self.turn)
        self.assertEqual(len(self.calls()), 1)

    def test_disconnect_retirement_is_permanent_even_with_a_stale_owner_probe(self):
        self.current = self.lease
        self.assertEqual(self.client.submit(**self.turn), "complete")
        old_probes = self.probes
        self.client.close()
        self.client.close()
        self.denied(self.client, self.turn)
        fresh = dict(operation_id=str(uuid4()), prompt="新一轮合成问题")
        self.current = replace(self.lease, **fresh)
        self.denied(self.client, fresh)
        self.assertEqual(self.probes, old_probes)
        self.assertEqual(len(self.calls()), 1)
        self.assertEqual(self.messages(), [("user", self.turn["prompt"]), ("assistant", _ANSWER)])

    def blocked_response(self, change):
        started, release = Event(), Event()

        def respond(_):
            started.set()
            return 200 if release.wait(6) else 503

        self.response = respond
        self.current = self.lease
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(self.client.submit, **self.turn)
            try:
                self.assertTrue(started.wait(4))
                # A fast server can read the POST just before the sender
                # records dispatch. A bare SQLite claim must not suffice.
                deadline = monotonic() + 2
                while self.client.status(**self.turn) is None and monotonic() < deadline:
                    release.wait(0.005)
                self.assertEqual(self.client.status(**self.turn), "running")
                self.assertIsNone(self.client.original_reply(**self.turn))
                self.assertIsNone(self.client.submit(**self.turn))
                self.assertEqual(self.messages(), [("user", self.turn["prompt"])])
                self.assertTrue(self.gate.acquire(timeout=1))
                try:
                    change()
                finally:
                    self.gate.release()
            finally:
                release.set()
            self.assertIsNone(pending.result(timeout=4))
        self.denied(self.client, self.turn)
        self.assertEqual(len(self.calls()), 1)
        self.assertEqual(self.messages(), [("user", self.turn["prompt"])])

    def test_revocation_during_actual_request_discards_late_result(self):
        self.blocked_response(lambda: setattr(self, "current", None))

    def test_expiry_during_actual_request_discards_late_result(self):
        with patch("mobile_outbound_turn.monotonic", return_value=self.lease.started) as clock:
            self.blocked_response(lambda: setattr(clock, "return_value", self.lease.expires))

    def revoke_after(self, visits):
        @contextmanager
        def retain():
            with self.retain() as lease:
                yield lease
                if self.probes == visits:
                    self.current = None

        self.current = self.lease
        client = open_desktop_outbound_turns(enabled=True, scope=self.scope,
                                             authority_gate=self.gate, retain_current=retain)
        self.assertIsNone(client.submit(**self.turn))
        self.assertIsNone(self.current)
        self.denied(client, self.turn)
        self.assertEqual(self.messages(), [("user", self.turn["prompt"])])

    def test_revoke_after_store_claim_blocks_provider(self):
        self.revoke_after(1)
        self.assertEqual(self.calls(), ())

    def test_revoke_after_return_check_blocks_final_writer(self):
        self.revoke_after(3)
        self.assertEqual(len(self.calls()), 1)

    def test_no_automatic_retry_after_provider_failure(self):
        self.response = lambda _: 503
        self.current = self.lease
        self.assertIsNone(self.client.submit(**self.turn))
        self.assertEqual(self.app.turn_status(self.thread, self.turn["operation_id"])["state"], "running")
        self.assertIsNone(self.client.status(**self.turn))
        self.assertIsNone(self.client.submit(**self.turn))
        self.assertIsNone(self.client.original_reply(**self.turn))
        self.assertEqual(len(self.calls()), 1)
        self.assertEqual(self.messages(), [("user", self.turn["prompt"])])


if __name__ == "__main__":
    unittest.main()

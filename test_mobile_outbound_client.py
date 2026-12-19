"""Real Workbench/Store/AssistantAPI, injected transport and synthetic loopback text."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, get_ident
from time import monotonic
import sys
import unittest
from unittest.mock import patch
from uuid import uuid4

from assistant_api import AssistantAPI
from assistant_store import AssistantStore
from mobile_loopback_text_provider import LoopbackMobileTextProvider
from mobile_outbound_client import VerifiedDelivery, open_desktop_outbound_client
from mobile_outbound_owner import DesktopOutboundPeer
from server import Workbench
from test_mobile_local_provider_composed import _ANSWER, _PRIVATE, _synthetic_provider


def _missed_handoff(pending, worker, dispatch_code, *, polled, provider_seen):
    # Only name a source location from the particular still-running dispatch.
    # An idle pool thread or reused ident must not be attributed to this call.
    allowed = {"assistant_store": "store", "mobile_model_coordinator": "coordinator",
               "mobile_loopback_text_provider": "provider", "mobile_outbound_turn": "turn",
               "mobile_outbound_owner": "owner", "mobile_outbound_client": "client"}
    phase = None
    stage = "returned" if pending.done() else "not-sampled"
    if worker and not pending.done():
        try:
            frame = sys._current_frames().get(worker[0])
            for _ in range(64):
                if frame is None:
                    break
                if frame.f_code is dispatch_code:
                    stage = phase or "dispatch"
                    break
                label = allowed.get(frame.f_globals.get("__name__"))
                if label and phase is None:
                    phase = f"{label}:{frame.f_lineno}"
                frame = frame.f_back
        except (AttributeError, RuntimeError, PermissionError):
            pass
    return (f"handoff not reached in 3s; dispatch={stage}; poll_seen={polled}; "
            f"provider_request_seen={provider_seen}; revocation_not_started")


class _Adapter:
    def __init__(self):
        self.polls = []
        self.replies = []
        self.offer = lambda route: None
        self.handoff = self.collect

    def poll_verified(self, route):
        self.polls.append(route)
        return self.offer(route)

    def publish(self, route, operation, take):
        return self.handoff(route, operation, take)

    def collect(self, route, operation, take):
        reply = take(route, operation)
        if reply is None:
            return False
        self.replies.append((route, operation, reply))
        return True


class OutboundClientTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "local.sqlite"
        self.reply = lambda req: 200
        port, self.calls = self.enterContext(_synthetic_provider(lambda req: self.reply(req)))
        self.model = LoopbackMobileTextProvider("synthetic", port, enabled=True, timeout_seconds=8)
        self.now = monotonic()
        for name in ("mobile_outbound_owner", "mobile_outbound_turn"):
            self.enterContext(patch(name + ".monotonic", lambda: self.now))
        self.operation, self.prompt = str(uuid4()), "只让本机回答本次合成消息"
        self.start()

    def start(self):
        self.lifetime = self.enterContext(ExitStack())
        self.work = Workbench(self.path)
        self.lifetime.callback(self.work.close)
        self.app = AssistantStore(self.path)
        self.lifetime.callback(self.app.close)
        if not hasattr(self, "thread"):
            self.thread = self.app.new_thread("合成工作会话")["id"]
            self.other = self.app.new_thread("合成未分享会话")["id"]
            self.app.save_memory(_PRIVATE[0])
            self.app.append(self.other, "user", _PRIVATE[3])
        self.peer = DesktopOutboundPeer("coordinator", "desktop", "device", "session")
        self.adapter = _Adapter()
        self.adapter.offer = self.item
        self.client = self.open()

    def open(self, **overrides):
        args = dict(enabled=True, workspace="workspace", assistant=self.app,
                    workbench=self.work, local_model=self.model, peer=self.peer,
                    thread_id=self.thread, transport=self.adapter)
        client = open_desktop_outbound_client(**(args | overrides))
        if client is not None:
            self.lifetime.callback(client.close)
        return client

    def item(self, route):
        return VerifiedDelivery(route, self.operation, self.prompt, self.now + 3.0)

    def confirm(self):
        self.assertTrue(self.client.confirm(self.client.review, confirmed=True))

    def messages(self, thread=None):
        result = AssistantAPI(self.app).handle("GET", "/api/assistant/threads/" + (thread or self.thread))
        return [(m["role"], m["text"]) for m in result["messages"]]

    def test_inert_until_exact_review_and_no_implicit_reactivation(self):
        self.assertIsNone(open_desktop_outbound_client())
        self.assertIsNone(open_desktop_outbound_client(enabled=1))
        self.assertIsNone(self.open(thread_id=uuid4().hex))
        self.assertIsNone(self.open(peer=object()))
        with self.assertRaises(ValueError):
            self.open(transport=object())
        review = self.client.review
        self.assertIs(review.peer, self.peer)
        self.assertEqual((review.workspace, review.thread_id), ("workspace", self.thread))
        self.assertIsNone(self.client.run_once())
        self.assertFalse(self.client.confirm(replace(review), confirmed=True))
        self.assertFalse(self.client.confirm(review, confirmed=1))
        self.assertFalse(self.client.confirm(review, confirmed=True))
        self.assertIsNone(self.client.run_once())
        self.client = self.open()
        self.now = self.client.review.expires
        self.assertFalse(self.client.confirm(self.client.review, confirmed=True))
        self.assertIsNone(self.client.run_once())
        self.assertEqual(self.adapter.polls, [])
        self.assertEqual(self.calls(), ())
        self.assertEqual(self.messages(), [])

    def test_idle_and_scope_expiry_do_not_poll_again(self):
        self.confirm()
        self.adapter.offer = lambda route: None
        self.assertIs(self.client.run_once(), False)
        self.now = self.adapter.polls[0].expires
        self.assertIsNone(self.client.run_once())
        self.assertEqual(len(self.adapter.polls), 1)
        self.assertEqual(self.calls(), ())

    def test_same_conversation_two_prompts_replays_and_real_store_restart(self):
        self.confirm()
        self.assertIs(self.client.run_once(), True)
        route = self.adapter.polls[0]
        self.assertEqual(self.adapter.replies, [(route, self.operation, _ANSWER)])
        self.assertNotIn(self.prompt, repr(self.item(route)))
        self.assertNotIn(self.thread, repr(route))
        self.assertIsNone(self.client.run_once())
        first_prompt = self.prompt
        self.prompt = "不接受同一编号的另一条消息"
        self.assertIsNone(self.client.run_once())
        self.operation, self.prompt = str(uuid4()), "第二条合成消息"
        self.assertIs(self.client.run_once(), True)
        self.assertEqual(len(self.adapter.replies), 2)
        self.assertEqual(self.adapter.replies[1], (route, self.operation, _ANSWER))
        self.assertEqual([body["messages"][1:] for _, body in self.calls()], [
            [{"role": "user", "content": first_prompt}],
            [{"role": "user", "content": self.prompt}]])
        self.assertNotIn(_PRIVATE[0], repr(self.calls()))
        self.assertEqual(self.messages(self.other), [("user", _PRIVATE[3])])
        expected = [("user", first_prompt), ("assistant", _ANSWER),
                    ("user", self.prompt), ("assistant", _ANSWER)]
        self.assertEqual(self.messages(), expected)
        old = self.client
        self.lifetime.close()
        self.start()
        self.assertEqual(self.messages(), expected)
        self.assertIsNone(old.run_once())
        self.assertIsNone(self.client.run_once())
        self.confirm()
        # Identical labels and new local consent do not revive the old binding.
        self.assertIsNone(self.client.run_once())
        self.assertNotEqual(self.adapter.polls[0].generation, route.generation)
        self.assertEqual(self.adapter.replies, [])
        self.assertEqual(len(self.calls()), 2)
        self.assertEqual(self.messages(), expected)
        self.operation, self.prompt = str(uuid4()), "重启后的新合成消息"
        self.assertIs(self.client.run_once(), True)
        self.assertEqual(self.messages(), expected + [("user", self.prompt), ("assistant", _ANSWER)])

    def test_crossed_or_reconstructed_route_cannot_dispatch(self):
        self.confirm()
        second = self.open(thread_id=self.other, peer=replace(self.peer))
        self.assertTrue(second.confirm(second.review, confirmed=True))
        self.adapter.offer = lambda route: None
        self.assertIs(second.run_once(), False)
        other_route = self.adapter.polls[0]
        self.adapter.offer = lambda route: self.item(other_route)
        self.assertIsNone(self.client.run_once())
        self.adapter.offer = lambda route: self.item(replace(route))
        self.assertIsNone(second.run_once())
        self.assertEqual(self.calls(), ())
        self.assertEqual(self.messages(), [])
        self.assertEqual(self.messages(self.other), [("user", _PRIVATE[3])])

    def test_invalid_delivery_or_local_deadline_never_reaches_store(self):
        cases = [dict(expires=t) for t in (self.now, self.now + 10.1, float("nan"),
                                         float("inf"), None, True)]
        cases += [dict(prompt=x) for x in ("", "\x00", "x" * 8001, "\ud800")]
        cases += [dict(operation_id="invalid operation")]
        for change in cases:
            client = self.open()
            self.assertTrue(client.confirm(client.review, confirmed=True))
            self.adapter.offer = lambda route: replace(self.item(route), **change)
            self.assertIsNone(client.run_once())
            client.close()
        self.assertEqual(self.messages(), [])
        self.assertEqual(self.calls(), ())

    def test_revocation_at_poll_boundary_cancels_admission(self):
        self.confirm()

        def poll(route):
            self.assertIsNone(self.client.run_once())  # no second flight
            self.client.disconnect()
            return self.item(route)

        self.adapter.offer = poll
        self.assertIsNone(self.client.run_once())
        self.assertIsNone(self.client.run_once())
        self.assertEqual(len(self.adapter.polls), 1)
        self.assertEqual(self.messages(), [])
        self.assertEqual(self.calls(), ())

    def test_revoke_during_model_neither_saves_reply_nor_hands_off(self):
        self.confirm()
        started, release = Event(), Event()

        def blocked(_):
            started.set()
            return 200 if release.wait(5) else 503

        self.reply = blocked
        with ThreadPoolExecutor(max_workers=2) as pool:
            pending = pool.submit(self.client.run_once)
            try:
                self.assertTrue(started.wait(3))
                self.assertIsNone(self.client.run_once())
                pool.submit(self.client.revoke).result(timeout=1)
            finally:
                release.set()
            self.assertIsNone(pending.result(timeout=3))
        self.assertEqual(len(self.calls()), 1)
        self.assertEqual(self.messages(), [("user", self.prompt)])
        self.assertEqual(self.adapter.replies, [])

    def test_shorter_transport_deadline_also_fences_completion(self):
        self.confirm()

        def expire(_):
            self.now += 3.0
            return 200

        self.reply = expire
        self.assertIsNone(self.client.run_once())
        self.assertIsNone(self.client.run_once())
        self.assertEqual(len(self.calls()), 1)
        self.assertEqual(self.messages(), [("user", self.prompt)])
        self.assertEqual(self.adapter.replies, [])

    def test_persisted_reply_not_publishable_after_disconnect_or_stop_or_expiry(self):
        for side_effect in (lambda: self.client.disconnect(), lambda: setattr(self, "now", self.now + 3.0),
                            lambda: self.app.append(self.thread, "user", "新的桌面问题"),
                            self.work.stop.set):
            self.client = self.open()
            self.confirm()
            self.operation = str(uuid4())

            def publish(route, op, take):
                side_effect()
                return self.adapter.collect(route, op, take)

            self.adapter.handoff = publish
            self.assertIsNone(self.client.run_once())
            self.assertEqual(self.adapter.replies, [])
            self.client.close()
        self.assertEqual(len(self.calls()), 4)
        self.assertEqual(self.messages().count(("assistant", _ANSWER)), 4)

    def test_revocation_after_local_read_before_handoff_still_wins(self):
        self.confirm()
        owner = self.client._owner
        original = owner.original_reply
        seen = []

        def revoke_on_read(delivery):
            reply = original(delivery)
            seen.append(reply)
            self.client.revoke()
            return reply

        with patch.object(owner, "original_reply", side_effect=revoke_on_read):
            self.assertIsNone(self.client.run_once())
        self.assertEqual(seen, [_ANSWER])
        self.assertEqual(self.adapter.replies, [])

    def test_retained_or_misdirected_or_asynchronous_take_yields_nothing(self):
        self.confirm()
        delayed = []

        def ignore(route, op, take):
            delayed.append((route, op, take))
            return True

        self.adapter.handoff = ignore
        self.assertIsNone(self.client.run_once())
        route, op, take = delayed[0]
        self.assertIsNone(take(route, op))
        probes = []

        def misdirect(route, op, take):
            with ThreadPoolExecutor(max_workers=1) as pool:
                probes.append(pool.submit(take, route, op).result(timeout=1))
            probes.extend([take(replace(route), op), take(route, op)])
            return True

        self.operation = str(uuid4())
        self.adapter.handoff = misdirect
        self.assertIsNone(self.client.run_once())
        self.assertEqual(probes, [None, None, None])

    def test_transport_lost_while_polling_closes_grant_without_store_effect(self):
        self.confirm()

        def fail(_):
            raise ConnectionError("synthetic poll disconnect")

        self.adapter.offer = fail
        self.assertIsNone(self.client.run_once())
        self.adapter.offer = self.item
        self.assertIsNone(self.client.run_once())
        self.assertEqual(len(self.adapter.polls), 1)
        self.assertEqual(self.messages(), [])
        self.assertEqual(self.calls(), ())

    def test_late_revocation_can_finish_while_transport_waits_for_handoff(self):
        self.confirm()
        ready, release = Event(), Event()

        def wait_to_take(route, operation, take):
            ready.set()
            if not release.wait(5):
                return False
            return self.adapter.collect(route, operation, take)

        # Sample only this invocation, on failure; do not query the database,
        # print payloads or retry a dispatch to diagnose a missed precondition.
        worker = []

        def dispatch():
            worker.append(get_ident())
            return self.client.run_once()

        self.adapter.handoff = wait_to_take
        with ThreadPoolExecutor(max_workers=2) as pool:
            pending = pool.submit(dispatch)
            try:
                if not ready.wait(3):
                    self.fail(_missed_handoff(pending, worker, dispatch.__code__,
                                              polled=bool(self.adapter.polls),
                                              provider_seen=bool(self.calls())))
                self.assertEqual(self.messages(), [("user", self.prompt), ("assistant", _ANSWER)])
                pool.submit(self.client.revoke).result(timeout=1)
            finally:
                release.set()
            self.assertIsNone(pending.result(timeout=3))
        self.assertEqual(len(self.calls()), 1)
        self.assertEqual(self.adapter.replies, [])

    def test_unknown_receipt_after_handoff_never_resends(self):
        self.confirm()
        probes = []

        def lose(route, op, take):
            probes.extend([take(route, op), take(route, op)])
            raise OSError("synthetic response lost after adapter took the bytes")

        self.adapter.handoff = lose
        self.assertIsNone(self.client.run_once())
        self.assertIsNone(self.client.run_once())
        self.assertEqual(probes, [_ANSWER, None])
        self.assertEqual(len(self.calls()), 1)
        self.assertEqual(len(self.adapter.polls), 1)
        self.assertEqual(self.messages(), [("user", self.prompt), ("assistant", _ANSWER)])


if __name__ == "__main__":
    unittest.main()

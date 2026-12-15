"""Test explicit desktop-only shares; no real identity, phone or relay involved."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
import unittest
from unittest.mock import patch
from uuid import uuid4

from assistant_api import AssistantAPI
from assistant_store import AssistantStore
from mobile_loopback_text_provider import LoopbackMobileTextProvider
from mobile_outbound_owner import DesktopOutboundPeer, open_desktop_outbound_owner
from server import Workbench
from test_mobile_local_provider_composed import _ANSWER, _synthetic_provider


class DesktopOutboundOwnerTests(unittest.TestCase):
    def setUp(self):
        db = Path(self.enterContext(TemporaryDirectory())) / "workspace.sqlite"
        self.workbench = Workbench(db)
        self.addCleanup(self.workbench.close)
        self.app = AssistantStore(db)
        self.addCleanup(self.app.close)
        self.thread = self.app.new_thread("合成会话")["id"]
        self.other = self.app.new_thread("不分享的合成会话")["id"]
        self.app.append(self.other, "user", "不应跨会话复制的内容")
        self.api = AssistantAPI(self.app)
        self.response = lambda _: 200
        port, self.calls = self.enterContext(_synthetic_provider(lambda req: self.response(req)))
        self.provider = LoopbackMobileTextProvider("synthetic", port, enabled=True, timeout_seconds=8)
        self.owner = self.open()
        self.addCleanup(self.owner.close)
        self.peer = DesktopOutboundPeer("coordinator", "desktop", "device", "session")
        self.op = str(uuid4())
        self.prompt = "合成本次文本 " + uuid4().hex
        self.now = monotonic()
        self.enterContext(patch("mobile_outbound_owner.monotonic", lambda: self.now))
        self.enterContext(patch("mobile_outbound_turn.monotonic", lambda: self.now))

    def open(self):
        return open_desktop_outbound_owner(enabled=True, workspace="workspace", assistant=self.app,
                                            workbench=self.workbench, local_model=self.provider)

    def propose(self, peer=None, thread=None):
        return self.owner.propose_share(peer=peer or self.peer, thread_id=thread or self.thread)

    def confirm(self, peer=None, thread=None):
        review = self.propose(peer=peer, thread=thread)
        self.assertIsNotNone(review)
        share = self.owner.confirm_share(review, confirmed=True)
        self.assertIsNotNone(share)
        return share

    def accept(self, share, peer=None, *, op=None, prompt=None):
        return self.owner.accept_verified_delivery(
            share=share, peer=peer or self.peer, operation_id=op or self.op,
            prompt=self.prompt if prompt is None else prompt)

    def messages(self, thread=None):
        results = self.api.handle("GET", "/api/assistant/threads/" + (thread or self.thread))
        return [(m["role"], m["text"]) for m in results["messages"]]

    def denied(self, delivery):
        self.assertIsNone(self.owner.submit(delivery))
        self.assertIsNone(self.owner.status(delivery))
        self.assertIsNone(self.owner.original_reply(delivery))

    def test_no_implicit_consent_or_reconstructed_native_review(self):
        self.assertIsNone(open_desktop_outbound_owner())
        self.assertIsNone(open_desktop_outbound_owner(enabled=1))
        self.assertIsNone(self.propose(peer=object()))
        self.assertIsNone(self.propose(thread=uuid4().hex))
        review = self.propose()
        self.assertIsNotNone(review)
        self.assertEqual(review.thread_id, self.thread)
        self.assertIs(review.peer, self.peer)
        self.assertIsNone(self.propose(thread=self.other))
        for decision in (None, False, 1, "true"):
            self.assertIsNone(self.owner.confirm_share(review, confirmed=decision))
        self.assertIsNone(self.owner.confirm_share(replace(review), confirmed=True))
        self.assertIsNone(self.accept(review))
        self.assertIsNone(self.accept(None))
        self.denied(None)
        self.assertEqual(self.calls(), ())
        self.assertEqual(self.messages(), [])
        self.assertTrue(self.owner.revoke(review))
        self.assertIsNone(self.owner.confirm_share(review, confirmed=True))

    def test_consecutive_same_thread_only_one_dispatch_each(self):
        share = self.confirm()
        self.assertIsNone(self.accept(share, replace(self.peer)))
        self.assertIsNone(self.accept(replace(share)))
        for bad in ("", "\ud800", "a" * 8001, "a\0b"):
            self.assertIsNone(self.accept(share, prompt=bad))
        original = self.accept(share)
        self.assertIsNotNone(original)
        self.assertNotIn(self.prompt, repr(original))
        self.assertIs(self.accept(share), original)
        self.assertIsNone(self.accept(share, prompt="不是原始问题"))
        self.assertIsNone(self.accept(share, op=str(uuid4())))
        self.assertIsNone(self.owner.original_reply(original))
        self.assertIsNone(self.owner.status(original))
        self.denied(replace(original))
        self.assertEqual(len(self.calls()), 0)
        self.assertEqual(self.owner.submit(original), "complete")
        self.assertEqual(self.owner.submit(original), "complete")
        self.assertEqual(self.owner.status(original), "complete")
        self.assertEqual(self.owner.original_reply(original), _ANSWER)
        self.assertTrue(self.owner.release_delivery(original))
        self.assertFalse(self.owner.release_delivery(original))
        self.denied(original)
        self.assertIsNone(self.accept(share))
        second = self.accept(share, op=str(uuid4()), prompt="第二条独立合成问题")
        self.assertEqual(self.owner.submit(second), "complete")
        self.assertEqual(self.owner.original_reply(second), _ANSWER)
        self.assertEqual(self.messages(), [
            ("user", self.prompt), ("assistant", _ANSWER),
            ("user", "第二条独立合成问题"), ("assistant", _ANSWER)])
        self.assertEqual(self.messages(self.other), [("user", "不应跨会话复制的内容")])
        self.assertEqual([x[1]["messages"][1:] for x in self.calls()], [
            [{"role": "user", "content": self.prompt}],
            [{"role": "user", "content": "第二条独立合成问题"}]])

    def test_prepared_review_and_exact_delivery_expire_without_renewal(self):
        review = self.propose()
        self.now = review.expires
        self.assertIsNone(self.owner.confirm_share(review, confirmed=True))
        share = self.confirm()
        started = self.now
        delivery = self.accept(share)
        self.now = started + 9
        self.assertIs(self.accept(share), delivery)
        self.now = started + 10
        self.owner.expire()
        self.denied(delivery)
        self.assertIsNone(self.accept(share))
        self.now = share.expires - 1
        other = self.accept(share, op=str(uuid4()))
        self.assertIsNotNone(other)
        self.now = share.expires
        self.denied(other)
        self.assertIsNone(self.accept(share, op=str(uuid4())))
        self.assertEqual(self.messages(), [])
        self.assertEqual(self.calls(), ())

    def test_no_retired_operation_eviction_at_capacity(self):
        share = self.confirm()
        for _ in range(16):
            delivery = self.accept(share, op=str(uuid4()))
            self.assertIsNotNone(delivery)
            self.assertTrue(self.owner.release_delivery(delivery))
        self.assertIsNone(self.accept(share))
        self.assertEqual(self.calls(), ())
        self.assertEqual(self.messages(), [])

    def test_revoke_then_reapprove_cannot_recover_retired_scope_or_operation(self):
        old = self.confirm()
        first = self.accept(old)
        self.assertEqual(self.owner.submit(first), "complete")
        self.assertTrue(self.owner.revoke(old))
        self.denied(first)
        self.assertIsNone(self.accept(old))
        second_peer = replace(self.peer)
        new = self.confirm(peer=second_peer)
        self.assertNotEqual(old.generation, new.generation)
        self.assertFalse(self.owner.revoke(old))
        self.assertFalse(self.owner.disconnect(self.peer))
        self.assertIsNone(self.accept(new))
        replay = self.accept(new, second_peer)
        self.assertIsNotNone(replay)
        self.denied(replay)
        self.assertTrue(self.owner.release_delivery(replay))
        amended = self.accept(new, second_peer, op=str(uuid4()), prompt="新授权下的合成问题")
        self.assertEqual(self.owner.submit(amended), "complete")
        self.assertEqual(len(self.calls()), 2)
        self.assertTrue(self.owner.disconnect(second_peer))
        self.denied(amended)
        self.assertIsNone(self.accept(new, second_peer))

    def test_revoke_during_provider_keeps_only_saved_user_message(self):
        share = self.confirm()
        delivery = self.accept(share)
        started, release = Event(), Event()

        def respond(_):
            started.set()
            return 200 if release.wait(6) else 503

        self.response = respond
        with ThreadPoolExecutor(max_workers=2) as pool:
            pending = pool.submit(self.owner.submit, delivery)
            try:
                self.assertTrue(started.wait(4))
                self.assertTrue(pool.submit(self.owner.revoke, share).result(timeout=2))
                self.denied(delivery)
                self.assertEqual(self.messages(), [("user", self.prompt)])
            finally:
                release.set()
            self.assertIsNone(pending.result(timeout=4))
        self.assertEqual(self.messages(), [("user", self.prompt)])
        self.assertEqual(len(self.calls()), 1)

    def test_regrant_while_old_provider_busy_cannot_claim_and_drop_new_turn(self):
        first = self.accept(self.confirm())
        started, release = Event(), Event()

        def respond(_):
            started.set()
            return 200 if release.wait(6) else 503

        self.response = respond
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(self.owner.submit, first)
            try:
                self.assertTrue(started.wait(4))
                self.assertTrue(self.owner.disconnect(self.peer))
                new_peer = replace(self.peer)
                new = self.confirm(peer=new_peer)
                second = self.accept(new, new_peer, op=str(uuid4()), prompt="新授权的合成问题")
                self.assertIsNotNone(second)
                self.assertIsNone(self.owner.submit(second))
                self.assertIsNone(self.owner.status(second))
                self.assertEqual(self.messages(), [("user", self.prompt)])
            finally:
                release.set()
            self.assertIsNone(pending.result(timeout=4))
        self.assertEqual(self.owner.submit(second), "complete")
        self.assertEqual(self.owner.original_reply(second), _ANSWER)
        self.assertEqual(self.messages(), [
            ("user", self.prompt), ("user", "新授权的合成问题"), ("assistant", _ANSWER)])
        self.assertEqual(len(self.calls()), 2)

    def test_new_owner_on_same_workspace_inherits_no_prior_grant(self):
        share = self.confirm()
        delivery = self.accept(share)
        self.assertEqual(self.owner.submit(delivery), "complete")
        self.owner.close()
        self.denied(delivery)
        self.assertIsNone(self.propose(peer=replace(self.peer)))
        self.owner = self.open()
        self.addCleanup(self.owner.close)
        self.assertIsNone(self.accept(share))
        self.denied(delivery)
        new_peer = replace(self.peer)
        new = self.confirm(peer=new_peer)
        self.assertNotEqual(new.generation, share.generation)
        self.denied(self.accept(new, new_peer))
        self.assertEqual(self.messages(), [("user", self.prompt), ("assistant", _ANSWER)])
        self.assertEqual(len(self.calls()), 1)

    def test_selected_but_not_yet_dispatched_operation_cannot_escape_revoke(self):
        share = self.confirm()
        delivery = self.accept(share)
        selection = self.owner._selection

        def revoke_after_selection(requested):
            exact_selection = selection(requested)
            self.assertIsNotNone(exact_selection)
            self.assertTrue(self.owner.revoke(share))
            return exact_selection

        with patch.object(self.owner, "_selection", side_effect=revoke_after_selection):
            self.assertIsNone(self.owner.submit(delivery))
        self.denied(delivery)
        self.assertEqual(self.messages(), [])
        self.assertEqual(self.calls(), ())

    def test_workbench_shutdown_blocks_a_still_valid_grant(self):
        share = self.confirm()
        delivery = self.accept(share)
        self.workbench.stop.set()
        self.denied(delivery)
        self.assertIsNone(self.accept(share))
        self.assertIsNone(self.propose())
        self.assertEqual(self.calls(), ())
        self.assertEqual(self.messages(), [])


if __name__ == "__main__":
    unittest.main()

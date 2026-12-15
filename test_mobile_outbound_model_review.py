"""Synthetic local model review through real SQLite; no listener or model I/O."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, current_thread
from time import monotonic
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import uuid4

from assistant_store import AssistantStore
from mobile_outbound_client import VerifiedDelivery, open_desktop_outbound_client
from mobile_outbound_owner import DesktopOutboundPeer
from mobile_outbound_runtime import DesktopOutboundLaunch, DesktopOutboundRuntime, prepare_desktop_outbound
from server import Workbench


class DesktopOutboundModelReviewTests(TestCase):
    def setUp(self):
        for target in ("socket.socket", "socket.getaddrinfo",
                       "mobile_loopback_text_provider.LoopbackMobileTextProvider._request"):
            spy = self.enterContext(patch(target, side_effect=AssertionError("unexpected model or network I/O")))
            self.addCleanup(spy.assert_not_called)
        db = Path(self.enterContext(TemporaryDirectory())) / "synthetic.sqlite"
        self.work = Workbench(db)
        self.addCleanup(self.work.close)
        self.app = AssistantStore(db)
        self.addCleanup(self.app.close)
        self.thread = self.app.new_thread("同一台电脑上的会话")["id"]
        self.wire = Mock(spec=["poll_verified", "publish"])
        self.addCleanup(self.wire.publish.assert_not_called)
        self.launch = DesktopOutboundLaunch(
            "workspace", DesktopOutboundPeer("test", "desktop", "phone", "synthetic-session"),
            "https://relay.invalid", self.wire, "lab/model.v1:4b", 31415)
        self.provider = prepare_desktop_outbound(self.launch)

    def runtime(self):
        runtime = DesktopOutboundRuntime(self.launch, assistant=self.app, workbench=self.work,
                                         local_model=self.provider, desktop_port=8765)
        self.addCleanup(runtime.close)
        return runtime

    def test_exact_target_in_original_review_only_not_a_reconstructed_approval(self):
        runtime = self.runtime()
        review = runtime.prepare_review(self.thread)
        self.assertEqual((review.model_name, review.model_port), ("lab/model.v1:4b", 31415))
        self.assertIs(review.peer, self.launch.peer)
        self.assertEqual(runtime.state(review), "pending")
        for spoof in (replace(review), replace(review, model_port=31416), replace(review, model_name="other")):
            self.assertFalse(runtime.approve(spoof, confirmed=True))
        self.assertTrue(runtime.revoke(review))
        self.wire.poll_verified.assert_not_called()

    def test_paths_urls_controls_and_misleading_aliases_are_not_review_labels(self):
        for alias in ("", "../private", "C:/Users/test", "https://host.invalid", "name@private", "a//b",
                      "a\u202eb", "a\u200bb", "model\nrelay", "alias ", "a" * 129):
            with self.subTest(alias=alias), self.assertRaises(ValueError):
                prepare_desktop_outbound(replace(self.launch, model_name=alias))
        self.wire.poll_verified.assert_not_called()

    def test_provider_must_match_before_show_and_after_owner_click(self):
        for field, drift in (("_model", "other"), ("_port", 31416), ("_enabled", False)):
            with self.subTest(field=field):
                runtime = self.runtime()
                with patch.object(self.provider, field, drift):
                    self.assertIsNone(runtime.prepare_review(self.thread))
                review = runtime.prepare_review(self.thread)
                self.assertIsNotNone(review)
                with patch.object(self.provider, field, drift):
                    self.assertFalse(runtime.approve(review, confirmed=True))
                self.assertEqual(runtime.state(review), "ended")
                self.assertFalse(runtime.approve(review, confirmed=True))
        self.wire.poll_verified.assert_not_called()

    def test_launch_or_provider_substitution_including_same_labels_retires_review(self):
        for field, replacement in (("_launch", replace(self.launch)),
                                   ("_launch", replace(self.launch, workspace="elsewhere")),
                                   ("_model", prepare_desktop_outbound(self.launch))):
            with self.subTest(field=field):
                runtime = self.runtime()
                review = runtime.prepare_review(self.thread)
                self.assertIsNotNone(review)
                with patch.object(runtime, field, replacement):
                    self.assertFalse(runtime.approve(review, confirmed=True))
                self.assertEqual(runtime.state(review), "ended")
        self.wire.poll_verified.assert_not_called()

    def test_target_change_while_polling_prevents_even_local_message_storage(self):
        def poll(route):
            self.provider._port += 1
            return VerifiedDelivery(route, str(uuid4()), "未批准的新目标", monotonic() + 5.0)

        self.wire.poll_verified.side_effect = poll
        client = open_desktop_outbound_client(
            enabled=True, workspace=self.launch.workspace, assistant=self.app, workbench=self.work,
            local_model=self.provider, peer=self.launch.peer, thread_id=self.thread, transport=self.wire)
        self.addCleanup(client.close)
        self.assertTrue(client.confirm(client.review, confirmed=True))
        self.assertIsNone(client.run_once())
        self.provider._port -= 1
        self.assertIsNone(client.active_deadline())
        self.assertEqual(self.app.history(self.thread), [])
        self.wire.poll_verified.assert_called_once()

    def test_launch_swapped_during_title_read_cannot_consume_review(self):
        runtime = self.runtime()
        review = runtime.prepare_review(self.thread)

        def title(_thread):
            runtime._launch = replace(self.launch, model_port=31416)
            return review.thread_label

        with patch.object(runtime, "_thread_title", side_effect=title):
            self.assertFalse(runtime.approve(review, confirmed=True))
        self.assertEqual(runtime.state(review), "ended")
        self.wire.poll_verified.assert_not_called()

    def test_native_owner_click_rechecks_target_before_first_poll_then_can_review_again(self):
        import tkinter as tk
        from mobile_outbound_owner_dialog import open_native_outbound_review

        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest("native Tk display unavailable")
        self.addCleanup(root.destroy)
        root.update()
        runtime = self.runtime()
        peers, polled = [], Event()

        def idle(route):
            peers.append((route.peer, route.thread_id, current_thread()))
            polled.set()
            return None

        self.wire.poll_verified.side_effect = idle

        def ask():
            dialog = open_native_outbound_review(
                enabled=True, parent=root, runtime=runtime, thread_id=self.thread,
                scope_current=lambda r: r.peer is self.launch.peer and r.thread_id == self.thread)
            self.assertIsNotNone(dialog)
            self.addCleanup(dialog.close)
            root.update()
            self.assertTrue(dialog._approve.winfo_viewable())
            return dialog

        stale = ask()
        with patch.object(self.provider, "_port", 31416):
            stale._approve.invoke()
        self.assertTrue(stale.closed)
        self.wire.poll_verified.assert_not_called()

        fresh = ask()
        self.wire.poll_verified.assert_not_called()
        fresh._approve.invoke()
        self.assertTrue(polled.wait(2))
        fresh._revoke_button.invoke()
        self.assertTrue(fresh.closed)
        peer, thread, worker = peers[0]
        worker.join(timeout=2)
        self.assertFalse(worker.is_alive())
        self.assertIs(peer, self.launch.peer)
        self.assertEqual(thread, self.thread)
        self.assertIsNone(runtime.prepare_review(self.thread))
        self.assertEqual(self.app.history(self.thread), [])

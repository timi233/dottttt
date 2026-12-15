"""Private file/selected chat preflight. Synthetic stores, no network or credentials."""
from contextlib import closing
from dataclasses import replace
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch

from assistant_store import AssistantStore
from mobile_outbound_owner import DesktopOutboundPeer
from mobile_outbound_runtime import (
    DesktopOutboundLaunch, DesktopOutboundRuntime, prepare_desktop_outbound, select_local_outbound_workspace,
)
from server import Workbench, serve


@skipUnless(os.name == "posix", "isolated POSIX private file test; not Windows ACL certification")
class OutboundWorkspaceChecks(TestCase):
    def setUp(self):
        for target in ("socket.socket", "socket.getaddrinfo", "server.ThreadingHTTPServer",
                       "mobile_loopback_text_provider.LoopbackMobileTextProvider._request"):
            spy = self.enterContext(patch(target, side_effect=AssertionError("unexpected listener, model or network")))
            self.addCleanup(spy.assert_not_called)
        self.dir = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.db = self.dir / "workspace.sqlite"
        self.work = Workbench(self.db)
        self.addCleanup(self.work.close)
        self.store = AssistantStore(self.db)
        self.addCleanup(self.store.close)
        self.db.chmod(0o600)
        self.thread = self.store.new_thread("同名会话")["id"]
        self.other = self.store.new_thread("同名会话")["id"]
        self.wire = Mock(spec=["poll_verified", "publish", "matches_launch"])
        self.wire.matches_launch.return_value = True
        self.addCleanup(self.wire.poll_verified.assert_not_called)
        self.addCleanup(self.wire.publish.assert_not_called)
        self.config = DesktopOutboundLaunch("test", DesktopOutboundPeer("d", "desk", "phone", "once"),
                                            "https://coordinator.invalid", self.wire, "model-test", 11434)

    def choose(self, **changes):
        return select_local_outbound_workspace(**(dict(enabled=True, launch=self.config, db=self.db,
            thread_id=self.thread, confirmed_thread_id=self.thread) | changes))

    def runtime(self, config, **kwargs):
        provider = prepare_desktop_outbound(config, workspace_db=self.db)
        runtime = DesktopOutboundRuntime(config, **(dict(assistant=self.store, workbench=self.work,
            desktop_port=8765, local_model=provider) | kwargs))
        self.addCleanup(runtime.close)
        return runtime

    def test_selection_is_inert_until_explicit_then_only_checks_file_metadata(self):
        with patch("sqlite3.connect", side_effect=AssertionError("no SQLite connection during selection")), \
             patch.object(self.store, "_tx", side_effect=AssertionError("no SQLite query during selection")):
            self.assertIsNone(self.choose(enabled=1, db=object(), launch=object()))
            with self.assertRaises(ValueError):
                self.choose(confirmed_thread_id=self.other)
            before = self.db.read_bytes()
            launch = self.choose()
            self.assertEqual(before, self.db.read_bytes())
        self.assertNotIn(str(self.db), repr(launch))
        self.assertNotIn(self.thread, repr(launch))

    def test_concrete_lane_without_local_selection_stops_before_server_creation(self):
        # Represent an already verified independent transport without TLS
        # keys, listeners, a public origin, or a real desktop/phone device.
        with patch("mobile_outbound_runtime._concrete_https", return_value=True):
            with self.assertRaisesRegex(ValueError, "未确认"):
                serve(self.db, desktop_outbound=self.config)
            good = self.choose()
            self.assertIsNotNone(prepare_desktop_outbound(good, workspace_db=self.db))

    def test_wrong_db_and_rebound_metadata_are_refused_before_server_creation(self):
        selection = self.choose()
        shadow = self.dir / "shadow.sqlite"
        shadow.write_bytes(self.db.read_bytes())
        shadow.chmod(0o600)
        with self.assertRaisesRegex(ValueError, "未确认"):
            serve(shadow, desktop_outbound=selection)
        for field, value in (("peer", replace(selection.peer)),
                             ("workspace", "lookalike"), ("coordinator", "https://other.invalid")):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "未确认"):
                prepare_desktop_outbound(replace(selection, **{field: value}), workspace_db=self.db)
        with closing(AssistantStore(shadow)) as foreign:
            self.assertEqual(foreign.threads()[-1]["id"], self.thread)
            with self.assertRaisesRegex(ValueError, "不一致"):
                self.runtime(selection, assistant=foreign)

    def test_other_thread_with_same_title_never_gets_a_review(self):
        selected = self.choose()
        runtime = self.runtime(selected)
        self.assertIsNone(runtime.prepare_review(self.other))
        review = runtime.prepare_review(self.thread)
        self.assertEqual(review.thread_id, self.thread)
        self.assertTrue(runtime.revoke(review))

    def test_owner_click_fails_if_private_target_or_file_identity_changed(self):
        selected = self.choose()
        runtime = self.runtime(selected)
        review = runtime.prepare_review(self.thread)
        self.db.chmod(0o640)
        self.assertFalse(runtime.approve(review, confirmed=True))
        self.assertEqual(runtime.state(review), "ended")
        self.db.chmod(0o600)
        review = runtime.prepare_review(self.thread)
        self.assertIsNotNone(review)
        original = self.db.with_name("original.sqlite")
        self.db.rename(original)
        try:
            self.db.write_bytes(original.read_bytes())
            self.db.chmod(0o600)
            self.assertFalse(runtime.approve(review, confirmed=True))
            self.assertIsNone(runtime.prepare_review(self.thread))
        finally:
            original.replace(self.db)

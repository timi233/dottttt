"""Real Tk controls; synthetic clock/runtime for deterministic owner races.

These tests do not independently establish peer identity, wire reachability
or publication. The exact runtime is also exercised by its integration gate.
"""
from dataclasses import dataclass, replace
from threading import Thread
from time import monotonic, sleep
from types import ModuleType
import sys
import tkinter as tk
from tkinter import ttk
from unittest import TestCase
from unittest.mock import patch

from mobile_outbound_owner import DesktopOutboundPeer
from mobile_outbound_owner_dialog import open_native_outbound_review


THREAD = "ab" * 16
OTHER = "cd" * 16
PEER = DesktopOutboundPeer("deployment-label", "desk-8845", "phone-341", "session-not-for-display")


@dataclass(frozen=True, eq=False)
class _Review:
    peer: DesktopOutboundPeer
    workspace: str
    thread_id: str
    thread_label: str
    generation: str
    expires: float
    coordinator: str
    model_name: str = "lab/model-test.v2:4b"
    model_port: int = 11434


class _Runtime:
    def __init__(self, now):
        self.now = now
        self.next_review = _Review(PEER, "workspace-local", THREAD, "周末安排\u202e",
                                   "local-gen-not-for-display", now() + 45.0, "staging.example.invalid")
        self.current = None
        self.prepared = []
        self.approved = []
        self.revoked = []
        self.mode = "ended"
        self.until = None

    def prepare_review(self, thread):
        self.prepared.append(thread)
        if self.current is not None:
            return None
        self.current = self.next_review
        self.mode = "pending"
        self.until = self.current.expires
        return self.current

    def approve(self, review, *, confirmed=False):
        self.approved.append((review, confirmed))
        if confirmed is True and self.state(review) == "pending":
            self.mode = "active"
            self.until = self.now() + 120.0
            return True
        return False

    def revoke(self, review):
        self.revoked.append(review)
        if self.current is review:
            self.current = None
            self.mode = "ended"
            return True
        return False

    def state(self, review):
        if review is self.current and self.now() < self.until:
            return self.mode
        return "ended"

    def deadline(self, review):
        return self.until if self.state(review) != "ended" else None


class NativeOutboundDisabledTest(TestCase):
    def test_not_exactly_enabled_reads_no_arguments(self):
        class Never:
            def __getattribute__(self, _name):
                raise AssertionError("default-off inspected an argument")
        for value in (None, False, 1, "yes"):
            self.assertIsNone(open_native_outbound_review(
                enabled=value, parent=Never(), runtime=Never(), thread_id=Never(), scope_current=Never()))


class NativeOutboundReviewTkTest(TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest("native Tk display unavailable: " + str(exc))
        self.root.update()
        self.addCleanup(self._destroy)
        isolated = ModuleType("mobile_outbound_runtime")
        isolated.DesktopOutboundReview = _Review
        self.enterContext(patch.dict(sys.modules, {"mobile_outbound_runtime": isolated}))
        self.clock = monotonic()
        self.enterContext(patch("mobile_outbound_owner_dialog.monotonic", lambda: self.clock))
        self.runtime = _Runtime(lambda: self.clock)
        self.selection = THREAD
        self.generation = 1
        self.popup = None

    def _destroy(self):
        if self.popup is not None:
            self.popup.close()
        try:
            self.root.destroy()
        except tk.TclError:
            pass

    def pump(self, predicate, seconds=2):
        until = monotonic() + seconds
        while monotonic() < until:
            self.root.update()
            if predicate():
                return
            sleep(.005)
        self.fail("native Tk state did not settle")

    def open(self, **overrides):
        generation, selection = self.generation, self.selection
        options = dict(enabled=True, parent=self.root, runtime=self.runtime, thread_id=selection,
                       scope_current=lambda review: (self.selection == selection == review.thread_id
                                                      and self.generation == generation))
        dialog = open_native_outbound_review(**(options | overrides))
        if dialog is not None:
            self.popup = dialog
            self.root.update()
        return dialog

    def find(self, title):
        stack = [self.popup.window]
        while stack:
            widget = stack.pop()
            if isinstance(widget, ttk.Button) and widget.cget("text") == title:
                return widget
            stack.extend(widget.winfo_children())
        self.fail("native button was not rendered: " + title)

    def text(self):
        stack = [self.popup.window]
        labels = []
        while stack:
            widget = stack.pop()
            if isinstance(widget, ttk.Label):
                labels.append(str(widget.cget("text")))
            stack.extend(widget.winfo_children())
        return "\n".join(labels)

    def test_reviews_exact_public_labels_and_no_hidden_identity_then_explicit_allow_and_revoke(self):
        window = self.open().window
        self.assertTrue(window.winfo_ismapped())
        snapshot = self.runtime.current
        rendered = self.text()
        for expected in (THREAD, PEER.device, PEER.desktop, snapshot.workspace,
                         "周末安排", snapshot.coordinator, "本机模型：" + snapshot.model_name,
                         f"模型地址：127.0.0.1:{snapshot.model_port}", "转发服务可以看到", "不是端到端加密", "默认未授权"):
            self.assertIn(expected, rendered)
        for secret in (PEER.session, snapshot.generation, PEER.deployment, "\u202e"):
            self.assertNotIn(secret, rendered)
        self.assertFalse(self.runtime.approved)
        # A second dialog cannot replace the exact pending object.
        self.assertIsNone(self.open())
        self.assertIs(snapshot, self.runtime.current)

        button = self.find("允许本次续聊")
        self.assertEqual(str(button.cget("takefocus")), "1")
        button.invoke()
        self.assertEqual(self.runtime.approved, [(snapshot, True)])
        self.assertEqual(self.runtime.state(snapshot), "active")
        self.assertIn("已允许本次续聊", self.text())
        self.assertIn("手机续聊已授权", self.text())
        self.assertNotIn("允许这台手机接着聊？", self.text())
        button.invoke()
        self.assertEqual(self.runtime.approved, [(snapshot, True)])
        self.find("撤销续聊").invoke()
        self.assertTrue(self.popup.closed)
        self.assertEqual(self.runtime.revoked, [snapshot])
        self.assertEqual(self.runtime.state(snapshot), "ended")

    def test_loopback_tls_authority_displays_exact_port_without_approving(self):
        authority = "staging.example.invalid:49152"
        self.runtime.next_review = replace(self.runtime.next_review, coordinator=authority)
        self.assertIsNotNone(self.open())
        self.assertIn(authority, self.text())
        self.assertEqual(self.runtime.approved, [])
        self.popup.close()
        for malformed in ("staging.example.invalid:0", "staging.example.invalid:65536",
                          "staging.example.invalid:0443", "staging.example.invalid:443/path",
                          "user@staging.example.invalid:443"):
            with self.subTest(authority=malformed):
                self.runtime.next_review = replace(self.runtime.next_review, coordinator=malformed)
                self.assertIsNone(self.open())
        self.assertEqual(self.runtime.approved, [])

    def test_decline_return_escape_and_wm_close_never_grant(self):
        for action in ("Return", "Escape", "WM_DELETE_WINDOW"):
            with self.subTest(action=action):
                self.runtime.next_review = replace(self.runtime.next_review)
                popup = self.open()
                pending = self.runtime.current
                no = self.find("不允许")
                # Under Xvfb there is no interactive window manager. Force
                # native focus before generating a keyboard event.
                no.focus_force()
                self.root.update()
                self.assertEqual(no.focus_get(), no)
                if action == "WM_DELETE_WINDOW":
                    popup.window.tk.call(popup.window.protocol(action))
                else:
                    no.event_generate(f"<KeyPress-{action}>")
                self.pump(lambda: popup.closed)
                self.assertIs(self.runtime.revoked[-1], pending)
                self.assertEqual(self.runtime.state(pending), "ended")
                self.assertEqual(self.runtime.approved, [])

    def test_navigating_away_then_back_before_click_still_revokes_old_snapshot(self):
        self.open()
        pending = self.runtime.current
        yes = self.find("允许本次续聊")
        self.selection, self.generation = OTHER, self.generation + 1
        self.selection, self.generation = THREAD, self.generation + 1
        # The captured epoch differs, even without another Tk tick.
        yes.invoke()
        self.assertTrue(self.popup.closed)
        self.assertEqual(self.runtime.approved, [])
        self.assertEqual(self.runtime.revoked, [pending])

    def test_pending_expired_at_button_click_and_live_grant_expires_without_click(self):
        self.open()
        pending = self.runtime.current
        self.clock = pending.expires
        self.find("允许本次续聊").invoke()
        self.assertTrue(self.popup.closed)
        self.assertFalse(self.runtime.approved)
        self.assertEqual(self.runtime.revoked, [pending])
        self.runtime.next_review = first = replace(pending, expires=self.clock + 40.0)
        self.open()
        self.find("允许本次续聊").invoke()
        self.clock = self.runtime.deadline(first)
        self.pump(lambda: self.popup.closed)
        self.assertEqual(self.runtime.revoked, [pending, first])

    def test_parent_close_revokes_just_the_active_review(self):
        popup = self.open()
        pending = self.runtime.current
        self.find("允许本次续聊").invoke()
        self.assertEqual(self.runtime.state(pending), "active")
        self.root.destroy()
        self.assertTrue(popup.closed)
        self.assertEqual(self.runtime.revoked, [pending])
        self.assertEqual(self.runtime.state(pending), "ended")

    def test_foreign_or_invalid_snapshot_or_nonbool_authority_never_show(self):
        original = self.runtime.next_review
        for update in ({"thread_id": OTHER}, {"coordinator": "someone@unverified.invalid"},
                       {"coordinator": "https://unverified.invalid/"}, {"expires": float("inf")},
                       {"model_name": "/home/private/models"}, {"model_name": "bad\u202elabel"},
                       {"model_port": 65536}, {"model_port": True},
                       {"workspace": "spoof\nlabel"}, {"peer": object()}):
            with self.subTest(update=update):
                wrong = self.runtime.next_review = replace(original, **update)
                self.assertIsNone(self.open())
                self.assertEqual(self.runtime.revoked[-1], wrong)
                self.assertFalse(self.runtime.approved)
                self.assertFalse(self.root.winfo_children())
        self.runtime.next_review = original
        self.assertIsNone(self.open(scope_current=lambda _review: 1))
        self.assertIs(self.runtime.revoked[-1], original)
        self.assertFalse(self.runtime.approved)

    def test_worker_cannot_create_tk_review(self):
        errors = []

        def open_from_worker(parent=self.root, runtime=self.runtime):
            try:
                open_native_outbound_review(enabled=True, parent=parent, runtime=runtime,
                                             thread_id=THREAD, scope_current=lambda _r: True)
            except TypeError:
                errors.append("rejected")

        worker = Thread(target=open_from_worker)
        worker.start()
        worker.join(2)
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, ["rejected"])
        self.assertFalse(self.runtime.prepared)

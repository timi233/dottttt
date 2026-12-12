"""Native Tk widgets plus actual synthetic first-party TLS dispatch when a display exists."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import gc
from hashlib import sha256
import json
from threading import Event, current_thread, main_thread
from time import monotonic, sleep
import tkinter as tk
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4
from weakref import ref

from mobile_first_party_context import (
    NativeHistoryCandidate, NativeHistoryDecision, NativeHistoryReview, _NativeHistoryRejected,
)
from mobile_first_party_history_dialog import open_native_history_review
from mobile_model_context import SelectedPriorUserText, TrustedTurnSelection
import test_mobile_first_party_history_host as wire


NOW = "  上一句具体是什么？\n保留换行和句尾。  "
EARLIER = ("旧消息：会议在二层。\n末尾有原样空格  ",
           " 第二条旧消息：集合在十点。\n")
ID = "d" * 32


def digest(text):
    return sha256(text.encode("utf-8")).hexdigest()


def preview(*, seconds=3, prior=EARLIER):
    selected = TrustedTurnSelection(ID, str(uuid4()), "Y" * 43, digest(NOW))
    return NativeHistoryReview(selected, NOW, tuple(
        NativeHistoryCandidate(SelectedPriorUserText(str(index) * 32, digest(text)), text)
        for index, text in enumerate(prior, 1)), deadline=monotonic() + seconds)


class NativeHistoryDialogTest(TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest("native Tk display unavailable: " + str(exc))
        self.bridge = self.worker = self._wire = None
        self._native_refs = [("root", ref(self.root))]
        self.addCleanup(self.close_root)
        self.root.title("Personal Agent · 隔离测试")
        self.root.geometry("720x550")
        self.root.update()
        self.active = active = Event()
        active.set()
        self.scope_threads = scope_threads = []

        def live(_review):
            # Keep the Tk callback independent of unittest's case lifetime.
            scope_threads.append(current_thread())
            return active.is_set()

        self.bridge = open_native_history_review(enabled=True, parent=self.root, scope_current=live)
        self._native_refs.append(("review bridge", ref(self.bridge)))
        self.worker = ThreadPoolExecutor(max_workers=2)

    def close_root(self):
        self.assertIs(current_thread(), main_thread())
        root, bridge, worker, wire_fixture = self.root, self.bridge, self.worker, self._wire
        try:
            if bridge is not None:
                bridge.close()  # Wake a real pending native review before any join.
            if worker is not None:
                worker.shutdown(wait=True)
            if wire_fixture is not None:
                # Stop host and provider only after their caller's worker has drained.
                wire_fixture.doCleanups()
        finally:
            try:
                root.destroy()
            except tk.TclError:
                # One case deliberately destroys the owner during an open review.
                pass
            finally:
                self.root = self.bridge = self.worker = self._wire = root = bridge = worker = wire_fixture = None
                # Destroy only removes the Tcl windows. Python widget/handler
                # cycles must be reclaimed here, not by a later HTTPS worker.
                gc.collect()
        self.assertEqual([name for name, weak in self._native_refs if weak() is not None], [],
                         "history test left native references beyond Tcl owner teardown")

    def pump(self, predicate, seconds=2, *, stage="waiting for native window/result"):
        until = monotonic() + seconds
        while monotonic() < until:
            self.root.update()
            result = predicate()
            if result:
                return result
            sleep(.003)
        self.fail(f"{stage}: no native window/result before the test deadline")

    def wait_dialog(self, pending, *, seconds=2, stage="opening native history review"):
        def shown():
            box = self.bridge._dialog
            if box is not None:
                return box
            if pending.done():
                try:
                    result = pending.result()
                except Exception as exc:
                    outcome = type(exc).__name__
                else:
                    is_http = type(result) is tuple and bool(result) and type(result[0]) is int
                    outcome = f"HTTP {result[0]}" if is_http else "local outcome"
                self.fail(f"{stage}: {outcome} before the expected dialog")
            return None

        box = self.pump(shown, seconds=seconds, stage=stage)
        self._native_refs.append(("history dialog", ref(box)))
        return box

    def wire_result(self, pending, expected, stage):
        # Let the genuine 6 s HTTPS transport finish after the native button,
        # rather than making a separate 1 s scheduler assumption.
        self.pump(pending.done, seconds=6, stage=stage)
        try:
            result = pending.result()
        except Exception as exc:
            self.fail(f"{stage}: {type(exc).__name__}")
        self.assertEqual(result, expected, stage)

    def run_review(self, review=None):
        value = preview() if review is None else review
        return value, self.worker.submit(self.bridge, value)

    def confirm(self, box, *indices):
        for index in indices:
            box._choices[index][2].invoke()
        self.assertFalse(box._approve.instate(["disabled"]))
        box._approve.invoke()

    def test_exact_scrollable_originals_unchecked_by_default_and_single_explicit_choice(self):
        request = preview()
        opened_on = []
        show = self.bridge._show

        def verify_show(job):
            opened_on.append(current_thread())
            return show(job)

        with patch.object(self.bridge, "_show", side_effect=verify_show):
            _, pending = self.run_review(request)
            box = self.wait_dialog(pending)
            self.assertTrue(box.winfo_ismapped())
            self.assertEqual(box._current_text.get("1.0", "end-1c"), request.current_text)
            self.assertEqual([w.get("1.0", "end-1c") for w in box._text_widgets], list(EARLIER))
            for text in (box._current_text, *box._text_widgets):
                self.assertEqual((text.cget("state"), int(text.cget("exportselection"))), ("disabled", 0))
            self.assertEqual(box._selected(), ())
            self.assertTrue(box._approve.instate(["disabled"]))
            box._approve.invoke()
            self.assertFalse(pending.done(), "an empty selection cannot be confirmed")
            self.confirm(box, 1)
            result = pending.result(1)
        self.assertIs(type(result), NativeHistoryDecision)
        self.assertIs(result.review, request)
        self.assertEqual(result.selected, (request.candidates[1].source,))
        self.assertIs(result.confirmed, True)
        self.assertIsNone(self.bridge._dialog)
        self.assertEqual(opened_on, [main_thread()])
        self.assertTrue(self.scope_threads and all(thread is main_thread() for thread in self.scope_threads))

    def test_declining_returns_current_only_but_cancel_and_window_close_reject(self):
        _, pending = self.run_review()
        self.wait_dialog(pending)._decline.invoke()
        self.assertIsNone(pending.result(1))
        _, pending = self.run_review()
        self.wait_dialog(pending)._cancel.invoke()
        with self.assertRaises(_NativeHistoryRejected):
            pending.result(1)
        _, pending = self.run_review()
        box = self.wait_dialog(pending)
        box.tk.call(box.protocol("WM_DELETE_WINDOW"))
        with self.assertRaises(_NativeHistoryRejected):
            pending.result(1)
        self.assertIsNone(self.bridge._dialog)

    def test_dead_missing_malformed_deadline_and_main_thread_are_inert(self):
        self.assertIsNone(open_native_history_review(enabled=1, parent=object(), scope_current=object()))
        request = preview()
        with self.assertRaises(_NativeHistoryRejected):
            self.bridge(request)
        for wrong in (None, monotonic() - 1, float("nan"), True, 1 << 1200):
            _, pending = self.run_review(replace(request, deadline=wrong))
            with self.assertRaises(_NativeHistoryRejected):
                pending.result(1)
            self.root.update()
            self.assertIsNone(self.bridge._dialog)
        _, malformed = self.run_review(replace(request, candidates=(replace(
            request.candidates[0], text="并非已审查的原文"),)))
        with self.assertRaises(_NativeHistoryRejected):
            malformed.result(1)
        self.assertFalse(self.scope_threads)

    def test_timeout_is_hard_with_main_thread_stalled_and_late_button_click(self):
        _, pending = self.run_review(preview(seconds=.65))
        box = self.wait_dialog(pending)
        box._choices[0][2].invoke()  # selection alone is not consent
        # Deliberately stop the event pump: only the worker's own waiter can
        # expire this review before the old physical window processes events.
        with self.assertRaises(_NativeHistoryRejected):
            pending.result(1.2)
        self.assertIs(self.bridge._dialog, box)
        box._approve.invoke()
        self.pump(lambda: self.bridge._dialog is None)
        self.assertFalse(box.winfo_exists())

    def test_scope_rechecked_after_display_and_cancel_close_are_worker_safe(self):
        _, pending = self.run_review()
        box = self.wait_dialog(pending)
        simultaneous = self.worker.submit(self.bridge, preview())
        with self.assertRaises(_NativeHistoryRejected):
            simultaneous.result(1)
        box._choices[0][2].invoke()
        self.active.clear()
        box._approve.invoke()  # final check must catch a revoke even before poll
        with self.assertRaises(_NativeHistoryRejected):
            pending.result(1)
        _, refused = self.run_review()
        self.pump(refused.done)
        with self.assertRaises(_NativeHistoryRejected):
            refused.result(1)
        self.assertIsNone(self.bridge._dialog)

        self.active.set()
        _, pending = self.run_review()
        box = self.wait_dialog(pending)
        self.worker.submit(self.bridge.cancel).result(1)
        with self.assertRaises(_NativeHistoryRejected):
            pending.result(1)
        self.pump(lambda: not box.winfo_exists())
        _, pending = self.run_review()
        self.wait_dialog(pending)
        self.worker.submit(self.bridge.close).result(1)
        with self.assertRaises(_NativeHistoryRejected):
            pending.result(1)
        self.pump(lambda: self.bridge._dialog is None)
        _, refire = self.run_review()
        with self.assertRaises(_NativeHistoryRejected):
            refire.result(1)
        self.assertIsNone(self.bridge._timer)

    def test_destroying_main_window_cancels_pending_and_no_late_callback(self):
        _, pending = self.run_review()
        self.wait_dialog(pending)
        self.root.destroy()
        with self.assertRaises(_NativeHistoryRejected):
            pending.result(1)
        self.assertIsNone(self.bridge._dialog)
        self.assertIsNone(self.bridge._timer)

    def test_invisible_controls_do_not_get_informed_history_approval(self):
        request = preview(prior=("原文\u202e方向标记",))
        _, pending = self.run_review(request)
        box = self.wait_dialog(pending)
        self.assertEqual(box._text_widgets[0].get("1.0", "end-1c"), request.candidates[0].text)
        self.assertTrue(box._choices[0][2].instate(["disabled"]))
        self.assertTrue(box._approve.instate(["disabled"]))
        box._decline.invoke()
        self.assertIsNone(pending.result(1))

    @staticmethod
    def _message_content(data):
        return data["messages"][-1]["content"]

    def test_headful_buttons_gate_real_private_tls_and_quoted_adapter_context(self):
        if not wire.OPENSSL:
            self.skipTest("OpenSSL required for synthetic TLS fixture")
        fixture = self._wire = wire.NativeHistoryHostTest(
            "test_history_disabled_never_previews_even_when_eligible_rows_exist")
        fixture.setUp()
        port, captured = fixture.enterContext(wire._synthetic_provider(lambda _: 200))
        host = fixture.open(port, self.bridge)
        device, cookie = fixture.pair(host)
        fixture.complete(host, cookie, wire.FIRST)
        approved = fixture.body(wire.FOLLOWUP)
        running = self.worker.submit(fixture.send, host, cookie, approved)
        # The TLS request still has its existing 6 s timeout and the native
        # review keeps its original hard cutoff; allow both to reach Tk.
        box = self.wait_dialog(running, seconds=5, stage="opening the exact-history decision")
        self.assertEqual(box._text_widgets[0].get("1.0", "end-1c"), wire.FIRST)
        self.confirm(box, 0)
        self.wire_result(running, (200, {"state": "complete"}), "approving the exact prior message")
        self.assertEqual(fixture.reply(host, cookie, approved), (200, {"text": wire._ANSWER}))

        current = fixture.body("只发当前的独立问题")
        running = self.worker.submit(fixture.send, host, cookie, current)
        self.wait_dialog(running, seconds=5, stage="opening the current-only decision")._decline.invoke()
        self.wire_result(running, (200, {"state": "complete"}), "declining prior messages")
        self.assertEqual(self._message_content(captured()[-1][1]), current["prompt"])

        denied = fixture.body("撤回时没有回复")
        csrf = fixture.proof(host, cookie)
        running = self.worker.submit(fixture.send, host, cookie, denied, csrf)
        box = self.wait_dialog(running, seconds=5, stage="opening the decision before revoke")
        self.assertTrue(host.owner_controls.revoke(device, fixture.thread, confirmed=True))
        self.bridge.cancel()
        self.wire_result(running, wire.DENIED, "revoking the pending native decision")
        self.pump(lambda: not box.winfo_exists())
        self.assertEqual(fixture.reply(host, cookie, denied, csrf), wire.DENIED)
        self.assertEqual(len(captured()), 3)
        self.assertEqual(json.loads(self._message_content(captured()[1][1])),
                         {"prior_user_messages": [wire.FIRST], "current_request": wire.FOLLOWUP})

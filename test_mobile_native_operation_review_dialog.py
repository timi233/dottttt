"""Actual Tk review widgets; opt in only with a disposable test display."""
import json
import os
from dataclasses import replace
from threading import Thread
from time import monotonic, sleep
import tkinter as tk
from uuid import uuid4
import unittest

from mobile_native_operation_authority import NativeOperationGrant, open_native_operation_authority
from mobile_native_operation_review_dialog import open_native_operation_review
from mobile_operator_review_cli import _LABELS


@unittest.skipUnless(os.environ.get("DOT_NATIVE_REVIEW_TEST") == "1", "private Tk test display required")
class NativeOperationReviewWindow(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.geometry("920x740")
        self.root.update()
        self.root.focus_force()
        self.addCleanup(self.close_root)
        self.now = 100.
        self.live = True
        self.outcomes = []
        self.checks = []
        self.scope = dict(deployment="proof_" + "A"*70, desktop="desktop", device="phone",
                          session="proven-phone-session", workspace="workspace",
                          thread_id=uuid4().hex, generation=uuid4().hex)

    def close_root(self):
        try:
            self.root.destroy()
        except tk.TclError:
            pass

    def fixture(self, prompt="这条合成消息只用于本地验收。"):
        operator = open_native_operation_authority(enabled=True, clock=lambda: self.now)
        review = operator.propose(scope=self.scope, operation_id=str(uuid4()), prompt=prompt)
        self.assertIsNotNone(review)

        def selected(item):
            self.checks.append(item is review)
            return self.live and item is review

        args = dict(enabled=True, parent=self.root, operator=operator, review=review,
                    scope_current=selected, on_result=lambda *values: self.outcomes.append(values))
        return operator, review, args

    def display(self, args):
        dialog = open_native_operation_review(**args)
        self.assertIsNotNone(dialog)
        self.root.update()
        self.assertTrue(dialog.window.winfo_viewable())
        self.assertFalse(dialog.closed)
        return dialog

    def pump(self, predicate, seconds=2):
        until = monotonic() + seconds
        while monotonic() < until:
            self.root.update()
            if predicate():
                return
            sleep(.01)
        self.fail("review surface did not reach expected state")

    @staticmethod
    def return_key(widget):
        widget.focus_force()
        widget.event_generate("<Return>")

    def test_inert_and_non_native_or_reconstructed_review_cannot_open(self):
        operator, review, args = self.fixture()
        self.assertIsNone(open_native_operation_review(**dict(args, enabled=False)))
        self.assertIsNone(open_native_operation_review(**dict(args, enabled=1)))
        self.assertIsNone(open_native_operation_review(**dict(args, review=replace(review))))
        self.assertIsNone(open_native_operation_review(**dict(args, operator=object())))
        worker_result = []
        thread = Thread(target=lambda: worker_result.append(open_native_operation_review(**args)))
        thread.start()
        thread.join(1)
        self.assertEqual(worker_result, [None])
        self.assertEqual(self.outcomes, [])
        self.assertTrue(operator.pending(review))

    def test_full_literal_exact_scope_and_both_explicit_permissions_via_tk(self):
        controls = "原文\n\t首尾空格  \u202e\u202d\u2069\x1b[31m → \u2028 \u3164 א אַ  \\  \""
        prompt = controls + "\n" + "X" * 6700 + "最终尾标"
        self.root.tk.call("tk", "scaling", 1.333333)
        operator, review, args = self.fixture(prompt)
        dialog = self.display(args)
        self.assertIsNone(open_native_operation_review(**args))  # no duplicate window for this operator
        shown = dialog._prompt_text.get("1.0", "end-1c")
        self.assertEqual(json.loads(shown), prompt)
        for control in ("\n", "\t", "\u202e", "\u202d", "\u2069", "\x1b", "\u2028", "\u3164", "א"):
            self.assertNotIn(control, shown)
        for escaped in (r"\n", r"\t", r"\u202e", r"\u2069", r"\u001b", r"\u2028", r"\u3164"):
            self.assertIn(escaped, shown)
        rows = dialog._scope_text.get("1.0", "end-1c").splitlines()
        self.assertEqual(len(rows), 8)
        self.assertEqual([json.loads(row.partition("：")[2]) for row in rows],
                         [review.scope[key] for _, key in _LABELS] + [review.operation_id])
        self.assertEqual(dialog._prompt_text.cget("state"), "disabled")
        self.assertFalse(bool(int(dialog._prompt_text.cget("exportselection"))))
        self.assertGreater(dialog.window.winfo_width(), 650)
        for widget in (dialog._prompt_text, dialog._scope_text, dialog._cancel, dialog._approve, dialog._send_check,
                       dialog._read_check):
            self.assertTrue(widget.winfo_viewable())
            self.assertGreater(widget.winfo_height(), 15)
            left = widget.winfo_rootx() - dialog.window.winfo_rootx()
            top = widget.winfo_rooty() - dialog.window.winfo_rooty()
            self.assertGreaterEqual(min(left, top), 0)
            self.assertLessEqual(left + widget.winfo_width(), dialog.window.winfo_width())
            self.assertLessEqual(top + widget.winfo_height(), dialog.window.winfo_height())

        self.assertEqual(self.outcomes, [])
        self.assertTrue(dialog._approve.instate(["disabled"]))
        dialog._approve.invoke()
        self.assertEqual(self.outcomes, [])
        dialog._send_check.invoke()
        self.assertTrue(dialog._approve.instate(["disabled"]))
        dialog._send_check.invoke()
        dialog._read_check.invoke()
        self.assertTrue(dialog._approve.instate(["disabled"]))
        dialog._send_check.invoke()
        self.assertTrue(dialog._approve.instate(["!disabled"]))
        self.return_key(dialog._approve)
        self.root.update()
        self.assertTrue(dialog.closed)
        self.assertFalse(dialog.window.winfo_exists())
        self.assertIsNone(dialog._review)
        self.assertEqual(len(self.outcomes), 1)
        shown_review, grant = self.outcomes[0]
        self.assertIs(shown_review, review)
        self.assertIs(type(grant), NativeOperationGrant)
        self.assertTrue(grant.authorize(review.operation_id, prompt))
        self.assertTrue(grant.matches_scope(dict(review.scope)))
        self.assertFalse(grant.authorize(review.operation_id, prompt + "!"))
        self.assertFalse(grant.matches_scope(dict(review.scope, workspace="another")))
        self.assertEqual(self.checks, [True] * len(self.checks))
        dialog.close()
        self.assertEqual(len(self.outcomes), 1)
        self.assertFalse(operator.pending(review))

    def test_enter_on_default_deny_and_escape_after_checks(self):
        operator, review, args = self.fixture()
        dialog = self.display(args)
        focused = self.root.focus_get()
        self.assertIs(focused, dialog._cancel)
        focused.event_generate("<Return>")
        self.root.update()
        self.assertEqual(self.outcomes, [(review, None)])
        self.assertFalse(operator.pending(review))
        self.outcomes.clear()

        operator, review, args = self.fixture()
        dialog = self.display(args)
        dialog._send_check.invoke()
        dialog._read_check.invoke()
        dialog._approve.focus_force()
        dialog._approve.event_generate("<Escape>")
        self.root.update()
        self.assertEqual(self.outcomes, [(review, None)])
        self.assertFalse(operator.pending(review))

    def test_wm_close_and_parent_destroy_decline_exactly_once(self):
        operator, review, args = self.fixture()
        dialog = self.display(args)
        dialog.window.tk.call(dialog.window.protocol("WM_DELETE_WINDOW"))
        self.root.update()
        self.assertEqual(self.outcomes, [(review, None)])
        self.assertFalse(operator.pending(review))
        self.outcomes.clear()

        operator, review, args = self.fixture()
        dialog = self.display(args)
        self.root.destroy()
        self.assertTrue(dialog.closed)
        self.assertEqual(self.outcomes, [(review, None)])
        self.assertFalse(operator.pending(review))
        dialog.close()
        self.assertEqual(len(self.outcomes), 1)

    def test_timer_expiry_and_scope_drift_at_explicit_click_are_denied(self):
        operator, review, args = self.fixture()
        dialog = self.display(args)
        dialog._send_check.invoke()
        dialog._read_check.invoke()
        self.now = review.expires
        self.pump(lambda: dialog.closed)
        self.assertEqual(self.outcomes, [(review, None)])
        self.assertFalse(operator.pending(review))
        self.outcomes.clear()

        operator, review, args = self.fixture()
        dialog = self.display(args)
        dialog._send_check.invoke()
        dialog._read_check.invoke()
        self.live = False
        dialog._approve.invoke()
        self.root.update()
        self.assertTrue(dialog.closed)
        self.assertEqual(self.outcomes, [(review, None)])
        self.assertFalse(operator.pending(review))


    def test_callback_failure_retires_grant_and_tears_down_display(self):
        operator, review, args = self.fixture()
        seen = []

        def unavailable(item, grant):
            seen.append((item, grant))
            raise RuntimeError("synthetic owner workflow unavailable")

        dialog = self.display(dict(args, on_result=unavailable))
        dialog._send_check.invoke()
        dialog._read_check.invoke()
        dialog._approve.invoke()
        self.assertTrue(dialog.closed)
        self.assertIsNone(dialog._review)
        self.assertEqual(len(seen), 1)
        original, grant = seen[0]
        self.assertIs(original, review)
        self.assertIs(type(grant), NativeOperationGrant)
        self.assertFalse(grant.authorize(review.operation_id, review.prompt))
        self.assertFalse(operator.pending(review))

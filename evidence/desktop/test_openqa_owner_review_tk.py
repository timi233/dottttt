"""Real Tk controls with synthetic metadata and no model/network dependency."""
from dataclasses import replace
import os
import tkinter as tk
import unittest

from openqa_owner_review import OwnerReview, ReviewStatus
from openqa_owner_review_dialog import OwnerReviewDialog
from test_openqa_owner_review import fixture_card, pin


@unittest.skipUnless(os.environ.get("DISPLAY") or os.name == "nt", "native Tk display required")
class NativeOwnerReview(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.addCleanup(self.root.destroy)
        self.card = fixture_card()
        self.snap = self.card
        self.r = OwnerReview()
        self.d = OwnerReviewDialog(self.root,self.r,lambda:self.snap)
        self.root.update()

    def test_native_allow_is_opt_in_never_execute(self):
        d, s = self.d, self.card.scope
        self.assertFalse(self.r.consume(d.ticket,s))
        d.allow_button.invoke()
        self.assertEqual(self.r.status,ReviewStatus.ALLOWED)
        self.assertIn("原件一次",d.detail.get())
        self.assertFalse(self.r.still_current(d.ticket,s))
        self.assertTrue(self.r.consume(d.ticket,s))
        d.refresh()
        self.assertIn("只余一次",d.detail.get())
        self.assertTrue(self.r.consume_verification(d.ticket,s))
        d.refresh()
        self.assertIn("不表示",d.detail.get())
        self.assertIn("disabled",d.allow_button.state())

    def test_cancel_after_confirm_and_after_consumption(self):
        d, s = self.d, self.card.scope
        d.allow_button.invoke()
        self.assertTrue(self.r.consume(d.ticket,s))
        d.cancel_button.invoke()
        self.assertEqual(self.r.status,ReviewStatus.CANCELED)
        self.assertFalse(self.r.consume_verification(d.ticket,s))
        self.assertIn("已取消",d.detail.get())

    def test_change_in_flight_visible_without_body_access(self):
        self.d.allow_button.invoke()
        self.assertTrue(self.r.consume(self.d.ticket,self.card.scope))
        self.snap = replace(self.card,scope=replace(self.card.scope,model_generation=pin("epoch:8")))
        self.d.refresh()
        self.assertIn("本机模型设置已变更",self.d.detail.get())
        self.assertFalse(self.r.still_current(self.d.ticket,self.card.scope))
        self.assertIn("disabled",self.d.allow_button.state())

    def test_delayed_native_click_cannot_allow_changed_original(self):
        self.snap = replace(self.card,scope=replace(self.card.scope,original_reference=pin("revised")))
        self.d.allow_button.invoke()
        self.assertEqual(self.r.status,ReviewStatus.CHANGED)
        self.assertIn("原始请求或答复已变更",self.d.detail.get())

    def test_display_label_tamper_invalidates_even_if_pins_unchanged(self):
        self.snap = replace(self.card,filenames=("不属于这批.txt",)+self.card.filenames[1:])
        self.d.allow_button.invoke()
        self.assertEqual(self.r.status,ReviewStatus.CHANGED)
        self.assertFalse(self.r.consume(self.d.ticket,self.card.scope))

    def test_unavailable_snapshot_does_not_reveal_errors(self):
        def failed():
            raise RuntimeError("sensitive-fixture-should-not-appear")
        self.d._snapshot = failed
        self.d.allow_button.invoke()
        self.assertEqual(self.r.status,ReviewStatus.CHANGED)
        self.assertNotIn("sensitive",self.d.detail.get())

    def test_escape_revokes_grant(self):
        d = self.d
        d.allow_button.invoke()
        d.window.focus_force()
        self.root.update()
        d.window.event_generate("<Escape>")
        self.root.update()
        self.assertFalse(d.window.winfo_exists())
        self.assertFalse(self.r.consume(d.ticket,self.card.scope))

    def test_destroy_parent_window_revokes(self):
        local_parent = tk.Toplevel(self.root)
        d = OwnerReviewDialog(local_parent,self.r,lambda:self.snap)
        d.allow_button.invoke()
        local_parent.destroy()
        self.root.update()
        self.assertEqual(self.r.status,ReviewStatus.CANCELED)

    def test_stale_window_close_cannot_cancel_new_review(self):
        later = OwnerReviewDialog(self.root,self.r,lambda:self.snap)
        self.d.close()
        self.root.update()
        later.allow_button.invoke()
        self.assertTrue(self.r.consume(later.ticket,self.card.scope))

    def test_invalid_snapshot_does_not_show_an_enabled_grant(self):
        d=OwnerReviewDialog(self.root,self.r,lambda: None)
        self.assertIn("disabled",d.allow_button.state())
        self.assertIn("无法核对",d.detail.get())
        self.assertFalse(self.r.consume(self.d.ticket,self.card.scope))

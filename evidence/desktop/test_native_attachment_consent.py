"""Native owner controller over genuine Tk, independent synthetic metadata.

These tests do not assert that arbitrary supplied metadata authenticates a
service/window. The trusted host reader and its ordinary entry are tested
separately. This suite proves no grant from possessing a matching Receipt,
both operation-specific consume orders and synchronous UI revocation.
"""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from hashlib import sha256
import os
import sys
from threading import current_thread, main_thread
import tkinter as tk
from unittest import TestCase, skipUnless

from assistant_desktop import AssistantWindow
from native_attachment_review import NativeAttachmentConsent
from native_attachment_review import Receipt


@skipUnless((sys.platform in ("linux","darwin") and (sys.platform=="darwin" or os.environ.get("DISPLAY"))),
            "requires a native Unix display")
class NativeBoundPermission(TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.addCleanup(self.root.destroy)
        self.root.update()
        # Only Tk window/owner controller are under test, not app networking.
        self.app = object.__new__(AssistantWindow)
        self.app.root=self.root
        self.r=Receipt(thread="a"*32,request="b"*32,task="c"*32,revision=3,
                       question="对照三份合成材料。",generation="d"*32,
                       slots=tuple(("同名.txt",sha256(bytes([i])).hexdigest()) for i in range(3)))
        self.current=self.r
        self.calls=[]
        def inspect():
            self.assertIs(current_thread(),main_thread())
            return self.current
        self.owner=NativeAttachmentConsent(self.app,inspect)
        self.addCleanup(self.owner.close)

    def panel(self,readback=False):
        lease=self.owner.open(self.r,self.calls.append,readback=readback)
        self.root.update()
        self.assertIsNotNone(lease)
        return lease

    def grant(self,readback=False):
        lease=self.panel(readback)
        lease._allow_button.invoke()
        return lease,self.calls[-1]

    def test_nothing_follows_from_receipt_alone(self):
        self.assertFalse(self.owner.consume(object(),self.r))
        l=self.panel()
        self.assertEqual(self.calls,[])
        self.assertTrue(l.current())
        self.assertFalse(self.owner.consume(l._ticket,self.r))
        self.assertFalse(self.owner.consume_readback(l._ticket,self.r))
        self.assertFalse(self.owner.still_current(l._ticket,self.r))

    def test_fresh_consume_each_phase_once_and_only_paint_after_verification(self):
        l,t=self.grant()
        with ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(sum(pool.map(lambda _: self.owner.consume(t,self.r),range(12))),1)
            self.assertFalse(self.owner.still_current(t,self.r))
            self.assertFalse(self.owner.consume_readback(t,self.r))
            self.assertEqual(sum(pool.map(lambda _: self.owner.consume_verification(t,self.r),range(12))),1)
            self.assertFalse(pool.submit(self.owner.still_current,t,self.r).result())
        self.assertTrue(self.owner.still_current(t,self.r))
        l._allow_button.invoke()
        self.assertEqual(self.calls,[t])
        l.close()
        self.assertFalse(self.owner.still_current(t,self.r))

    def test_readback_ticket_never_authorizes_initial_candidate_or_second_read(self):
        l,t=self.grant(True)
        self.assertFalse(self.owner.consume(t,self.r))
        self.assertFalse(self.owner.consume_verification(t,self.r))
        self.assertFalse(self.owner.still_current(t,self.r))
        self.assertTrue(self.owner.consume_readback(t,self.r))
        self.assertTrue(self.owner.still_current(t,self.r))
        self.assertFalse(self.owner.consume_readback(t,self.r))
        self.assertFalse(self.owner.consume(t,self.r))
        self.assertFalse(self.owner.consume_verification(t,self.r))

    def test_click_checks_live_receipt_all_fields_without_echoing_question(self):
        r=self.r
        for change in ({"revision":4},{"task":"4"*32},{"thread":"e"*32},{"request":"f"*32},
                       {"generation":"0"*32},{"question":"changed"},{"slots":r.slots[::-1]}):
            panel=self.panel()
            self.current=replace(r,**change)
            panel._allow_button.invoke()
            self.current=r
            self.assertFalse(panel.current())
            self.assertEqual(self.calls,[])

    def test_replacement_receipt_deactivates_until_new_review(self):
        _,t=self.grant()
        self.assertFalse(self.owner.consume(t,replace(self.r,slots=self.r.slots[::-1])))
        self.assertFalse(self.owner.consume(t,self.r))

    def test_offthread_revocation_and_old_close_cannot_cancel_new_panel(self):
        old,t=self.grant()
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(old.close).result()
        self.assertFalse(self.owner.consume(t,self.r))
        new,t2=self.grant()
        old.close()
        self.assertTrue(self.owner.consume(t2,self.r))
        self.assertTrue(new.current())

    def test_unmap_and_destroy_cancel(self):
        l,t=self.grant()
        l._window.withdraw()
        self.root.update()
        self.assertFalse(self.owner.consume(t,self.r))
        l,t=self.grant()
        l._window.destroy()
        self.root.update()
        self.assertFalse(self.owner.consume(t,self.r))

    def test_native_escape_is_default_refusal(self):
        l=self.panel()
        l._window.focus_force()
        self.root.update()
        l._window.event_generate("<Escape>")
        self.root.update()
        self.assertEqual(self.calls,[])
        self.assertFalse(l.current())

    def test_foreign_issuer_and_noncurrent_receipt_cannot_mint(self):
        l,t=self.grant()
        other=NativeAttachmentConsent(self.app,lambda: self.r)
        self.addCleanup(other.close)
        self.assertFalse(other.consume(t,self.r))
        self.assertIsNone(other.open(replace(self.r,task="0"*32),self.calls.append))
        self.assertTrue(self.owner.consume(t,self.r))
        self.current=None
        self.assertFalse(l.current())
        self.assertFalse(self.owner.consume_verification(t,self.r))

    def test_final_native_paint_rechecks_host_selection(self):
        _,t=self.grant(True)
        self.assertTrue(self.owner.consume_readback(t,self.r))
        self.current=replace(self.r,revision=self.r.revision+1)
        self.assertFalse(self.owner.still_current(t,self.r))
        self.current=self.r
        self.assertFalse(self.owner.still_current(t,self.r))

    def test_mode_scope_and_storage_disclosure_visible(self):
        def texts(widget):
            found=[]
            for w in widget.winfo_children():
                if w.winfo_class()=="TLabel" and w.cget("text"):
                    found.append(w.cget("text"))
                found.extend(texts(w))
            return found
        for mode in (False,True):
            lease=self.panel(mode)
            text=" ".join(texts(lease._window))
            self.assertIn("无真实模型",text)
            self.assertIn("校验摘要",text)
            self.assertIn("不会继承",text)
            if mode:
                self.assertIn("不调用模型",text)
            else:
                self.assertIn("保存原任务的核对位置",text)
            self.assertEqual(text.count("同名.txt"),3)

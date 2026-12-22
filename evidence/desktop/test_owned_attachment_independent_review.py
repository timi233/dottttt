"""Pinned synthetic HTTP response through actual host/GUI, never a real model.

A trusted owner creates an isolated evaluation only; this is not ordinary
workstation provisioning, an app-store build, or open-ended answer quality.
The QA supervisor opens its own /proc/self/ns/net before unshare and preserves
the fd across exec; DOT_TEST_REVIEW_PARENT_NETNS_FD names only that fd number.
The production owner verifies the fd against the kernel; an env flag is not
proof. Requires a separate no-egress namespace and authenticated test X11.
"""
from contextlib import closing
from functools import partial
import json
import os
from pathlib import Path
import sys
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from weakref import ref

from assistant_desktop import row_id
from evidence.desktop import test_ordinary_memory_native as native
from evidence.desktop.staged_attachment_loopback import MODEL, SyntheticAttachmentPeer
from evidence.desktop.test_owned_attachment_independent_receipt import (
    CITATIONS, MANIFEST, NAME, QUESTION, QUOTE, make_originals, receipt_and_export, run_releasing_window,
)
from native_attachment_review import OwnedEvaluation
import unix_launcher


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY") and os.getenv("DOT_TEST_PARENT_NETNS")
                     and os.getenv("DOT_TEST_REVIEW_PARENT_NETNS_FD"),
                     "isolated Linux X11 and namespace")
class IndependentOwnerWitness(unittest.TestCase):
    def test_authored_receipts_one_wire_request_revoke_switch_restart_export(self):
        self._drive(revoke_inflight=False)

    def test_withdraw_after_real_response_before_queued_delivery_publishes_nothing(self):
        self._drive(revoke_inflight=True)

    def _drive(self, *, revoke_inflight):
        self.assertNotEqual(os.environ["DOT_TEST_PARENT_NETNS"],os.readlink("/proc/self/ns/net"))
        field, value = "归档柜位", "白榆 B-27"
        # These values were pinned independently before the host's dispatch.
        pinned = ((NAME,"52a711fc4b4d8709a32cf0f5e7c77515dfb4df02b4eb9bdd80ce20bfd3297f68"),
                  (NAME,"3473e4f5de79ecfdc0b841f0b2a49f0d48218cf59f18c6afdc0d6780a10a305b"),
                  (NAME,"23259bb50d59585ae6477c9084a0adfee0c15d954a72b76634ca39f8d563645d"))
        self.assertEqual(MANIFEST,pinned)
        # Test-only ground truth, not supplied to the runtime. Wire peer checks
        # exact outgoing question and bytes before releasing this canned reply.
        payload=json.dumps({"value":value, "citations":[{"attachment":slot,"line":line,"quote":QUOTE}
                           for slot,line in CITATIONS]},ensure_ascii=False)
        envelope=json.dumps({"model":MODEL,"choices":[{"index":0,"finish_reason":"stop",
                             "message":{"role":"assistant","content":payload}}]},ensure_ascii=False).encode()
        fixture=SimpleNamespace(field=field,question=QUESTION,manifest=MANIFEST)
        calls=[]
        app_harness=native.OrdinaryMemoryNative()
        with TemporaryDirectory() as tmp, SyntheticAttachmentPeer(fixture,envelope) as peer:
            paths=make_originals(Path(tmp))
            sent, release = Event(), Event()
            def exchange(r):
                calls.append((r.field,r.question))
                raw = peer.exchange(r)
                if revoke_inflight:
                    sent.set()  # the real loopback peer has already answered once
                    if not release.wait(5):
                        raise TimeoutError("test did not release its held wire response")
                return raw

            def pick_thread(app, ident):
                index,=[i for i,row in enumerate(app.thread_rows) if row_id(row)==ident]
                app.threads.selection_clear(0,"end")
                app.threads.selection_set(index)
                app.threads.event_generate("<<ListboxSelect>>")
            def dialog(app, title):
                windows=[w for w in app.root.winfo_children() if w.winfo_class()=="Toplevel"
                         and w.title()==title and w.winfo_viewable()]
                self.assertLessEqual(len(windows),1)
                return windows[0] if windows else None
            same_title="合成归档台账"
            first, second, task, export, prior_dialog = None,None,None,None,None
            with OwnedEvaluation(field,MANIFEST,exchange,
                                 parent_netns_fd=int(os.environ["DOT_TEST_REVIEW_PARENT_NETNS_FD"])) as approval:
                real=unix_launcher.main
                def launch(driver):
                    # Only supply the trusted approval through the product's
                    # specified launcher interface; never patch host/UI internals.
                    with patch.object(unix_launcher,"main",partial(real,attachment_review=approval)):
                        run_releasing_window(self, app_harness, approval.database, driver)
                phase=0
                def run(app, *, restarted=False):
                    nonlocal phase, first, second, task, export, prior_dialog
                    holding = revoke_inflight and not restarted and phase == 13 and sent.is_set()
                    if not app.snapshot or (app.active and not holding):
                        return False
                    if not restarted and phase<=1:
                        if phase==1:
                            first=app.chat_id
                            self.assertTrue(first)
                        with patch("tkinter.simpledialog.askstring", lambda *a, **kw: same_title):
                            app.new_button.invoke()
                    elif not restarted and phase==2:
                        second=app.chat_id
                        self.assertTrue(second and second!=first)
                        with patch("tkinter.filedialog.askopenfilenames", lambda **kw: paths):
                            app.attach_button.invoke()
                    elif not restarted and phase==3:
                        self.assertEqual(app.attachment_list.size(),3)
                        self.assertEqual(app.api.tasks(),[])
                        app.compose.insert("1.0",QUESTION)
                        app.send_button.invoke()
                    elif not restarted and phase==4:
                        item=app.attachment_links.get(second)
                        if not item or item[1]!="complete": return False
                        task=item[0]
                        self.assertEqual([r["batch_id"] for r in app.api.tasks()],[task])
                        app.attachment_history_button.invoke()
                    elif not restarted and phase in (5,7,11):
                        btn=app._native_attachment_review_entry.button
                        if not btn.winfo_viewable(): return False
                        self.assertEqual((len(calls),peer.requests),(0,0))
                        btn.invoke()
                    elif not restarted and phase==6:
                        panel=dialog(app,"核对这一批原件")
                        if panel is None:return False
                        app_harness.click(panel,"取消")
                        self.assertEqual((len(calls),peer.requests),(0,0))
                    elif not restarted and phase==8:
                        panel=dialog(app,"核对这一批原件")
                        if panel is None:return False
                        prior_dialog=ref(panel)
                        pick_thread(app,first)
                    elif not restarted and phase==9:
                        if app.chat_id!=first:return False
                        self.assertFalse(prior_dialog() is not None and prior_dialog().winfo_exists())
                        self.assertEqual(app.attachment_history_rows,())
                        self.assertFalse(app._native_attachment_review_entry.button.winfo_viewable())
                        self.assertEqual((len(calls),peer.requests),(0,0))
                        pick_thread(app,second)
                    elif not restarted and phase==10:
                        if app.chat_id!=second or app.attachment_history_rows!=((task,"complete"),):return False
                        if not app.attachment_history_open:app.attachment_history_button.invoke()
                    elif not restarted and phase==12:
                        panel=dialog(app,"核对这一批原件")
                        if panel is None:return False
                        self.assertEqual((len(calls),peer.requests),(0,0))
                        app_harness.click(panel,"仅允许本次核对")
                    elif not restarted and phase==13 and revoke_inflight:
                        if not sent.is_set(): return False
                        panel=dialog(app,"核对这一批原件")
                        self.assertIsNotNone(panel)
                        self.assertEqual((len(calls),peer.requests),(1,1))
                        app_harness.click(panel,"取消")  # real native cancel after dispatch
                        pick_thread(app,first)
                        release.set()
                    elif not restarted and phase==14 and revoke_inflight:
                        if app.chat_id!=first: return False
                        self.assertNotIn("已核对三份原文并保存位置",app.attachment_card.get("1.0","end"))
                        self.assertEqual((len(calls),peer.requests),(1,1))
                        # No verified locator was committed to this fresh synthetic workspace.
                        with closing(sqlite3.connect(approval.database.as_uri()+"?mode=ro",uri=True)) as conn:
                            entry=conn.execute("SELECT name FROM sqlite_schema WHERE type='table' AND "
                                               "name='native_review_original_locators'").fetchone()
                            if entry:
                                self.assertEqual(conn.execute("SELECT count(*) FROM native_review_original_locators").fetchone(),(0,))
                        return True
                    elif not restarted and phase==13:
                        text=app.attachment_card.get("1.0","end")
                        if "已核对三份原文并保存位置" not in text:
                            self.assertNotIn("未显示结果",app.status.get())
                            return False
                        for i,line in CITATIONS:self.assertIn(f"附件 {i} · {NAME} · 第 {line} 行：{QUOTE}",text)
                        saved,export=receipt_and_export(self,app,second,task)
                        self.assertEqual(saved["mode"],"offline")
                        self.assertNotIn("已核对三份原文并保存位置".encode(),export)
                        self.assertEqual((calls,peer.requests),([(field,QUESTION)],1))
                        self.assertEqual(peer.receipt.slots,tuple((i,*pin) for i,pin in enumerate(MANIFEST,1)))
                        # No Tk update or timer between invoke and read: erase before returning to the owner.
                        panel=dialog(app,"核对这一批原件")
                        self.assertIsNotNone(panel)
                        app_harness.click(panel,"取消")
                        self.assertNotIn(QUOTE,app.attachment_card.get("1.0","end"))
                        self.assertEqual((len(calls),peer.requests),(1,1))
                        return True
                    elif restarted and phase==0:
                        self.assertEqual((len(calls),peer.requests),(1,1))
                        if app.chat_id!=second:
                            pick_thread(app,second)
                            return False
                        if app.attachment_history_rows!=((task,"complete"),):return False
                        app.attachment_history_button.invoke()
                    elif restarted and phase==1:
                        app.attachment_read.invoke()
                    elif restarted and phase==2:
                        self.assertIn(MANIFEST[0][1][:12],app.attachment_card.get("1.0","end"))
                        btn=app._native_attachment_review_entry.button
                        if not btn.winfo_viewable():return False
                        self.assertEqual((len(calls),peer.requests),(1,1))
                        self.assertEqual(receipt_and_export(self,app,second,task)[1],export)
                        btn.invoke()
                    elif restarted and phase==3:
                        panel=dialog(app,"只读复核原件位置")
                        if panel is None:return False
                        self.assertNotIn("已核对保存的原文位置",app.attachment_card.get("1.0","end"))
                        app_harness.click(panel,"只读复核一次")
                    elif restarted and phase==4:
                        text=app.attachment_card.get("1.0","end")
                        if "已核对保存的原文位置" not in text:
                            self.assertNotIn("未显示结果",app.status.get())
                            return False
                        for i,line in CITATIONS:self.assertIn(f"附件 {i} · {NAME} · 第 {line} 行：{QUOTE}",text)
                        self.assertEqual((len(calls),peer.requests),(1,1))
                        self.assertEqual(receipt_and_export(self,app,second,task)[1],export)
                        return True
                    else:self.fail(f"unexpected phase {phase}")
                    phase+=1
                    return False
                with patch("server.ask_model",side_effect=AssertionError("real model forbidden")) as model:
                    try:
                        launch(run)
                        if not revoke_inflight:
                            phase=0
                            launch(lambda app:run(app,restarted=True))
                        model.assert_not_called()
                    finally:
                        release.set()

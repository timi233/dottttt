"""Two real Linux launcher lifetimes; private synthetic HTTP peer, never a model."""
from contextlib import closing
from dataclasses import replace
from functools import partial
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, HTTPServer
import os
import socket
import sqlite3
import sys
from threading import Event, Thread
from time import monotonic
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from evidence.desktop import test_ordinary_memory_native as native
from evidence.desktop.test_owned_attachment_independent_receipt import run_releasing_window
import native_attachment_review as review
import unix_launcher

@unittest.skipUnless(sys.platform=="linux" and os.getenv("DISPLAY") and
                     os.getenv("DOT_TEST_REVIEW_PARENT_NETNS_FD"), "requires isolated native Linux")
class NativeTerminal(unittest.TestCase):
    def go(self,mode):
        from evidence.desktop import pinned_local_attachment_wire as wire
        fd=int(os.environ["DOT_TEST_REVIEW_PARENT_NETNS_FD"])
        self.assertTrue(review.isolated(fd))
        question="Which packing label appears on the invented sample?"
        bodies=(b"Foam: A4\n",b"Sample color: ochre\n",b"Old label: ST11\n")
        manifest=tuple(("record.txt",sha256(b).hexdigest()) for b in bodies)
        sent,release=Event(),Event()
        posted=[];wire_calls=[];ids=[];task=None
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args):pass
            def do_POST(self):
                posted.append(self.rfile.read(int(self.headers["Content-Length"])))
                sent.set()
                if mode!="drop":release.wait(2)
                # End this connection with no valid HTTP reply.
                self.close_connection=True
        listener=HTTPServer(("127.0.0.1",0),Handler)
        t=Thread(target=listener.serve_forever,kwargs={"poll_interval":.02});t.start()
        self.addCleanup(lambda:(release.set(),listener.shutdown(),t.join(3),listener.server_close()))
        def exchange(req):
            wire_calls.append(1)
            data=b"synthetic response-deadline evidence"
            with socket.create_connection(listener.server_address,timeout=3) as sock:
                wire._exchange(sock,data,monotonic()+.50,req.claim_send,SimpleNamespace(raw_request=None))
            self.fail("artificial peer should not return an envelope")
        harness=native.OrdinaryMemoryNative()
        owner=review.OwnedEvaluation._from_heldout(question,manifest,bodies,exchange,
                                                  lambda *args:(),parent_netns_fd=fd)
        with owner, patch("server.ask_model",side_effect=AssertionError("no inference")):
            main=unix_launcher.main
            def run(driver):
                with patch.object(unix_launcher,"main",partial(main,attachment_review=owner)):
                    run_releasing_window(self,harness,owner.database,driver)
            phase=0
            def initial(a):
                nonlocal phase,task
                if not a.snapshot:return False
                if a.active and not (mode in ("cancel","drift","close") and phase==5 and sent.is_set()):return False
                entry=a._native_attachment_review_entry
                if phase==0:
                    entry._host._seed_button.invoke()
                elif phase==1:
                    ids.append(a.chat_id);a.send_button.invoke()
                elif phase==2:
                    if not a.attachment_history_rows or a.attachment_history_rows[0][1]!="complete":return False
                    task=a.attachment_history_rows[0][0];a.attachment_history_button.invoke()
                elif phase==3:
                    if not entry.button.winfo_viewable():return False
                    entry.button.invoke()
                elif phase==4:
                    panel,=[w for w in a.root.winfo_children() if w.winfo_class()=="Toplevel" and w.title()=="核对这一批原件"]
                    harness.click(panel,"允许本题本机推理一次")
                elif phase==5 and mode=="close":
                    if not sent.is_set():return False
                    return True
                elif phase==5 and mode=="cancel":
                    if not sent.is_set():return False
                    panel,=[w for w in a.root.winfo_children() if w.winfo_class()=="Toplevel" and w.title()=="核对这一批原件"]
                    harness.click(panel,"取消")
                elif phase==5 and mode=="drift":
                    if not sent.is_set():return False
                    with closing(sqlite3.connect(owner.database)) as other,other:
                        other.execute("UPDATE files SET content=content||X'42' WHERE batch_id=?",(task,))
                elif mode in ("cancel","drift","close"):
                    self.assertNotIn("本次核对超时",a.attachment_card.get("1.0","end"));return True
                else:
                    reason="deadline" if mode=="delay" else "incomplete"
                    self.assertEqual(a.attachment_card.get("1.0","end-1c"),review._NO_ANSWER[reason])
                    self.assertNotIn("来源或许可已变化",a.status.get())
                    return True
                phase+=1
                return False
            run(initial)
            release.set()
            self.assertEqual(len(posted),1);self.assertEqual(len(wire_calls),1)
            self.assertIsNone(owner.take_observation())  # failure is never a candidate/success card
            with closing(sqlite3.connect(owner.database.as_uri()+"?mode=ro",uri=True)) as db:
                exists=db.execute("SELECT type FROM sqlite_schema WHERE name='native_review_terminal_receipts'").fetchone()
                if mode in ("cancel","drift","close"):
                    self.assertIsNone(exists);return
                self.assertEqual(exists,("table",))
                expected="deadline" if mode=="delay" else "incomplete"
                row,=db.execute("SELECT task,binding,reason FROM native_review_terminal_receipts").fetchall()
                self.assertEqual((row[0],row[2]),(task,expected));self.assertRegex(row[1],"^[0-9a-f]{64}$")
            phase=0
            def reopen(a):
                nonlocal phase
                if not a.snapshot or a.active:return False
                if phase==0:
                    if a.chat_id!=ids[0]:
                        from assistant_desktop import row_id
                        ix=[i for i,r in enumerate(a.thread_rows) if row_id(r)==ids[0]]
                        if not ix:return False
                        a.threads.selection_clear(0,"end");a.threads.selection_set(ix[0])
                        a.threads.event_generate("<<ListboxSelect>>");return False
                    if a.attachment_history_rows!=((task,"complete"),):return False
                    if not a.attachment_history_open:a.attachment_history_button.invoke()
                elif phase==1:
                    entry=a._native_attachment_review_entry
                    if not entry.button.winfo_viewable():return False
                    self.assertNotIn(review._NO_ANSWER[expected],a.attachment_card.get("1.0","end"))
                    entry.button.invoke()
                else:
                    self.assertEqual(a.attachment_card.get("1.0","end-1c"),review._NO_ANSWER[expected])
                    self.assertFalse(any(w.winfo_class()=="Toplevel" for w in a.root.winfo_children()))
                    self.assertEqual(a.api.task(task)["result"]["mode"],"offline")
                    a.attachment_history_button.invoke()
                    self.assertNotIn(review._NO_ANSWER[expected],a.attachment_card.get("1.0","end"))
                    return True
                phase+=1;return False
            with patch.object(review,"originals",side_effect=AssertionError("terminal receipt must read no original bodies")):
                run(reopen)
            self.assertEqual(len(posted),1);self.assertEqual(len(wire_calls),1)
            self.assertIsNone(owner.take_observation())

    def test_actual_loopback_response_deadline_and_restart(self):self.go("delay")
    def test_actual_early_disconnect_is_not_a_deadline(self):self.go("drop")
    def test_withdrawn_lease_after_submit_gets_no_durable_terminal_card(self):self.go("cancel")
    def test_source_mutation_after_submit_gets_no_durable_terminal_card(self):self.go("drift")
    def test_owner_window_closed_after_submit_does_not_publish(self):self.go("close")


class BoundStatus(unittest.TestCase):
    def test_same_names_cannot_rebind_a_terminal_state_or_import_arbitrary_reason(self):
        with closing(sqlite3.connect(":memory:")) as db:
            r=review.Receipt("a"*32,"b"*32,"c"*32,1,"Kit size?",
                             (("label.txt","4"*64),("label.txt","5"*64),("label.txt","6"*64)),"d"*32)
            review._save_terminal(db,r,"incomplete")
            # Fresh process and view generations may change, never the source task binding.
            self.assertEqual(review._terminal_reason(db,replace(r,revision=3,generation="7"*32)),"incomplete")
            self.assertIsNone(review._terminal_reason(db,replace(r,task="8"*32)))
            for other in (replace(r,thread="9"*32),replace(r,request="8"*32),replace(r,slots=r.slots[::-1]),
                          replace(r,question="Different kit?")):
                with self.assertRaises(review.Unavailable):review._terminal_reason(db,other)
            with self.assertRaises(review.Unavailable):review._save_terminal(db,r,"deadline")
            db.execute("UPDATE native_review_terminal_receipts SET reason='private peer text'")
            with self.assertRaises(review.Unavailable):review._terminal_reason(db,r)

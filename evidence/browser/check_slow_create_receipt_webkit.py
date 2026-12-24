"""Actual first conversation COMMIT boundary, separate from list latency.

Private WebKit/XTest + genuine loopback/SQLite. No model or user data.
"""
from contextlib import closing, contextmanager
import json
from pathlib import Path
import socket
import sqlite3
from threading import Event, local
from time import monotonic
import unittest
from unittest.mock import patch

from assistant_api import AssistantAPI
from assistant_desktop import BASE
from assistant_store import AssistantStore
from evidence.browser.measure_offline_first_turn_webkit import ctrl_enter, private_display
from evidence.browser.test_dashboard_poll_receipt_webkit import DashboardPollWebKit
from server import Handler


class SlowCreateReceipt(DashboardPollWebKit):
    def set_prompt(self,raw):
        self.b.act(f"{{const p=document.querySelector('#prompt');p.value={json.dumps(raw)};p.dispatchEvent(new Event('input',{{bubbles:true}}));p.focus()}}")
        self.b.expect("document.activeElement.id==='prompt'", "ordinary prompt not focused")

    def test_blocked_create_commit_has_truthful_first_stage_not_saved_history(self):
        # Observe only the disposable fixture's DB using an independent
        # SQLite reader; no extra dashboard GET competing with the write.
        store=self.srv.assistant.store
        with store._lock:
            location=Path(store._db.execute("PRAGMA database_list").fetchone()[2])
        def durable_counts():
            with closing(sqlite3.connect(location.as_uri()+"?mode=ro",uri=True,timeout=0)) as reader:
                return tuple(reader.execute("SELECT COUNT(*) FROM "+table).fetchone()[0]
                             for table in ("assistant_threads","assistant_messages","assistant_turn_operations"))
        self.assertEqual(durable_counts(),(0,0,0))
        raw="  Synthetic slow <b>first</b>  ";text=raw.strip();later="Next independent unsent draft"
        enter,release=Event(),Event();wire=local();writes=[]
        original_handle,original_tx=AssistantAPI.handle,AssistantStore._tx
        def handle(api,method,path,payload=None):
            wire.create=api is self.srv.assistant and method=="POST" and path==BASE+"/threads"
            if api is self.srv.assistant and method=="POST" and path.startswith(BASE+"/threads"):
                writes.append((path,dict(payload)))
            try:return original_handle(api,method,path,payload)
            finally:wire.create=False
        @contextmanager
        def transaction(owner,write=False):
            with original_tx(owner,write):
                yield
                if owner is store and write and getattr(wire,"create",False):
                    # The real insert executed inside the transaction; hold
                    # immediately before actual COMMIT, never fake a row.
                    enter.set()
                    if not release.wait(25):raise AssertionError("create COMMIT fixture not released")
        self.release.set()  # No fault in eventual true turn receipt.
        self.pause_list.set();self.b.act("window.testPoll()");self.held(self.list_held)
        with patch.object(AssistantAPI,"handle",handle),patch.object(AssistantStore,"_tx",transaction):
            try:
                self.set_prompt(raw);start=monotonic();ctrl_enter(self.b.view);self.held(enter)
                # The original 5s receipt gate really cannot succeed with a
                # deliberately uncommitted create. This separate negative
                # control asserts truthful pending UI, never a saved turn.
                while monotonic()-start<=5.05:self.b.spin(.025)
                self.assertEqual(durable_counts(),(0,0,0));self.assertEqual([path for path,_ in writes],[BASE+"/threads"])
                self.b.expect(f"!document.querySelector('#messages').textContent.includes({json.dumps(text)})&&"
                              f"document.querySelector('#prompt').value==={json.dumps(raw)}&&"
                              "document.querySelector('#send').disabled&&document.querySelector('#checkTurnReceiptRow').hidden",
                              "uncommitted first turn masqueraded as saved")
                try:
                    self.b.expect("document.querySelector('#firstCreatePendingRow')?.hidden===false&&"
                                  "document.querySelector('#firstCreateStatus').textContent.includes('尚未发送')&&"
                                  "document.querySelector('#messages').textContent.includes('尚未发送')",
                                  "pending create did not explain the actual first-turn phase")
                except AssertionError:
                    self.b.expect("document.querySelector('#messages').textContent.includes('正在处理当前请求')","baseline generic notice missing")
                    print("ACTUAL_BASELINE_SLOW_CREATE over5s=1 uncommitted_rows=0 turn_post=0 generic_pending=1",flush=True)
                    raise
                self.b.act("document.querySelector('#firstCreateDetails summary').click()")
                self.b.expect(f"document.querySelector('#firstCreateDetails').open&&document.querySelector('#firstCreateOriginal').textContent==={json.dumps(text)}&&"
                              "!document.querySelector('#firstCreateOriginal b')", "wait panel did not expose literal original separately")
                self.set_prompt(later);ctrl_enter(self.b.view);self.b.spin(.15)
                self.assertEqual([path for path,_ in writes],[BASE+"/threads"]);self.assertEqual(durable_counts(),(0,0,0))
                self.b.expect(f"document.querySelector('#firstCreateOriginal').textContent==={json.dumps(text)}&&document.querySelector('#prompt').value==={json.dumps(later)}&&"
                              "document.querySelector('#send').disabled", "next draft replaced original pending or rearmed send")
                release.set()
                self.b.expect(f"document.querySelector('#messages .human p')?.textContent==={json.dumps(text)}&&"
                              f"document.querySelector('#prompt').value==={json.dumps(later)}&&"
                              "!document.querySelector('#send').disabled&&document.querySelector('#firstCreatePendingRow').hidden&&"
                              "document.querySelector('#firstCreateOriginal').textContent===''&&document.activeElement.id==='prompt'&&"
                              "document.querySelector('#firstCreateRecovery').hidden",
                              "real committed first turn did not preserve new draft/focus or clear wait panel")
                self.assertFalse(self.release_list.is_set())
                self.assertIn(len(writes),(2,3));self.assertEqual(writes[-1][1]["text"],text)
                self.assertTrue(writes[-1][0].endswith("/turns"));thread_path=writes[-1][0].removesuffix("/turns")
                self.assertIn([path for path,_ in writes[1:-1]],([], [thread_path+"/proposals"]))
                if len(writes)==3:self.assertEqual(writes[1][1]["text"],text)
                self.assertEqual(durable_counts(),(1,2,1))
                print(f"ACTUAL_WEBKIT_SLOW_CREATE beyond5s_pending=1 independent_durable_counts_zero=1 no_turn_before_commit=1 create_post=1 preflights={len(writes)-2} turn_post=1 late_saved=1 next_draft_focus=1 list_still_held=1",flush=True)
            finally:release.set();self.release_list.set()


    def test_lost_create_receipt_clears_pending_stage_and_requires_explicit_thread_choice(self):
        raw="  Synthetic same-title first  ";text=raw.strip();later="New unsent draft after slow create"
        other=self.api.request(BASE+"/threads",{"title":text})["id"]
        self.b.act("window.newListDone=false;window.testPoll().then(()=>window.newListDone=true)")
        button=f"document.querySelector('#threads button[data-thread-id=\"{other}\"]')"
        self.b.expect(f"window.newListDone===true&&{button}?.getAttribute('aria-current')==='false'&&active===null", "same-title synthetic sibling was automatically selected")
        entered,release=Event(),Event();orig_handle,orig_reply=AssistantAPI.handle,Handler.reply
        writes=[];created=[]
        def record(api,method,path,payload=None):
            if api is self.srv.assistant and method=="POST" and path.startswith(BASE+"/threads"):
                writes.append((path,dict(payload)))
            return orig_handle(api,method,path,payload)
        def hold(handler,status,body,html=False):
            if handler.server is self.srv and handler.command=="POST" and handler.path==BASE+"/threads" and status==200:
                created.append(body["id"]);entered.set()
                if not release.wait(20):raise AssertionError("actual create receipt not released")
                handler.connection.shutdown(socket.SHUT_RDWR);handler.close_connection=True;return
            return orig_reply(handler,status,body,html)
        with patch.object(AssistantAPI,"handle",record),patch.object(Handler,"reply",hold):
            try:
                self.set_prompt(raw);ctrl_enter(self.b.view);self.held(entered)
                self.b.expect("document.querySelector('#firstCreatePendingRow').hidden===false&&"
                              f"document.querySelector('#firstCreateOriginal').textContent==={json.dumps(text)}&&"
                              f"{button}.disabled&&active===null&&document.querySelector('#messages').textContent.includes('尚未发送')",
                              "pending create receipt allowed mistaken sibling selection")
                self.b.act(f"{button}.click()")
                self.b.expect("active===null&&document.querySelector('#send').disabled", "disabled sibling selected before receipt")
                self.set_prompt(later);self.pause_list.set();release.set();self.held(self.list_held)
                self.b.expect("document.querySelector('#firstCreatePendingRow').hidden&&document.querySelector('#firstCreateOriginal').textContent===''&&"
                              "!document.querySelector('#createReceiptHelp').hidden&&document.querySelector('#messages').textContent==='消息没有发送。请先核对会话列表。'&&"
                              f"document.querySelector('#prompt').value==={json.dumps(later)}&&document.querySelector('#send').disabled&&"
                              "document.querySelector('#checkTurnReceiptRow').hidden&&active===null", "lost create became a saved/selected turn or retained stale draft view")
                self.assertEqual([path for path,_ in writes],[BASE+"/threads"]);self.assertEqual(len(created),1);self.assertNotEqual(created[0],other)
                try:
                    self.b.expect("document.querySelector('#firstCreateRecovery')?.hidden===false&&"
                                  "document.querySelector('#firstCreateRecoveryText')?.value===''&&"
                                  "!document.querySelector('#firstCreateRecoveryDetails').open&&"
                                  "document.querySelector('#firstCreateRecoveryStatus').textContent.includes('未关联任何会话')",
                                  "changed original was not retained as a separate unsubmitted draft")
                except AssertionError:
                    self.assertEqual([path for path,_ in writes],[BASE+"/threads"])
                    for thread in (other,created[0]):self.assertEqual(self.api.request(BASE+"/threads/"+thread)["messages"],[])
                    print("ACTUAL_BASELINE_LOST_ORIGINAL both_threads_empty=1 no_turn_post=1 next_draft_different=1 recovery_absent=1",flush=True)
                    raise
                self.b.act("document.querySelector('#firstCreateRecoveryDetails summary').click()")
                self.b.expect(f"document.querySelector('#firstCreateRecoveryText').value==={json.dumps(raw)}&&"
                              "document.querySelector('#firstCreateRecoveryText').readOnly&&"
                              f"document.querySelector('#prompt').value==={json.dumps(later)}&&"
                              f"!document.querySelector('#messages').textContent.includes({json.dumps(text)})",
                              "explicit recovery did not show exact original literal text separately")
                self.b.act("document.querySelector('#firstCreateRecoverySelect').click()")
                self.b.expect("document.activeElement.id==='firstCreateRecoveryText'&&"
                              "document.activeElement.selectionStart===0&&document.activeElement.selectionEnd===document.activeElement.value.length&&"
                              f"document.querySelector('#prompt').value==={json.dumps(later)}",
                              "copy selection changed the newer composer or failed to select exact original")
                self.set_prompt(later);ctrl_enter(self.b.view);self.b.spin(.15)
                self.assertEqual([path for path,_ in writes],[BASE+"/threads"])
                self.b.act(f"{button}.click()")
                self.b.expect(f"active==={json.dumps(other)}&&{button}.getAttribute('aria-current')==='true'&&"
                              "!document.querySelector('#send').disabled&&document.querySelector('#firstCreatePendingRow').hidden&&"
                              "document.querySelector('#createReceiptHelp').hidden&&document.querySelector('#firstCreateOriginal').textContent===''&&"
                              f"document.querySelector('#prompt').value==={json.dumps(later)}&&document.activeElement.id==='prompt'&&"
                              "!document.querySelector('#firstCreateRecovery').hidden&&"
                              "!document.querySelector('#firstCreateRecoveryDetails').open&&"
                              "document.querySelector('#firstCreateRecoveryText').value===''", "explicit same-title choice lost newer draft or disclosed unbound original")
                self.release_list.set();self.b.spin(.2)
                self.b.expect(f"active==={json.dumps(other)}&&document.querySelector('#prompt').value==={json.dumps(later)}&&"
                              "document.querySelector('#firstCreatePendingRow').hidden&&"
                              "!document.querySelector('#firstCreateRecovery').hidden&&"
                              "document.querySelector('#firstCreateRecoveryText').value===''", "late list overrode explicit selection")
                self.b.act("document.querySelector('#firstCreateRecoveryDetails summary').click()")
                self.b.expect(f"document.querySelector('#firstCreateRecoveryText').value==={json.dumps(raw)}&&"
                              f"document.querySelector('#prompt').value==={json.dumps(later)}&&"
                              "!document.querySelector('#messages .human')&&"
                              f"![localStorage,sessionStorage].some(store=>Object.keys(store).some(k=>store.getItem(k).includes({json.dumps(raw)})))",
                              "original was associated or persisted, or lost after explicit selection")
                self.b.act("document.querySelector('#firstCreateRecoveryDiscard').click()")
                self.b.expect("document.querySelector('#firstCreateRecovery').hidden&&"
                              "document.querySelector('#firstCreateRecoveryText').value===''&&"
                              f"document.querySelector('#prompt').value==={json.dumps(later)}&&document.activeElement.id==='prompt'",
                              "explicit discard altered current draft or retained original")
                for thread in (other,created[0]):self.assertEqual(self.api.request(BASE+"/threads/"+thread)["messages"],[])
                self.assertEqual([path for path,_ in writes],[BASE+"/threads"])
                print("ACTUAL_WEBKIT_CREATE_UNKNOWN one_create_post=1 no_turn_post=1 same_title_not_selected=1 explicit_choice=1 next_draft_focus=1 stale_pending_cleared=1 exact_unbound_original_copy_discard=1",flush=True)
            finally:release.set();self.release_list.set()


    def test_rejected_create_retains_changed_original_but_not_duplicate_editor(self):
        # A server-side 400 before any insert is a known rejection, not an
        # unknown commit. It still has no message to which the old text belongs.
        raw="  未发送 <tag>\n旧原稿  ";later="new draft";entered,release=Event(),Event();writes=[]
        original_handle=AssistantAPI.handle
        def reject(api,method,path,payload=None):
            if api is self.srv.assistant and method=="POST" and path==BASE+"/threads":
                writes.append(path);entered.set()
                if not release.wait(15):raise AssertionError("rejection fixture not released")
                raise ValueError("synthetic pre-insert rejection")
            return original_handle(api,method,path,payload)
        with patch.object(AssistantAPI,"handle",reject):
            try:
                self.set_prompt(raw);ctrl_enter(self.b.view);self.held(entered)
                self.set_prompt(later);release.set()
                self.b.expect("document.querySelector('#firstCreatePendingRow').hidden&&"
                              "document.querySelector('#firstCreateOriginal').textContent===''&&"
                              "!document.querySelector('#firstCreateRecovery').hidden&&"
                              "document.querySelector('#notice').textContent.includes('被拒绝')&&"
                              "document.querySelector('#send').disabled&&active===null&&"
                              f"document.querySelector('#prompt').value==={json.dumps(later)}",
                              "known rejection failed to preserve changed unbound original")
                ctrl_enter(self.b.view);self.b.spin(.15)
                self.assertEqual(writes,[BASE+"/threads"])
                self.b.act("document.querySelector('#firstCreateRecoveryDetails summary').click()")
                self.b.expect(f"document.querySelector('#firstCreateRecoveryText').value==={json.dumps(raw)}",
                              "known rejection original lost its exact whitespace or line breaks")
                self.b.act("document.querySelector('#firstCreateRecoveryDiscard').click()")
                self.b.expect("document.querySelector('#firstCreateRecovery').hidden&&"
                              "!document.querySelector('#send').disabled&&"
                              f"document.querySelector('#prompt').value==={json.dumps(later)}&&document.activeElement.id==='prompt'",
                              "discard of unbound original changed the newer editor")
                # New rejection without changing the editor must not duplicate
                # the still-visible draft in the independent recovery area.
                entered.clear();ctrl_enter(self.b.view);self.held(entered)
                self.b.expect("document.querySelector('#firstCreatePendingRow').hidden&&"
                              "document.querySelector('#firstCreateRecovery').hidden&&"
                              "document.querySelector('#firstCreateRecoveryText').value===''&&"
                              "document.querySelector('#notice').textContent.includes('原稿仍在输入框')&&"
                              f"document.querySelector('#prompt').value==={json.dumps(later)}&&!document.querySelector('#send').disabled",
                              "unchanged rejection duplicated or lost the original draft")
                self.assertEqual(writes,[BASE+"/threads"]*2)
                self.assertEqual(self.api.request(BASE)["threads"],[])
                self.assertFalse(self.turns)
                print("ACTUAL_WEBKIT_CREATE_REJECT changed_original_recoverable=1 repeat_create_blocked=1 explicit_discard=1 unchanged_editor_no_duplicate=1 zero_commits_or_turns=1",flush=True)
            finally:release.set()


    def test_unconfirmed_first_turn_after_timely_create_receipt(self):
        self.check_unconfirmed_after_create(slow=False)

    def test_unconfirmed_first_turn_slow_create_fails_prerequisite_not_turn(self):
        self.check_unconfirmed_after_create(slow=True)

    def check_unconfirmed_after_create(self, *, slow):
        # The actual insert is held inside its SQLite transaction, and the
        # later actual request is decoded but stopped before begin_turn.
        # Drop its reply, exactly the uncertainty the fault test exercises.
        raw="Unconfirmed first turn stays in the editor"
        store=self.srv.assistant.store
        with store._lock:
            location=Path(store._db.execute("PRAGMA database_list").fetchone()[2])
        def durable_counts():
            with closing(sqlite3.connect(location.as_uri()+"?mode=ro",uri=True,timeout=0)) as conn:
                return tuple(conn.execute("SELECT COUNT(*) FROM "+table).fetchone()[0]
                             for table in ("assistant_threads","assistant_messages","assistant_turn_operations"))
        original_handle,original_tx,original_reply=AssistantAPI.handle,AssistantStore._tx,Handler.reply
        wire=local();inserted,release=Event(),Event()
        created,posts,reads,turns,receipts=[],[],[],[],[]
        def handle(api,method,path,payload=None):
            wire.create=api is self.srv.assistant and method=="POST" and path==BASE+"/threads"
            try:
                if api is self.srv.assistant and method=="POST":
                    posts.append((path,dict(payload)))
                    if path.endswith("/turns"):
                        turns.append((path,dict(payload)))
                        raise ValueError("synthetic withheld before turn write")
                return original_handle(api,method,path,payload)
            finally:wire.create=False
        @contextmanager
        def tx(owner,write=False):
            with original_tx(owner,write):
                yield
                if owner is store and write and getattr(wire,"create",False):
                    inserted.set()
                    if not release.wait(20):raise AssertionError("create barrier not released")
        def reply(handler,status,body,html=False):
            if handler.server is self.srv:
                if handler.command=="POST" and handler.path==BASE+"/threads" and status==200:
                    created.append(body["id"]);receipts.append(monotonic())
                if handler.command=="POST" and handler.path.endswith("/turns") and status==400:
                    handler.connection.shutdown(socket.SHUT_RDWR);handler.close_connection=True;return
                if handler.command=="GET" and "/turns/" in handler.path:
                    reads.append((handler.path,status))
            return original_reply(handler,status,body,html)
        with patch.object(AssistantAPI,"handle",handle),patch.object(AssistantStore,"_tx",tx),patch.object(Handler,"reply",reply):
            try:
                self.set_prompt(raw);start=monotonic();ctrl_enter(self.b.view);self.held(inserted)
                if slow:
                    while monotonic()-start<=5.05:self.b.spin(.025)
                    self.assertEqual(durable_counts(),(0,0,0))
                    self.assertEqual(posts,[(BASE+"/threads",{"title":raw[:36]})])
                    self.assertEqual((receipts,turns,reads),([],[],[]))
                    self.b.expect("!document.querySelector('#firstCreatePendingRow').hidden&&"
                                  "document.querySelector('#messages').textContent.includes('尚未发送')&&"
                                  "!document.querySelector('#notice').textContent.includes('不要重复发送')&&"
                                  "document.querySelector('#checkTurnReceiptRow').hidden&&document.querySelector('#send').disabled&&"
                                  f"document.querySelector('#prompt').value==={json.dumps(raw)}&&active===null&&"
                                  "!document.querySelector('#messages .human')",
                                  "slow uncommitted create was incorrectly classified as a lost turn")
                    print("ACTUAL_CREATE_PREREQUISITE_NEGATIVE beyond5s=1 real_durable_rows=0 turn_attempts=0 unknown_turn_warning=0 truthful_pending=1",flush=True)
                release.set()
                self.b.expect("document.querySelector('#notice').textContent.includes('不要重复发送')&&"
                              "!document.querySelector('#send').disabled&&"
                              f"document.querySelector('#prompt').value==={json.dumps(raw)}&&"
                              "document.querySelector('#messages').textContent==='上一条消息是否已保存，还未确认。'&&"
                              "document.querySelector('#firstCreatePendingRow').hidden&&"
                              "document.querySelector('#turnReceiptStatus').textContent.includes('不要重复发送')",
                              "actual lost-turn uncertainty was not shown after the exact create receipt")
                observed=monotonic()
                self.assertEqual(len(receipts),1)
                self.assertEqual(receipts[0]-start>5,slow, "slow-create negative must fail the same prerequisite")
                self.assertLessEqual(observed-receipts[0],5)
                self.assertEqual(len(created),1)
                [(path,attempt)]=turns
                self.assertEqual(path,BASE+"/threads/"+created[0]+"/turns")
                self.assertEqual(attempt["text"],raw)
                self.assertEqual(reads,[(path+"/"+attempt["id"],400)])
                self.assertEqual(durable_counts(),(1,0,0))
                self.assertEqual(self.api.request(path.removesuffix("/turns"))["messages"],[])
                self.assertIn(len(posts),(2,3))
                self.assertEqual(posts[0][0],BASE+"/threads")
                self.assertEqual(posts[-1],turns[0])
                self.assertIn([p for p,_ in posts[1:-1]],([], [path.removesuffix("/turns")+"/proposals"]))
                print(f"ACTUAL_R45_TURN_FAULT create_prerequisite={'FAIL (deliberate negative)' if slow else 'PASS'} create_elapsed={receipts[0]-start:.3f}s post_create_unknown_elapsed={observed-receipts[0]:.3f}s exact_attempt=1 exact_read400=1 stored_messages=0 stored_operations=0 no_replay=1 draft_retained=1",flush=True)
            finally:release.set()


if __name__=="__main__":
    private_display()
    suite=unittest.TestSuite(SlowCreateReceipt(name) for name in (
        'test_blocked_create_commit_has_truthful_first_stage_not_saved_history',
        'test_lost_create_receipt_clears_pending_stage_and_requires_explicit_thread_choice',
        'test_rejected_create_retains_changed_original_but_not_duplicate_editor',
        'test_unconfirmed_first_turn_after_timely_create_receipt',
        'test_unconfirmed_first_turn_slow_create_fails_prerequisite_not_turn'))
    raise SystemExit(not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful())

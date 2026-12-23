"""Synthetic private SQLite only; no HTTP, inference, customer data or disk archive."""
from contextlib import closing
from dataclasses import fields, replace
from pathlib import Path
import os
import sqlite3
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from uuid import uuid4

from assistant_store import AssistantStore
from ordinary_native_text_owner import NativeTextOwner, NativeWorkspacePin
from ordinary_history_snapshot import NativeHistorySnapshotSource
from server import Workbench


@unittest.skipUnless(sys.platform=="linux", "private Linux native archive")
class ProjectionTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.db = root/"synthetic.sqlite"
        self.db.touch(mode=0o600)
        with closing(Workbench(self.db)):
            pass  # Use the real Workbench schema including local task linking.
        self.pin = NativeWorkspacePin(self.db)
        self.addCleanup(self.pin.close)  # Close after store.
        self.store = self.enterContext(closing(AssistantStore(self.db)))
        self.c = self.store._db
        self.store._ordinary_native_text_pin = self.pin
        self.alive = True
        self.owner = NativeTextOwner(self.db,self.store,service_port=8765,alive=lambda:self.alive)
        self.addCleanup(self.owner.close)
        self.a,self.b = [self.store.new_thread("合成会话")["id"] for _ in range(2)]
        self.store.append(self.a,"user","红纸鹤")
        self.store.append(self.b,"assistant","别的会话不可导出")
        self.store.save_memory("不可读的其他来源")
        # Independent already-rendered view witness. Never rebuild it from SQL.
        self.view = (self.a,3,"合成会话",(("user","红纸鹤"),))
        self.src = NativeHistorySnapshotSource(self.owner,selected=lambda:self.view)
        self.addCleanup(self.src.close)

    def test_completed_native_visible_turn_excludes_system_and_forbidden_sources(self):
        self.c.execute("INSERT INTO assistant_messages VALUES(?,?,?,?,?)",
                       (uuid4().hex,self.a,"system","不可读的系统长段落","fixture"))
        op,binding = str(uuid4()),b"X"*32
        kw={"origin_binding":binding}
        self.store.begin_native_model_turn(self.a,op,"合成问题",**kw)
        attempt=self.store.claim_native_model_turn(self.a,op,**kw)["attempt_id"]
        self.store.complete_native_model_turn(self.a,op,attempt,"合成回答",**kw)
        self.view=(self.a,3,"合成会话",(("user","红纸鹤"),("user","合成问题"),("assistant","合成回答")))
        changed=self.c.total_changes
        observed=[]
        def authorize(action,table,col,schema,origin):
            if action in (sqlite3.SQLITE_DELETE,sqlite3.SQLITE_INSERT,sqlite3.SQLITE_UPDATE):
                return sqlite3.SQLITE_DENY
            if action == sqlite3.SQLITE_READ:
                observed.append((table,col))
                if table not in ("assistant_threads","assistant_messages","assistant_turn_operations",
                                 "assistant_local_proposals","workbench_chat_task_links"):
                    return sqlite3.SQLITE_DENY
                if table=="assistant_turn_operations" and col not in ("thread_id","state"):
                    return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        self.c.set_authorizer(authorize)
        try:
            snap=self.src.capture()
            self.assertTrue(self.src.current(snap))
            self.assertFalse(self.src.current(replace(snap)))
        finally:
            self.c.set_authorizer(None)
        self.assertEqual((snap.title,snap.messages),self.view[2:])
        self.assertEqual([f.name for f in fields(snap)],["title","messages"])
        self.assertIn(("assistant_messages","text"),observed)
        self.assertEqual(self.c.total_changes,changed)
        self.assertFalse(self.c.in_transaction)

    def test_same_title_other_thread_stale_epoch_append_or_title_rejected(self):
        original=self.view
        for replacement in ((self.b,4,original[2],(("assistant","别的会话不可导出"),)),
                            (self.a,5,*original[2:]),None):
            snap=self.src.capture()
            self.view=replacement
            self.assertFalse(self.src.current(snap))
            self.view=original
            self.assertFalse(self.src.current(snap))
        self.store.append(self.a,"assistant","到得较晚")
        with self.assertRaises(ValueError): self.src.capture()
        self.view=(*original[:3],original[3]+(("assistant","到得较晚"),))
        snap=self.src.capture()
        self.c.execute("UPDATE assistant_threads SET title='新题目' WHERE id=?",(self.a,))
        self.assertFalse(self.src.current(snap))

    def test_other_thread_pending_ignored_but_current_incomplete_or_card_refused(self):
        self.store.begin_native_model_turn(self.b,str(uuid4()),"另一个会话未完成",origin_binding=b"Y"*32)
        self.assertTrue(self.src.current(self.src.capture()))
        self.c.execute("INSERT INTO workbench_tasks (id,thread) VALUES('taskA','wb-A')")
        self.c.execute("INSERT INTO workbench_chat_task_links VALUES('taskA',?)",(self.a,))
        with self.assertRaises(ValueError): self.src.capture()
        self.c.execute("DELETE FROM workbench_chat_task_links WHERE task_id='taskA'")
        self.store.begin_native_model_turn(self.a,str(uuid4()),"待处理",origin_binding=b"Z"*32)
        self.view=(*self.view[:3],self.view[3]+(("user","待处理"),))
        with self.assertRaises(ValueError): self.src.capture()

    def test_wrong_role_or_empty_title_or_missing_visible_witness_refused(self):
        original=self.view
        for bad in ((self.a,True,*original[2:]),(self.a,3,"",original[3]),
                    (self.a,3,original[2],()),(self.a,3,original[2],(("assistant","不是库里文字"),))):
            self.view=bad
            with self.assertRaises(ValueError): self.src.capture()
        self.view=original
        self.c.execute("INSERT INTO assistant_messages VALUES(?,?,?,?,?)",
                       (uuid4().hex,self.a,"tool","不可读卡片","fixture"))
        with self.assertRaises(ValueError): self.src.capture()
        self.c.execute("DELETE FROM assistant_messages WHERE role='tool'")
        self.c.execute("UPDATE assistant_messages SET role='system' WHERE thread_id=?",(self.a,))
        with self.assertRaises(ValueError): self.src.capture()

    def test_bounded_sql_materialization_and_limits_preserved_on_failure(self):
        category=sqlite3.SQLITE_LIMIT_LENGTH
        baseline=self.c.getlimit(category)
        self.c.execute("UPDATE assistant_messages SET text=zeroblob(2000000) WHERE thread_id=?",(self.a,))
        with self.assertRaises(ValueError): self.src.capture()
        self.assertEqual(self.c.getlimit(category),baseline)
        self.c.execute("UPDATE assistant_messages SET text='样本' WHERE thread_id=?",(self.a,))
        self.c.executemany("INSERT INTO assistant_messages VALUES(?,?,?,?,?)",
                           [(uuid4().hex,self.a,"user","样本","fixture") for _ in range(499)])
        self.view=(self.a,3,self.view[2],(("user","样本"),)*500)
        snap=self.src.capture()
        self.c.execute("INSERT INTO assistant_messages VALUES(?,?,?,?,?)",
                       (uuid4().hex,self.a,"user","隐含的额外条目","fixture"))
        self.assertFalse(self.src.current(snap))
        self.assertEqual(self.c.getlimit(category),baseline)

    def test_live_privo_scope_gone_or_replaced_no_reopen_and_never_restore(self):
        snap=self.src.capture()
        renamed=self.db.with_suffix(".retired")
        os.rename(self.db,renamed)
        self.db.touch(mode=0o600)
        self.assertFalse(self.src.current(snap))
        self.assertEqual(self.db.stat().st_size,0)  # Replacement never opened or initialized.
        self.db.unlink()
        os.rename(renamed,self.db)
        with self.assertRaises(ValueError): self.src.capture()

    def test_read_transaction_rollback_does_not_touch_preexisting_work(self):
        self.c.execute("BEGIN")
        try:
            with self.assertRaises(ValueError): self.src.capture()
            self.assertTrue(self.c.in_transaction)
        finally:
            self.c.rollback()
        snap=self.src.capture()
        self.owner.close()
        self.assertFalse(self.src.current(snap))

    def test_worker_thread_cannot_run_view_or_read_and_closed_source_cannot_revive(self):
        snap=self.src.capture()
        result=[]
        def worker():
            self.assertFalse(self.src.current(snap))
            with self.assertRaises(ValueError): self.src.capture()
            result.append("blocked")
        t=Thread(target=worker);t.start();t.join(2)
        self.assertEqual(result,["blocked"])
        self.assertTrue(self.src.current(snap))
        self.src.close()
        self.assertFalse(self.src.current(snap))
        with self.assertRaises(ValueError): self.src.capture()

    def test_scope_changes_during_read_and_atomically_new_snapshot_supersedes_old(self):
        first=self.src.capture()
        second=self.src.capture()
        self.assertFalse(self.src.current(first)); self.assertTrue(self.src.current(second))
        events=iter([self.view,(self.a,4,*self.view[2:])])
        src=NativeHistorySnapshotSource(self.owner,selected=lambda:next(events))
        try:
            with self.assertRaises(ValueError): src.capture()
        finally:
            src.close()

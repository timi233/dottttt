"""Source-only unprivileged Linux service-drain/child-custody witness.

Real Workbench/Inbox, AssistantStore, MarkdownActions, worker and reminder
transactions. No listener, model, user data, real writer, or product wiring.
This is one-way stop-and-close of a disposable service, not online export.
"""
from array import array
from contextlib import closing
import base64
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread, get_ident
from time import monotonic
from unittest import TestCase, skipUnless
from unittest.mock import patch

from approved_action import MarkdownActions
from assistant_store import AssistantStore
from ordinary_native_text_owner import NativeWorkspacePin
from server import Workbench
from test_macos_archive_owner_integration_candidate import _BODY, _CHILD, _marker
from test_macos_archive_pin_owner_candidate import _LOCK_PROBE


class _ServiceDrainFixture:
    """A fixed disposable service owner, exposing no raw connection/callback.

    Workbench.owner's separate SQLite service-lock connection is thread-
    affine; create and close all objects on the same service coordinator.
    Ordinary fixture calls may use the real thread-safe stores only while
    admitted. Once admission closes, first wait all admitted calls, then
    stop and actually join both background loops. Do not acquire the archive
    lease with a scheduler or Workbench worker still owning the workspace.
    """
    def __init__(self, db):
        self.__db = db
        self.__lock = Lock()
        self.__ready = Event()
        self.__request = Event()
        self.__idle = Event(); self.__idle.set()
        self.__stop = Event()
        self.__stop_requested = Event()
        self.__body = Event()
        self.__release = Event()
        self.__finished = Event()
        self.__phase = "starting"
        self.__active = 0
        self.__archive = False
        self.__closing = False
        self.__quiesced = False
        self.__children = 0
        self.__exit = None
        self.__receipt = None
        self.__uncertain = False
        self.__closes = []
        self.__fault = None
        self.__coordinator = Thread(target=self._own, name="fixture-service-owner")
        self.__coordinator.start()
        if not self.__ready.wait(5) or self.status()["phase"] != "running":
            self.cleanup()
            raise AssertionError("private fixture service startup failed")

    def status(self):
        with self.__lock:
            return {"phase": self.__phase, "active": self.__active,
                    "quiesced": self.__quiesced, "children": self.__children,
                    "exit": self.__exit, "receipt": self.__receipt,
                    "closing": self.__closing, "closes": tuple(self.__closes)}

    def _ordinary(self, method, *args):
        with self.__lock:
            if self.__phase != "running":
                return "fenced"
            self.__active += 1
            self.__idle.clear()
        try:
            return method(*args)
        finally:
            with self.__lock:
                self.__active -= 1
                if self.__active == 0:
                    self.__idle.set()

    def preview(self):
        return self._ordinary(self.__actions.propose, "fixture preview", "fixed synthetic literal")

    def schedule(self):
        return self._ordinary(self.__store.schedule, "extra synthetic", "2099-01-01T00:00:00+00:00")

    def new_task(self):
        return self._ordinary(self.__wb.new, {"instruction":"new synthetic attachment", "expected":1})

    def _current(self):
        return self.__pin.current()

    def current(self):
        return self._ordinary(self._current)

    def _receipts(self):
        return self.__wb.status(self.__task), self.__store.reminder_receipt(self.__reminder)

    def receipts(self):
        return self._ordinary(self._receipts)

    def request_archive(self):
        with self.__lock:
            if self.__phase != "running":
                return False
            self.__phase = "draining"
            self.__archive = True
            self.__request.set()
            return True

    def request_close(self):
        with self.__lock:
            self.__closing = True
            if self.__phase == "closed":
                return "closed"
            if self.__phase == "error":
                return "error"
            if self.__archive and self.__phase in ("draining", "archive"):
                self.__uncertain = True
                self.__receipt = "unknown"
            if self.__phase == "running":
                self.__phase = "draining"
                self.__request.set()
            return "pending-close"

    def _scheduler(self):
        # Same loop as the nested server.serve background callback, operating
        # on the actual private Store, not a fake reminder queue. The fixture
        # does not claim to run the ordinary server's listener or nested loop.
        while not self.__stop.is_set():
            try:
                self.__store.tick()
            except sqlite3.Error:
                pass
            self.__stop.wait(1)

    def _wait_child(self, proc):
        while True:
            try:
                code = proc.wait()
                if type(code) is int:
                    with self.__lock:
                        self.__exit = code
                    return
            except BaseException:
                pass
            with self.__lock:
                self.__uncertain = True
                self.__receipt = "unknown"
            Event().wait(.05)

    def _transfer(self, cap):
        with self.__lock:
            if self.__closing:
                return False
        info = os.fstat(cap)
        parent, child = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        proc = None
        try:
            proc = subprocess.Popen([sys.executable,"-IBS","-c",_CHILD,
                str(child.fileno()),str(info.st_dev),str(info.st_ino)],
                stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                env={"LC_ALL":"C"},close_fds=True,pass_fds=(child.fileno(),))
            with self.__lock:
                self.__children += 1
            child.close()
            parent.settimeout(5)
            _marker(parent,b"M")
            parent.setblocking(False)
            with self.__lock:
                if self.__closing:
                    return False
                if parent.sendmsg([b"D"],[(socket.SOL_SOCKET,socket.SCM_RIGHTS,
                                           array("i",[cap]))],socket.MSG_DONTWAIT)!=1:
                    raise AssertionError("fixture rights not delivered")
            parent.settimeout(5)
            _marker(parent,b"A")
            parent.setblocking(False)
            with self.__lock:
                if self.__closing:
                    return False
                if parent.send(_BODY,socket.MSG_DONTWAIT)!=len(_BODY):
                    raise AssertionError("fixture body not delivered")
            parent.settimeout(5)
            _marker(parent,b"B")
            self.__body.set()
            self.__release.wait()  # independent, fixed cooperative test rendezvous
            if parent.send(b"R")!=1:
                raise AssertionError("fixture release failed")
            return True
        finally:
            # Even a socket-close error must not escape the still-live child
            # and unwind the actual directory lease before verified exit.
            try:
                try:
                    parent.close()
                finally:
                    child.close()
            finally:
                if proc is not None:
                    self._wait_child(proc)

    def _archive_after_drain(self):
        completed = False
        # All other actual connections stay open, but no new calls, worker or
        # scheduler writes are admitted now. Demonstrate the real DB inode's
        # writer lock survives the leased child. No application row is written.
        self.__store._db.execute("BEGIN IMMEDIATE")
        try:
            with self.__pin.archive_anchor_lease() as (cap, _):
                completed = self._transfer(cap)
        except BaseException:
            with self.__lock:
                self.__uncertain = True
        finally:
            # Child wait/lease exit always precedes any SQLite/PIN close.
            self.__store._db.rollback()
        return completed and self.__exit==0

    def _closed_fact(self, name):
        with self.__lock:
            self.__closes.append(name)

    def _own(self):
        wb = pin = store = actions = scheduler = None
        completed = False
        try:
            # Real serve() startup order and actual separate service lease.
            wb = self.__wb = Workbench(self.__db, model=None, _defer_worker=True)
            pin = self.__pin = NativeWorkspacePin(self.__db)
            store = self.__store = AssistantStore(self.__db)
            actions = self.__actions = MarkdownActions(self.__db)
            self.__reminder = store.schedule("fixture due", "2001-01-01T00:00:00+00:00")["id"]
            self.__task = wb.new({"instruction":"inventory synthetic attachment", "expected":1})["batch_id"]
            wb.upload(self.__task,{"event_id":"fixture-attachment","filename":"fixture.txt",
                                   "data":base64.b64encode(b"fixed synthetic attachment\n").decode()})
            wb.start(self.__task)
            wb.worker.start()
            scheduler = Thread(target=self._scheduler, name="fixture-reminder-scheduler")
            scheduler.start()
            with self.__lock:
                self.__phase = "running"
            self.__ready.set()
            self.__request.wait()
            # No new user call can reserve after the transition to draining.
            # Existing ordinary calls may perform their actual one-shot DB
            # operation before releasing admission. Do not close behind them.
            self.__idle.wait()
            self.__stop.set()
            wb.stop.set(); wb.wake.set()
            self.__stop_requested.set()
            scheduler.join()
            wb.worker.join()
            with self.__lock:
                self.__quiesced = True
                execute = self.__archive and not self.__closing
                if execute:
                    self.__phase = "archive"
            if execute:
                completed = self._archive_after_drain()
        except BaseException as exc:
            with self.__lock:
                self.__fault = type(exc).__name__
                self.__uncertain = True
        finally:
            # Even an exceptional coordinator unwind cannot skip the admission
            # fence or close a connection still held by a fixture caller.
            with self.__lock:
                if self.__phase in ("starting","running"):
                    self.__phase = "draining"
            self.__ready.set()
            self.__idle.wait()
            # Also quiesce on partial startup. These are actual joins, not
            # an Event-set count or a guess that the background task stopped.
            self.__stop.set()
            if wb is not None:
                wb.stop.set(); wb.wake.set()
            if scheduler is not None and scheduler.ident is not None:
                scheduler.join()
            if wb is not None and wb.worker.ident is not None:
                wb.worker.join()
            try:
                # Same LIFO dependency order as real serve(), but do not
                # silently continue to close the Pin if an earlier DB close
                # failed. The separate service-lock is released *last* on
                # its creator thread, after all same-inode owners and Pin.
                if wb is not None:
                    wb._close_runtime(); self._closed_fact("workbench+inbox")
                if actions is not None:
                    actions.close(); self._closed_fact("markdown")
                if store is not None:
                    store.close(); self._closed_fact("store")
                if pin is not None:
                    pin.close(); self._closed_fact("pin")
                if wb is not None:
                    wb.owner.close(); self._closed_fact("service-lock")
            except BaseException as exc:
                with self.__lock:
                    self.__fault = type(exc).__name__
                    self.__uncertain = True
            with self.__lock:
                if self.__archive:
                    self.__receipt = "synthetic-exit" if completed and not self.__uncertain else "unknown"
                self.__phase = "error" if self.__fault else "closed"
                self.__finished.set()

    def fixture_stop_requested(self):
        return self.__stop_requested.wait(5)

    def fixture_body_received(self, seconds=5):
        return self.__body.wait(seconds)

    def fixture_release(self):
        self.__release.set()

    def receipt(self, seconds):
        with self.__lock:
            if not self.__archive:
                return "not-started"
        expired = not self.__finished.wait(seconds)
        with self.__lock:
            if expired:
                self.__uncertain = True
                self.__receipt = "unknown"
            return self.__receipt

    def wait_closed(self, seconds):
        return self.__finished.wait(seconds) and self.status()["phase"]=="closed"

    def cleanup(self):
        self.fixture_release()
        self.request_close()
        self.__coordinator.join(7)
        if self.__coordinator.is_alive() or not self.wait_closed(0):
            raise AssertionError("disposable service shutdown unverified")


@skipUnless(sys.platform=="linux" and hasattr(os,"geteuid") and os.geteuid()!=0,
            "real unprivileged Linux private service/child witness only")
class ServiceDrainControls(TestCase):
    def setUp(self):
        self.tmp=Path(self.enterContext(TemporaryDirectory(prefix="pa-service-drain-"))).resolve()
        self.db=self.tmp/"synthetic.sqlite"
        self.db.touch(mode=0o600)
        self.service_lock=Path(str(self.db)+".service-lock")
        self.model=self.enterContext(patch("server.ask_model",side_effect=AssertionError("no model")))
        self.connect=self.enterContext(patch("http.client.HTTPConnection.connect",side_effect=AssertionError("no network")))

    def fixture(self):
        o=_ServiceDrainFixture(self.db)
        self.addCleanup(o.cleanup)
        return o

    def probe(self, path, busy):
        result=subprocess.run([sys.executable,"-IBS","-c",_LOCK_PROBE,str(path)],
            stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
            env={"LC_ALL":"C"},cwd=self.tmp,close_fds=True,timeout=5)
        self.assertEqual(result.returncode,0 if busy else 3)

    def prompt(self, call, expected):
        results=[]
        thread=Thread(target=lambda:results.append(call()))
        thread.start(); thread.join(2)
        self.assertFalse(thread.is_alive(),"fenced service call blocked behind draining owner")
        self.assertEqual(results,[expected])

    def fenced(self, o):
        for fn in (o.preview,o.schedule,o.new_task,o.current,o.receipts):
            self.prompt(fn,"fenced")
        self.prompt(o.request_archive,False)

    def snapshot(self, outcome, *, previews, reminder_fired=True):
        with closing(sqlite3.connect(self.db,timeout=0)) as db:
            rows=db.execute("SELECT outcome,result,error FROM workbench_tasks").fetchall()
            self.assertEqual(len(rows),1)
            state,result,error=rows[0]
            self.assertEqual(state,outcome)
            if outcome=="complete":
                self.assertIsNone(error)
                verified=json.loads(result)
                self.assertEqual(verified["mode"],"offline")
                self.assertEqual([f["filename"] for f in verified["files"]],["fixture.txt"])
                self.assertIn("fixed synthetic attachment",verified["text"])
            else:
                self.assertIsNone(result)
                self.assertEqual(error,None if outcome=="running" else "上次服务中断，未自动重试；请新建任务。")
            self.assertEqual(db.execute("SELECT outcome FROM assistant_task_alerts").fetchall(),
                             [] if outcome=="running" else [(outcome,)])
            self.assertEqual(db.execute("SELECT state FROM assistant_reminders").fetchall(),
                             [("fired" if reminder_fired else "scheduled",)])
            self.assertEqual(db.execute("SELECT count(*) FROM assistant_alerts").fetchone()[0],int(reminder_fired))
            self.assertEqual(db.execute("SELECT state FROM local_markdown_actions").fetchall(),[("pending",)]*previews)
            self.assertEqual(db.execute("SELECT count(*) FROM assistant_turn_operations").fetchone()[0],0)
        self.model.assert_not_called(); self.connect.assert_not_called()
        self.assertEqual(set(self.tmp.iterdir()),{self.db,self.service_lock})

    def test_real_active_call_worker_and_tick_drain_before_rights_and_ordered_close(self):
        tick_enter,tick_release=Event(),Event()
        work_enter,work_release=Event(),Event()
        preview_enter,preview_release=Event(),Event()
        completed=[]; close_order=[]; creator=[]
        original_init=Workbench.__init__
        original_work=Workbench._process
        original_tick=AssistantStore.tick
        original_preview=MarkdownActions.propose
        original_wclose=Workbench._close_runtime
        original_aclose=MarkdownActions.close
        original_sclose=AssistantStore.close
        original_pclose=NativeWorkspacePin.close
        def created(obj,*a,**kw):
            original_init(obj,*a,**kw)
            creator.append(get_ident())
        def process(obj,*a):
            work_enter.set()
            if not work_release.wait(5):
                raise AssertionError("worker release missing")
            result=original_work(obj,*a)
            completed.append(("work",result[0]["mode"]))
            return result
        def tick(obj,*a):
            tick_enter.set()
            if not tick_release.wait(5):
                raise AssertionError("scheduler release missing")
            result=original_tick(obj,*a)
            completed.append(("tick",len(result)))
            return result
        def preview(obj,*a):
            preview_enter.set()
            if not preview_release.wait(5):
                raise AssertionError("preview release missing")
            result=original_preview(obj,*a)
            completed.append(("preview",result["state"]))
            return result
        def close_wrapper(name, method):
            def closed(obj):
                self.probe(self.service_lock,True)
                self.assertEqual(get_ident(),creator[0])
                close_order.append(name)
                return method(obj)
            return closed
        with patch.object(Workbench,"__init__",created), \
             patch.object(Workbench,"_process",process), \
             patch.object(AssistantStore,"tick",tick), \
             patch.object(MarkdownActions,"propose",preview), \
             patch.object(Workbench,"_close_runtime",close_wrapper("workbench+inbox",original_wclose)), \
             patch.object(MarkdownActions,"close",close_wrapper("markdown",original_aclose)), \
             patch.object(AssistantStore,"close",close_wrapper("store",original_sclose)), \
             patch.object(NativeWorkspacePin,"close",close_wrapper("pin",original_pclose)):
            o=self.fixture()
            caller=None
            try:
                self.assertTrue(work_enter.wait(3) and tick_enter.wait(3))
                answer=[]
                caller=Thread(target=lambda:answer.append(o.preview()))
                caller.start()
                self.assertTrue(preview_enter.wait(3))
                self.assertTrue(o.request_archive())
                self.assertEqual(o.status()["active"],1)
                self.fenced(o)
                self.assertFalse(o.fixture_body_received(.05))
                self.assertEqual(o.status()["children"],0)
                self.probe(self.service_lock,True)
                # Ordinary caller must really finish; neither stop flags nor
                # background ownership may be treated as a fake acknowledgement.
                preview_release.set(); caller.join(3)
                self.assertFalse(caller.is_alive())
                self.assertEqual(len(answer),1)
                self.assertEqual(answer[0]["state"],"pending")
                self.assertTrue(o.fixture_stop_requested())
                tick_release.set()
                self.assertFalse(o.fixture_body_received(.05))
                self.assertEqual(o.status()["phase"],"draining")
                self.assertFalse(o.status()["quiesced"])
                self.assertEqual(close_order,[])
                work_release.set()
                self.assertTrue(o.fixture_body_received())
                self.assertCountEqual(completed,[('preview','pending'),('tick',1),('work','offline')])
                self.assertEqual(o.status()["phase"],"archive")
                self.assertTrue(o.status()["quiesced"])
                self.assertEqual(o.status()["children"],1)
                self.assertIsNone(o.status()["exit"])
                self.assertEqual(o.receipt(.05),"unknown")
                self.prompt(o.request_close,"pending-close")
                self.fenced(o)
                self.assertFalse(o.wait_closed(.05))
                self.probe(self.db,True)
                self.probe(self.service_lock,True)
                self.assertEqual(close_order,[])
                o.fixture_release()
                self.assertEqual(o.receipt(5),"unknown")
                self.assertTrue(o.wait_closed(5))
                self.assertEqual(o.status()["exit"],0)
                self.assertEqual(o.status()["closes"],("workbench+inbox","markdown","store","pin","service-lock"))
                self.assertEqual(close_order,["workbench+inbox","markdown","store","pin"])
                self.probe(self.db,False)
                self.probe(self.service_lock,False)
                self.fenced(o)
            finally:
                preview_release.set(); tick_release.set(); work_release.set(); o.fixture_release()
                if caller is not None:
                    caller.join(5)
                o.cleanup()
        # Stopping worker is quiescence, not a fake successful task drain.
        # Existing Workbench policy leaves a running row honestly unsettled.
        self.snapshot("running",previews=1)
        with closing(Workbench(self.db,model=None,_defer_worker=True)):
            pass  # Ordinary restart recovers it as interrupted, no auto replay.
        self.snapshot("failed",previews=1)

    def test_close_during_actual_drain_cancels_unstarted_child(self):
        work_enter,work_release=Event(),Event()
        original_work=Workbench._process
        def process(obj,*a):
            work_enter.set()
            if not work_release.wait(5):
                raise AssertionError("worker release missing")
            return original_work(obj,*a)
        with patch.object(Workbench,"_process",process):
            o=self.fixture()
            try:
                self.assertTrue(work_enter.wait(3))
                self.assertTrue(o.request_archive())
                self.assertTrue(o.fixture_stop_requested())
                self.prompt(o.request_close,"pending-close")
                self.assertEqual(o.receipt(.05),"unknown")
                self.assertFalse(o.wait_closed(.05))
                self.assertEqual(o.status()["children"],0)
                self.probe(self.service_lock,True)
                self.fenced(o)
                work_release.set()
                self.assertTrue(o.wait_closed(5))
                self.assertEqual(o.receipt(0),"unknown")
                self.assertEqual(o.status()["children"],0)
                self.assertIsNone(o.status()["exit"])
                self.probe(self.service_lock,False)
            finally:
                work_release.set(); o.cleanup()
        with closing(sqlite3.connect(self.db,timeout=0)) as db:
            reminder=db.execute("SELECT state FROM assistant_reminders").fetchall()
        self.assertIn(reminder,([("scheduled",)],[("fired",)]))
        self.snapshot("running",previews=0,reminder_fired=reminder==[("fired",)])

    def test_quiescent_completion_keeps_existing_real_receipts_and_never_restarts(self):
        o=self.fixture()
        self.assertEqual(o.preview()["state"],"pending")
        deadline=monotonic()+5
        while monotonic()<deadline:
            task,reminder=o.receipts()
            if task["state"]=="complete" and reminder["state"]=="fired":
                break
            Event().wait(.02)
        else:
            self.fail("actual worker and scheduler receipts not complete")
        self.assertTrue(o.request_archive())
        self.assertTrue(o.fixture_body_received())
        self.probe(self.service_lock,True)
        self.fenced(o)
        o.fixture_release()
        self.assertEqual(o.receipt(5),"synthetic-exit")
        self.assertTrue(o.wait_closed(5))
        self.assertEqual(o.status()["children"],1)
        self.assertEqual(o.status()["exit"],0)
        self.probe(self.service_lock,False)
        self.fenced(o)
        self.snapshot("complete",previews=1)


if __name__=="__main__":
    import unittest
    unittest.main()

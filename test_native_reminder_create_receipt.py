"""Synthetic ordinary reminder creation, exact read and real cold-start delivery."""
from contextlib import closing, ExitStack
from datetime import datetime, timedelta, timezone
import gc
from http.client import HTTPConnection
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic, sleep
import tkinter as tk
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import assistant_desktop as desktop
from assistant_store import AssistantStore, utc
from test_proposal_http import local_app, request
from test_task_alerts import running_service
from test_web_review_create_receipts_http import _lost_post

ROUTE = desktop.BASE + "/reminders"
TEXT = "合成提醒：下次检查样例，勿重复。"


class ReminderDurability(unittest.TestCase):
    def test_exact_store_read_does_not_tick_and_replay_never_revives_cancelled(self):
        with TemporaryDirectory() as tmp:
            with closing(AssistantStore(Path(tmp)/"fixture.sqlite")) as s:
                payload = {"text":TEXT, "due_at":"2020-01-01T00:00:00+00:00", "request_id":"c"*32}
                one = s.schedule(**payload)
                self.assertEqual(s.reminder_receipt(payload["request_id"]),one)
                self.assertEqual(s.alerts(),[])
                s.cancel_reminder(one["id"])
                end = s.reminder_receipt(one["id"])
                self.assertEqual(end["state"],"cancelled")
                self.assertEqual(s.schedule(**payload),end)
                self.assertEqual(s.tick("2021-01-01T00:00:00Z"),[])
                self.assertEqual(s.alerts(),[])
                self.assertEqual(len(s.reminders()),1)
                for changed in ({"text":"different"},{"due_at":"2021-01-01T00:00:00Z"}):
                    with self.assertRaises(ValueError):
                        s.schedule(**{**payload,**changed})
                for invalid in (None,"C"*32,"a"*31,123):
                    with self.assertRaises(ValueError):
                        s.schedule(**{**payload,"request_id":invalid})
                # Deliberately independent legacy caller remains independent.
                self.assertNotEqual(s.schedule(TEXT,payload["due_at"])["id"],one["id"])

    def call(self, port,path,body=None,status=200):
        code,row = request(port,path,body)
        self.assertEqual(code,status,row)
        return row

    def raw_call(self,port,path,body,headers,*,status):
        with closing(HTTPConnection("127.0.0.1",port,timeout=6)) as conn:
            conn.request("GET" if body is None else "POST",path,body,
                         {"Content-Type":"application/json",**headers})
            reply=conn.getresponse()
            self.assertEqual(reply.status,status)
            self.assertEqual(reply.getheader("Cache-Control"),"no-store")
            return json.loads(reply.read())

    def test_real_background_delivery_after_lost_creation_cold_restart_and_lost_read_receipt(self):
        with TemporaryDirectory() as tmp:
            db = Path(tmp).resolve() / "fixture.sqlite"
            exact = ROUTE + "/" + "a1"*16
            def private_alert_rows():
                with closing(sqlite3.connect(db.as_uri()+"?mode=ro",uri=True)) as ro:
                    return ro.execute("SELECT id,reminder_id,text,state FROM assistant_alerts").fetchall()
            with local_app(db) as port:
                due = datetime.now(timezone.utc)+timedelta(seconds=8)
                plan = {"text":TEXT, "due_at":utc(due), "request_id":"a1"*16}
                raw=json.dumps(plan)
                same={"Sec-Fetch-Site":"same-origin","Origin":f"http://127.0.0.1:{port}"}
                for key,value in (("request_id","b2"*16),("text","other"),("due_at",utc(due+timedelta(minutes=1)))):
                    ambiguous=raw[:-1]+","+json.dumps(key)+":"+json.dumps(value)+"}"
                    self.raw_call(port,ROUTE,ambiguous,same,status=400)
                for site in ("same-site","none","cross-site"):
                    self.raw_call(port,ROUTE,raw,{**same,"Sec-Fetch-Site":site},status=403)
                self.raw_call(port,ROUTE,raw,{"Sec-Fetch-Site":"same-origin"},status=403)
                self.assertEqual(self.call(port,desktop.BASE)["reminders"],[])
                # Real upstream create completed, its initiating HTTP client
                # received no bytes. No exact/root GET before shutdown.
                _lost_post(port, ROUTE, plan)
                self.assertEqual(private_alert_rows(),[])
            # Due time passes while the ordinary service is stopped.
            self.assertEqual(private_alert_rows(),[])
            sleep(max(0,(due-datetime.now(timezone.utc)).total_seconds())+.05)
            with local_app(db) as port:
                cutoff = monotonic()+5
                notices = []
                while monotonic()<cutoff:
                    notices = private_alert_rows()
                    if notices:
                        break
                    sleep(.03)
                self.assertEqual(len(notices),1,"background scheduler did not deliver after cold restart")
                nid, rid, rendered, state = notices[0]
                self.assertEqual((rid,rendered,state),(plan["request_id"],TEXT,"unread"))
                fired = self.call(port,exact)
                self.assertEqual(fired["state"],"fired")
                self.assertEqual(self.call(port,ROUTE,plan),fired)
                self.call(port,ROUTE,{**plan,"text":"other"},status=400)
                self.call(port,ROUTE,{**plan,"due_at":utc(due+timedelta(minutes=1))},status=400)
                self.call(port,desktop.BASE+"/drafts/"+rid,status=400)
                self.call(port,exact,plan,status=400)
                self.assertEqual(request(port,exact,origin="https://other.invalid")[0],403)
                for site in ("same-site","none","cross-site"):
                    self.assertNotIn("text",self.raw_call(port,exact,None,{"Sec-Fetch-Site":site},status=403))
                self.assertEqual(len(self.call(port,desktop.BASE)["reminders"]),1)
                # The alert dismissal also really commits but its response
                # disappears; restart must never resurrect it or fire again.
                _lost_post(port,desktop.BASE+"/alerts",{"id":nid,"dismiss":True})
            with local_app(db) as port:
                self.assertEqual(self.call(port,exact),fired)
                self.assertEqual(self.call(port,ROUTE,plan),fired)
                self.assertEqual(self.call(port,desktop.BASE)["alerts"],[])
                self.assertEqual(private_alert_rows(),[(nid,rid,TEXT,"dismissed")])


class LostCreate(desktop.AssistantAPI):
    def __init__(self, port):
        super().__init__(port)
        self.creates,self.reads = [],[]
        self.bad_read = True
        self.lose_create = True
        self.bad_overview = None

    def request(self,path,data=None):
        if path==ROUTE and isinstance(data,dict) and "text" in data:
            self.creates.append(data.copy())
            reply = super().request(path,data)
            if self.lose_create:
                raise desktop.ClientError("合成创建回执断线")
            return reply
        if path.startswith(ROUTE+"/") and data is None:
            self.reads.append(path)
            row = super().request(path,data)
            if self.bad_read:
                return {**row,"text":"错误的同类回执"}
            return row
        result = super().request(path,data)
        if path == desktop.BASE and data is None and self.bad_overview is not None and self.creates:
            ident = self.creates[0]["request_id"]
            if self.bad_overview == "missing":
                result["reminders"] = [r for r in result["reminders"] if r["id"] != ident]
            else:
                result["reminders"] = [{**r, **self.bad_overview} if r["id"] == ident else r
                                       for r in result["reminders"]]
        return result


class NativeReminderCreate(unittest.TestCase):
    def setUp(self):
        try:
            self.root=tk.Tk()
        except tk.TclError:
            self.skipTest("a native Tk display is required")
        resources=self.enterContext(ExitStack())
        self.workers=[]
        self.app=None
        self.addCleanup(self.clean)
        def thread(*args,**kwargs):
            t=Thread(*args,**kwargs); self.workers.append(t); return t
        resources.enter_context(patch.object(desktop,"threading",SimpleNamespace(Thread=thread)))
        self.db=Path(resources.enter_context(TemporaryDirectory())).resolve()/"fixture.sqlite"
        self.port=resources.enter_context(running_service(self.db))
        self.api=LostCreate(self.port)
        self.local=desktop.AssistantAPI(self.port)
        self.app=desktop.AssistantWindow(self.root,self.api)
        self.root.geometry("960x660")
        self.pump()
        self.epoch=self.app.snapshot["memory_create_epoch"]
        self.frame=self.app.panels["reminders"][0]
        self.app.tabs.select(self.frame); self.root.update()

    def clean(self):
        try:
            for item in self.root.tk.splitlist(self.root.tk.call("after","info")):
                self.root.after_cancel(item)
            for t in self.workers:
                t.join(5)
            self.assertFalse(any(t.is_alive() for t in self.workers))
        finally:
            self.root.destroy()
            self.root=self.app=None
            gc.collect()

    def pump(self):
        until=monotonic()+5
        while monotonic()<until:
            self.root.update()
            if not self.app.active:
                return
            sleep(.005)
        self.fail("native reminder receipt was not rendered")

    def button(self, name):
        w,=[w for frame in self.frame.winfo_children() for w in frame.winfo_children()
            if w.winfo_class()=="TButton" and w.cget("text")==name]
        return w

    def review(self,record,choice):
        deadline=monotonic()+4
        errors,clicked=[],[]
        timer=None
        def descendants(w):
            for c in w.winfo_children():
                yield c
                yield from descendants(c)
        def drive():
            nonlocal timer
            timer=None
            dialogs=[w for w in self.root.winfo_children() if isinstance(w,tk.Toplevel)]
            dlg=next((w for w in dialogs if w.title()=="未确认的提醒"),None)
            if dlg is None or not dlg.winfo_viewable():
                if monotonic()<deadline:
                    timer=self.root.after(15,drive)
                    return
                errors.append(AssertionError("actual recovery dialog did not appear"))
                for w in dialogs:
                    w.destroy()
                return
            try:
                widgets=list(descendants(dlg))
                labels="\n".join(w.cget("text") for w in widgets if w.winfo_class()=="TLabel")
                self.assertIn(record["id"],labels)
                self.assertIn(record["due_at"],labels)
                box,=[w for w in widgets if w.winfo_class()=="Text"]
                self.assertEqual(box.get("1.0","end-1c"),TEXT)
                self.assertEqual(box.cget("state"),"disabled")
                button,=[w for w in widgets if w.winfo_class()=="TButton" and w.cget("text")==choice]
                clicked.append(choice); button.invoke()
            except BaseException as exc:
                errors.append(exc); dlg.destroy()
        timer=self.root.after(15,drive)
        try:
            self.button("查看并核对提醒…").invoke()
        finally:
            if timer is not None:
                self.root.after_cancel(timer)
        if errors:
            raise errors[0]
        self.assertEqual(clicked,[choice]); self.pump()

    def test_matching_create_receipt_renders_one_pending_plan_without_recovery(self):
        self.api.lose_create = False
        when=(datetime.now()+timedelta(hours=1)).strftime("%Y-%m-%d %H:%M")
        with patch.object(self.app,"prompt_text",return_value=TEXT),patch.object(self.app,"prompt_reminder_time",return_value=when):
            self.button("新建提醒").invoke()
        self.pump()
        row,=self.local.request(desktop.BASE)["reminders"]
        self.assertEqual(self.app.snapshot["reminders"],[row])
        self.assertEqual(self.api.creates,[{"request_id":row["id"],"text":TEXT,"due_at":row["due_at"],"epoch":self.epoch}])
        self.assertEqual(self.api.reads,[])
        self.assertTrue(self.button("新建提醒").instate(["!disabled"]))
        self.assertTrue(self.button("撤回所选").instate(["!disabled"]))

    def test_actual_tk_lost_create_never_prompts_second_create_and_manual_exact_checks_terminal(self):
        when=(datetime.now()+timedelta(hours=1)).strftime("%Y-%m-%d %H:%M")
        with patch.object(self.app,"prompt_text",return_value=TEXT),patch.object(self.app,"prompt_reminder_time",return_value=when):
            self.button("新建提醒").invoke()
        self.pump()
        record,=self.local.request(desktop.BASE)["reminders"]
        self.assertRegex(record["id"],r"^[0-9a-f]{32}$")
        self.assertEqual(self.api.creates,[{"request_id":record["id"],"text":TEXT,"due_at":record["due_at"],"epoch":self.epoch}])
        self.assertEqual(self.app.snapshot["reminders"],[])
        self.assertEqual(self.api.reads,[])
        self.review(record,"关闭")
        self.assertEqual(self.api.reads,[])
        self.review(record,"仅核对保存状态")
        self.assertEqual(self.api.reads,[ROUTE+"/"+record["id"]+"/epoch/"+self.epoch])
        self.assertEqual(self.app.snapshot["reminders"],[])
        self.assertEqual(len(self.local.request(desktop.BASE)["reminders"]),1)
        self.local.request(ROUTE,{"id":record["id"],"cancel":True})
        self.api.bad_read=False
        self.api.bad_overview={"state":"scheduled","cancelled_at":None}
        self.review(record,"仅核对保存状态")
        self.assertEqual(self.api.reads,[ROUTE+"/"+record["id"]+"/epoch/"+self.epoch]*2)
        current,=self.app.snapshot["reminders"]
        self.assertEqual(current["state"],"cancelled")
        self.assertEqual(current["id"],record["id"])
        self.assertTrue(self.button("撤回所选").instate(["disabled"]))
        # Even a list response started after the exact read may be
        # incomplete or contradictory. It cannot undo a terminal receipt.
        for conflict in ("missing",{"text":"wrong"},{"due_at":"2040-01-01T00:00:00.000000+00:00"},
                         {"created_at":"2040-01-01T00:00:00.000000+00:00"}):
            self.api.bad_overview=conflict
            self.app.refresh(); self.pump()
            self.assertEqual(self.app.snapshot["reminders"],[current])
            self.assertTrue(self.button("撤回所选").instate(["disabled"]))
        self.api.bad_overview=None
        self.app.refresh(); self.pump()
        self.assertEqual(self.app.snapshot["reminders"],[current])
        self.assertNotIn(current["id"],self.app._confirmed_reminder_creates)
        self.assertIsNotNone(self.button("新建提醒"))
        self.assertEqual(len(self.api.creates),1)
        self.assertEqual(self.local.request(desktop.BASE)["alerts"],[])

    def _late_receipt_after_terminal_overview(self, *, late_read):
        # A second local client or a due tick can change a reminder while the
        # first window is still waiting for its creation POST / recovery GET.
        captured, release = Event(), Event()
        original = self.api.request
        exact_prefix = ROUTE + "/"
        receipts = []
        block_overview = False
        self.api.lose_create = late_read
        self.api.bad_read = False

        def wire(path, data=None):
            if block_overview and path == desktop.BASE and data is None:
                raise desktop.ClientError("合成：后续概览暂不可读")
            reply = original(path, data)
            if not captured.is_set() and ((late_read and path.startswith(exact_prefix) and data is None)
                                       or (not late_read and path == ROUTE and data and "text" in data)):
                receipts.append(reply)
                captured.set()
                if not release.wait(5):
                    raise AssertionError("fixture did not release the actual receipt")
            return reply

        def wait_until(check):
            deadline = monotonic() + 5
            while monotonic() < deadline:
                self.root.update()
                if check():
                    return
                sleep(.005)
            self.fail("native reminder observation did not arrive")

        with patch.object(self.api, "request", side_effect=wire):
            try:
                with patch.object(self.app, "prompt_text", return_value=TEXT), patch.object(
                        self.app, "prompt_reminder_time", return_value="2099-07-09 10:00"):
                    self.button("新建提醒").invoke()
                if late_read:
                    self.pump()
                    with patch.object(self.app, "_review_pending_reminder", return_value="check"):
                        self.button("查看并核对提醒…").invoke()
                wait_until(captured.is_set)
                initial, = receipts
                rid = initial["id"]
                self.assertEqual(initial["state"], "scheduled")
                if late_read:
                    with closing(AssistantStore(self.db)) as store:
                        store.tick("2100-01-01T00:00:00Z")
                else:
                    self.local.request(ROUTE, {"id": rid, "cancel": True})
                decoy_id = self.local.request(ROUTE, {"text": TEXT, "due_at": initial["due_at"]})["id"]
                decoy = self.local.request(exact_prefix + decoy_id)
                exact = self.local.request(exact_prefix + rid)
                self.assertEqual(exact["state"], "fired" if late_read else "cancelled")
                self.app.refresh()
                wait_until(lambda: self.app.snapshot["reminders"] == [decoy])
                if late_read:
                    self.assertEqual([r["reminder_id"] for r in self.app.snapshot["alerts"]], [rid])
                block_overview = True
            finally:
                release.set()
            self.pump()
            # An observed terminal state is not itself an exact receipt.
            # Neither a poll nor a stale reply can add the old actionable row.
            self.assertEqual(self.app.snapshot["reminders"], [decoy])
            self.assertIsNotNone(self.app._pending_reminder_create)
            self.assertIn("核对", self.app.status.get())
            self.review(initial, "仅核对保存状态")
            self.assertIsNone(self.app._pending_reminder_create)
            self.assertEqual({r["id"]: r for r in self.app.snapshot["reminders"]},
                             {rid: exact, decoy["id"]: decoy})
            self.assertEqual(len(self.api.creates), 1)
            self.assertEqual(self.api.reads, [exact_prefix + rid + "/epoch/" + self.epoch] *
                             (1 + int(late_read)))
            if late_read:
                self.assertEqual([r["reminder_id"] for r in self.app.snapshot["alerts"]], [rid])

    def test_late_create_receipt_cannot_offer_a_cancelled_reminder_as_scheduled(self):
        self._late_receipt_after_terminal_overview(late_read=False)

    def test_late_exact_read_cannot_offer_a_fired_reminder_as_scheduled(self):
        self._late_receipt_after_terminal_overview(late_read=True)

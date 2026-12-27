"""Ordinary native one-time reminder creation is bound to its original service."""
from datetime import datetime
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI, BASE, local_to_utc
from desktop import ClientError
from evidence.desktop import test_ordinary_memory_native as native
from test_task_alerts import running_httpd

ROUTE=BASE+"/reminders"
TEXT="两套合成工作区的提醒事项"
WHEN="2099-07-09 10:00"


def exercise(folder,mode):
    case=native.OrdinaryMemoryNative()
    olddir=folder/"original"
    newdir=folder/"replacement"
    olddir.mkdir(mode=0o700)
    newdir.mkdir(mode=0o700)
    real=AssistantAPI.request
    stage=0
    oldport=None
    oldepoch=None
    pending_id=None
    writes,reads,errors=[],[],[]
    due=datetime.fromisoformat(local_to_utc(WHEN)).isoformat(timespec="microseconds")

    held, release = Event(), Event()
    committed = False

    def request(api,path,data=None,**kw):
        nonlocal committed
        if path==ROUTE and data is not None:
            if mode=="create":
                api.port=newport
            writes.append((api.port,dict(data)))
            try:
                result=real(api,path,data,**kw)
            except ClientError:
                errors.append(path)
                raise
            committed=True
            if mode in ("read","local"):
                raise ClientError("合成：真实保存响应丢失")
            if mode=="late":
                held.set()
                case.assertTrue(release.wait(5),"replacement overview did not arrive")
            return result
        if path==BASE and data is None and mode=="cached" and committed and api.port==oldport:
            # The acknowledged old receipt is cached before its overview.
            # First overview after that receipt is from the replacement.
            api.port=newport
        if path.startswith(ROUTE+"/") and data is None:
            if mode=="read":
                api.port=newport
            reads.append((api.port,path))
            try:
                return real(api,path,data,**kw)
            except ClientError:
                errors.append(path)
                raise
        return real(api,path,data,**kw)

    def dialog_sequence(app):
        seen=[]
        stopped=False
        steps=(("新建提醒",TEXT),("提醒时间",WHEN))
        def fill():
            if stopped or len(seen)==len(steps):
                return
            title,value=steps[len(seen)]
            dialog=next((w for w in app.root.winfo_children()
                         if w.winfo_class()=="Toplevel" and w.title()==title),None)
            if dialog is None:
                app.root.after(15,fill)
                return
            seen.append(title)
            dialog.entry.delete(0,"end")
            dialog.entry.insert(0,value)
            app.root.after(15,fill)
            dialog.ok()
        alarm=app.root.after(3000,lambda:[w.destroy() for w in app.root.winfo_children()
                                         if w.winfo_class()=="Toplevel" and w.title() in {s[0] for s in steps}])
        try:
            app.root.after(15,fill)
            case.click(app.panels["reminders"][0],"新建提醒")
        finally:
            stopped=True
            app.root.after_cancel(alarm)
        case.assertEqual(seen,[s[0] for s in steps])

    def review(app, choice):
        seen=[]
        stopped=False
        def descendants(w):
            for child in w.winfo_children():
                yield child
                yield from descendants(child)
        def choose():
            if stopped:
                return
            dialog=next((w for w in app.root.winfo_children()
                         if w.winfo_class()=="Toplevel" and w.title()=="未确认的提醒"),None)
            if dialog is None:
                app.root.after(15,choose)
                return
            body,=[w for w in descendants(dialog) if w.winfo_class()=="Text"]
            seen.append(body.get("1.0","end-1c"))
            button,=[w for w in descendants(dialog) if w.winfo_class()=="TButton" and w.cget("text")==choice]
            button.invoke()
        alarm=app.root.after(3000,lambda:[w.destroy() for w in app.root.winfo_children()
                                         if w.winfo_class()=="Toplevel" and w.title()=="未确认的提醒"])
        try:
            app.root.after(15,choose)
            case.click(app.panels["reminders"][0],"查看并核对提醒…")
        finally:
            stopped=True
            app.root.after_cancel(alarm)
        case.assertEqual(seen,[TEXT])

    with running_httpd(newdir/"replacement.sqlite") as target:
        newport=target.server_port
        newapi=AssistantAPI(newport)
        newepoch=real(newapi,BASE)["memory_create_epoch"]
        real(newapi,ROUTE,{"text":"替换工作区已有提醒","due_at":due})
        sibling,=real(newapi,BASE)["reminders"]
        def drive(app):
            nonlocal stage,oldport,oldepoch,pending_id
            if not app.snapshot or (app.active and not (mode=="late" and stage in (1,2))):
                return False
            if stage==0:
                oldport=app.api.port
                oldepoch=app.snapshot["memory_create_epoch"]
                case.assertNotEqual(oldepoch,newepoch)
                app.tabs.select(app.panels["reminders"][0])
                dialog_sequence(app)
            elif stage==1:
                oldapi=AssistantAPI(oldport)
                if mode=="late" and not held.is_set():
                    return False
                oldstate,newstate=real(oldapi,BASE),real(newapi,BASE)
                if mode=="cached":
                    case.assertEqual(app.snapshot["memory_create_epoch"],newepoch)
                    case.assertEqual(app.snapshot["reminders"],[sibling],
                                     "old cached acknowledgement polluted a different workspace list")
                    case.assertEqual(newstate["reminders"],[sibling])
                    case.assertEqual(len(oldstate["reminders"]),1)
                    case.assertIn("本机提醒服务已变化",app.status.get())
                    case.assertEqual(len(writes),1)
                    case.assertIn("epoch",writes[0][1])
                    app.api.port=oldport
                    return True
                if mode=="create":
                    case.assertEqual(newstate["reminders"],[sibling],
                                     "old confirmed form created a reminder in the replacement workspace")
                    case.assertEqual(oldstate["reminders"],[])
                else:
                    case.assertEqual(len(oldstate["reminders"]),1)
                pending=app._pending_reminder_create
                case.assertIsNotNone(pending)
                pending_id=pending[0]
                case.assertEqual(pending[1:],(TEXT,due))
                expected={"request_id":pending_id,"text":TEXT,"due_at":due,"epoch":oldepoch}
                if mode in ("read","late"):
                    payload={k:v for k,v in expected.items() if k!="epoch"}
                    clone=real(newapi,ROUTE,payload)
                    case.assertEqual(clone["id"],pending_id)
                if mode=="late":
                    app.api.port=newport
                    app.refresh(explicit=True)
                else:
                    if mode!="read":
                        case.assertEqual(writes,[(newport if mode=="create" else oldport,expected)])
                    review(app,"仅核对保存状态")
                    stage=3
                    return False
            elif stage==2:
                if "snapshot" in app.active or app.snapshot["memory_create_epoch"]!=newepoch:
                    return False
                case.assertEqual(app.snapshot["reminders"],real(newapi,BASE)["reminders"],
                                 "an old pending pointer hid the new service's same-number row")
                release.set()
            else:
                oldstate,newstate=real(AssistantAPI(oldport),BASE),real(newapi,BASE)
                expected={"request_id":pending_id,"text":TEXT,"due_at":due,"epoch":oldepoch}
                if mode=="local":
                    case.assertIsNone(app._pending_reminder_create)
                    case.assertEqual(len(oldstate["reminders"]),1)
                    case.assertEqual(newstate["reminders"],[sibling])
                    case.assertEqual(reads,[(oldport,ROUTE+"/"+pending_id+"/epoch/"+oldepoch)])
                else:
                    case.assertIsNotNone(app._pending_reminder_create,
                                         "replacement receipt incorrectly settled old pending text")
                    case.assertEqual(app._pending_reminder_create[1:],(TEXT,due))
                    case.assertEqual(app._pending_reminder_scope[0],oldepoch)
                    case.assertEqual(reads,[(newport,ROUTE+"/"+pending_id+"/epoch/"+oldepoch)] if mode=="read" else [])
                    case.assertEqual(len(oldstate["reminders"]),0 if mode=="create" else 1)
                    case.assertEqual(len(newstate["reminders"]),1 if mode=="create" else 2)
                    expected_errors=([ROUTE] if mode=="create" else
                                     [ROUTE+"/"+pending_id+"/epoch/"+oldepoch] if mode=="read" else [])
                    case.assertEqual(errors,expected_errors)
                    case.assertEqual(app.snapshot["reminders"],newstate["reminders"])
                    case.assertIn("当前服务不能确认",app._reminder_create_notice.cget("text"))
                    review(app,"关闭")
                case.assertEqual(writes,[(newport if mode=="create" else oldport,expected)])
                app.api.port=oldport
                return True
            stage+=1
            return False
        with patch.object(AssistantAPI,"request",request),patch("server.ask_model",side_effect=AssertionError):
            try:
                case.run_app(olddir/"original.sqlite",drive)
            finally:
                release.set()


@unittest.skipUnless(sys.platform=="linux" and os.getenv("DISPLAY") and os.getenv("DOT_TEST_PARENT_NETNS"),
                     "private native display and both services on isolated loopback required")
class NativeReminderCreateEpoch(unittest.TestCase):
    def check(self,mode):
        with TemporaryDirectory() as folder:
            result=subprocess.run([sys.executable,"-B",__file__,"--fixture",folder,mode],
                                  capture_output=True,text=True,timeout=40)
            self.assertEqual(result.returncode,0,result.stdout+result.stderr[-3500:])

    def test_confirmed_old_form_never_creates_in_unobserved_replacement(self):
        self.check("create")
    def test_replacement_same_id_receipt_cannot_settle_original_pending_text(self):
        self.check("read")
    def test_same_service_exact_read_recovers_once_without_replay(self):
        self.check("local")
    def test_late_old_receipt_cannot_hide_or_settle_replacement_same_number(self):
        self.check("late")
    def test_confirmed_old_receipt_cache_does_not_pollute_replacement(self):
        self.check("cached")


if __name__=="__main__":
    if len(sys.argv)==4 and sys.argv[1]=="--fixture":
        from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
        loopback_only_linux()
        exercise(Path(sys.argv[2]),sys.argv[3])
    else:
        unittest.main()

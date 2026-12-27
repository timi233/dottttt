"""An ordinary native follow-up confirmation is bound to its actual local service."""
from datetime import datetime
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI, BASE, local_to_utc
from desktop import ClientError
from evidence.desktop import test_ordinary_memory_native as native
from test_task_alerts import running_httpd

ROUTE=BASE+"/followups"
TEXT="两套合成工作区的跟进事项"
STEP="先核对原项目清单"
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

    def request(api,path,data=None,**kw):
        if path==ROUTE and data is not None:
            if mode=="create":
                # The server is replaced after the three explicit dialogs
                # but before the genuine request; no new overview arrives.
                api.port=newport
            writes.append((api.port,dict(data)))
            try:
                result=real(api,path,data,**kw)
            except ClientError:
                errors.append(path)
                raise
            if mode in ("read","local"):
                # A real committed write with a lost response.
                raise ClientError("合成：真实保存响应丢失")
            return result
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
        steps=(("新建跟进",TEXT),("下一步",STEP),("提醒时间",WHEN))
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
            case.click(app.panels["followups"][0],"新建跟进")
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
                         if w.winfo_class()=="Toplevel" and w.title()=="未确认的跟进"),None)
            if dialog is None:
                app.root.after(15,choose)
                return
            body,=[w for w in descendants(dialog) if w.winfo_class()=="Text"]
            seen.append(body.get("1.0","end-1c"))
            button,=[w for w in descendants(dialog) if w.winfo_class()=="TButton" and w.cget("text")==choice]
            button.invoke()
        alarm=app.root.after(3000,lambda:[w.destroy() for w in app.root.winfo_children()
                                         if w.winfo_class()=="Toplevel" and w.title()=="未确认的跟进"])
        try:
            app.root.after(15,choose)
            case.click(app.panels["followups"][0],"查看并核对跟进…")
        finally:
            stopped=True
            app.root.after_cancel(alarm)
        case.assertEqual(seen,["跟进：\n"+TEXT+"\n\n下一步：\n"+STEP])

    with running_httpd(newdir/"replacement.sqlite") as target:
        newport=target.server_port
        newapi=AssistantAPI(newport)
        newepoch=real(newapi,BASE)["memory_create_epoch"]
        sibling=real(newapi,ROUTE,{"text":"替换工作区已有跟进","next_step":"不要改变"})
        def drive(app):
            nonlocal stage,oldport,oldepoch,pending_id
            if not app.snapshot or app.active:
                return False
            if stage==0:
                oldport=app.api.port
                oldepoch=app.snapshot["memory_create_epoch"]
                case.assertNotEqual(oldepoch,newepoch)
                app.tabs.select(app.panels["followups"][0])
                dialog_sequence(app)
            elif stage==1:
                oldapi=AssistantAPI(oldport)
                oldstate,newstate=real(oldapi,BASE),real(newapi,BASE)
                if mode=="create":
                    # A baseline wrongly creates this request in the other
                    # physical DB. Check durable state before wire shape.
                    case.assertEqual(newstate["followups"],[sibling],
                                     "old confirmed form created a follow-up in the replacement workspace")
                    case.assertEqual(newstate["reminders"],[])
                    case.assertEqual(oldstate["followups"],[])
                    case.assertEqual(oldstate["reminders"],[])
                else:
                    case.assertEqual(len(oldstate["followups"]),1)
                    case.assertEqual(len(oldstate["reminders"]),1)
                pending=app._pending_followup_create
                case.assertIsNotNone(pending)
                pending_id=pending[0]
                case.assertEqual(pending[1:],(TEXT,STEP,due))
                expected={"request_id":pending_id,"text":TEXT,"next_step":STEP,"due_at":due,"epoch":oldepoch}
                # For the baseline wrong-read case, prove wrong receipt
                # settling independently of payload shape at the final stage.
                if mode!="read":
                    case.assertEqual(writes,[(newport if mode=="create" else oldport,expected)])
                if mode=="read":
                    # A real same-ID/text/time record already exists in the
                    # replacement. It is not the old service's receipt.
                    payload={k:v for k,v in expected.items() if k!="epoch"}
                    clone=real(newapi,ROUTE,payload)
                    case.assertEqual(clone["followup"]["id"],pending_id)
                review(app,"仅核对保存状态")
            else:
                oldstate,newstate=real(AssistantAPI(oldport),BASE),real(newapi,BASE)
                original_payload={"request_id":pending_id,"text":TEXT,"next_step":STEP,"due_at":due,"epoch":oldepoch}
                case.assertEqual(writes,[(newport if mode=="create" else oldport,original_payload)])
                if mode=="local":
                    case.assertIsNone(app._pending_followup_create)
                    case.assertEqual(len(oldstate["followups"]),1)
                    case.assertEqual(len(oldstate["reminders"]),1)
                    case.assertEqual(newstate["followups"],[sibling])
                    case.assertEqual(reads,[(oldport,ROUTE+"/"+pending_id+"/epoch/"+oldepoch)])
                else:
                    case.assertIsNotNone(app._pending_followup_create,
                                         "replacement receipt incorrectly settled old pending text")
                    case.assertEqual(app._pending_followup_create[1:],(TEXT,STEP,due))
                    case.assertEqual(app._pending_followup_scope[0],oldepoch)
                    case.assertEqual(reads,[] if mode=="create" else [
                        (newport,ROUTE+"/"+pending_id+"/epoch/"+oldepoch)])
                    case.assertEqual(len(oldstate["followups"]),0 if mode=="create" else 1)
                    case.assertEqual(len(newstate["followups"]),1 if mode=="create" else 2)
                    case.assertEqual(len(newstate["reminders"]),0 if mode=="create" else 1)
                    case.assertEqual(errors,[ROUTE] if mode=="create" else [ROUTE+"/"+pending_id+"/epoch/"+oldepoch])
                    case.assertIn("当前服务不能确认",app._followup_create_notice.cget("text"))
                    review(app,"关闭")
                    case.assertEqual(len(writes),1)
                app.api.port=oldport
                return True
            stage+=1
            return False
        with patch.object(AssistantAPI,"request",request),patch("server.ask_model",side_effect=AssertionError):
            case.run_app(olddir/"original.sqlite",drive)


@unittest.skipUnless(sys.platform=="linux" and os.getenv("DISPLAY") and os.getenv("DOT_TEST_PARENT_NETNS"),
                     "private native display and both services on isolated loopback required")
class NativeFollowupCreateEpoch(unittest.TestCase):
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


if __name__=="__main__":
    if len(sys.argv)==4 and sys.argv[1]=="--fixture":
        from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
        loopback_only_linux()
        exercise(Path(sys.argv[2]),sys.argv[3])
    else:
        unittest.main()

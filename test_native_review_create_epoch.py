"""Two actual private SQLite services; stale native draft/preview confirmation is no grant."""
from pathlib import Path
import os
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI, BASE
from desktop import ClientError
from evidence.desktop import test_ordinary_memory_native as native
from test_task_alerts import running_httpd

BODY="合成草稿：明确保留原始 Markdown 正文。"
TITLE="合成交付物标题"


def exercise(folder,area,mode):
    case=native.OrdinaryMemoryNative()
    olddir,newdir=folder/"original",folder/"replacement"
    olddir.mkdir(mode=0o700)
    newdir.mkdir(mode=0o700)
    real=AssistantAPI.request
    route=BASE+"/"+area
    is_draft=area=="drafts"
    stage=0
    oldport=oldepoch=source_id=pending_id=None
    writes,reads,errors=[],[],[]
    held,release=Event(),Event()
    committed=False

    def request(api,path,data=None,**kw):
        nonlocal committed
        if path==route and data is not None:
            if mode=="create":
                # After the genuine owner dialog, immediately before HTTP.
                api.port=newport
            writes.append((api.port,dict(data)))
            if mode in ("missing","bad-missing"):
                raise ClientError("合成：尚未发送保存请求")
            try:
                result=real(api,path,data,**kw)
            except ClientError:
                errors.append(path)
                raise
            committed=True
            if mode in ("read","local"):
                raise ClientError("合成：真实提交后的回执丢失")
            if mode=="late":
                held.set()
                case.assertTrue(release.wait(5),"replacement overview not observed")
            return result
        if path==BASE and data is None and mode=="cached" and committed and api.port==oldport:
            api.port=newport
        if path.startswith(route+"/") and data is None:
            if mode=="read":
                api.port=newport
            reads.append((api.port,path))
            try:
                result=real(api,path,data,**kw)
            except ClientError:
                errors.append(path)
                raise
            if mode=="bad-missing":
                return {**result,"id":"f"*32}
            return result
        return real(api,path,data,**kw)

    def descendants(w):
        for child in w.winfo_children():
            yield child
            yield from descendants(child)

    def dialog(app,title,button,response=None,check_label=None):
        seen,failures=[],[]
        stopped=False
        switching=False
        def fill():
            nonlocal switching
            if stopped:
                return
            win=next((w for w in app.root.winfo_children()
                      if w.winfo_class()=="Toplevel" and w.title()==title),None)
            if win is None:
                app.root.after(15,fill)
                return
            try:
                if mode=="observed" and check_label is None and app.snapshot.get("memory_create_epoch")!=newepoch:
                    if not switching:
                        app.api.port=newport
                        app.refresh()
                        switching=True
                    app.root.after(15,fill)
                    return
                seen.append(title)
                if check_label is None:
                    win.entry.delete(0,"end")
                    win.entry.insert(0,response)
                    win.ok()
                else:
                    widgets=list(descendants(win))
                    body,=[w for w in widgets if w.winfo_class()=="Text"]
                    case.assertEqual(body.get("1.0","end-1c"),BODY)
                    case.assertEqual(body.cget("state"),"disabled")
                    if not is_draft:
                        case.assertIn("标题："+TITLE,"\n".join(w.cget("text") for w in widgets
                                                             if w.winfo_class()=="TLabel"))
                    b,=[w for w in widgets if w.winfo_class()=="TButton" and w.cget("text")==check_label]
                    b.invoke()
            except Exception as exc:
                failures.append(exc)
                win.destroy()
        alarm=app.root.after(3500,lambda:[w.destroy() for w in app.root.winfo_children()
                                         if w.winfo_class()=="Toplevel" and w.title()==title])
        try:
            app.root.after(15,fill)
            case.click(app.panels["drafts"][0],button)
        finally:
            stopped=True
            app.root.after_cancel(alarm)
        if failures:
            raise failures[0]
        case.assertEqual(seen,[title])

    def review(app,close=False):
        dialog(app,"未确认的草稿" if is_draft else "未确认的写入预览",
               "查看并核对草稿…" if is_draft else "查看并核对写入预览…",
               check_label="关闭" if close else ("仅核对保存状态" if is_draft else "仅核对预览状态"))

    def pending(app):
        return app._pending_draft_create if is_draft else app._pending_preview_create

    def scope(app):
        return app._pending_draft_scope if is_draft else app._pending_preview_scope

    def notice(app):
        return app._draft_create_notice if is_draft else app._preview_create_notice

    def payload(ident):
        data={"request_id":ident,"text":BODY,"epoch":oldepoch}
        if not is_draft:
            data["title"]=TITLE
        return data

    def verify_no_file_or_decision(rows):
        case.assertTrue(all(r["state"]=="pending" for r in rows))
        if not is_draft:
            case.assertTrue(all(not Path(r["destination"]).exists() for r in rows))

    with running_httpd(newdir/"replacement.sqlite") as target:
        newport=target.server_port
        newapi=AssistantAPI(newport)
        newepoch=real(newapi,BASE)["memory_create_epoch"]
        unrelated={"text":"替换工作区内原待确认记录"}
        if not is_draft:
            unrelated["title"]="原预览"
        real(newapi,route,unrelated)
        siblings=real(newapi,BASE)[area]
        case.assertEqual(len(siblings),1)

        def drive(app):
            nonlocal stage,oldport,oldepoch,source_id,pending_id
            if not app.snapshot or (app.active and not (mode=="late" and stage in (2,3))):
                return False
            if stage==0:
                oldport=app.api.port
                oldepoch=app.snapshot["memory_create_epoch"]
                case.assertNotEqual(oldepoch,newepoch)
                if not is_draft:
                    source=real(app.api,BASE+"/drafts",{"text":BODY})
                    source_id=source["id"]
                    app.refresh(explicit=True)
            elif stage==1:
                frame,_,box,_=app.panels["drafts"]
                app.tabs.select(frame)
                if not is_draft:
                    ix=next(i for i,row in enumerate(app.snapshot["drafts"]) if row["id"]==source_id)
                    box.selection_clear(0,"end")
                    box.selection_set(ix)
                    app.panel_detail("drafts")
                    case.assertEqual(app.selected_record("drafts")["id"],source_id)
                dialog(app,"新建待确认草稿" if is_draft else "本机文件写入",
                       "新建草稿" if is_draft else "生成写入预览",BODY if is_draft else TITLE)
            elif stage==2:
                if mode=="late" and not held.is_set():
                    return False
                oldstate,newstate=real(AssistantAPI(oldport),BASE)[area],real(newapi,BASE)[area]
                if mode=="observed":
                    case.assertEqual(app.snapshot["memory_create_epoch"],newepoch)
                    case.assertEqual(oldstate,[])
                    case.assertEqual(newstate,siblings)
                    case.assertEqual(writes,[])
                    case.assertEqual(reads,[])
                    saved=pending(app)
                    case.assertIsNotNone(saved)
                    case.assertEqual(saved[1:],(BODY,) if is_draft else (TITLE,BODY))
                    case.assertEqual(scope(app)[0],oldepoch)
                    case.assertIn("未提交",app.status.get())
                    review(app,close=True)
                    app.api.port=oldport
                    return True
                if mode=="cached":
                    case.assertEqual(app.snapshot["memory_create_epoch"],newepoch)
                    case.assertEqual(app.snapshot[area],siblings,"old cached creation polluted the new workspace")
                    case.assertEqual(newstate,siblings)
                    case.assertEqual(len(oldstate),1)
                    verify_no_file_or_decision(oldstate+newstate)
                    case.assertEqual(len(writes),1)
                    case.assertEqual(writes[0],(oldport,payload(oldstate[0]["id"])))
                    app.api.port=oldport
                    return True
                if mode=="create":
                    # The actual database check precedes any payload assertion.
                    case.assertEqual(newstate,siblings,"old owner confirmation wrote in the replacement workspace")
                    case.assertEqual(oldstate,[])
                elif mode in ("missing","bad-missing"):
                    case.assertEqual(oldstate,[])
                else:
                    case.assertEqual(len(oldstate),1)
                saved=pending(app)
                case.assertIsNotNone(saved)
                pending_id=saved[0]
                case.assertEqual(saved[1:],(BODY,) if is_draft else (TITLE,BODY))
                if mode in ("read","late"):
                    clone=real(newapi,route,{k:v for k,v in payload(pending_id).items() if k!="epoch"})
                    case.assertEqual(clone["id"],pending_id)
                if mode=="late":
                    app.api.port=newport
                    app.refresh()
                else:
                    review(app)
                    stage=4
                    return False
            elif stage==3:
                if "snapshot" in app.active or app.snapshot["memory_create_epoch"]!=newepoch:
                    return False
                case.assertEqual(app.snapshot[area],real(newapi,BASE)[area],
                                 "old pending pointer hid a new same-ID row")
                release.set()
            else:
                oldstate,newstate=real(AssistantAPI(oldport),BASE)[area],real(newapi,BASE)[area]
                verify_no_file_or_decision(oldstate+newstate)
                if mode=="local":
                    case.assertIsNone(pending(app))
                    case.assertEqual(len(oldstate),1)
                    case.assertEqual(newstate,siblings)
                    case.assertEqual(reads,[(oldport,route+"/"+pending_id+"/epoch/"+oldepoch)])
                elif mode in ("missing","bad-missing"):
                    case.assertIsNotNone(pending(app))
                    case.assertEqual(pending(app)[1:],(BODY,) if is_draft else (TITLE,BODY))
                    case.assertEqual(oldstate,[])
                    case.assertEqual(newstate,siblings)
                    case.assertEqual(reads,[(oldport,route+"/"+pending_id+"/epoch/"+oldepoch)])
                    absent="当前服务未找到原编号" in notice(app).cget("text")
                    case.assertEqual(absent,mode=="missing")
                    review(app,close=True)
                else:
                    case.assertIsNotNone(pending(app),"replacement receipt incorrectly settled original pending text")
                    case.assertEqual(pending(app)[1:],(BODY,) if is_draft else (TITLE,BODY))
                    case.assertEqual(scope(app)[0],oldepoch)
                    case.assertEqual(reads,[(newport,route+"/"+pending_id+"/epoch/"+oldepoch)] if mode=="read" else [])
                    case.assertEqual(len(oldstate),0 if mode=="create" else 1)
                    case.assertEqual(len(newstate),1 if mode=="create" else 2)
                    case.assertEqual(app.snapshot[area],newstate)
                    case.assertIn("当前服务不能确认",notice(app).cget("text"))
                    review(app,close=True)
                case.assertEqual(writes,[(newport if mode=="create" else oldport,payload(pending_id))])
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
                     "private native display and both isolated loopback services required")
class NativeReviewCreateEpoch(unittest.TestCase):
    def check(self,area,mode):
        with TemporaryDirectory() as folder:
            child=subprocess.run([sys.executable,"-B",__file__,"--fixture",folder,area,mode],
                                 capture_output=True,text=True,timeout=40)
            self.assertEqual(child.returncode,0,child.stdout+child.stderr[-3500:])

    def test_draft_old_confirmation_cannot_create_in_replacement(self): self.check("drafts","create")
    def test_preview_old_confirmation_cannot_create_in_replacement(self): self.check("actions","create")
    def test_draft_same_id_replacement_cannot_settle_original(self): self.check("drafts","read")
    def test_preview_same_id_replacement_cannot_settle_original(self): self.check("actions","read")
    def test_draft_old_receipt_cannot_hide_new_workspace_row(self): self.check("drafts","late")
    def test_preview_old_receipt_cannot_hide_new_workspace_row(self): self.check("actions","late")
    def test_draft_old_confirmed_cache_cannot_pollute_new_workspace(self): self.check("drafts","cached")
    def test_preview_old_confirmed_cache_cannot_pollute_new_workspace(self): self.check("actions","cached")
    def test_draft_same_service_lost_receipt_recovers_once(self): self.check("drafts","local")
    def test_preview_same_service_lost_receipt_recovers_once(self): self.check("actions","local")
    def test_observed_service_change_during_real_dialog_preserves_unsent_input(self):
        self.check("drafts","observed");self.check("actions","observed")
    def test_exact_same_service_absence_remains_reviewable_without_replay(self):
        self.check("drafts","missing");self.check("actions","missing")
    def test_wrong_absence_id_is_not_a_positive_missing_receipt(self):
        self.check("drafts","bad-missing");self.check("actions","bad-missing")


if __name__=="__main__":
    if len(sys.argv)==5 and sys.argv[1]=="--fixture":
        from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
        loopback_only_linux()
        exercise(Path(sys.argv[2]),sys.argv[3],sys.argv[4])
    else:
        unittest.main()

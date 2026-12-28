"""Actual native live upload receipts before final whole-batch confirmation."""
from base64 import b64decode
from contextlib import closing
from hashlib import sha256
import os,sqlite3,subprocess,sys
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI,BASE,thread_path
from evidence.desktop import test_ordinary_memory_native as native


def exercise(folder,mode):
    case=native.OrdinaryMemoryNative()
    originals=(b"Independent synthetic A",b"Independent synthetic B",b"Independent synthetic C")
    paths=[]
    for i,body in enumerate(originals):
        parent=folder/f"room-{i}";parent.mkdir()
        file=parent/"同名合成.txt";file.write_bytes(body);paths.append(str(file))
    digests=tuple(sha256(b).hexdigest() for b in originals)
    db=folder/"ordinary.sqlite"
    real=AssistantAPI.request
    ids=[];task=None;requests=[];writes=[]
    # First real database commit can precede the response, and the second
    # request can remain un-dispatched while the first receipt is visible.
    first_committed,release_first,second_waiting,release_second=(Event() for _ in range(4))
    stage=0;progress_deadline=None

    def request(api,path,data=None,**kwargs):
        nonlocal task
        requests.append((path,data))
        if data is not None:writes.append((path,data))
        if path.endswith("/files") and data is not None:
            i=int(data["event_id"].rsplit(":",1)[1])
            if i==1 and mode!="bad-first":
                second_waiting.set();case.assertTrue(release_second.wait(6))
            result=real(api,path,data,**kwargs)
            if i==0:
                first_committed.set()
                if mode=="bad-first":
                    return {**result,"files":[{**result["files"][0],"sha256":"0"*64}]}
                case.assertTrue(release_first.wait(6))
            if i==1 and mode=="bad-second":
                return {**result,"files":[*result["files"][:-1],{**result["files"][-1],"event_id":data["event_id"]+":bad"}]}
            return result
        result=real(api,path,data,**kwargs)
        if path.endswith("/attachment-batches") and data is not None:
            task=result["batch_id"]
        return result
    def rows(app):return tuple(app.attachment_list.get(0,"end"))
    def verify_prefix(app,n):
        status=real(app.api,f"/api/tasks/{task}")
        case.assertEqual((status["expected"],status["ready"]),(3,n))
        case.assertEqual([r["sha256"] for r in status["files"]],list(digests[:n]))
        if n<3:case.assertEqual(status["state"],"collecting")
        return status
    def pick(app,tid):
        index=next(i for i,r in enumerate(app.thread_rows) if r["id"]==tid)
        app.threads.selection_clear(0,"end");app.threads.selection_set(index)
        app.threads.event_generate("<<ListboxSelect>>")
    def assert_slots(app,confirmed):
        values=rows(app);case.assertEqual(len(values),3)
        for i,label in enumerate(values):
            if i<confirmed:
                case.assertTrue(label.startswith("已确认收件"),values)
            else:
                case.assertTrue(label.startswith("待收件确认"),values)
            case.assertIn(f"第 {i+1} 份",label)
            case.assertIn("同名合成.txt",label)
        case.assertIn("收件不等于分析",app.attachment_notice.get())
        case.assertIn("待确认不表示未送达",app.attachment_notice.get())
        case.assertNotIn("已分析",app.attachment_summary.get())
    def writes_exact(n,app):
        posts=[(path,body) for path,body in writes if path.endswith("/files")]
        case.assertEqual(len(posts),n)
        case.assertEqual([b64decode(body["data"]) for _,body in posts],list(originals[:n]))
        case.assertEqual(len([p for p,_ in writes if p.endswith("/attachment-batches")]),1)
        # The progress path has no additional task creation/receipt poll.
        case.assertTrue(all(p.endswith("/attachment-batches") or p.endswith("/files") for p,_ in writes))
    def clear_failed_draft(app):
        # Teardown only, as an explicit synthetic user action; no retry or
        # new task. Keep the actual server's partial immutable batch.
        with patch("tkinter.messagebox.askyesno",new=lambda *args,**kwargs:True):
            app.attachment_edit.invoke()
        while app.attachment_list.size():
            app.attachment_list.selection_set(0)
            app.attachment_list.event_generate("<<ListboxSelect>>")
            app.attachment_remove.invoke()
        app.compose.delete("1.0","end")
    def drive(app):
        nonlocal stage,progress_deadline
        if not app.snapshot or (stage not in (3,4,5,6,7) and app.active):return False
        if stage==0:
            ids[:]=[real(app.api,BASE+"/threads",{"title":"合成同名会话"})["id"] for _ in range(2)]
            app.refresh(explicit=True)
        elif stage==1:
            if app.chat_id!=ids[0]:
                if any(r["id"]==ids[0] for r in app.thread_rows):pick(app,ids[0])
                return False
            app.root.geometry("700x500")
            with patch("tkinter.filedialog.askopenfilenames",new=lambda *a,**kwargs:tuple(paths)):
                app.attach_button.invoke()
        elif stage==2:
            case.assertEqual(len(rows(app)),3)
            case.assertFalse(any("已确认收件" in r for r in rows(app)))
            app.compose.insert("1.0","分别整理这三份附件")
            app.send_button.invoke()
        elif stage==3:
            if not first_committed.is_set():return False
            verify_prefix(app,1)
            if mode=="bad-first":
                if "send" in app.active:return False
                assert_slots(app,0)
                case.assertNotIn("收件确认 · 1/3",app.attachment_summary.get())
                writes_exact(1,app);clear_failed_draft(app);return True
            # First bytes really exist in SQLite, but their ACK has not
            # returned to the client and must not be painted as received.
            assert_slots(app,0)
            case.assertNotIn("收件确认 · 1/3",app.attachment_summary.get())
            release_first.set();stage=4;return False
        elif stage==4:
            if not second_waiting.is_set():return False
            verify_prefix(app,1)
            if progress_deadline is None:progress_deadline=monotonic()+1.2
            if "收件确认 · 1/3" not in app.attachment_summary.get():
                case.assertLess(monotonic(),progress_deadline,
                    "实际第1份已取得有效回执，第二份尚未发出，但界面未显示逐份收件确认")
                return False
            assert_slots(app,1)
            for width in (360,420,700):
                app.root.geometry(f"{width}x500")
                app.root.update_idletasks()
                for widget in (app.attachment_list,app.attachment_notice_label):
                    case.assertTrue(widget.winfo_viewable(),str(widget))
                    case.assertLessEqual(widget.winfo_rootx()+widget.winfo_width(),app.root.winfo_rootx()+app.root.winfo_width())
                    case.assertLessEqual(widget.winfo_rooty()+widget.winfo_height(),app.root.winfo_rooty()+app.root.winfo_height())
                summary=next(w for w in app.attachment_bar.winfo_children()
                    if w.winfo_class()=="TLabel" and w.cget("textvariable")==str(app.attachment_summary))
                case.assertGreaterEqual(summary.winfo_width(),summary.winfo_reqwidth())
            # No added read/preview/model request is needed for the part
            # confirmed by the original upload response.
            case.assertFalse(any(path==f"/api/tasks/{task}" for path,data in requests if data is None))
            case.assertFalse(any("/sources/" in path for path,_ in requests))
            if mode=="switch":
                pick(app,ids[1]);stage=5;return False
            release_second.set();stage=7;return False
        elif stage==5:
            if app.chat_id!=ids[1]:return False
            case.assertFalse(rows(app))
            case.assertNotIn("收件确认 · 1/3",app.attachment_summary.get())
            pick(app,ids[0]);stage=6;return False
        elif stage==6:
            if app.chat_id!=ids[0]:return False
            assert_slots(app,1);case.assertIn("收件确认 · 1/3",app.attachment_summary.get())
            release_second.set();stage=7;return False
        elif stage==7:
            if "send" in app.active:return False
            if mode=="bad-second":
                verify_prefix(app,2)
                assert_slots(app,1)
                case.assertIn("收件确认 · 1/3",app.attachment_summary.get())
                case.assertIn("尚未确认整组送达",app.attachment_notice.get())
                writes_exact(2,app);clear_failed_draft(app);return True
            verify_prefix(app,3)
            writes_exact(3,app)
            case.assertFalse(rows(app))
            case.assertNotIn("收件确认 · 1/3",app.attachment_summary.get())
            case.assertNotIn(ids[0],app.attachment_pending)
            case.assertEqual(app.compose.get("1.0","end-1c"),"")
            return True
        stage+=1;return False
    with patch.object(AssistantAPI,"request",request),patch("server.ask_model",side_effect=AssertionError("no model")):
        try:case.run_app(db,drive)
        finally:release_first.set();release_second.set()


@unittest.skipUnless(sys.platform=="linux" and os.getenv("DISPLAY") and os.getenv("DOT_TEST_PARENT_NETNS"),
                     "private native display and isolated loopback required")
class NativeAttachmentUploadProgress(unittest.TestCase):
    def check(self,mode):
        with TemporaryDirectory() as temp:
            p=subprocess.run([sys.executable,"-B",__file__,"--fixture",temp,mode],
                             capture_output=True,text=True,timeout=45)
            self.assertEqual(p.returncode,0,p.stdout+p.stderr[-5000:])
    def test_actual_one_of_three_confirmed_while_later_post_waits(self):self.check("success")
    def test_actual_same_name_thread_switch_keeps_exact_pending_batch(self):self.check("switch")
    def test_wrong_first_receipt_never_claims_received(self):self.check("bad-first")
    def test_wrong_second_receipt_preserves_only_first_confirmed(self):self.check("bad-second")


if __name__=="__main__":
    if len(sys.argv)==4 and sys.argv[1]=="--fixture":
        from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
        loopback_only_linux()
        exercise(Path(sys.argv[2]),sys.argv[3])
    else:unittest.main()

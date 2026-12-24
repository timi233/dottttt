"""Actual ordinary desktop CTA: explicit title before exact new chat, then picker only."""
from pathlib import Path
import os
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch
from hashlib import sha256

import assistant_desktop as desktop
from desktop import ClientError
from assistant_desktop import AssistantAPI, BASE, thread_path
from evidence.desktop import test_ordinary_memory_native as native

TITLE, SECOND = "合成附件会话甲", "合成附件会话乙"
TEXT = "  合成未发送附件任务。\n保留空格与文件顺序。  "
CTA = "新建会话并加附件…"


def exercise(folder, scenario):
    case=native.OrdinaryMemoryNative()
    real=AssistantAPI.request
    read=desktop.read_chat_attachments
    posts,picks,reads=[],[],[]
    proof={}
    phase=0
    held,release=Event(),Event()
    view=[None]
    p1,p2=folder/"one"/"sample.txt",folder/"two"/"sample.txt"
    for path,data in ((p1,b"fixture first"),(p2,b"fixture second")):
        path.parent.mkdir(0o700)
        path.write_bytes(data);path.chmod(0o600)
    original_bytes=(p1.read_bytes(),p2.read_bytes())
    files=(str(p1),str(p2))
    input_text = "" if scenario=="attachment-only" else TEXT

    def request(api,path,data=None,*args,**kwargs):
        if data is not None:
            posts.append((path,data.copy()))
        doc=real(api,path,data,*args,**kwargs)
        if scenario=="capability-off" and path==BASE and data is None:
            return {**doc,"inline_attachments_enabled":False}
        if data and path==BASE+"/threads" and data.get("title")==TITLE:
            proof["new"]=doc["id"]
            if scenario in ("late-switch","changed-draft"):
                held.set()
                if not release.wait(7):
                    raise AssertionError("held synthetic receipt not released")
            if scenario=="lost-receipt":
                raise ClientError("真实新会话已创建，但合成回执断线")
            if scenario=="wrong-receipt":
                return {**doc,"title":"不匹配的合成回执"}
        return doc

    def select(app, identifier):
        row=[r["id"] for r in app.thread_rows].index(identifier)
        app.threads.selection_clear(0,"end")
        app.threads.selection_set(row)
        # Dispatch the actual selection event before proceeding.
        app.threads.event_generate("<<ListboxSelect>>")
        app.root.update_idletasks()

    def picker(**kwargs):
        app=view[0]
        picks.append(kwargs["title"])
        case.assertEqual(app.chat_id,proof["new"])
        case.assertTrue(app._thread_visit_current(app.chat_id,app._attachment_selection_revision))
        case.assertEqual(app.compose.get("1.0","end-1c"),input_text)
        case.assertEqual(app.attachment_drafts,{})
        case.assertEqual(posts,[(BASE+"/threads",{"title":TITLE})])
        if scenario=="file-cancel":
            return ()
        if scenario=="stale-picker":
            select(app,proof["other"])
            select(app,proof["new"])
            case.assertEqual(app.chat_id,proof["new"])
        return files

    def reader(paths, existing, *, field_tables=False):
        reads.append(tuple(paths))
        return read(paths,existing,field_tables=field_tables)

    with socket.socket() as observer:
        observer.bind(("127.0.0.1",0));observer.listen(1);observer.setblocking(False)
        def driver(app):
            nonlocal phase
            view[0]=app
            if not app.snapshot or (app.active and not held.is_set()):
                return False
            case.assertFalse(app.snapshot["model_enabled"])
            if scenario=="capability-off":
                case.assertFalse(app.snapshot["inline_attachments_enabled"])
                case.assertIsNone(app.chat_id)
                case.assertTrue(app.attach_button.instate(["disabled"]))
                app.attach_button.invoke()
                app.choose_chat_attachments()
                case.assertEqual((posts,picks,reads),([],[],[]))
                return True
            case.assertTrue(app.snapshot["inline_attachments_enabled"])
            if phase==0:
                case.assertIsNone(app.chat_id)
                case.assertTrue(app.attach_button.instate(["!disabled"]))
                case.assertEqual(app.attach_button.cget("text"),CTA)
                case.assertEqual(picks,[])
                app.compose.insert("1.0",input_text)
                if scenario=="stale-picker":
                    proof["other"]=real(app.api,BASE+"/threads",{"title":SECOND})["id"]
                    app.refresh()
            elif phase==1:
                case.assertIsNone(app.chat_id)
                case.assertEqual(app.compose.get("1.0","end-1c"),input_text)
                if scenario=="stale-picker":
                    case.assertIn(proof["other"],[r["id"] for r in app.thread_rows])
                with patch("tkinter.simpledialog.askstring",
                           return_value=None if scenario=="title-cancel" else TITLE):
                    app.attach_button.invoke()
            elif scenario=="title-cancel":
                case.assertIsNone(app.chat_id)
                case.assertEqual(app.compose.get("1.0","end-1c"),TEXT)
                case.assertEqual((posts,picks,reads),([],[],[]))
                return True
            elif scenario in ("lost-receipt","wrong-receipt"):
                case.assertIsNone(app.chat_id)
                case.assertEqual(app.compose.get("1.0","end-1c"),TEXT)
                case.assertEqual((picks,reads),([],[]))
                case.assertEqual(posts,[(BASE+"/threads",{"title":TITLE})])
                case.assertEqual(app.attachment_drafts,{})
                return True
            elif scenario in ("file-cancel","stale-picker"):
                case.assertEqual(app.chat_id,proof["new"])
                case.assertEqual(app.compose.get("1.0","end-1c"),TEXT)
                case.assertEqual(len(picks),1)
                case.assertEqual(reads,[])
                case.assertEqual(app.attachment_drafts,{})
                case.assertEqual(real(app.api,thread_path(app.chat_id))["messages"],[])
                return True
            elif scenario in ("late-switch","changed-draft"):
                if phase==2:
                    if not held.is_set():
                        return False
                    case.assertEqual(picks,[])
                    proof["other"]=real(app.api,BASE+"/threads",{"title":SECOND})["id"]
                    app.refresh()
                elif phase==3:
                    if set(r["id"] for r in app.thread_rows)!={proof["new"],proof["other"]}:
                        return False
                    case.assertIsNone(app.chat_id)
                    if scenario=="late-switch":
                        select(app,proof["other"])
                    else:
                        app.compose.insert("end-1c","新内容")
                        release.set()
                elif phase==4:
                    if scenario=="late-switch":
                        if app.chat_id!=proof["other"]:
                            return False
                        app.compose.insert("1.0","乙会话独立草稿")
                        release.set()
                    else:
                        release.set()
                elif phase==5:
                    if app.active:
                        return False
                    case.assertEqual((picks,reads),([],[]))
                    case.assertEqual(app.attachment_drafts,{})
                    if scenario=="late-switch":
                        case.assertEqual(app.chat_id,proof["other"])
                        case.assertEqual(app.compose.get("1.0","end-1c"),"乙会话独立草稿")
                        case.assertNotEqual(app.typed.get(proof["new"]),TEXT)
                    else:
                        case.assertIsNone(app.chat_id)
                        case.assertEqual(app.compose.get("1.0","end-1c"),TEXT+"新内容")
                    return True
            elif scenario in ("normal","attachment-only"):
                if app.active:
                    return False
                if phase==2:
                    case.assertEqual(app.chat_id,proof["new"])
                    case.assertEqual(app.compose.get("1.0","end-1c"),input_text)
                    case.assertEqual(len(picks),1)
                    case.assertEqual(reads,[files])
                    items=app.attachment_drafts[proof["new"]]
                    case.assertEqual(tuple(x.source_key for x in items),files)
                    case.assertEqual(tuple(x.data for x in items),original_bytes)
                    case.assertEqual(tuple(x.sha256 for x in items),tuple(sha256(x).hexdigest() for x in original_bytes))
                    case.assertEqual(app.attachment_list.size(),2)
                    case.assertNotIn(None,app.attachment_drafts)
                    if scenario=="attachment-only":
                        case.assertEqual(posts,[(BASE+"/threads",{"title":TITLE})])
                        case.assertEqual(real(app.api,thread_path(app.chat_id))["messages"],[])
                        return True
                    proof["items"]=items
                    # A later disk edit must not silently replace a snapshot.
                    p1.write_bytes(b"changed after selecting")
                    with patch("tkinter.simpledialog.askstring",return_value=SECOND):
                        app.new_button.invoke()
                elif phase==3:
                    case.assertNotEqual(app.chat_id,proof["new"])
                    proof["other"]=app.chat_id
                    case.assertEqual(app.attachment_drafts.get(app.chat_id,()),())
                    case.assertEqual(app.compose.get("1.0","end-1c"),"")
                    case.assertEqual(app.attachment_drafts[proof["new"]],proof["items"])
                    select(app,proof["new"])
                elif phase==4:
                    case.assertEqual(app.chat_id,proof["new"])
                    case.assertEqual(app.compose.get("1.0","end-1c"),TEXT)
                    case.assertEqual(app.attachment_drafts[proof["new"]],proof["items"])
                    case.assertEqual(app.attachment_list.size(),2)
                    case.assertEqual(posts,[(BASE+"/threads",{"title":TITLE}),
                                            (BASE+"/threads",{"title":SECOND})])
                    for key in ("new","other"):
                        case.assertEqual(real(app.api,thread_path(proof[key]))["messages"],[])
                    return True
            phase+=1
            return False

        from contextlib import nullcontext
        exit_prompts = []
        def discard_only_this_fixture(title, message, **kw):
            # Each non-capability scenario intentionally finishes with a
            # verified local draft, with or without originals. A deliberate
            # fixture exit discards it after all product assertions above.
            case.assertEqual(title, "确认退出本机服务")
            case.assertIn("未提交" if scenario in ("normal", "attachment-only") else "文字输入", message)
            case.assertEqual(kw["default"], "no")
            exit_prompts.append(True)
            return True
        expect_draft = scenario != "capability-off"
        try:
            with (patch.object(AssistantAPI,"request",request),
                  patch("tkinter.filedialog.askopenfilenames",side_effect=picker),
                  patch.object(desktop,"read_chat_attachments",side_effect=reader),
                  patch("tkinter.messagebox.askyesno",new=discard_only_this_fixture)
                  if expect_draft else nullcontext()):
                case.run_app(folder/"fixture.sqlite",driver)
            case.assertEqual(exit_prompts, [True] if expect_draft else [])
        finally:
            release.set()
        with case.assertRaises(BlockingIOError):
            observer.accept()
        case.assertFalse(any(path!=BASE+"/threads" for path,_ in posts))


@unittest.skipUnless(sys.platform in ("linux","darwin") and (sys.platform=="darwin" or os.getenv("DISPLAY")),
                     "native Unix display required")
class NativeFirstAttachmentEntry(unittest.TestCase):
    def run_scenario(self,scenario):
        with TemporaryDirectory() as tmp:
            child=subprocess.run([sys.executable,"-B",str(Path(__file__).resolve()),
                                  "--fixture",tmp,scenario],capture_output=True,text=True,timeout=40)
            self.assertEqual(child.returncode,0,child.stdout+child.stderr[-3000:])
    def test_actual_title_picker_snapshot_and_other_chat_still_untouched(self):
        self.run_scenario("normal")
    def test_first_attachment_without_any_text_remains_a_local_draft(self):
        self.run_scenario("attachment-only")
    def test_disabled_inline_capability_never_offers_new_attachment_path(self):
        self.run_scenario("capability-off")
    def test_cancel_title_never_creates_thread_or_opens_picker(self):
        self.run_scenario("title-cancel")
    def test_cancel_file_picker_keeps_confirmed_empty_chat_without_files(self):
        self.run_scenario("file-cancel")
    def test_lost_and_wrong_creation_receipts_do_not_open_picker(self):
        for scenario in ("lost-receipt","wrong-receipt"):
            with self.subTest(scenario=scenario):self.run_scenario(scenario)
    def test_changed_current_text_or_late_selection_does_not_open_picker(self):
        for scenario in ("late-switch","changed-draft"):
            with self.subTest(scenario=scenario):self.run_scenario(scenario)
    def test_nested_picker_switch_back_never_reads_selected_file(self):
        self.run_scenario("stale-picker")


if __name__=="__main__":
    if len(sys.argv)==4 and sys.argv[1]=="--fixture":
        exercise(Path(sys.argv[2]).resolve(),sys.argv[3])
    else:
        unittest.main(verbosity=2)

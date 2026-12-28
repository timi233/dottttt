"""Strict named Word tables, actual ordinary native comparison and source proof."""
from hashlib import sha256
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI, BASE, thread_path
from evidence.desktop import test_ordinary_memory_native as native
from test_attachment_typed_field import txt, book_xml, cols, typed_row, src

FIELD,TARGET,ENTITY="资产标识","余量","Quartz-38"
Q=f"逐份比较这4份附件中「{FIELD}」为「{ENTITY}」的「{TARGET}」原文字面及原始类型"
OLD=f"逐份核对这4份附件中「{FIELD}」为「{ENTITY}」的「{TARGET}」原文值"
NATURAL=f"帮我查一下「{FIELD}」是「{ENTITY}」的「{TARGET}」原文是什么？"
# Test-only, actually emitted by stock python-docx 1.2.0; see provenance beside
# the originals. The production parser, service and UI run unchanged even in
# a Python environment without that optional document writer.
_WORD_FIXTURES = {
    2: "b4cb3b074f3511d3cfeb5562d6b864b5a8aa41fc972a6f6d985f75d776eed0c3",
    4: "a06585b792780f9c4b6f3e9963400eab31695b645a479b8114a054e1a29aa7a1",
}


def stock_original(slot):
    path = Path(__file__).resolve().parent / "evidence" / "office" / f"r97_relation_slot{slot}.docx"
    content = path.read_bytes()
    if sha256(content).hexdigest() != _WORD_FIXTURES[slot]:
        raise AssertionError("pinned synthetic stock Word original changed")
    return content


def exercise(folder,mode):
    case=native.OrdinaryMemoryNative()
    real=AssistantAPI.request
    owners,writes,receipts=[],[],[]
    stage,step,task=0,0,None
    entered,release=Event(),Event()
    h=(FIELD,TARGET)
    rows=(
        txt(f"{FIELD}\t{TARGET}\nFjord-06\t0005\n{ENTITY}\t0005","登记.txt"),
        src("同名记录.docx",stock_original(2)),
        src("清单.xlsx",book_xml(cols(1,*h)+typed_row(7,ENTITY,"n","5"))[1]),
        src("同名记录.docx",stock_original(4)),
    )
    paths=[]
    for index,(name,raw,_digest) in enumerate(rows):
        place=folder/f"slot{index}"
        place.mkdir()
        path=place/name
        path.write_bytes(raw)
        paths.append(str(path))

    unsupported=folder/"other.csv"
    unsupported.write_text("资产标识,余量\nQuartz-38,0005",encoding="utf-8")

    def request(api,path,data=None,**kw):
        if data is not None:writes.append((path,data,kw.get("source_preview",False)))
        result=real(api,path,data,**kw)
        if path.endswith("/relation-compare"):
            receipts.append(result)
            if mode=="wrong":
                return {**result,"context_refs":[{**r,"region":1} for r in result["context_refs"]],
                        "value_anchor":{**result["value_anchor"],"region":1}}
            if mode=="late":
                entered.set()
                case.assertTrue(release.wait(5))
        return result

    def pick(app,thread):
        ix=next(i for i,r in enumerate(app.thread_rows) if r["id"]==thread)
        app.threads.selection_clear(0,"end");app.threads.selection_set(ix)
        app.threads.event_generate("<<ListboxSelect>>")
    def walk(w):
        yield w
        for c in w.winfo_children():yield from walk(c)
    def card(app):return app.attachment_card.get("1.0","end-1c")
    def raw(app):return app.compose.get("1.0","end-1c")
    def compose(app,text):
        app.compose.delete("1.0","end");app.compose.insert("1.0",text)
    def source_calls():return [(p,d,f) for p,d,f in writes if "/sources/" in p]
    def fit(win,widgets):
        win.update_idletasks()
        for w in widgets:
            case.assertTrue(w.winfo_viewable(),str(w))
            case.assertGreaterEqual(w.winfo_width(),w.winfo_reqwidth(),str(w))
            case.assertGreaterEqual(w.winfo_height(),w.winfo_reqheight(),str(w))
            case.assertLessEqual(w.winfo_rootx()+w.winfo_width(),win.winfo_rootx()+win.winfo_width())
            case.assertLessEqual(w.winfo_rooty()+w.winfo_height(),win.winfo_rooty()+win.winfo_height())

    def drive(app):
        nonlocal stage,task,step
        if not app.snapshot or (stage not in (7,8,9) and app.active):return False
        if stage==0:
            owners[:]=[real(app.api,BASE+"/threads",{"title":"同名仓储"})["id"] for _ in range(2)]
            app.refresh(explicit=True)
        elif stage==1:
            if app.chat_id!=owners[0]:
                if any(r["id"]==owners[0] for r in app.thread_rows):pick(app,owners[0])
                return False
            app.root.geometry("700x500")
            case.assertTrue(app._field_table_picker_ready(),"actual local ProductEntry required")
            with patch("tkinter.filedialog.askopenfilenames",new=lambda *a,**kw:
                       (paths[1],paths[3]) if mode=="guard" else
                       (paths[1],str(unsupported)) if mode=="wrong-format" else tuple(paths)):
                app.attach_button.invoke()
        elif stage==2:
            case.assertEqual(app.attachment_list.size(),2 if mode in ("guard","wrong-format") else 4,
                             "native picker must admit strict named Word tables only for comparison")
            selected=app.attachment_drafts[owners[0]]
            case.assertEqual([f.relation_table for f in selected],
                             [True,True] if mode=="guard" else [True,False] if mode=="wrong-format" else [False,True,False,True])
            case.assertEqual(writes,[])
            if mode in ("guard","wrong-format"):
                case.assertFalse(app.attachment_relation_plan.winfo_manager())
                compose(app,Q.replace("4份","2份"));app.send_button.invoke()
                case.assertEqual(writes,[]);case.assertNotIn(owners[0],app.attachment_pending)
                case.assertIn("未提交",app.status.get())
                for n in (2,1):
                    app.root.update_idletasks()
                    app.attachment_list.selection_clear(0,"end");app.attachment_list.selection_set(0)
                    app.attachment_list.event_generate("<<ListboxSelect>>")
                    case.assertTrue(app.attachment_list.winfo_viewable())
                    case.assertTrue(app.attachment_remove.instate(["!disabled"]))
                    app.attachment_remove.invoke()
                    case.assertEqual(app.attachment_list.size(),n-1)
                app.compose.delete("1.0","end")
                case.assertEqual(real(app.api,thread_path(owners[0])+"/task-links")["tasks"],[])
                return True
            fit(app.root,[app.attachment_relation_plan,app.attachment_notice_label])
            case.assertFalse(app.attachment_field_example.winfo_manager())
            for rejected in (OLD,"直接分析这批附件"):
                compose(app,rejected);app.send_button.invoke()
                case.assertEqual(writes,[]);case.assertNotIn(owners[0],app.attachment_pending)
                case.assertIn("未提交",app.status.get())
            if mode=="direct":compose(app,Q)
            else:
                compose(app,NATURAL);app.root.update_idletasks()
                with patch("assistant_desktop.read_chat_attachments",side_effect=AssertionError("no reread")):
                    app.attachment_relation_plan.invoke()
                win=app._relation_plan_window;case.assertIsNotNone(win)
                win.update_idletasks()
                controls=list(walk(win))
                equal=next(w for w in controls if w.winfo_class()=="TRadiobutton" and w.cget("text").startswith("核对："))
                compare=next(w for w in controls if w.winfo_class()=="TRadiobutton" and w.cget("text").startswith("比较："))
                adopt=next(w for w in controls if w.winfo_class()=="TButton" and w.cget("text")=="采用此问法")
                labels=[w for w in controls if w.winfo_class()=="TLabel"]
                texts=lambda:[w.cget("text") for w in labels]
                case.assertTrue(equal.instate(["disabled"]))
                case.assertTrue(adopt.instate(["disabled"]))
                case.assertNotIn(Q,texts())
                compare.invoke();case.assertIn(Q,texts());case.assertTrue(adopt.instate(["!disabled"]))
                for width in (360,420,700):
                    win.geometry(f"{width}x460");fit(win,[*labels,equal,compare,adopt])
                case.assertEqual(raw(app),NATURAL);case.assertEqual(writes,[])
                with patch("assistant_desktop.read_chat_attachments",side_effect=AssertionError("no reread")):
                    adopt.invoke()
            case.assertEqual(raw(app),Q);case.assertEqual(writes,[])
            app.send_button.invoke()
        elif stage==3:
            links=real(app.api,thread_path(owners[0])+"/task-links")["tasks"]
            if not links or links[0]["state"] not in ("complete","failed"):
                app.refresh(explicit=True);return False
            case.assertEqual(links[0]["state"],"complete")
            task=links[0]["task_id"]
            if app.attachment_history_rows!=((task,"complete"),):
                app.refresh(explicit=True);return False
            case.assertEqual([p for p,_,_ in writes],[thread_path(owners[0])+"/attachment-batches"]+
                             [f"/api/tasks/{task}/files"]*4)
            app.attachment_history_button.invoke();app.attachment_read.invoke()
        elif stage==4:
            text=card(app)
            for item in ("已逐份比较原文关系 · 4 份附件",
                         '附件 2 · "同名记录.docx" · 正文第 2 张表 · 表头第 1 行 · 实体第 3 行第 1 列 / 值第 3 行第 2 列："0005"',
                         '附件 4 · "同名记录.docx" · 正文第 1 张表 · 表头第 1 行 · 实体第 2 行第 1 列 / 值第 2 行第 2 列："0006"',
                         "数值（未格式化）","未调用模型"):
                case.assertIn(item,text)
            options=app.attachment_table_choice.cget("values")
            case.assertEqual(len(options),4)
            case.assertIn("Word 第 2 表 / 第 3 行",options[1]);case.assertIn("Word 第 1 表 / 第 2 行",options[3])
            case.assertEqual(source_calls(),[])
            fit(app.root,[app.attachment_table_read])
            app.attachment_table_choice.current(1)
            app.attachment_table_choice.event_generate("<<ComboboxSelected>>")
            app.attachment_table_read.invoke()
            if mode in ("wrong","late"):
                stage=6 if mode=="wrong" else 7
                return False
        elif stage==5:
            ix=1 if step==0 else 3
            table,row,value=(2,3,"0005") if ix==1 else (1,2,"0006")
            text=card(app)
            case.assertIn(f"附件 {ix+1} · 同名记录.docx",text)
            case.assertIn(f"正文第 {table} 张表 · 表头第 1 行 · 实体第 {row} 行第 1 列 / 值第 {row} 行第 2 列",text)
            case.assertIn(f"「{TARGET}」：{value}〔文本〕",text)
            case.assertIn(rows[ix][2],text);case.assertNotIn(rows[3 if ix==1 else 1][2],text)
            case.assertEqual(receipts[step]["value_anchor"],{"format":"docx","region":table,"row":row,"column":2})
            case.assertEqual(receipts[step]["attachment"],ix+1)
            case.assertEqual(receipts[step]["sha256"],rows[ix][2])
            case.assertEqual(source_calls()[step],(f"/api/tasks/{task}/sources/{ix}/relation-compare",
                {"format":"docx","region":table,"row":row,"entity_field":FIELD,"entity":ENTITY,
                 "target_field":TARGET,"cell_type":"text"},True))
            if step==0:
                step=1
                app.attachment_table_choice.current(3)
                app.attachment_table_choice.event_generate("<<ComboboxSelected>>");app.attachment_table_read.invoke()
                return False
            case.assertEqual(len(source_calls()),2)
            case.assertEqual(real(app.api,thread_path(owners[1])+"/task-links")["tasks"],[])
            return True
        elif stage==6:
            case.assertIn("未显示原文",card(app));case.assertNotIn("0005",card(app))
            case.assertFalse(app.attachment_table_actions.winfo_manager())
            case.assertEqual(len(source_calls()),1);return True
        elif stage==7:
            if not entered.is_set():return False
            pick(app,owners[1])
        elif stage==8:
            if app.chat_id!=owners[1]:return False
            pick(app,owners[0])
        else:
            if app.chat_id!=owners[0]:return False
            release.set()
            if app.active:return False
            case.assertFalse(app._attachment_table_visible)
            case.assertNotIn("已核对全批原件关系",card(app))
            case.assertEqual(len(source_calls()),1);return True
        stage+=1;return False

    with patch.object(AssistantAPI,"request",request),patch("server.ask_model",side_effect=AssertionError("offline only")):
        try:case.run_app(folder/"ordinary.sqlite",drive)
        finally:release.set()


@unittest.skipUnless(sys.platform=="linux" and os.getenv("DISPLAY") and os.getenv("DOT_TEST_PARENT_NETNS"),
                     "pinned synthetic Word originals, private native X display and isolated loopback required")
class NativeWordRelationComparison(unittest.TestCase):
    def check(self,mode):
        with TemporaryDirectory() as folder:
            result=subprocess.run([sys.executable,"-B",__file__,"--fixture",folder,mode],
                                  capture_output=True,text=True,timeout=45)
            self.assertEqual(result.returncode,0,result.stdout+result.stderr[-3500:])
    def test_modal_comparison_explicit_and_same_name_word_physical_tables(self):self.check("modal")
    def test_direct_explicit_comparison_after_legacy_and_arbitrary_requests_refused(self):self.check("direct")
    def test_pure_word_cannot_enter_comparison_or_upload(self):self.check("guard")
    def test_unsupported_csv_word_mix_cannot_enter_comparison_or_upload(self):self.check("wrong-format")
    def test_same_value_wrong_word_table_proof_not_rendered(self):self.check("wrong")
    def test_late_word_comparison_receipt_never_reappears_on_same_thread_revisit(self):self.check("late")


if __name__=="__main__":
    if len(sys.argv)==4 and sys.argv[1]=="--fixture":
        from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
        loopback_only_linux()
        exercise(Path(sys.argv[2]),sys.argv[3])
    else:unittest.main()

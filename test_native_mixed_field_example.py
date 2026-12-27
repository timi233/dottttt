"""Ordinary Tk's exact mixed-field discovery must be editable and never auto-send."""
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI, BASE, thread_path
from evidence.desktop import test_ordinary_memory_native as native
from test_attachment_typed_field import txt, word, book, cols

KEY, VALUE = "封签编号", "Orchid-317"
EXAMPLE = "这三份附件的「负责人」是什么？"
QUESTION = EXAMPLE.replace("负责人", KEY)


def exercise(folder, mode):
    case = native.OrdinaryMemoryNative()
    real = AssistantAPI.request
    owners, writes, paths = [], [], []
    stage = 0
    task = None
    items = (txt(f"仓区：南库\n{KEY}：{VALUE}"),
             word("工位：水台", f"{KEY}：{VALUE}"),
             book(cols(3,"备选编号",VALUE), cols(6,KEY,VALUE)))
    for name, content, _ in items:
        path = folder / name
        path.write_bytes(content)
        paths.append(str(path))

    def request(api, path, data=None, **kwargs):
        if data is not None:
            writes.append(path)
        return real(api,path,data,**kwargs)

    def choose(app, files):
        with patch("tkinter.filedialog.askopenfilenames",new=lambda *args, **kw:tuple(files)):
            app.attach_button.invoke()

    def pick(app, ident, *, event=True):
        ix = next(i for i,row in enumerate(app.thread_rows) if row["id"] == ident)
        app.threads.selection_clear(0, "end")
        app.threads.selection_set(ix)
        if event:
            app.threads.event_generate("<<ListboxSelect>>")

    def compose(app):
        return app.compose.get("1.0","end-1c")

    def remove_all(app):
        for old_size in range(app.attachment_list.size(),0,-1):
            app.root.update_idletasks()
            case.assertTrue(app.attachment_list.winfo_viewable())
            app.attachment_list.selection_clear(0,"end")
            app.attachment_list.selection_set(0)
            app.attachment_list.event_generate("<<ListboxSelect>>")
            app.attachment_remove.invoke()
            case.assertEqual(app.attachment_list.size(),old_size-1)

    def drive(app):
        nonlocal stage, task
        if not app.snapshot or app.active:
            return False
        if stage == 0:
            owners[:] = [real(app.api,BASE+"/threads",{"title":"同名会话"})["id"] for _ in range(2)]
            app.refresh(explicit=True)
        elif stage == 1:
            if app.chat_id != owners[0]:
                if any(row["id"]==owners[0] for row in app.thread_rows):
                    pick(app, owners[0])
                return False
            choose(app,paths)
        elif stage == 2:
            case.assertEqual(app.attachment_list.size(),3)
            case.assertEqual(compose(app),"")
            case.assertEqual(writes,[])
            button = getattr(app,"attachment_field_example",None)
            case.assertIsNotNone(button,"attached TXT/Word/XLSX had no discoverable offline field example")
            if not button.winfo_viewable():
                return False
            if mode == "send":
                app.root.focus_force()
                button.invoke()
                case.assertEqual(compose(app),EXAMPLE)
                case.assertEqual(app.compose.get("sel.first","sel.last"),"负责人")
                case.assertIs(app.root.focus_get(),app.compose)
                case.assertEqual(writes,[])
                # Explicitly change only the offered label. No submission
                # occurs when the button inserts text or when it is edited.
                start=app.compose.index("sel.first")
                app.compose.delete("sel.first","sel.last")
                app.compose.insert(start,KEY)
                case.assertEqual(compose(app),QUESTION)
                case.assertEqual(writes,[])
                app.send_button.invoke()
            else:
                entered="  不要覆盖\n "
                app.compose.insert("1.0",entered)
                button.invoke()  # before any later widget repaint
                case.assertEqual(compose(app),entered)
                case.assertEqual(writes,[])
                app.compose.focus_force()
                app.compose.delete("1.0","end")
                app.compose.event_generate("<KeyRelease>",keysym="BackSpace")
                stage=10
                return False
        elif stage == 3:
            link=real(app.api,thread_path(owners[0])+"/task-links")["tasks"]
            if not link or link[0]["state"]!="complete":
                app.refresh(explicit=True)
                return False
            task=link[0]["task_id"]
            if app.attachment_history_rows!=((task,"complete"),):
                app.refresh(explicit=True)
                return False
            case.assertEqual(len(writes),4)
            case.assertEqual(writes,[thread_path(owners[0])+"/attachment-batches"]+[f"/api/tasks/{task}/files"]*3)
            app.attachment_history_button.invoke()
            app.attachment_read.invoke()
        elif stage == 4:
            card=app.attachment_card.get("1.0","end-1c")
            for text in (f'3 份原件均记录为 "{VALUE}"','附件 1 · "盘点.txt" · 第 2 行',
                         '附件 2 · "交接.docx" · 正文第 2 段',
                         '附件 3 · "清单.xlsx" · 工作表 "项目"，字段 A6 / 值 B6',"未调用模型"):
                case.assertIn(text,card)
            case.assertNotIn("B3",card)
            case.assertEqual(compose(app),"")
            case.assertEqual(real(app.api,thread_path(owners[1])+"/task-links")["tasks"],[])
            case.assertEqual(len(real(app.api,"/api/tasks")["tasks"]),1)
            return True
        elif stage == 10:
            if not app.attachment_field_example.winfo_viewable():
                return False
            pick(app,owners[1],event=False)
            app.attachment_field_example.invoke()
            case.assertEqual(app.chat_id,owners[0])
            case.assertEqual(compose(app),"")
            case.assertEqual(writes,[])
            app.threads.event_generate("<<ListboxSelect>>")
        elif stage == 11:
            case.assertEqual(app.chat_id,owners[1])
            case.assertFalse(app.attachment_field_example.winfo_viewable())
            choose(app,paths[:1])
        elif stage == 12:
            case.assertEqual(app.attachment_list.size(),1)
            case.assertFalse(app.attachment_field_example.winfo_viewable())
            case.assertEqual(compose(app),"")
            remove_all(app)
            pick(app,owners[0])
        else:
            case.assertEqual(app.chat_id,owners[0])
            case.assertEqual(app.attachment_list.size(),3)
            if not app.attachment_field_example.winfo_viewable():
                return False
            case.assertEqual(compose(app),"")
            case.assertEqual(writes,[])
            remove_all(app)
            case.assertEqual(real(app.api,thread_path(owners[0])+"/task-links")["tasks"],[])
            case.assertEqual(real(app.api,thread_path(owners[1])+"/task-links")["tasks"],[])
            return True
        stage+=1
        return False

    with patch.object(AssistantAPI,"request",request), patch("server.ask_model",side_effect=AssertionError):
        case.run_app(folder/"ordinary.sqlite",drive)


@unittest.skipUnless(sys.platform=="linux" and os.getenv("DISPLAY") and os.getenv("DOT_TEST_PARENT_NETNS"),
                     "private native X display and isolated loopback required")
class NativeMixedFieldExample(unittest.TestCase):
    def check(self,mode):
        with TemporaryDirectory() as folder:
            result=subprocess.run([sys.executable,"-B",__file__,"--fixture",folder,mode],
                                  capture_output=True,text=True,timeout=35)
            self.assertEqual(result.returncode,0,result.stdout+result.stderr[-3000:])

    def test_user_edits_example_then_manual_send_has_all_three_actual_proofs(self):
        self.check("send")

    def test_never_overwrites_nonempty_or_uses_queued_new_selection_or_single_format(self):
        self.check("guard")


if __name__=="__main__":
    if len(sys.argv)==4 and sys.argv[1]=="--fixture":
        from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
        loopback_only_linux()
        exercise(Path(sys.argv[2]),sys.argv[3])
    else:
        unittest.main()

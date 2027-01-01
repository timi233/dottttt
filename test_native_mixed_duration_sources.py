"""Duration ranking keeps the exact original Word row and Excel cell discoverable."""
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch
from uuid import uuid4

from assistant_desktop import AssistantAPI, BASE, ChatAttachmentBatch, read_chat_attachments, submit_chat_attachments
from desktop import Desktop
from test_attachment_typed_field import book, cols
import test_native_chat_attachments as fixture
from test_native_chat_attachments import RecordingAPI
from test_task_alerts import running_service
from test_word_table_offline_field import DOCX_AVAILABLE, stock_table
from windows_launcher import InstalledWindow

FIELD = "交货周期"
Q = "这三份附件里，哪份附件的交货周期最短？"
WORD = "7个工作日"
EXCEL = "9工作日"


@skipUnless(DOCX_AVAILABLE and (os.getenv("DISPLAY") or sys.platform in ("darwin", "win32")),
            "native display and pinned stock Word fixture required")
class NativeDurationSources(TestCase):
    root = fixture.TestNativeChatAttachments.root
    pump = fixture.TestNativeChatAttachments.pump
    close = fixture.TestNativeChatAttachments.close

    def submit(self, root, home, control, *, refused=False):
        owner = control.request(BASE+"/threads", {"title":"交付周期核对"})["id"]
        paths = []
        for name, body in (
            ("报价.txt", ("交货周期：12工作日").encode()),
            ("报价.docx", stock_table((("字段","值"), ("备注","旁项不应显示")),
                                    (("字段","值"), ("旧交货周期","5工作日"), (FIELD,WORD)))),
            ("报价.xlsx", book(cols(3,"旧交货周期","2工作日"),cols(9,FIELD,"9自然日" if refused else EXCEL))[1]),
        ):
            path = home/name
            path.write_bytes(body)
            paths.append(path)
        items=read_chat_attachments(paths, (), field_tables=True)
        task,_=submit_chat_attachments(control,ChatAttachmentBatch(owner,Q,uuid4().hex,items),[])
        self.pump(root, lambda: control.task(task)["state"]=="complete")
        return owner,task

    def test_native_duration_rank_explicit_word_and_excel(self):
        root,app=self.root(),None
        try:
            with TemporaryDirectory() as folder, running_service(Path(folder,"state.sqlite")) as port, \
                    patch("server.ask_model",side_effect=AssertionError("offline")) as model:
                api,control=RecordingAPI(port),AssistantAPI(port)
                owner,task=self.submit(root,Path(folder),control)
                app=InstalledWindow(root,api)
                self.pump(root,lambda: app.chat_id==owner and not app.active and
                          app.attachment_history_rows==((task,"complete"),))
                app.compose.insert("1.0","草稿保留")
                app.attachment_history_button.invoke()
                app.attachment_read.invoke()
                card=lambda: app.attachment_card.get("1.0","end-1c")
                self.pump(root, lambda: "最短原文时长：" in card() and not app.active)
                report=card()
                self.assertIn('值 B9：「交货周期」 = "9工作日"', report)
                self.assertIn('正文第 2 张表，第 3 行',report)
                self.assertEqual(api.writes, [])
                self.assertEqual(tuple(app.attachment_table_choice["values"]),
                    ("附件 2 · 第 2 表 / 第 3 行","附件 3 · 项目!B9"))
                self.assertTrue(app.attachment_table_read.winfo_viewable())
                app.attachment_table_read.invoke()
                self.pump(root,lambda: "不是排版预览" in card() and not app.active)
                self.assertIn("值："+WORD,card())
                self.assertIn("第 2 张表，第 3 行",card())
                self.assertNotIn("旁项不应显示",card())
                self.assertEqual(api.writes,[(f"/api/tasks/{task}/sources/1",{},True)])
                app.attachment_table_choice.current(1)
                app.attachment_table_choice.event_generate("<<ComboboxSelected>>")
                root.update()
                self.assertEqual(card(),report)
                self.assertEqual(len(api.writes),1)
                app.attachment_table_read.invoke()
                self.pump(root,lambda: "常量原值" in card() and not app.active)
                self.assertIn("项目!B9："+EXCEL,card())
                self.assertNotIn("B3",card())
                self.assertNotIn(WORD,card())
                self.assertEqual(api.writes[-1],
                    (f"/api/tasks/{task}/sources/2/cell",{"sheet":"项目","cell":"B9"},True))
                self.assertEqual(len(api.writes),2)
                self.assertEqual(app.compose.get("1.0","end-1c"),"草稿保留")
                model.assert_not_called()
        finally:
            self.close(root,app)

    def test_workbench_duration_rank_explicit_word_row_and_no_refused_row(self):
        root=self.root()
        try:
            with TemporaryDirectory() as folder, running_service(Path(folder,"state.sqlite")) as port, \
                    patch("server.ask_model",side_effect=AssertionError("offline")) as model:
                api,control=RecordingAPI(port),AssistantAPI(port)
                _,task=self.submit(root,Path(folder),control)
                _,refused=self.submit(root,Path(folder),control,refused=True)
                view=Desktop(root,api)
                self.pump(root,lambda: task in view.items and refused in view.items and not view.busy)
                for key,expected in ((refused,"查看原文"),(task,"核对引用行")):
                    view.tree.selection_set(key)
                    self.pump(root,lambda: view.selected==key and not view.busy)
                    view.source_selection.current(1)
                    view.source_selection.event_generate("<<ComboboxSelected>>")
                    root.update()
                    self.assertEqual(view.source_btn.cget("text"),expected)
                    self.assertEqual(api.writes,[])
                view.prompt.insert("1.0","工作台草稿")
                view.source_btn.invoke()
                self.pump(root,lambda: not view.busy)
                output=view.output.get("1.0","end-1c")
                self.assertIn("仅显示本次核对字段",output)
                self.assertIn("值："+WORD,output)
                self.assertNotIn("旁项不应显示",output)
                self.assertEqual(api.writes,[(f"/api/tasks/{task}/sources/1",{},True)])
                view.source_btn.invoke()
                self.pump(root,lambda: not view.busy)
                self.assertNotIn("仅显示本次核对字段",view.output.get("1.0","end-1c"))
                self.assertEqual(view.prompt.get("1.0","end-1c"),"工作台草稿")
                model.assert_not_called()
        finally:
            for timer in root.tk.splitlist(root.tk.call("after","info")):
                root.after_cancel(timer)
            root.destroy()

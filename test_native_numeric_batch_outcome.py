"""The worker can finish while a whole-batch sum/ranking remains unanswered."""
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest import TestCase, skipUnless
from unittest.mock import patch

from assistant_desktop import AssistantAPI, _read_attachment_receipt, read_attachment_card, thread_path
from desktop import Desktop, LocalAPI, details, incomplete_field_listing_label
from test_attachment_typed_field import txt, word, book, cols
from test_task_alerts import running_service
import test_word_table_source_preview as fixture


SUM = "这三份附件的设备数量合计是多少？"
RANK = "这三份附件里哪份附件的「设备数量」最高？"


def originals(cell="39 件"):
    return (txt("设备数量：18 台"), word("设备数量：73 台"), book(cols(6, "设备数量", cell)))


class NativeNumericBatchOutcome(TestCase):
    start = fixture.WordTableSourcePreview.start
    call = fixture.WordTableSourcePreview.call

    def setUp(self):
        self.db = Path(self.enterContext(TemporaryDirectory())) / "batch.db"
        self.model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline only")))
        self.addCleanup(self.model.assert_not_called)

    def test_both_refusals_success_control_and_cold_exports(self):
        states = []
        with running_service(self.db) as port:
            for question, cell, expected, card_label in ((SUM, "39 件", "未能合计", "未能合计"),
                                                         (RANK, "39 件", "未能排名", "未能排名"),
                                                         (SUM, "39 台", "已完成", "原文核对"),
                                                         (RANK, "39 台", "已完成", "原文核对")):
                with self.subTest(question=question, cell=cell):
                    path, thread, result = self.start(port, originals(cell), prompt=question)
                    key = path.rsplit("/", 1)[-1]
                    state = LocalAPI(port).task(key)
                    self.assertEqual((state["state"], state["result"]), ("complete", result))
                    self.assertTrue(details(state).startswith("状态："+expected), details(state).splitlines()[0])
                    client = AssistantAPI(port)
                    card = read_attachment_card(client, thread, key)
                    self.assertTrue(card.startswith(card_label+" · 3 份附件\n"), card.splitlines()[0])
                    if expected != "已完成":
                        self.assertIn("单位不一致", card)
                        epoch = client.request(thread_path(thread)+"/history-head")["epoch"]
                        receipt = _read_attachment_receipt(client,thread,key,"complete",epoch)
                        self.assertIn(expected,receipt)
                        for private in ("18 台", "73 台", "39 件"):
                            self.assertNotIn(private,card)
                            self.assertNotIn(private,receipt)
                    else:
                        self.assertIn("130 台" if question == SUM else "最高原文数值", card)
                    status, md = self.call(port,path+"/result.md")
                    self.assertEqual(status,200)
                    self.assertIn(result["text"].encode(),md)
                    states.append((path,result,md))
        with running_service(self.db) as port:
            for path,result,md in states:
                self.assertEqual(self.call(port,path)[1]["result"],result)
                self.assertEqual(self.call(port,path+"/result.md"),(200,md))

    def test_report_body_or_other_mode_is_not_a_numeric_disposition(self):
        head = "未合计：整批原件不满足条件，不显示部分值或小计。"
        manifest = [{"filename":n,"sha256":h} for n,_,h in originals()]
        body = head+"\n单位不一致；不换算，也不补全未标注的单位。\n未调用模型。"
        for mode,files,text in (("offline",manifest,body),("literal-fields",manifest,head),
                                ("literal-fields",manifest,"「备注」原文：\n"+body),
                                ("literal-fields",manifest,body+" 其他"),
                                ("literal-fields",manifest[:1],body)):
            self.assertFalse(incomplete_field_listing_label({"mode":mode,"files":files,"text":text}))

    @skipUnless(sys.platform=="linux" and os.getenv("DISPLAY") and os.getenv("DOT_TEST_PARENT_NETNS"),
                "private Linux Tk/loopback fixture required")
    def test_actual_workbench_tree_and_details_on_refresh(self):
        # Keep Tk destruction on its own process/main thread; a subsequent
        # service worker must not become the thread collecting its Tk objects.
        if not os.environ.get("DOT_NUMERIC_OUTCOME_TK_CHILD"):
            proc = subprocess.run([sys.executable,"-B","-m","unittest",self.id()],
                                  env={**os.environ,"DOT_NUMERIC_OUTCOME_TK_CHILD":"1"},
                                  stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,timeout=25)
            self.assertEqual(proc.returncode,0,proc.stdout)
            return
        from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
        import tkinter as tk
        loopback_only_linux()
        with running_service(self.db) as port:
            task,_,result = self.start(port, originals(), prompt=SUM)
            key = task.rsplit("/",1)[-1]
            root = tk.Tk()
            try:
                app = Desktop(root,LocalAPI(port))
                deadline = monotonic()+8
                while monotonic()<deadline:
                    root.update()
                    if not app.busy and app.selected==key and app.tree.exists(key):
                        break
                    sleep(.015)
                self.assertEqual(app.selected,key)
                self.assertTrue(app.tree.item(key,"text").startswith("未能合计  ·  "),app.tree.item(key,"text"))
                text = app.output.get("1.0","end-1c")
                self.assertTrue(text.startswith("状态：未能合计"),text.splitlines()[0])
                self.assertIn(result["text"],text)
            finally:
                root.destroy()

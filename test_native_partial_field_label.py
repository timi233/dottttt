"""Native views label a terminal but partially verified field request truthfully."""
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic,sleep
from unittest import TestCase,skipUnless
from unittest.mock import patch

from assistant_desktop import AssistantAPI,read_attachment_card
from desktop import Desktop,LocalAPI,details
from test_mixed_field_values import Q,material
from test_task_alerts import running_service
import test_word_table_source_preview as fixture


class NativePartialFieldLabel(TestCase):
    call=fixture.WordTableSourcePreview.call
    start=fixture.WordTableSourcePreview.start

    def setUp(self):
        self.path=Path(self.enterContext(TemporaryDirectory()))/"fixture.sqlite"
        self.model=self.enterContext(patch("server.ask_model",side_effect=AssertionError("offline only")))

    def make(self,port):
        return self.start(port,material(missing=True,duplicate=True),prompt=Q)

    def test_actual_native_selected_report_has_partial_heading_and_keeps_saved_result(self):
        with running_service(self.path) as port:
            path,thread,result=self.make(port)
            task=path.rsplit("/",1)[-1]
            api=LocalAPI(port)
            before=api.task(task)
            self.assertEqual(before["state"],"complete")  # worker done; fields incomplete
            self.assertIn("部分核对",before["result"]["text"])
            md=self.call(port,path+"/result.md")
            self.assertTrue(details(before).startswith("状态：部分核对"))
            card=read_attachment_card(AssistantAPI(port),thread,task)
            self.assertTrue(card.startswith("部分核对 · 3 份附件\n"))
            self.assertIn("完整字段 1/3",card)
            for hidden in ("MDL-712","MDL-714","MDL-716","MDL-729","000915","000916","917"):
                self.assertNotIn(hidden,card)
            self.assertEqual(api.task(task),before)
            self.assertEqual(self.call(port,path+"/result.md"),md)
            self.assertIn(result["text"],card)
        self.model.assert_not_called()

    @skipUnless(sys.platform=="linux" and os.getenv("DISPLAY") and os.getenv("DOT_TEST_PARENT_NETNS"),
                "private Linux Tk/loopback fixture required")
    def test_native_workbench_list_and_selected_card_truthful_after_actual_refresh(self):
        from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
        import tkinter as tk
        loopback_only_linux()
        with running_service(self.path) as port:
            path,_,result=self.make(port)
            task=path.rsplit("/",1)[-1]
            root=tk.Tk()
            try:
                app=Desktop(root,LocalAPI(port))
                deadline=monotonic()+8
                while monotonic()<deadline:
                    root.update()
                    if not app.busy and app.selected==task and app.tree.exists(task):
                        break
                    sleep(.015)
                self.assertEqual(app.selected,task)
                self.assertTrue(app.tree.item(task,"text").startswith("部分核对  ·  "))
                body=app.output.get("1.0","end-1c")
                self.assertTrue(body.startswith("状态：部分核对"))
                self.assertIn(result["text"],body)
                self.assertEqual(LocalAPI(port).task(task)["result"],result)
            finally:
                root.destroy()
        self.model.assert_not_called()

"""A real native owner chooses the bounded text filter without sending the files."""
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI, BASE, thread_path
from evidence.desktop import test_ordinary_memory_native as native
from test_attachment_typed_field import word

BUTTON = "填入精确筛选示例"


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY") and os.getenv("DOT_TEST_PARENT_NETNS"),
                     "isolated native Tk required")
class CountedFilterNative(unittest.TestCase):
    def test_native_text_example_edits_no_send_no_second_read_and_fail_closed(self):
        from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
        loopback_only_linux()
        folder = Path(self.enterContext(TemporaryDirectory()))
        paths = [folder/"订单.TXT", folder/"记录.md", folder/"说明.LOG"]
        office = folder/"普通正文.docx"
        office.write_bytes(word("示例：合成材料")[1])
        csv = folder/"记录.csv"
        csv.write_text("a,b",encoding="utf-8")
        for p in paths:
            p.write_text("独立字段：不同测试值", encoding="utf-8")
        owners, writes, requests, stage = [], [], [], 0
        real = AssistantAPI.request
        def api(client, path, data=None, **kwargs):
            requests.append(path)
            if data is not None:
                writes.append(path)
            return real(client, path, data, **kwargs)
        self.enterContext(patch.object(AssistantAPI, "request", api))
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("unexpected inference")))
        def attach(app, items):
            with patch("tkinter.filedialog.askopenfilenames",return_value=tuple(str(x) for x in items)):
                app.attach_button.invoke()
        def pick(app, ident, *, dispatch):
            row = next(i for i, val in enumerate(app.thread_rows) if val["id"] == ident)
            app.threads.selection_clear(0,"end")
            app.threads.selection_set(row)
            if dispatch:
                app.threads.event_generate("<<ListboxSelect>>")
        def visible(app):
            # A completed real file-picker callback may have packed the parent
            # and button before X11 maps them. Flush idle geometry exactly
            # once; do not poll, wait, or dispatch queued input events.
            app.root.update_idletasks()
            def walk(w):
                for child in w.winfo_children():
                    yield child
                    yield from walk(child)
            return [x for x in walk(app.chat_tab) if x.winfo_class() == "TButton" and
                    x.cget("text") == BUTTON and x.winfo_viewable()]
        def remove(app, index):
            app.attachment_list.selection_clear(0, "end")
            app.attachment_list.selection_set(index)
            app.attachment_list.event_generate("<<ListboxSelect>>")
            app.attachment_remove.invoke()
        def drive(app):
            nonlocal stage
            if not app.snapshot or app.active:
                return False
            def draft():
                return app.compose.get("1.0", "end-1c")
            if stage == 0:
                owners[:] = [real(app.api, BASE+"/threads", {"title":"同名会话"})["id"] for _ in range(2)]
                app.refresh(explicit=True)
            elif stage == 1:
                if app.chat_id != owners[0]:
                    if any(t["id"] == owners[0] for t in app.thread_rows):
                        pick(app, owners[0], dispatch=True)
                    return False
                attach(app, paths[:1])
            elif stage == 2:
                self.assertEqual(app.attachment_list.size(),1)
                self.assertEqual(visible(app),[])
                attach(app, paths[1:])
            elif stage == 3:
                self.assertEqual(app.attachment_list.size(),3)
                self.assertEqual(draft(),"")
                found = visible(app)
                self.assertEqual(len(found),1,"A three-text batch has no visible exact filter example")
                self.assertIn("若每份都是 UTF-8 纯文本", app.attachment_notice.get())
                action, = found
                # A changed thread selection can precede its queued event.
                pick(app, owners[1], dispatch=False)
                action.invoke()
                self.assertEqual(draft(),"")
                pick(app, owners[0], dispatch=True)
                app.compose.focus_force()
                app.compose.event_generate("<KeyRelease>", keysym="Left")
            elif stage == 4:
                action, = visible(app)
                # Even before the KeyRelease repaint, respect whitespace-only user text.
                app.compose.insert("1.0","  \n")
                action.invoke()
                self.assertEqual(draft(),"  \n")
                app.compose.delete("1.0","end")
                app.compose.focus_force()
                app.compose.event_generate("<KeyRelease>",keysym="BackSpace")
            elif stage == 5:
                action, = visible(app)
                before = len(requests)
                action.focus_force()
                with patch("assistant_desktop.read_chat_attachments", side_effect=AssertionError("must not reread")), \
                     patch("assistant_desktop.os.open", side_effect=AssertionError("must not reopen")):
                    action.invoke()
                self.assertEqual(draft(),"这三份附件中，「验收状态」等于「通过」的是哪些？")
                self.assertIs(app.root.focus_get(), app.compose)
                self.assertEqual(app.compose.get("sel.first","sel.last"),"验收状态")
                self.assertIn("尚未提交", app.status.get())
                self.assertEqual(len(requests),before)
                self.assertEqual(visible(app),[])
                app.compose.replace("sel.first","sel.last","状态")
                self.assertIn("「状态」", draft())
                self.assertEqual(writes,[])
                app.compose.delete("1.0","end")
                attach(app,[office])
            elif stage == 6:
                self.assertEqual(app.attachment_list.size(),4)
                self.assertEqual(visible(app),[])
                remove(app,3)
                attach(app,[csv])
            else:
                self.assertEqual(app.attachment_list.size(),4)
                self.assertEqual(visible(app),[])
                while app.attachment_list.size():
                    remove(app,0)
                for owner in owners:
                    self.assertEqual(real(app.api,thread_path(owner)+"/task-links")["tasks"],[])
                self.assertEqual(writes,[])
                model.assert_not_called()
                return True
            stage += 1
            return False
        native.OrdinaryMemoryNative().run_app(folder/"native.sqlite",drive)

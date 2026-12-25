"""Real Linux Tk sidebar plus first-party HTTP/SQLite with same-title conversations."""
from contextlib import closing
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

from assistant_desktop import BASE
from assistant_store import AssistantStore
from evidence.desktop import test_ordinary_memory_native as native


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY"), "requires native X11")
class ChatListContinuity(unittest.TestCase):
    def setUp(self):
        self.db = Path(self.enterContext(TemporaryDirectory())) / "ordinary.sqlite"
        with closing(AssistantStore(self.db)) as store:
            self.ids = []
            for i in range(74):
                tid = store.new_thread("同名会话")["id"]
                self.ids.insert(0, tid)
                store.append(tid, "user", f"记录 {tid}")

    @staticmethod
    def click_row(app, i):
        box = app.threads
        box.see(i)
        app.root.update_idletasks()
        _, y, _, h = box.bbox(i)
        box.focus_force()
        box.event_generate("<ButtonPress-1>", x=7, y=y+h//2)
        box.event_generate("<ButtonRelease-1>", x=7, y=y+h//2)

    def test_new_thread_arrives_then_down_uses_displayed_conversation(self):
        step = 0
        target, adjacent = self.ids[35:37]
        draft = "这条只属于原会话的未发草稿"

        def driver(app):
            nonlocal step
            if not app.snapshot or app.active:
                return False
            box = app.threads
            if step == 0:
                self.click_row(app, 35)
            elif step == 1:
                self.assertEqual(app.chat_id, target)
                self.assertIn(target, app.history.get("1.0", "end-1c"))
                app.compose.insert("1.0", draft)
                app.api.request(BASE + "/threads", {"title": "同名会话"})
                app.refresh()
            elif step == 2:
                self.assertEqual(len(app.thread_rows), 75)
                self.assertEqual(app.chat_id, target)
                self.assertEqual(box.curselection(), (36,))
                box.event_generate("<KeyPress-Down>")
            elif step == 3:
                self.assertEqual(app.chat_id, adjacent, "Down jumped to an unrelated conversation after poll")
                self.assertEqual(box.curselection(), (37,))
                self.assertIn(adjacent, app.history.get("1.0", "end-1c"))
                self.assertEqual(app.compose.get("1.0", "end-1c"), "")
                box.event_generate("<KeyPress-Up>")
            else:
                self.assertEqual(app.chat_id, target)
                self.assertEqual(app.compose.get("1.0", "end-1c"), draft)
                return True
            step += 1
            return False
        native.OrdinaryMemoryNative().run_app(self.db, driver, discard_verified_text=True)

    def test_browsing_other_rows_does_not_snap_back_on_snapshot(self):
        step = 0
        top = None
        def driver(app):
            nonlocal step, top
            if not app.snapshot or app.active:
                return False
            box = app.threads
            if step == 0:
                app.compose.insert("1.0", "当前会话草稿")
                box.yview(40)
                app.root.update_idletasks()
                self.assertIsNone(box.bbox(0))
                top = app.thread_rows[box.nearest(0)]["id"]
                self.assertNotEqual(top, self.ids[0])
                app.api.request(BASE + "/threads", {"title": "同名会话"})
                app.refresh()
            else:
                self.assertEqual(app.thread_rows[box.nearest(0)]["id"], top, "poll scrolled away from browsing position")
                self.assertEqual(app.chat_id, self.ids[0])
                self.assertEqual(box.curselection(), (1,))
                self.assertEqual(app.compose.get("1.0", "end-1c"), "当前会话草稿")
                self.assertIn(self.ids[0], app.history.get("1.0", "end-1c"))
                return True
            step += 1
            return False
        native.OrdinaryMemoryNative().run_app(self.db, driver, discard_verified_text=True)

    def test_undo_is_local_to_the_visible_chat_draft(self):
        step = 0
        a, b = self.ids[35:37]
        secret = "仅甲会话可见的未发送草稿"
        other = "仅乙会话草稿"

        def undo(app):
            app.compose.focus_force()
            app.compose.event_generate("<<Undo>>")

        def driver(app):
            nonlocal step
            if not app.snapshot or app.active:
                return False
            if step == 0:
                self.click_row(app, 35)
            elif step == 1:
                self.assertEqual(app.chat_id, a)
                app.compose.insert("1.0", secret)
                self.click_row(app, 36)
            elif step == 2:
                self.assertEqual(app.chat_id, b)
                self.assertEqual(app.compose.get("1.0", "end-1c"), "")
                undo(app)
            elif step == 3:
                self.assertEqual(app.compose.get("1.0", "end-1c"), "",
                                 "Undo in the second chat must never expose the first chat's draft")
                self.assertEqual(app.typed[a], secret)
                # Undo still works for ordinary edits made in this conversation.
                app.compose.insert("1.0", other)
                undo(app)
            elif step == 4:
                self.assertEqual(app.compose.get("1.0", "end-1c"), "")
                app.compose.insert("1.0", other)
                self.click_row(app, 35)
            elif step == 5:
                self.assertEqual(app.chat_id, a)
                self.assertEqual(app.compose.get("1.0", "end-1c"), secret)
                undo(app)
            elif step == 6:
                self.assertEqual(app.compose.get("1.0", "end-1c"), secret)
                self.click_row(app, 36)
            else:
                self.assertEqual(app.chat_id, b)
                self.assertEqual(app.compose.get("1.0", "end-1c"), other)
                for ident in (a, b):
                    record = app.api.request(BASE + "/threads/" + ident)
                    self.assertEqual([m["text"] for m in record["messages"]], [f"记录 {ident}"])
                return True
            step += 1
            return False

        native.OrdinaryMemoryNative().run_app(self.db, driver, discard_verified_text=True)

"""Ordinary native follow-up identity cues at compact desktop width."""
from contextlib import closing
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI, BASE
from assistant_store import AssistantStore
from evidence.desktop import test_ordinary_memory_native as native


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY"), "actual native Tk required")
class NativeFollowupIdentity(unittest.TestCase):
    def test_equal_long_titles_show_next_step_and_keep_exact_selected_record(self):
        from tkinter.font import Font

        db = Path(self.enterContext(TemporaryDirectory())).resolve() / "followups.sqlite"
        title = "同一个长标题" * 18
        due = "2097-05-07T09:30:00Z"
        step_a, step_b = "核对甲方合成记录", "联系乙方合成记录"
        with closing(AssistantStore(db)) as store:
            a = store.new_followup(title, step_a, due)
            b = store.new_followup(title, step_b)
            c = store.new_followup(title, step_a)
            d = store.new_followup("另一件待办", "另一个步骤")
        by_id = {row["id"]: row for row in (a, b, c, d)}
        snapshots, posts = [], []
        real = AssistantAPI.request

        def wire(api, path, data=None, **kwargs):
            if data is not None:
                posts.append((path, data))
            return real(api, path, data, **kwargs)

        def drive(app):
            if not app.snapshot or app.active:
                return False
            frame, _, box, detail = app.panels["followups"]
            if not snapshots:
                app.root.geometry("700x500")
                app.tabs.select(frame)
                app.root.update_idletasks()
                self.assertEqual((app.root.winfo_width(), app.root.winfo_height()), (700, 500))
                self.assertTrue(box.winfo_viewable())
                rows = app.snapshot["followups"]
                self.assertEqual({row["id"]: row for row in rows}, by_id)
                labels = {row["id"]: box.get(i) for i, row in enumerate(rows)}
                self.assertEqual(len(set(labels.values())), 4, "same-title follow-ups must be visibly distinguishable")
                font = Font(root=app.root, font=box.cget("font"))
                for row in (a, b, c):
                    cue = f"待跟进 · {row['id'][:8]} · 下一步：{row['next_step']}"
                    self.assertTrue(labels[row["id"]].startswith(cue + "    "), labels[row["id"]])
                    self.assertLessEqual(font.measure(cue) + 8, box.winfo_width(),
                                         "the step/identity cue must fit the visible compact list")
                self.assertEqual(labels[d["id"]], "待跟进    另一件待办")
                chosen = next(i for i, row in enumerate(rows) if row["id"] == b["id"])
                box.selection_clear(0, "end")
                box.selection_set(chosen)
                box.activate(chosen)
                box.event_generate("<<ListboxSelect>>")
                self.assertEqual(app.selected_record("followups"), b)
                visible = detail.get("1.0", "end-1c")
                self.assertIn(title, visible)
                self.assertIn("下一步：" + step_b, visible)
                self.assertIn("跟进编号：" + b["id"], visible)
                self.assertIn("关联提醒：未设置提醒", visible)
                self.assertNotIn(step_a, visible)
                self.assertNotIn(a["id"], visible)
                snapshots.append(visible)
                app.refresh(True)
                return False
            self.assertEqual(app.selected_record("followups"), b)
            self.assertEqual(detail.get("1.0", "end-1c"), snapshots[0])
            self.assertEqual({row["id"]: row for row in app.snapshot["followups"]}, by_id)
            self.assertEqual(posts, [])
            return True

        with patch.object(AssistantAPI, "request", wire):
            native.OrdinaryMemoryNative().run_app(db, drive)
        self.assertEqual(posts, [])

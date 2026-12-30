"""Native memory list shows the differing words in otherwise identical previews."""
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI, BASE
from evidence.desktop import test_ordinary_memory_native as native
from test_native_memory_keyboard_cancel import activate


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY") and os.getenv("DOT_TEST_PARENT_NETNS"),
                     "isolated Linux native display and loopback required")
class SimilarMemoryCaptions(unittest.TestCase):
    def test_choose_specific_copy_by_its_differing_words_then_cancel_or_edit(self):
        from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
        loopback_only_linux()
        ui = native.OrdinaryMemoryNative()
        head = "周末出行计划，先集合再按名单安排交通。" * 6
        tail = "。回程统一安排，提前十分钟集合。" * 4
        east, west = [head + place + tail for place in ("东区停车场", "西区停车场")]
        draft = "这段会话草稿\n不能发送或弄丢。"
        real, note = AssistantAPI.request, BASE + "/memory"
        writes, phase, records = [], 0, []

        def observe(api, path, data=None, **kwargs):
            if data is not None:
                writes.append((path, data.copy()))
            return real(api, path, data, **kwargs)

        def visit(app):
            nonlocal phase
            if not app.snapshot or app.active:
                return False
            if phase == 0:
                records.extend(real(app.api, note, {"text": body}) for body in (west, east, west))
                app.compose.insert("1.0", draft)
                app.refresh()
            elif phase == 1:
                app.root.geometry("700x500")
                frame, box, detail = ui.open_panel(app)
                app.root.update()
                def labels():
                    return dict(zip((r["id"] for r in app._memory_rows), box.get(0, "end")))
                before = labels()
                older, middle, newer = (r["id"] for r in records)
                self.assertIn("东区停车场", before[middle], "the identifying word was hidden by the shared 56-character prefix")
                from tkinter.font import Font
                font = Font(root=app.root, font=box.cget("font"))
                for ident, place in ((older, "西区停车场"), (middle, "东区停车场"), (newer, "西区停车场")):
                    label = before[ident]
                    self.assertLess(font.measure(label[:label.index(place) + len(place)]), box.winfo_width() - 8)
                    self.assertIn("周末出行计划", label)
                for ident, ordinal in ((older, "1 / 2"), (newer, "2 / 2")):
                    self.assertIn("西区停车场", before[ident])
                    self.assertIn(ordinal, before[ident])
                    self.assertLess(before[ident].index("西区停车场"), 30)
                app._memory_search_entry.insert(0, "西区停车场")
                cur = labels()
                self.assertEqual(cur, {k: before[k] for k in (older, newer)})
                choice = next(i for i, txt in enumerate(box.get(0, "end")) if "1 / 2" in txt)
                box.selection_clear(0, "end")
                box.selection_set(choice)
                box.event_generate("<<ListboxSelect>>")
                app.root.update_idletasks()
                self.assertEqual(app.selected_record("memory"), records[0])
                self.assertIn(west, detail.get("1.0", "end-1c"))
                ui.click(frame, "清除查找")
                self.assertEqual(app.selected_record("memory"), records[0])
                activate(app, ui, "编辑记忆", "编辑所选", "这条不要写入", "取消")
            elif phase == 2:
                self.assertEqual(writes, [])
                self.assertCountEqual(real(app.api, BASE)["memory"], records)
                self.assertEqual(app.selected_record("memory"), records[0])
                activate(app, ui, "编辑记忆", "编辑所选", west + "次选南门", "保存")
            else:
                self.assertEqual([(p, d["id"], d["text"]) for p, d in writes],
                                 [(note, records[0]["id"], west + "次选南门")])
                self.assertCountEqual(real(app.api, BASE)["memory"],
                                      [{**records[0], "text": west + "次选南门"}, *records[1:]])
                app.tabs.select(app.chat_tab)
                self.assertEqual(app.compose.get("1.0", "end-1c"), draft)
                self.assertFalse(real(app.api, BASE)["threads"])
                return True
            phase += 1
            return False

        with TemporaryDirectory() as tmp, patch.object(AssistantAPI, "request", observe), patch(
                "server.ask_model", side_effect=AssertionError("no inference")):
            ui.run_app(Path(tmp) / "synthetic.sqlite", visit, discard_verified_text=True)

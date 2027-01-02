"""Finding a note by its Unicode-equivalent spelling must not rewrite it."""
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI, BASE
from evidence.desktop import test_ordinary_memory_native as native


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY") and os.getenv("DOT_TEST_PARENT_NETNS"),
                     "private native X11 and loopback required")
class NativeMemoryUnicodeFind(unittest.TestCase):
    def test_normalized_search_keeps_distinct_literal_rows_and_edits_only_chosen_id(self):
        from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
        loopback_only_linux()
        ui = native.OrdinaryMemoryNative()
        path = BASE + "/memory"
        texts = ("东馆：Ｃａｆｅ\u0301／ＡＢ１２", "西馆：café/ab12", "北馆：cafe/ab12")
        corrected = texts[0] + "，周五取件"
        records, writes = [], []
        real = AssistantAPI.request
        phase = 0

        def observe(api, route, data=None, **kwargs):
            if data is not None:
                writes.append((route, data.copy()))
            return real(api, route, data, **kwargs)

        def drive(app):
            nonlocal phase
            if not app.snapshot or app.active:
                return False
            _, box, detail = ui.open_panel(app)
            if phase == 0:
                records.extend(real(app.api, path, {"text": t}) for t in texts)
                app.refresh()
            elif phase == 1:
                self.assertEqual(app.selected_record("memory"), records[2])
                with patch.object(app.api, "request", side_effect=AssertionError("local find must not request")):
                    entry = app._memory_search_entry
                    entry.insert(0, "CAFÉ/AB12")
                    self.assertEqual(list(box.get(0, "end")), [texts[1], texts[0]])
                    self.assertEqual(entry.get(), "CAFÉ/AB12")
                    self.assertEqual(app._memory_count.cget("text"), "找到 2 / 3 条")
                    self.assertIsNone(app.selected_record("memory"))
                    self.assertTrue(all(b.instate(["disabled"]) for b in app._memory_buttons))
                    entry.delete(0, "end")
                    entry.insert(0, "ＣＡＦｅ\u0301／ａｂ１２")
                    self.assertEqual(list(box.get(0, "end")), [texts[1], texts[0]])
                    box.selection_set(1)
                    box.event_generate("<<ListboxSelect>>")
                    self.assertEqual(app.selected_record("memory"), records[0])
                    self.assertEqual(detail.get("1.0", "end-1c"), texts[0])
                self.assertEqual(writes, [])
                ui.edit_dialog(app, "编辑所选", title="编辑记忆", default=texts[0], value=corrected)
            else:
                self.assertEqual([(p, v["id"], v["text"]) for p, v in writes],
                                 [(path, records[0]["id"], corrected)])
                self.assertEqual(real(app.api, BASE)["memory"],
                                 [records[2], records[1], {**records[0], "text": corrected}])
                return True
            phase += 1
            return False

        with TemporaryDirectory() as tmp, patch.object(AssistantAPI, "request", observe), patch(
                "server.ask_model", side_effect=AssertionError("no inference")):
            ui.run_app(Path(tmp) / "notes.sqlite", drive)

    def test_separate_keywords_find_one_complete_note_not_a_union_of_notes(self):
        from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
        loopback_only_linux()
        ui = native.OrdinaryMemoryNative()
        bodies = ("东馆取件单 Ｃ１２\n下周五带上回执", "西馆参考 C12", "东馆已取消")
        records = []
        real = AssistantAPI.request

        def drive(app):
            if not app.snapshot or app.active:
                return False
            if not records:
                records.extend(real(app.api, BASE + "/memory", {"text": t}) for t in bodies)
                app.refresh()
                return False
            _, box, detail = ui.open_panel(app)
            query = app._memory_search_entry
            query.focus_force()
            app.root.update()
            before_draft = "留在会话里的文字"
            app.compose.insert("1.0", before_draft)
            with patch.object(app.api, "request", side_effect=AssertionError("local search must not request")):
                query.insert(0, "周五　c12 东馆")
                self.assertEqual(tuple(box._row_ids), (records[0]["id"],), "each keyword must match the same note")
                self.assertFalse(box.curselection())
                self.assertTrue(all(b.instate(["disabled"]) for b in app._memory_buttons))
                query.event_generate("<Down>")
                app.root.update()
                self.assertEqual(app.selected_record("memory"), records[0])
                self.assertEqual(detail.get("1.0", "end-1c"), bodies[0])
                query.delete(0, "end")
                query.insert(0, "西馆 周五")
                self.assertEqual(box.size(), 0, "tokens in different notes cannot be combined")
                self.assertIsNone(app.selected_record("memory"))
                self.assertTrue(all(b.instate(["disabled"]) for b in app._memory_buttons))
                self.assertEqual(app.compose.get("1.0", "end-1c"), before_draft)
            self.assertEqual(real(app.api, BASE)["memory"], list(reversed(records)))
            return True

        with TemporaryDirectory() as tmp, patch("server.ask_model", side_effect=AssertionError("no inference")):
            ui.run_app(Path(tmp) / "notes.sqlite", drive, discard_verified_text=True)

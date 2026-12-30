"""Explicitly pasting a multiline exception into an existing single-line memory."""
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI, BASE
from evidence.desktop import test_ordinary_memory_native as native


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY") and os.getenv("DOT_TEST_PARENT_NETNS"),
                     "requires actual isolated X11 and loopback")
class MemoryPaste(unittest.TestCase):
    def test_review_pasted_lines_cancel_then_save_exact_selected_memory(self):
        from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
        loopback_only_linux()
        ui, real = native.OrdinaryMemoryNative(), AssistantAPI.request
        path = BASE + "/memory"
        old, other, inserted = "习惯：占位。", "习惯：北区。", "南区🐸\n\n例外：人工确认"
        expected = "习惯：" + inserted + "\n。"
        phase, writes, records = 0, [], []

        def observe(api, where, data=None, **kw):
            if data is not None:
                writes.append((where, dict(data)))
            return real(api, where, data, **kw)

        def exercise(app, save):
            errors = []
            def fill():
                dialog = next((w for w in app.root.winfo_children() if w.winfo_class() == "Toplevel"
                               and w.title() == "编辑记忆" and w.winfo_viewable() and w.grab_current() is w), None)
                if dialog is None:
                    app.root.after(15, fill)
                    return
                try:
                    entry = dialog.entry
                    self.assertEqual(entry.get(), old)
                    entry.focus_force()
                    entry.selection_clear()
                    entry.icursor(3)
                    entry.selection_range(3, 5)
                    # This is a real Tk clipboard paste, not insertion into the editor.
                    app.root.clipboard_clear()
                    app.root.clipboard_append(inserted)
                    dialog.update()
                    entry.event_generate("<<Paste>>")
                    dialog.update()
                    field = dialog.entry
                    self.assertEqual(field.winfo_class(), "Text", "pasted lines are still hidden in a one-line Entry")
                    self.assertIs(dialog.focus_get(), field)
                    self.assertEqual(field.get("1.0", "end-1c"), "习惯：" + inserted + "。")
                    self.assertEqual(field.get("1.0", "insert"), "习惯：" + inserted)
                    self.assertTrue(all(field.dlineinfo(i) for i in ("1.0", "2.0", "3.0")))
                    field.event_generate("<KeyPress-Return>")
                    self.assertEqual(field.get("1.0", "end-1c"), expected)
                    self.assertFalse(writes)
                    ui.click(dialog, "保存" if save else "取消")
                except Exception as exc:
                    errors.append(exc)
                    if dialog.winfo_exists():
                        dialog.cancel()
            def timeout():
                errors.append(AssertionError("edit dialog did not settle"))
                for w in app.root.winfo_children():
                    if w.winfo_class() == "Toplevel":
                        w.cancel()
            alarm = app.root.after(3000, timeout)
            try:
                app.root.after(10, fill)
                ui.click(app.panels["memory"][0], "编辑所选")
            finally:
                app.root.after_cancel(alarm)
            if errors:
                raise errors[0]

        def visit(app):
            nonlocal phase
            if not app.snapshot or app.active:
                return False
            if phase == 0:
                records.extend(real(app.api, path, {"text": t}) for t in (old, other))
                app.compose.insert("1.0", "独立草稿")
                app.refresh()
            elif phase == 1:
                if len(app.snapshot["memory"]) != 2:
                    return False
                _, box, _ = ui.open_panel(app)
                idx = [r["id"] for r in app._memory_rows].index(records[0]["id"])
                box.selection_clear(0, "end")
                box.selection_set(idx)
                box.event_generate("<<ListboxSelect>>")
                app.root.update_idletasks()
                exercise(app, False)
            elif phase == 2:
                self.assertFalse(writes)
                self.assertCountEqual(real(app.api, BASE)["memory"], records)
                exercise(app, True)
            else:
                self.assertEqual([(p, d["id"], d["text"]) for p,d in writes], [(path, records[0]["id"], expected)])
                self.assertCountEqual(real(app.api, BASE)["memory"], [{**records[0], "text": expected}, records[1]])
                self.assertEqual(app.compose.get("1.0", "end-1c"), "独立草稿")
                return True
            phase += 1
            return False
        with TemporaryDirectory() as tmp, patch.object(AssistantAPI, "request", observe), patch(
                "server.ask_model", side_effect=AssertionError("offline only")):
            ui.run_app(Path(tmp) / "synthetic.sqlite", visit, discard_verified_text=True)

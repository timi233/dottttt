"""Multiline PRIMARY drag-selection must not turn Return into a memory write."""
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI, BASE
from evidence.desktop import test_ordinary_memory_native as native


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY") and os.getenv("DOT_TEST_PARENT_NETNS"),
                     "requires actual isolated X11 and loopback")
class NativeMemoryPrimaryPaste(unittest.TestCase):
    def test_middle_paste_then_return_edits_only_until_explicit_save(self):
        from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
        loopback_only_linux()
        ui, real = native.OrdinaryMemoryNative(), AssistantAPI.request
        original, other = "北区：", "北区：二组"
        inserted = "先确认𠮷\n再派单"
        initial = original + inserted
        complete = initial + "\n补充备注"
        records, posts = [], []
        phase = 0

        def wire(api, path, data=None, **kw):
            if data is not None:
                posts.append((path, data.copy()))
            return real(api, path, data, **kw)

        def edit(app, save):
            errors = []
            def fill():
                dialog = next((w for w in app.root.winfo_children() if w.winfo_class() == "Toplevel"
                               and w.title() == "编辑记忆" and w.winfo_viewable() and w.grab_current() is w), None)
                if dialog is None:
                    app.root.after(10, fill)
                    return
                try:
                    entry = dialog.entry
                    entry.focus_force()
                    entry.selection_clear()
                    # A real selection in another Tk Text owns X11 PRIMARY, not CLIPBOARD.
                    source = app.tk.Text(dialog, height=2, exportselection=True)
                    source.pack()
                    source.insert("1.0", inserted)
                    source.tag_add("sel", "1.0", "end-1c")
                    dialog.update()
                    self.assertEqual(entry.selection_get(selection="PRIMARY", type="UTF8_STRING"), inserted)
                    x = entry.winfo_width() - 3
                    entry.event_generate("<ButtonPress-2>", x=x, y=4)
                    entry.event_generate("<ButtonRelease-2>", x=x, y=4)
                    dialog.update()
                    field = dialog.entry
                    value = field.get("1.0", "end-1c") if field.winfo_class() == "Text" else field.get()
                    self.assertEqual(value, initial, "real middle click did not paste the fixture")
                    field.event_generate("<KeyPress-Return>")
                    if dialog.winfo_exists():
                        self.assertEqual(field.get("1.0", "end-1c"), initial + "\n")
                        field.insert("insert", "补充备注")
                        self.assertFalse(posts)
                        ui.click(dialog, "保存" if save else "取消")
                except Exception as exc:
                    errors.append(exc)
                    if dialog.winfo_exists():
                        dialog.cancel()
            def stop():
                errors.append(AssertionError("editor did not settle"))
                for w in app.root.winfo_children():
                    if w.winfo_class() == "Toplevel":
                        w.cancel()
            timer = app.root.after(3500, stop)
            try:
                app.root.after(10, fill)
                ui.click(app.panels["memory"][0], "编辑所选")
            finally:
                app.root.after_cancel(timer)
            if errors:
                raise errors[0]

        def stored():
            with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
                return dict(conn.execute("SELECT id,text FROM assistant_memory"))

        def drive(app):
            nonlocal phase
            if not app.snapshot or app.active:
                return False
            if phase == 0:
                records.extend(real(app.api, BASE + "/memory", {"text": v}) for v in (original, other))
                app.compose.insert("1.0", inserted)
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
                edit(app, False)
            elif phase == 2:
                self.assertEqual(stored(), {records[0]["id"]: original, records[1]["id"]: other},
                                 "Return committed the unreviewed pasted memory without explicit Save")
                self.assertEqual(posts, [])
                edit(app, True)
            else:
                self.assertEqual([(p, d["id"], d["text"]) for p, d in posts],
                                 [(BASE + "/memory", records[0]["id"], complete)])
                self.assertEqual(stored(), {records[0]["id"]: complete, records[1]["id"]: other})
                self.assertEqual(app.compose.get("1.0", "end-1c"), inserted)
                return True
            phase += 1
            return False
        with TemporaryDirectory() as tmp, patch.object(AssistantAPI, "request", wire):
            db = Path(tmp) / "synthetic.sqlite"
            ui.run_app(db, drive, discard_verified_text=True)

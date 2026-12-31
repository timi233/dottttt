"""Replacing selected lines in a saved note must not retain its obsolete instructions."""
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI, BASE
from evidence.desktop import test_ordinary_memory_native as native


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY") and os.getenv("DOT_TEST_PARENT_NETNS"),
                     "requires an isolated X11 display and loopback")
class SavedNotePaste(unittest.TestCase):
    def test_reverse_selection_replace_undo_cancel_then_explicit_save(self):
        self._exercise(whole_note=False)

    def test_ctrl_a_replaces_entire_note_without_keeping_any_old_lines(self):
        self._exercise(whole_note=True)

    def _exercise(self, *, whole_note):
        from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
        loopback_only_linux()
        old = "接站安排\n周六去旧站\n东门见"
        replacement = "周日去新站\n先打电话"
        expected = replacement if whole_note else old.replace("周六去旧站", replacement)
        driver = native.OrdinaryMemoryNative()
        original, accepted, writes = [], [], []
        real = AssistantAPI.request
        def observe(api, path, data=None, **kwargs):
            if data is not None:
                writes.append((path, dict(data)))
            return real(api, path, data, **kwargs)
        def edit(app, save):
            errors, done = [], []
            def keys():
                dlg = app.root.grab_current()
                if dlg is None or getattr(dlg, "title", lambda: "")() != "编辑记忆":
                    app.root.after(10, keys)
                    return
                try:
                    editor = dlg.entry
                    def value(): return editor.get("1.0", "end-1c")
                    self.assertEqual(value(), old)
                    editor.focus_force()
                    editor.update()
                    if whole_note:
                        editor.mark_set("insert", "2.2")
                        editor.event_generate("<Control-a>")
                        self.assertEqual(tuple(map(str, editor.tag_ranges("sel"))),
                                         ("1.0", editor.index("end-1c")))
                    else:
                        editor.tag_add("sel", "2.0", "2.end")
                        editor.mark_set("insert", "2.0")  # reverse selection
                    editor.clipboard_clear()
                    editor.clipboard_append(replacement)
                    editor.event_generate("<Control-v>")
                    editor.update()
                    self.assertEqual(value(), expected)
                    self.assertFalse(editor.tag_ranges("sel"))
                    editor.event_generate("<<Undo>>")
                    editor.update()
                    self.assertEqual(value(), old)
                    editor.event_generate("<<Redo>>")
                    editor.update()
                    self.assertEqual(value(), expected)
                    self.assertEqual(writes, [])
                    done.append(True)
                    driver.click(dlg, "保存" if save else "取消")
                except Exception as exc:
                    errors.append(exc)
                    dlg.cancel()
            app.root.after(15, keys)
            driver.click(app.panels["memory"][0], "编辑所选")
            if errors: raise errors[0]
            self.assertEqual(done, [True])
        def visit(app):
            if not app.snapshot or app.active: return False
            if not original:
                original.append(real(app.api, BASE + "/memory", {"text": old}))
                app.refresh()
                return False
            if not app.snapshot["memory"]: return False
            if not accepted:
                _, box, _ = driver.open_panel(app)
                app.root.update()
                box.selection_set(0)
                box.event_generate("<<ListboxSelect>>")
                app.root.update()
                edit(app, False)
                self.assertEqual(real(app.api, BASE)["memory"], original)
                self.assertEqual(writes, [])
                edit(app, True)
                accepted.append(True)
                return False
            self.assertEqual([(p, d["id"], d["text"]) for p,d in writes],
                             [(BASE + "/memory", original[0]["id"], expected)])
            self.assertEqual(real(app.api, BASE)["memory"], [dict(original[0], text=expected)])
            return True
        with TemporaryDirectory() as tmp, patch.object(AssistantAPI, "request", observe), patch(
                "server.ask_model", side_effect=AssertionError("no inference")):
            driver.run_app(Path(tmp) / "synthetic.sqlite", visit)

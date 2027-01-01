"""Find a task by its complete pasted instruction, including its differing last character."""
import gc
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from desktop import LocalAPI
from evidence.desktop import test_ordinary_memory_native as native


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY"), "native Linux Tk required")
class PastedTaskFinder(unittest.TestCase):
    def test_full_instruction_and_correctable_over_limit_never_navigate_a_prefix(self):
        prefix = "𠮷" * 8191
        titles = (prefix + "甲", prefix + "乙")
        with TemporaryDirectory() as tmp:
            driver = native.OrdinaryMemoryNative()
            state, requests = {}, []
            request = LocalAPI.request

            def record(api, path, data=None, **kw):
                if api is state.get("view_api"):
                    requests.append((path, data is not None))
                return request(api, path, data, **kw)

            def drive(app):
                if not app.snapshot:
                    return False
                if not state:
                    ctl = LocalAPI(app.api.port)
                    state["ids"] = [ctl.create(t, 1)["batch_id"] for t in titles]
                    driver.click(app.root, "多文件工作台")
                    return False
                view = app.files_view
                if view.busy or len(view.items) != 2:
                    return False
                win, entry = view.win, view.find_entry
                state["view_api"] = view.api
                origin = view.selected
                i = next(i for i, value in enumerate(state["ids"]) if value != origin)
                wanted, title = state["ids"][i], titles[i]
                view.prompt.insert("1.0", "尚未提交")
                view.tree.focus_force()
                win.update()
                view.tree.event_generate("<Control-f>")
                win.update()
                self.assertIs(win.focus_get(), entry)
                win.clipboard_clear()
                win.clipboard_append(title)
                entry.event_generate("<<Paste>>")
                win.update()
                self.assertEqual(len(entry.get()), 8192, "valid pasted task instruction was discarded")
                self.assertEqual(entry.get(), title)
                self.assertEqual(view.selected, origin, "pasting must not open another task")
                self.assertEqual(view._find_matches, (wanted,))
                entry.insert("end", "多")
                win.update()
                self.assertEqual(len(entry.get()), 8193)
                self.assertIn("8192", view.find_status.get())
                self.assertEqual(view._find_matches, ())
                self.assertTrue(view.find_next.instate(["disabled"]))
                entry.event_generate("<Return>")
                win.update()
                self.assertEqual(view.selected, origin, "invalid text navigated using an older match")
                entry.delete(entry.index("end") - 1, "end")
                win.update()
                self.assertEqual(entry.get(), title)
                entry.event_generate("<Return>")
                win.update()
                self.assertEqual((view.selected, view.tree.focus(), view.tree.selection()),
                                 (wanted, wanted, (wanted,)))
                self.assertIn(title, view.output.get("1.0", "end-1c"))
                self.assertEqual(view.prompt.get("1.0", "end-1c"), "尚未提交")
                self.assertIs(win.focus_get(), entry)
                self.assertEqual(requests, [], "searching loaded titles must not fetch or write")
                return True

            try:
                with patch.object(LocalAPI, "request", record), patch("server.ask_model",
                        side_effect=AssertionError("no model for local search")):
                    driver.run_app(Path(tmp) / "fixture.sqlite", drive)
            finally:
                state.clear()
                gc.collect()

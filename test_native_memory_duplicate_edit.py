"""The editable text alone cannot identify two independently saved equal memories."""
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


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY") and os.getenv("DOT_TEST_PARENT_NETNS"),
                     "private X11 and loopback required")
class DuplicateEdit(unittest.TestCase):
    def test_visible_original_copy_cancel_and_edit_older_only(self):
        from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
        loopback_only_linux()
        driver = native.OrdinaryMemoryNative()
        body = "先电话确认再上门。"
        changed = "周三先电话确认再上门。"
        draft = "别发送这份草稿"
        db = Path(self.enterContext(TemporaryDirectory())) / "synthetic.sqlite"
        with closing(AssistantStore(db)) as store:
            older, newer = [store.save_memory(body) for _ in range(2)]
        writes, finished = [], []
        request = AssistantAPI.request

        def observe(api, path, data=None, **kw):
            if data is not None:
                writes.append((path, data.copy()))
            return request(api, path, data, **kw)

        def flow(app):
            if not app.snapshot or app.active:
                return False
            if finished:
                self.assertEqual([(p, d["id"], d["text"]) for p, d in writes],
                                 [(BASE + "/memory", older["id"], changed)])
                self.assertCountEqual(request(app.api, BASE)["memory"], [newer, {**older, "text": changed}])
                self.assertEqual(app.compose.get("1.0", "end-1c"), draft)
                return True
            app.compose.insert("1.0", draft)
            frame, box, _ = driver.open_panel(app)
            app.root.update()
            for row, cue, action in [(newer, "同文记忆 2 / 2", "取消"), (older, "同文记忆 1 / 2", "保存")]:
                i = app._memory_rows.index(row)
                box.selection_clear(0, "end")
                box.selection_set(i)
                box.event_generate("<<ListboxSelect>>")
                app.root.update()
                self.assertIn(cue, box.get(i))
                self.assertEqual(app.selected_record("memory"), row)
                labels = []

                def inspect():
                    dialog = next((w for w in app.root.winfo_children() if w.winfo_class() == "Toplevel"
                                   and w.title() == "编辑记忆" and w.winfo_viewable() and w.grab_current() is w), None)
                    if dialog is None or not dialog.entry.winfo_viewable():
                        app.root.after(10, inspect)
                        return
                    def walk(w):
                        for child in w.winfo_children():
                            yield child
                            yield from walk(child)
                    widgets = list(walk(dialog))
                    labels.extend(w.cget("text") for w in widgets if w.winfo_class() == "TLabel" and w.winfo_viewable())
                    dialog.entry.delete(0, "end")
                    dialog.entry.insert(0, changed)
                    next(w for w in widgets if w.winfo_class() == "TButton" and w.cget("text") == action).invoke()

                alarm = app.root.after(3500, lambda: [w.destroy() for w in app.root.winfo_children()
                                                       if w.winfo_class() == "Toplevel" and w.title() == "编辑记忆"])
                try:
                    app.root.after(10, inspect)
                    driver.click(frame, "编辑所选")
                finally:
                    app.root.after_cancel(alarm)
                self.assertIn(cue, "\n".join(labels), "the visible editor lost the selected copy's identity")
                if action == "取消":
                    self.assertEqual(writes, [])
                    self.assertCountEqual(request(app.api, BASE)["memory"], [newer, older])
            finished.append(True)
            return False

        with patch.object(AssistantAPI, "request", observe), patch("server.ask_model", side_effect=AssertionError):
            driver.run_app(db, flow, discard_verified_text=True)

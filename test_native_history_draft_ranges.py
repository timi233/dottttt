"""A user can excerpt a saved result without losing either unfinished edit range."""
from contextlib import closing
import gc
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_store import AssistantStore
from desktop import LocalAPI
from evidence.desktop import test_ordinary_memory_native as native
from test_word_check_reuse import wait_complete


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY"), "actual Linux Tk required")
class HistoryDraftRanges(unittest.TestCase):
    def test_selecting_old_result_keeps_two_draft_ranges_for_the_next_edit(self):
        with TemporaryDirectory() as folder:
            db = Path(folder) / "synthetic.sqlite"
            with closing(AssistantStore(db)) as store:
                store.new_thread("已有合成会话")
            driver = native.OrdinaryMemoryNative()
            ids, were, observed = {}, {}, []
            request = LocalAPI.request

            def record(api, path, data=None, **options):
                if were.get("watch") is api:
                    observed.append((path, data is not None))
                return request(api, path, data, **options)

            def rows():
                with closing(sqlite3.connect(db)) as conn:
                    return conn.execute("SELECT id, outcome, result FROM workbench_tasks ORDER BY id").fetchall()

            def key(widget, event):
                widget.focus_force()
                widget.update()
                widget.event_generate(event)
                widget.update()

            def select_draft(draft, body):
                draft.insert("end-1c", body)
                draft.mark_set("insert", "2.0")
                key(draft, "<Shift-Right>")
                key(draft, "<Shift-Right>")

            def selected(widget):
                indices = tuple(map(str, widget.tag_ranges("sel")))
                return (indices, widget.get(*indices) if indices else "")

            def drive(app):
                if not app.snapshot or app.active:
                    return False
                if not ids:
                    if not app.chat_id:
                        app.threads.selection_set(0)
                        app.threads.event_generate("<<ListboxSelect>>")
                        return False
                    control = LocalAPI(app.api.port)
                    for marker in ("北区", "东区"):
                        ident = control.create("合成交接", 1)["batch_id"]
                        file = db.parent / (marker + ".txt")
                        file.write_text(marker + "的合成编号 824", encoding="utf-8")
                        control.upload(ident, file)
                        self.assertEqual(wait_complete(control, ident)["state"], "complete")
                        ids[marker] = ident
                    ids["待收"] = control.create("合成交接", 2)["batch_id"]
                    select_draft(app.compose, "会话草稿\n甲乙保留")
                    self.assertEqual(selected(app.compose)[1], "甲乙")
                    key(app.compose, "<<Copy>>")
                    self.assertEqual(app.compose.clipboard_get(), "甲乙")
                    were.update(thread=app.chat_id, stored=rows())
                    driver.click(app.root, "多文件工作台 ↗")
                    return False
                view = app.files_view
                if view.busy or set(view.items) != set(ids.values()):
                    return False
                were["watch"] = view.api
                select_draft(view.prompt, "下一批任务\n丙丁保留")
                self.assertEqual(selected(view.prompt)[1], "丙丁")
                key(view.prompt, "<<Copy>>")
                self.assertEqual(view.prompt.clipboard_get(), "丙丁")
                # Switch from a collecting batch explicitly to one of two
                # same-title finished batches by the already loaded filename.
                view.tree.selection_set(ids["待收"])
                view.win.update()
                self.assertEqual(view.selected, ids["待收"])
                view.find_entry.insert(0, "东区.txt")
                key(view.find_entry, "<Return>")
                self.assertEqual(view.selected, ids["东区"])
                out = view.output
                text = "东区的合成编号 824"
                at = out.search(text, "1.0", stopindex="end")
                self.assertTrue(at)
                out.mark_set("insert", at)
                out.see(at)
                key(out, "<Shift-Right>")
                key(out, "<Shift-Right>")
                self.assertEqual(selected(out)[1], "东区")
                key(out, "<<Copy>>")
                self.assertEqual(out.clipboard_get(), "东区")
                # Reading/copying the result must not redirect the next edit
                # into an insertion at the old cursor in either draft.
                self.assertEqual((selected(app.compose)[1], selected(view.prompt)[1]), ("甲乙", "丙丁"))
                key(view.prompt, "<KeyPress-x>")
                self.assertEqual(view.prompt.get("1.0", "end-1c"), "下一批任务\nx保留")
                view.win.tk.call(view.win.protocol("WM_DELETE_WINDOW"))
                self.assertEqual(app.chat_id, were["thread"])
                key(app.compose, "<KeyPress-y>")
                self.assertEqual(app.compose.get("1.0", "end-1c"), "会话草稿\ny保留")
                self.assertEqual(app.compose.clipboard_get(), "东区")
                self.assertEqual(observed, [])
                self.assertEqual(rows(), were["stored"])
                app.compose.delete("1.0", "end")
                return True

            try:
                with patch.object(LocalAPI, "request", record), patch("server.ask_model",
                           side_effect=AssertionError("unexpected inference")) as model:
                    driver.run_app(db, drive)
                    model.assert_not_called()
            finally:
                were.clear()
                gc.collect()

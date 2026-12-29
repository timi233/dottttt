"""Navigate the already loaded native Workbench tasks, using its real local service."""
import gc
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import UUID

from desktop import LocalAPI
from evidence.desktop import test_ordinary_memory_native as native


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY"), "native display and isolated loopback")
class TaskFinder(unittest.TestCase):
    def test_long_same_title_keyboard_and_local_only_search(self):
        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "only-synthetic.sqlite"
            driver = native.OrdinaryMemoryNative()
            prefix = "待核对的合成资料" * 5
            labels = [prefix + " ＢＥＴＡ｜归档", prefix + " ＢＥＴＡ｜归档", prefix + " Alpha｜计划"]
            state, requests = {}, []
            request = LocalAPI.request

            def observe(client, path, data=None, **kwargs):
                if client is state.get("view_client"):
                    requests.append((path, data is not None))
                return request(client, path, data, **kwargs)

            def drive(app):
                if not app.snapshot:
                    return False
                if "ids" not in state:
                    control = LocalAPI(app.api.port)
                    state["ids"] = [control.create(title, 1)["batch_id"] for title in labels]
                    driver.click(app.root, "多文件工作台 ↗")
                    return False
                view = app.files_view
                if view.busy or len(view.items) != 3:
                    return False
                state["view_client"] = view.api
                window = view.win
                window.geometry("650x520")
                window.update_idletasks()
                first, second, other = state["ids"]
                captions = [view.tree.item(i, "text") for i in state["ids"]]
                self.assertEqual(len(set(captions)), 3,
                                 "real Workbench renders indistinguishable same-title / long-prefix rows")
                self.assertTrue(all(c.startswith("#" + i[-8:]) for i, c in zip(state["ids"], captions)))
                origin = view.selected
                view.prompt.insert("1.0", "私人草稿，仅留在界面")
                view.tree.focus_force()
                window.update()
                view.tree.event_generate("<Control-f>")
                window.update()
                finder = window.focus_get()
                self.assertIsNotNone(finder)
                self.assertEqual(finder.winfo_class(), "TEntry")
                self.assertEqual(finder, view.find_entry)
                for widget in (finder, view.find_next):
                    self.assertTrue(widget.winfo_viewable())
                    self.assertGreater(widget.winfo_width(), 20)
                    self.assertLessEqual(widget.winfo_rootx() + widget.winfo_width(),
                                         window.winfo_rootx() + window.winfo_width())
                detail = view.output.get("1.0", "end-1c")

                def search(text):
                    finder.delete(0, "end")
                    finder.insert(0, text)
                    window.update()

                def key(stroke):
                    finder.event_generate(stroke)
                    window.update()

                search("找不到这条")
                key("<Return>")
                self.assertEqual(view.selected, origin)
                self.assertIn("0", view.find_status.get())
                self.assertEqual(view.output.get("1.0", "end-1c"), detail)
                self.assertTrue(view.find_next.instate(["disabled"]))
                search("归档 bEtA 收件")
                self.assertIn("2", view.find_status.get())
                self.assertEqual(view.selected, origin, "typing must not change the open task")
                order = [i for i in view.items if i in (first, second)]
                start = order[(order.index(origin) + 1) % 2] if origin in order else order[0]
                key("<Return>")
                self.assertEqual(view.selected, start)
                key("<Down>")
                self.assertEqual(view.selected, next(i for i in order if i != start))
                key("<Up>")
                self.assertEqual(view.selected, start)
                self.assertEqual(window.focus_get(), finder)
                search("#" + first[-8:])
                key("<Return>")
                self.assertEqual(view.tree.selection(), (first,))
                self.assertEqual(view.tree.focus(), first, "native arrow keys start on the actual opened row")
                self.assertIn(labels[0], view.output.get("1.0", "end-1c"))
                key("<Escape>")
                self.assertEqual(finder.get(), "")
                self.assertEqual(view.selected, first)
                self.assertEqual(set(view.tree.get_children()), {first, second, other})
                self.assertEqual(view.prompt.get("1.0", "end-1c"), "私人草稿，仅留在界面")
                self.assertEqual(requests, [], "lookup/navigation must not fetch rows or write anything")
                with closing(sqlite3.connect(db)) as sql:
                    self.assertEqual(sql.execute("select count(*) from workbench_tasks").fetchone()[0], 3)
                return True

            try:
                with patch.object(LocalAPI, "request", observe), patch("server.ask_model", side_effect=AssertionError("offline")):
                    driver.run_app(db, drive)
            finally:
                state.clear()
                gc.collect()

    def test_find_same_question_by_visible_filename_without_reading_originals(self):
        from test_attachment_typed_field import book, cols, txt, word
        from test_task_alerts import running_service
        from test_word_table_source_preview import WordTableSourcePreview

        with TemporaryDirectory() as folder:
            db = Path(folder) / "name-search.sqlite"
            fixture = WordTableSourcePreview()
            ids, wire, phase = {}, [], []
            driver = native.OrdinaryMemoryNative()
            # These synthetic task IDs deliberately overlap the short filename
            # markers, so metadata search cannot depend on random UUID contents.
            task_ids = [UUID("a7b80000-0000-4000-8000-000000000001"),
                        UUID("a7b80000-0000-4000-8000-000000000002")]
            with running_service(db) as port, patch("inbox.uuid4", side_effect=task_ids):
                for suffix in ("Ａ７", "Ｂ８"):
                    field = "交接编号"
                    body = "原件独有词" + suffix
                    rows = (txt(f"{field}：{body}"),
                            word(f"{field}：{body}", name="合成资料" * 5 + "卷" + suffix + "校订.docx"),
                            book(cols(4, field, body)))
                    path, _, report = fixture.start(port, rows, prompt=f"这三份附件的「{field}」是什么？")
                    self.assertEqual(report["mode"], "literal-fields")
                    ids[suffix] = path.rsplit("/", 1)[-1]

            self.assertEqual(list(ids.values()), [u.hex for u in task_ids])
            request = LocalAPI.request
            capture = []
            def observe(client, path, data=None, **kwargs):
                if capture:
                    wire.append((path, data is not None))
                return request(client, path, data, **kwargs)

            def drive(app):
                if not app.snapshot or app.active:
                    return False
                if not phase:
                    if not app.chat_id:
                        app.threads.selection_set(0)
                        app.threads.event_generate("<<ListboxSelect>>")
                        return False
                    app.compose.insert("end", "合成会话草稿")
                    driver.click(app.root, "多文件工作台 ↗")
                    app.files_window.geometry("650x480")
                    phase.append(app.chat_id)
                    return False
                view = app.files_view
                if view.busy or set(view.items) != set(ids.values()):
                    return False
                view.win.update_idletasks()
                origin = view.selected
                target_suffix = next(k for k, v in ids.items() if v != origin)
                view.prompt.insert("1.0", "合成工作台草稿")
                capture.append(True)
                def search(q):
                    view.find_entry.delete(0, "end")
                    view.find_entry.insert(0, q)
                    view.win.update_idletasks()
                search("原件独有词")
                self.assertIn("0 项匹配", view.find_status.get())
                self.assertTrue(view.find_next.instate(["disabled"]), "filename lookup must not search answers")
                marker = "a7" if target_suffix == "Ａ７" else "b8"
                # A short token can legitimately match the other task's ID,
                # while its filename supplies the second search term.
                search(marker + " 校订.docx")
                position = list(view.items).index(origin) + 1
                self.assertEqual(view.find_status.get(), f"第 {position}/2 项")
                self.assertEqual(view.selected, origin, "ambiguous search must not switch tasks")
                # 卷 is part of the filename and cannot occur in a hex ID.
                search("卷" + marker + " 校订.docx")
                self.assertEqual(view.selected, origin, "typing must not switch tasks")
                self.assertEqual(view.find_status.get(), "1 项匹配", "long visible filename did not find its task")
                view.find_next.invoke()
                view.win.update()
                self.assertEqual(view.selected, ids[target_suffix])
                view.jump_result_btn.invoke()
                self.assertIn("原件独有词" + target_suffix, view.output.get("1.0", "end-1c"))
                self.assertEqual(view.prompt.get("1.0", "end-1c"), "合成工作台草稿")
                view.win.tk.call(view.win.protocol("WM_DELETE_WINDOW"))
                self.assertFalse(view.win.winfo_viewable())
                self.assertEqual(app.chat_id, phase[0])
                self.assertEqual(app.compose.get("1.0", "end-1c"), "合成会话草稿")
                self.assertEqual(wire, [], "find, read result and return must not touch task/source APIs")
                app.compose.delete("1.0", "end")
                return True

            try:
                with patch.object(LocalAPI, "request", observe), patch("server.ask_model",
                        side_effect=AssertionError("offline fixture must not infer")):
                    driver.run_app(db, drive)
            finally:
                gc.collect()

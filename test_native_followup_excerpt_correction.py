"""Carry an explicitly copied two-file result through overlength follow-up edits."""
from contextlib import closing
from pathlib import Path
import os
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI, BASE
from desktop import LocalAPI
from evidence.desktop import test_ordinary_memory_native as native
from test_word_check_reuse import wait_complete


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY") and os.getenv("DOT_TEST_PARENT_NETNS"),
                     "requires actual Tk and isolated loopback")
class ExcerptCorrection(unittest.TestCase):
    def test_revise_copied_result_without_losing_the_other_field_or_resubmitting(self):
        with TemporaryDirectory() as folder:
            db = Path(folder) / "synthetic.sqlite"
            driver = native.OrdinaryMemoryNative()
            state, posts = {}, []
            request = AssistantAPI.request

            def record(api, path, data=None, **kw):
                if data is not None:
                    posts.append(path)
                return request(api, path, data, **kw)

            def form(app, actions):
                # Drive the same modal Entry widgets used by a desktop user.
                # 'paste' never imports a task or retrieves a source again.
                dialogs, errors = iter(actions), []
                timer = None
                finished = False

                def fill():
                    nonlocal timer, finished
                    timer = None
                    windows = [w for w in app.root.winfo_children()
                               if w.winfo_class() == "Toplevel" and hasattr(w, "entry") and w.winfo_viewable()]
                    if not windows:
                        timer = app.root.after(10, fill)
                        return
                    win, = windows
                    try:
                        title, initial, action, last = next(dialogs)
                        self.assertEqual(win.title(), title)
                        self.assertEqual(win.entry.get(), initial)
                        if action is None:
                            finished = True
                            win.cancel()
                            return
                        if action == "paste":
                            win.entry.focus_force()
                            win.entry.delete(0, "end")
                            win.update()
                            win.entry.event_generate("<<Paste>>")
                            win.update()
                            self.assertEqual(win.entry.get().strip(), state["excerpt"])
                        else:
                            win.entry.delete(0, "end")
                            win.entry.insert(0, action)
                        if not last:
                            timer = app.root.after(10, fill)
                        else:
                            finished = True
                        win.ok()
                    except Exception as exc:
                        errors.append(exc)
                        win.cancel()

                def stop():
                    errors.append(AssertionError("follow-up form did not settle"))
                    for w in app.root.winfo_children():
                        if w.winfo_class() == "Toplevel" and hasattr(w, "entry"):
                            w.cancel()
                timer = app.root.after(10, fill)
                alarm = app.root.after(3500, stop)
                try:
                    driver.click(app.panels["followups"][0], "新建跟进")
                finally:
                    if timer is not None:
                        app.root.after_cancel(timer)
                    app.root.after_cancel(alarm)
                if errors:
                    raise errors[0]
                self.assertTrue(finished, "invalid input ended the form instead of allowing correction")

            def drive(app):
                if not app.snapshot or app.active:
                    return False
                if not state:
                    control = LocalAPI(app.api.port)
                    batch = control.create("查原文字段：负责人", 2)["batch_id"]
                    for n, name in enumerate(("林甲", "林甲")):
                        file = db.parent / f"第{n+1}份合成记录.txt"
                        file.write_text(f"负责人：{name}\n", encoding="utf-8")
                        control.upload(batch, file)
                    task = wait_complete(control, batch)
                    self.assertEqual(task["result"]["mode"], "literal-fields")
                    state["batch"] = batch
                    driver.click(app.root, "多文件工作台 ↗")
                    return False
                if "excerpt" not in state:
                    view = app.files_view
                    if view.busy or view.selected != state["batch"]:
                        return False
                    out = view.output
                    start = f"{view._result_line}.0"
                    out.tag_add("sel", start, "end-1c")
                    out.event_generate("<<Copy>>")
                    pasted = out.clipboard_get().strip()
                    self.assertIn("林甲", pasted)
                    self.assertIn("第2份合成记录.txt", pasted)
                    self.assertGreater(len(pasted), 160)
                    self.assertLess(len(pasted), 2048)
                    state["excerpt"] = pasted
                    # Leave the reader open; only the user's explicit copies/pastes
                    # carry report text into a separate ordinary follow-up.
                    app.tabs.select(app.panels["followups"][0])
                    long_step = "核" * 2049
                    form(app, [("新建跟进", "", "paste", False),
                               ("新建跟进", pasted, "交接复核", False),
                               ("下一步", "", long_step, False),
                               ("下一步", long_step, None, True)])
                    self.assertEqual(posts, [])
                    form(app, [("新建跟进", "", "交接复核", False),
                               ("下一步", "", long_step, False),
                               ("下一步", long_step, "paste", False),
                               ("提醒时间", "", "", True)])
                    return False
                if not app.snapshot.get("followups"):
                    return False
                self.assertEqual(posts, [BASE + "/followups"])
                with closing(sqlite3.connect(db)) as con:
                    self.assertEqual(con.execute("select text,next_step,reminder_id from assistant_followups").fetchall(),
                                     [("交接复核", state["excerpt"], None)])
                    for table in ("assistant_reminders", "assistant_messages", "assistant_alerts"):
                        self.assertEqual(con.execute("select count(*) from " + table).fetchone()[0], 0)
                return True

            with patch.object(AssistantAPI, "request", record), patch("server.ask_model",
                      side_effect=AssertionError("unexpected inference")) as model:
                driver.run_app(db, drive)
                model.assert_not_called()

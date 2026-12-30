"""Different plans with a long shared prefix must remain recognizable before withdrawal."""
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI
from assistant_store import AssistantStore
from evidence.desktop import test_ordinary_memory_native as native


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY") and os.getenv("DOT_TEST_PARENT_NETNS"),
                     "requires isolated real Linux Tk")
class ClippedReminderDestination(unittest.TestCase):
    def test_list_and_withdrawal_show_distinct_words_not_just_shared_prefix(self):
        from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
        from tkinter import font
        loopback_only_linux()
        folder = self.enterContext(TemporaryDirectory())
        db = Path(folder) / "plans.sqlite"
        start = "检查参会人名单、寄存单和返程资料；" * 9
        bodies = [start + "送至" + place + "大厅，交前台核对" for place in ("北馆", "南馆")]
        due = "2099-03-07T04:52:00Z"
        with closing(AssistantStore(db)) as store:
            ids = [store.schedule(body, due)["id"] for body in bodies]
        calls = []
        driver = native.OrdinaryMemoryNative()
        request = AssistantAPI.request

        def observe(client, path, data=None, **kwargs):
            calls.append((path, data is not None))
            return request(client, path, data, **kwargs)

        def drive(app):
            if not app.snapshot or app.active:
                return False
            pane, _, box, detail = app.panels["reminders"]
            app.root.geometry("700x500")
            app.tabs.select(pane)
            app.root.update()
            self.assertEqual(app.root.winfo_width(), 700)
            baseline = calls[:]
            measure = font.Font(root=app.root, font=box.cget("font")).measure
            surfaces = []
            for i, word in enumerate(("北馆", "南馆")):
                other = ("南馆", "北馆")[i]
                idx = box._row_ids.index(ids[i])
                box.selection_clear(0, "end")
                box.selection_set(idx)
                box.activate(idx)
                box.see(idx)
                box.event_generate("<<ListboxSelect>>")
                app.root.update()
                self.assertEqual(app.selected_record("reminders")["id"], ids[i])
                self.assertIn(bodies[i], detail.get("1.0", "end-1c"))
                label = box.get(idx)
                surfaces.append(("list", word in label, other not in label))
                if word in label:
                    self.assertLess(measure(label[:label.index(word) + len(word)]), box.winfo_width() - 8)
                name = ".__tk__messagebox"
                tk = app.root.tk
                seen, timers = [], []
                def decline():
                    if not int(tk.call("winfo", "exists", name)) or not int(tk.call("winfo", "ismapped", name)):
                        timers.append(app.root.after(10, decline))
                        return
                    try:
                        app.root.update_idletasks()
                        children = [name]
                        while children:
                            widget = children.pop()
                            children.extend(tk.splitlist(tk.call("winfo", "children", widget)))
                            if tk.call("winfo", "class", widget) in ("TLabel", "Label") and int(tk.call("winfo", "ismapped", widget)):
                                seen.append(str(tk.call(widget, "cget", "-text")))
                    finally:
                        tk.call(name + ".no", "invoke")
                self.assertEqual(str(app._cancel_plan_button.cget("state")), "normal", app.status.get())
                alarm = app.root.after(2500, lambda: tk.call("destroy", name) if int(tk.call("winfo", "exists", name)) else None)
                try:
                    timers.append(app.root.after(10, decline))
                    driver.click(pane, "撤回所选")
                finally:
                    app.root.after_cancel(alarm)
                    for callback in timers:
                        app.root.after_cancel(callback)
                    decline = None  # Break Tcl-owning closure on Tk's thread.
                message = "\n".join(seen)
                self.assertIn("撤回这条提醒", message)
                surfaces.append(("confirmation", word in message, other not in message))
            self.assertEqual(surfaces, [("list", True, True), ("confirmation", True, True)] * 2)
            self.assertEqual(calls, baseline)
            return True

        with patch.object(AssistantAPI, "request", observe):
            driver.run_app(db, drive)
        self.assertFalse(any(write for _, write in calls))
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as con:
            self.assertEqual(con.execute("SELECT id,text,state FROM assistant_reminders ORDER BY rowid").fetchall(),
                             [(key, body, "scheduled") for key, body in zip(ids, bodies)])
            self.assertEqual(con.execute("SELECT COUNT(*) FROM assistant_reminder_cancellations").fetchone(), (0,))

"""Same wording AND same due instant: distinguish the exact native one-off before a decision."""
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from weakref import ref

from assistant_desktop import AssistantAPI
from assistant_store import AssistantStore
from evidence.desktop import test_ordinary_memory_native as native


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY"), "real X11 Tk required")
class OneOffTwins(unittest.TestCase):
    def test_twin_ids_visible_in_list_detail_and_declined_dialog_without_mutation(self):
        path = Path(self.enterContext(TemporaryDirectory())) / "plans.sqlite"
        due = "2099-03-07T04:52:00Z"
        text = "带资料"
        ids = ["abcdefab" + "0" * 23 + i for i in "1234"]
        with closing(AssistantStore(path)) as store:
            for ident, caption, when in zip(ids, (text, text, text, "带雨伞"),
                                            (due, due, "2099-03-08T04:52:00Z", due)):
                store.schedule(caption, when, request_id=ident)
        calls, stage = [], []
        real = AssistantAPI.request
        driver = native.OrdinaryMemoryNative()

        def wire(client, route, data=None, **kwargs):
            calls.append((route, data is not None))
            return real(client, route, data, **kwargs)

        def declined_dialog(app, pane):
            # Read the visible native modal, then choose No. No synthetic confirmation.
            outcome = []
            name = ".__tk__messagebox"
            tk = app.root.tk
            def visit(node):
                for child in tk.splitlist(tk.call("winfo", "children", node)):
                    yield child
                    yield from visit(child)
            pending = None
            def decline():
                nonlocal pending
                pending = None
                if not int(tk.call("winfo", "exists", name)):
                    pending = app.root.after(5, decline)
                    return
                app.root.update_idletasks()
                if not int(tk.call("winfo", "ismapped", name)):
                    pending = app.root.after(5, decline)
                    return
                try:
                    labels = [c for c in visit(name) if tk.call("winfo", "class", c) in ("TLabel", "Label")
                              and int(tk.call("winfo", "ismapped", c))]
                    outcome.append("\n".join(str(tk.call(c, "cget", "-text")) for c in labels))
                finally:
                    tk.call(name + ".no", "invoke")
            callback_refs = (ref(visit), ref(decline))
            alarm = app.root.after(2500, lambda: tk.call("destroy", name)
                                   if int(tk.call("winfo", "exists", name)) else None)
            try:
                pending = app.root.after(5, decline)
                driver.click(pane, "撤回所选")
            finally:
                try:
                    app.root.after_cancel(alarm)
                    if pending is not None:
                        app.root.after_cancel(pending)
                finally:
                    # Recursive closures own the Tcl interpreter. Release their
                    # self-references on Tk's thread, not in some later worker GC.
                    decline = visit = None
            self.assertEqual(len(outcome), 1)
            return outcome[0], callback_refs

        def drive(app):
            if not app.snapshot or app.active:
                return False
            pane, _, box, detail = app.panels["reminders"]
            if stage:
                self.assertEqual(app.selected_record("reminders")["id"], ids[1])
                self.assertEqual(box.index("active"), box._row_ids.index(ids[1]))
                self.assertIs(app.root.focus_get(), box)
                self.assertIn(ids[1], detail.get("1.0", "end-1c"))
                self.assertEqual(app.compose.get("1.0", "end-1c"), "未发送的文字")
                return True
            app.root.geometry("700x500")
            app.tabs.select(pane)
            app.root.update_idletasks()
            app.compose.insert("1.0", "未发送的文字")
            baseline = list(calls)
            observed = {}
            for ident in (ids[0], ids[2], ids[3], ids[1]):
                idx = box._row_ids.index(ident)
                box.selection_clear(0, "end")
                box.selection_set(idx)
                box.activate(idx)
                box.see(idx)
                box.focus_force()
                box.event_generate("<<ListboxSelect>>")
                app.root.update()
                self.assertIs(app.root.focus_get(), box)
                self.assertEqual(app.selected_record("reminders")["id"], ident)
                label, body = box.get(idx), detail.get("1.0", "end-1c")
                message, callback_refs = declined_dialog(app, pane)
                observed[ident] = (label, body, message)
                self.assertTrue(all(handle() is None for handle in callback_refs),
                                "closed dialog still owns a Tk callback")
                if ident in ids[:2] and ident in label and ident in body:
                    from tkinter import font
                    font_used = font.Font(root=app.root, font=box.cget("font"))
                    self.assertLess(font_used.measure(label[:label.index(ident) + len(ident)]),
                                    box.winfo_width() - 8)
                    at = detail.search(ident, "1.0", exact=True)
                    self.assertIsNotNone(detail.bbox(at + " +31c"), "exact ID clipped within selected detail")
            for ident in ids:
                for value in observed[ident]:
                    if ident in ids[:2]:
                        self.assertIn(ident, value, f"equal-time/equal-text plans collide: {observed[ident]!r}")
                    else:
                        self.assertNotIn(ident, value, "unique plan should not acquire a number")
                    self.assertFalse(any(other in value for other in ids if other != ident))
            self.assertEqual(calls, baseline)
            stage.append(True)
            app.refresh(False)
            return False

        with patch.object(AssistantAPI, "request", wire):
            driver.run_app(path, drive, discard_verified_text=True)
        self.assertFalse(any(write for _, write in calls))
        with closing(sqlite3.connect(path)) as sql:
            self.assertEqual(sql.execute("SELECT id,state FROM assistant_reminders ORDER BY id").fetchall(),
                             [(key, "scheduled") for key in ids])
            self.assertEqual(sql.execute("SELECT count(*) FROM assistant_reminder_cancellations").fetchone()[0], 0)
            self.assertEqual(sql.execute("SELECT count(*) FROM assistant_alerts").fetchone()[0], 0)

"""Real reminder list and cancel dialog distinguish equal-caption plans across years."""
from contextlib import closing
from datetime import datetime
import gc
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI, BASE
from assistant_store import AssistantStore
from evidence.desktop import test_ordinary_memory_native as native

LABEL = "同名年度计划"
EARLY = "2097-04-20T08:30:00+00:00"
LATE = "2098-04-20T08:30:00+00:00"


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY"),
                     "requires actual X11 Tk cancel confirmation and loopback")
class CalendarIdentity(unittest.TestCase):
    def test_native_exact_dates_distinguish_same_caption_and_preserve_cancellation_scope(self):
        db = Path(self.enterContext(TemporaryDirectory())).resolve() / "calendar.sqlite"
        with closing(AssistantStore(db)) as store:
            first, second = (store.schedule(LABEL, date)["id"] for date in (EARLY,LATE))
        driver = native.OrdinaryMemoryNative()
        real_request = AssistantAPI.request
        writes = []
        stage = []

        def wire(client, path, data=None, **options):
            if data is not None:
                writes.append((path, data.copy()))
            return real_request(client, path, data, **options)

        def durable():
            with closing(sqlite3.connect(db)) as sql:
                return (sql.execute("SELECT id,state,due_at FROM assistant_reminders ORDER BY due_at").fetchall(),
                        sql.execute("SELECT reminder_id FROM assistant_reminder_cancellations").fetchall(),
                        sql.execute("SELECT count(*) FROM assistant_alerts").fetchone()[0])

        original = durable()

        def select(app,index):
            frame, _, box, detail = app.panels["reminders"]
            app.tabs.select(frame)
            app.root.update_idletasks()  # The cold-open Listbox is mapped by selecting its tab.
            self.assertTrue(box.winfo_viewable())
            box.selection_clear(0,"end")
            box.selection_set(index)
            box.event_generate("<<ListboxSelect>>")
            app.root.update_idletasks()
            # Verify both full clock lines fit the visible Text viewport.
            # They may wrap; both first and last character must remain visible.
            for index in ("1.0", "1.end -1c", "2.0", "2.end -1c"):
                if index.startswith("2.") and not detail.get("2.0","2.end"):
                    continue  # The red baseline lacks the UTC line.
                line = detail.dlineinfo(index)
                self.assertIsNotNone(line, f"plan time is clipped at {index}")
                x,y,width,height,_ = line
                self.assertGreaterEqual(min(x,y), 0)
                self.assertLessEqual(x+width, detail.winfo_width())
                self.assertLessEqual(y+height, detail.winfo_height())
            return frame, box, detail.get("1.0","end-1c")

        def confirm(app,frame,answer):
            seen = []
            dialog = ".__tk__messagebox"
            def descendants(name):
                for child in app.root.tk.splitlist(app.root.tk.call("winfo","children",name)):
                    yield str(child)
                    yield from descendants(child)
            def finish():
                if not int(app.root.tk.call("winfo","exists",dialog)):
                    app.root.after(5,finish)
                    return
                try:
                    title = app.root.tk.call("wm","title",dialog)
                    labels = [w for w in descendants(dialog)
                              if app.root.tk.call("winfo","class",w) in ("TLabel","Label")
                              and app.root.tk.call(w,"cget","-text")]
                    app.root.update_idletasks()
                    texts = "\n".join(str(app.root.tk.call(w,"cget","-text")) for w in labels)
                    # Actual modal labels must fit the rectangle allocated by Tk.
                    win = lambda option, name: int(app.root.tk.call("winfo", option, name))
                    for label in labels:
                        self.assertEqual(win("ismapped", label), 1, (label, texts))
                        self.assertGreaterEqual(win("width", label), win("reqwidth", label))
                        self.assertGreaterEqual(win("height", label), win("reqheight", label))
                        x = win("rootx", label) - win("rootx", dialog)
                        y = win("rooty", label) - win("rooty", dialog)
                        self.assertGreaterEqual(min(x,y),0)
                        self.assertLessEqual(x + win("width",label),win("width",dialog))
                        self.assertLessEqual(y + win("height",label),win("height",dialog))
                    seen.append((title,texts))
                    app.root.tk.call(dialog+"."+answer,"invoke")
                except Exception as exc:
                    seen.append(exc)
                    app.root.tk.call(dialog+".no","invoke")
            alarm=app.root.after(3000,lambda: app.root.tk.call("destroy",dialog)
                                 if int(app.root.tk.call("winfo","exists",dialog)) else None)
            try:
                app.root.after(5,finish)
                driver.click(frame,"撤回所选")
            finally:
                app.root.after_cancel(alarm)
            self.assertEqual(len(seen),1)
            self.assertIsInstance(seen[0],tuple)
            self.assertEqual(seen[0][0],"撤回提醒")
            return seen[0][1]

        def drive(app):
            if not app.snapshot or "snapshot" in app.active:
                return False
            rows = app.snapshot.get("reminders",[])
            if not stage:
                # Smallest supported ordinary desktop window, not a claim of a
                # mobile or unsupported sub-minimum desktop layout.
                app.root.geometry("700x500")
                app.root.update_idletasks()
                self.assertEqual((app.root.winfo_width(),app.root.winfo_height()),(700,500))
                self.assertEqual([r["id"] for r in rows],[first,second])
                frame, box, one_detail = select(app,0)
                one_confirm = confirm(app,frame,"no")
                _, _, two_detail = select(app,1)
                two_confirm = confirm(app,frame,"no")
                self.assertEqual(writes,[])
                self.assertEqual(durable(),original)
                records = list(box.get(0,"end"))
                from tkinter import font
                list_font = font.Font(root=app.root,font=box.cget("font"))
                available = box.winfo_width() - 2*(int(box.cget("borderwidth"))+int(box.cget("highlightthickness")))
                widths = [list_font.measure(record) for record in records]
                self.assertTrue(all(width <= available for width in widths),(widths,available))
                print(f"700×500 native reminder: list labels {widths}px / {available}px available; "
                      "both selected time lines and modal labels fit.", flush=True)
                # Show all three independent pre-fix collisions in one red.
                observed = (records[0] != records[1],one_detail != two_detail,
                            one_confirm != two_confirm)
                self.assertEqual(observed,(True,True,True),
                    f"same-caption years collide in list/detail/confirmation: {observed}; "
                    f"list={records!r}; detail={one_detail!r}; confirmation={one_confirm!r}")
                for index, (date, detail, dialog) in enumerate(
                        ((EARLY, one_detail, one_confirm), (LATE, two_detail, two_confirm))):
                    stamp = datetime.fromisoformat(date)
                    local = stamp.astimezone().isoformat(sep=" ")
                    utc = stamp.isoformat(sep=" ")
                    self.assertIn(local, records[index])
                    for content in (detail, dialog):
                        self.assertIn(local, content)
                        self.assertIn("UTC：" + utc, content)
                self.assertNotIn("2097",two_confirm)
                self.assertNotIn("2098",one_confirm)
                # Owner explicitly confirms *second* actual dialog. No action
                # on equal-caption first plan, and no trigger/replay.
                self.assertEqual(confirm(app,frame,"yes"),two_confirm)
                stage.append("sent")
                return False
            if "change-reminders" in app.active or rows[1]["state"]!="cancelled":
                return False
            self.assertEqual(len(writes),1)
            self.assertEqual((writes[0][0],writes[0][1]["id"],writes[0][1]["cancel"]),
                             (BASE+"/reminders",second,True))
            self.assertEqual([r["state"] for r in rows],["scheduled","cancelled"])
            self.assertEqual(durable()[1:],([(second,)],0))
            return True

        with patch.object(AssistantAPI,"request",wire):
            try:
                driver.run_app(db,drive)
                def reopened(app):
                    if not app.snapshot or "snapshot" in app.active:
                        return False
                    rows=app.snapshot["reminders"]
                    self.assertEqual([(r["id"],r["state"]) for r in rows],
                                     [(first,"scheduled"),(second,"cancelled")])
                    _,_,detail=select(app,1)
                    self.assertIn("2098",detail)
                    self.assertIn("UTC",detail)
                    self.assertEqual(len(writes),1)
                    self.assertEqual(durable()[1:],([(second,)],0))
                    return True
                driver.run_app(db,reopened)
            finally:
                gc.collect()

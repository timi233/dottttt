"""Two same-title local rules stay distinguishable in the ordinary Tk dialog.

Uses the actual launcher, loopback HTTP and SQLite. Only the initial synthetic
fixture enables a rule; selecting, navigating and resizing must not write.
"""
from contextlib import closing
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

ROUTE = BASE + "/recurring"
FIRST, SECOND = "a" * 32, "b" * 32
TITLE = "晚间核对"
LONG_ZONE = "America/Argentina/Buenos_Aires"


@unittest.skipUnless(sys.platform in ("linux", "darwin") and (sys.platform == "darwin" or os.getenv("DISPLAY")),
                     "requires a native Unix display and the ordinary local service")
class RecurringReadability(unittest.TestCase):
    def test_exact_selected_plan_and_buttons_across_three_native_widths(self):
        self.check_titles(TITLE)

    def test_maximum_title_full_text_and_native_targets(self):
        self.check_titles("首" + "合" * 158 + "尾", long=True)

    def check_titles(self, title, *, long=False):
        db = Path(self.enterContext(TemporaryDirectory())).resolve() / "readability.sqlite"
        with closing(AssistantStore(db)) as store:
            epoch = store.recurring_rules()["epoch"]
            common = dict(op="create", epoch=epoch, text=title)
            store.recurring_change(dict(common, id=FIRST, zone="UTC+05:45", minute="08:30", weekday=None),
                                   at="2026-01-02T00:00:00+00:00")
            self.assertEqual(len(store.tick("2026-01-02T02:45:00+00:00")), 1)
            store.recurring_change(dict(common, id=SECOND, zone=LONG_ZONE, minute="22:45", weekday=2),
                                   at="2026-01-02T03:00:00+00:00")

        def durable():
            with closing(sqlite3.connect(db)) as con:
                return list(con.iterdump())

        driver, opened, writes, reads = native.OrdinaryMemoryNative(), False, [], []
        before = []
        real_request = AssistantAPI.request

        def record(client, path, data=None):
            if data is not None:
                writes.append(path)
            elif path == ROUTE:
                reads.append(path)
            return real_request(client, path, data)

        def descend(w):
            for kid in w.winfo_children():
                yield kid
                yield from descend(kid)

        def display(app):
            nonlocal opened
            if not app.snapshot:
                return False
            if not opened:
                rules = real_request(app.api, ROUTE)
                real_request(app.api, ROUTE, dict(op="start", id=FIRST, revision=1, epoch=rules["epoch"]))
                before[:] = durable()
                frame = app.panels["reminders"][0]
                app.tabs.select(frame)
                driver.click(frame, "周期提醒…")
                opened = True
                return False
            v = app._recurring_rules_view
            if v.busy:
                return False
            # Enlarge again to exercise both directions, without replacing controls.
            for width in (640, 420, 360, 640):
                v.window.geometry(f"{width}x560")
                v.window.update_idletasks()
                self.assertEqual(v.window.winfo_width(), width)
                for rule, expected, absent in (
                        (SECOND, ("每周三", "22:45", LONG_ZONE, "地区时区", "尚无记录", "未启用时不会触发"),
                         ("UTC+05:45", "08:30", "2026-01-02")),
                        (FIRST, ("每天", "08:30", "UTC+05:45", "固定偏移", "2026-01-02", "已启用"),
                         (LONG_ZONE, "22:45", "尚无记录", "未启用时不会触发"))):
                    # Use the real selection event binding, not a call to sync().
                    v.list.selection_set(rule)
                    v.list.event_generate("<<TreeviewSelect>>")
                    v.window.update_idletasks()
                    labels = [w for w in descend(v.window) if w.winfo_class() == "TLabel" and w.winfo_ismapped()]
                    rendered = "\n".join(str(w.cget("text")) for w in labels)
                    if long:
                        reader = v.detail_reader
                        self.assertTrue(reader.winfo_viewable())
                        self.assertTrue(reader.instate(["readonly"]))
                        self.assertEqual(reader.get(), title)
                        self.assertIn("提醒全文", rendered)
                        scroll, = [control for control in reader.master.winfo_children()
                                   if control.winfo_class() == "TScrollbar"]
                        for position in (1.0, 0.0):
                            reader.tk.call(scroll.cget("command"), "moveto", position)
                            v.window.update_idletasks()
                            left, right = reader.xview()
                            self.assertTrue(0 < left < right == 1 if position else 0 == left < right < 1)
                        # The real table (not its heading or an overlay) and
                        # the controls must still be reachable beside the text.
                        v.list.see(rule)
                        v.window.update_idletasks()
                        bounds = v.list.bbox(rule, "state")
                        self.assertTrue(bounds)
                        x, y, w, h = bounds
                        x, y = x+w//2, y+h//2
                        self.assertEqual(v.list.identify_row(y), rule)
                        self.assertEqual(v.list.identify_region(x, y), "cell")
                        self.assertIs(v.window.winfo_containing(v.list.winfo_rootx()+x,
                                                                v.list.winfo_rooty()+y), v.list)
                        for control in (*v.buttons.values(), v.refresh_button, v.forget_button,
                                        v.create_button, reader, scroll):
                            self.assertIs(v.window.winfo_containing(
                                control.winfo_rootx()+control.winfo_width()//2,
                                control.winfo_rooty()+control.winfo_height()//2), control)
                    else:
                        self.assertIn(title, rendered)
                    for token in ("计划时刻", "最近触发日", *expected):
                        self.assertIn(token, rendered, f"{width}px {rule[0]} selected")
                    for token in absent:
                        self.assertNotIn(token, rendered)
                    buttons = [v.create_button, *v.buttons.values(), v.refresh_button, v.forget_button]
                    boxes = []
                    for widget in [*buttons, *labels]:
                        x = widget.winfo_rootx() - v.window.winfo_rootx()
                        y = widget.winfo_rooty() - v.window.winfo_rooty()
                        width_px, height = widget.winfo_width(), widget.winfo_height()
                        self.assertTrue(widget.winfo_ismapped())
                        self.assertGreaterEqual(min(x, y), 0)
                        self.assertLessEqual(x + width_px, width, (widget, width))
                        self.assertLessEqual(y + height, v.window.winfo_height(), (widget, width))
                        self.assertGreaterEqual(width_px, widget.winfo_reqwidth(), (widget, width))
                        self.assertGreaterEqual(height, widget.winfo_reqheight(), (widget, width))
                        if widget in buttons:
                            boxes.append((x, y, x + width_px, y + height))
                    for n, (x, y, r, b) in enumerate(boxes):
                        for xx, yy, rr, bb in boxes[:n]:
                            self.assertTrue(r <= xx or rr <= x or b <= yy or bb <= y)
            self.assertEqual(reads, [ROUTE])
            self.assertEqual(writes, [])
            self.assertEqual(durable(), before)
            return True

        with patch.object(AssistantAPI, "request", record):
            try:
                driver.run_app(db, display)
            finally:
                gc.collect()

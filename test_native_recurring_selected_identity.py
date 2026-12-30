"""Read and check the exact selected recurring reminder in a real native window."""
from contextlib import closing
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
IDS = ("deadbeef" + "1" * 24, "deadbeef" + "2" * 24, "deadbeef" + "3" * 24)
TITLE = "周末图书归还复核"
ZONES = ("UTC", "Asia/Shanghai", "Asia/Shanghai")


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY"), "requires real native X11")
class SelectedRule(unittest.TestCase):
    def launch(self, interact):
        db = Path(self.enterContext(TemporaryDirectory())).resolve() / "rules.sqlite"
        with closing(AssistantStore(db)) as s:
            epoch = s.recurring_rules()["epoch"]
            for ident, zone in zip(IDS, ZONES):
                s.recurring_change(dict(op="create", id=ident, epoch=epoch, text=TITLE,
                                        zone=zone, minute="16:42", weekday=2))
        ui = native.OrdinaryMemoryNative()
        posts, reads = [], []
        real = AssistantAPI.request
        def record(api, path, data=None, **kwargs):
            if data is not None:
                posts.append((path, data.copy()))
            elif path == ROUTE:
                reads.append(path)
            return real(api, path, data, **kwargs)
        opened = False
        def drive(a):
            nonlocal opened
            if not a.snapshot or a.active:
                return False
            if not opened:
                a.tabs.select(a.panels["reminders"][0])
                ui.click(a.panels["reminders"][0], "周期提醒…")
                opened = True
                return False
            v = a._recurring_rules_view
            if v.busy:
                return False
            return interact(v, posts, reads)
        with patch.object(AssistantAPI, "request", record):
            ui.run_app(db, drive)
        with closing(sqlite3.connect(db)) as sql:
            return sql.execute("SELECT id, revision FROM assistant_recurring_rules ORDER BY id").fetchall()

    def pick(self, view, ident):
        tree = view.list
        tree.see(ident)
        view.window.update_idletasks()
        x, y, w, h = tree.bbox(ident, "text")
        for event in ("<ButtonPress-1>", "<ButtonRelease-1>"):
            tree.event_generate(event, x=x + w // 2, y=y + h // 2)
        view.window.update()
        self.assertEqual(tree.selection(), (ident,))
        self.assertEqual(tree.focus(), ident)

    def test_refresh_keeps_arrow_navigation_on_the_selected_rule(self):
        phase = []
        def drive(v, posts, reads):
            rows = v.list.get_children()
            self.assertEqual(set(rows), set(IDS))
            if not phase:
                self.pick(v, rows[1])
                phase.extend(rows)
                v.refresh_button.invoke()
                return False
            self.assertEqual(tuple(phase), rows)
            self.assertEqual(v.list.selection(), (rows[1],))
            v.list.focus_force()
            v.list.event_generate("<KeyPress-Down>")
            self.assertEqual(v.list.selection(), (rows[2],))
            self.assertEqual(v.selected()["id"], rows[2])
            self.assertEqual(posts, [])
            self.assertEqual(reads, [ROUTE, ROUTE])
            return True
        self.assertEqual(self.launch(drive), [(i, 1) for i in IDS])

    def test_real_default_no_dialog_distinguishes_identical_named_plans(self):
        reviews = []
        def drive(v, posts, reads):
            if len(reviews) == 3:
                self.assertEqual(len(posts), 1)
                route, payload = posts[0]
                self.assertEqual((route, payload["op"], payload["id"]), (ROUTE, "delete", IDS[2]))
                self.assertEqual(set(v.list.get_children()), set(IDS[:2]))
                return True
            n = len(reviews)
            self.assertEqual(posts, [])
            ident = IDS[n]
            self.pick(v, ident)
            tk = v.window.tk
            modal = str(v.window) + ".__tk__messagebox"
            def respond():
                if not int(tk.call("winfo", "exists", modal)):
                    v.window.after(5, respond)
                    return
                reviews.append((str(tk.call(modal + ".msg", "cget", "-text")),
                                str(tk.call(modal + ".no", "cget", "-default"))))
                tk.call(modal + (".yes" if n == 2 else ".no"), "invoke")
            alarm = v.window.after(3000, lambda: tk.call("destroy", modal))
            try:
                v.window.after(5, respond)
                v.buttons["delete"].invoke()
            finally:
                v.window.after_cancel(alarm)
            message, default = reviews[n]
            self.assertEqual(default, "active")
            for cue in (TITLE, "每周三", "16:42", ZONES[n], ident):
                self.assertIn(cue, message)
            for sibling in set(IDS) - {ident}:
                self.assertNotIn(sibling, message)
            return False
        self.assertEqual(self.launch(drive), [(i, 1) for i in IDS[:2]])

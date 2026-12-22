"""Native completion remains visible even if an older real GET arrives late."""
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI, BASE
from assistant_store import AssistantStore
from evidence.desktop import test_ordinary_memory_native as native


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY"), "isolated Tk/X11 required")
class NativeCompleteFollowupPoll(unittest.TestCase):
    def test_done_receipt_before_old_snapshot_keeps_only_sibling_notice(self):
        db = Path(self.enterContext(TemporaryDirectory())) / "synthetic.sqlite"
        due = "2010-05-17T09:00:00+08:00"
        with closing(AssistantStore(db)) as store:
            a, b = [store.new_followup("同名事项", "核对下周预约", due) for _ in range(2)]
            self.assertEqual(store.alerts(), [])

        fix = native.OrdinaryMemoryNative()
        original = AssistantAPI.request
        arm, captured, release, delivered = (Event() for _ in range(4))
        gate_fresh, fresh_wanted = Event(), Event()
        writes = []
        def wire(client, path, data=None, **kwargs):
            result = original(client, path, data, **kwargs)
            if data is not None:
                writes.append((path, data, result))
            elif path == BASE and arm.is_set():
                if not captured.is_set():
                    self.assertCountEqual([x["reminder_id"] for x in result["alerts"]],
                                          [a["reminder_id"], b["reminder_id"]])
                    captured.set()
                    if not release.wait(7):
                        raise AssertionError("old dashboard never released")
                    delivered.set()
                elif not gate_fresh.is_set():
                    fresh_wanted.set()
                    if not gate_fresh.wait(7):
                        raise AssertionError("fresh dashboard never released")
            return result

        def select(app):
            frame, _, box, _ = app.panels["followups"]
            app.tabs.select(frame)
            ids = [row["id"] for row in app.snapshot["followups"]]
            box.selection_clear(0, "end")
            box.selection_set(ids.index(a["id"]))
            app.panel_detail("followups")
            return frame

        def assert_view(app, open_a):
            rows = {r["id"]: r["state"] for r in app.snapshot["followups"]}
            self.assertEqual(rows, {a["id"]: "open" if open_a else "done", b["id"]: "open"})
            self.assertCountEqual([r["reminder_id"] for r in app.snapshot["alerts"]],
                                  [b["reminder_id"]] + ([a["reminder_id"]] if open_a else []))
            for panel, label in (("followups", "跟进"), ("alerts", "通知")):
                title = app.tabs.tab(app.panels[panel][0], "text").strip()
                self.assertEqual(title, f"{label} ({2 if open_a else 1})")
        stage = 0
        def driver(app):
            nonlocal stage
            if not app.snapshot:
                return False
            if stage == 0:
                if app.active:
                    return False
                assert_view(app, True)
                select(app)
                arm.set()
                app.refresh()
            elif stage == 1:
                if not captured.is_set():
                    return False
                # Drive the normal Linux Tk confirmation, not the method
                # behind the button. A second invocation after success must
                # neither ask again nor issue another command.
                def yes():
                    box = ".__tk__messagebox"
                    if int(app.root.tk.call("winfo", "exists", box)):
                        app.root.tk.call(box + ".yes", "invoke")
                    else:
                        app.root.after(5, yes)
                app.root.after(5, yes)
                fix.click(select(app), "完成所选")
            elif stage == 2:
                if "change-followups" in app.active or not writes:
                    return False
                try:
                    self.assertEqual([(p, d, r["state"]) for p, d, r in writes],
                                     [(BASE + "/followups", {"id": a["id"], "complete": True}, "done")])
                    assert_view(app, False)
                    fix.click(select(app), "完成所选")
                finally:
                    release.set()
            elif stage == 3:
                if not (delivered.is_set() and fresh_wanted.is_set()):
                    return False
                try:
                    assert_view(app, False)
                finally:
                    gate_fresh.set()
            elif "snapshot" not in app.active:
                assert_view(app, False)
                return True
            else:
                return False
            stage += 1
            return False
        try:
            with patch.object(AssistantAPI, "request", wire):
                fix.run_app(db, driver)
        finally:
            release.set()
            gate_fresh.set()
        self.assertEqual(len(writes), 1)

        def reopened(app):
            if not app.snapshot:
                return False
            assert_view(app, False)
            return True
        fix.run_app(db, reopened)
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
            self.assertCountEqual(conn.execute("SELECT reminder_id,state FROM assistant_alerts").fetchall(),
                                  [(a["reminder_id"], "dismissed"), (b["reminder_id"], "unread")])
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM assistant_messages").fetchone()[0], 0)

    def test_lost_or_mismatched_receipt_reads_back_without_duplicate_write(self):
        from desktop import ClientError
        from tkinter import messagebox
        for mode in ("lost", "sibling"):
            with self.subTest(mode=mode), TemporaryDirectory() as tmp:
                db = Path(tmp) / "synthetic.sqlite"
                with closing(AssistantStore(db)) as store:
                    a, b = [store.new_followup("同名", "同一个步骤") for _ in range(2)]
                    decoy = store.complete_followup(b["id"])
                fix = native.OrdinaryMemoryNative()
                attempted, checking, release = (Event() for _ in range(3))
                original = AssistantAPI.request
                writes = []

                def wire(client, path, data=None, **kwargs):
                    result = original(client, path, data, **kwargs)
                    if data is not None:
                        writes.append((path, data))
                        attempted.set()
                        if mode == "lost":
                            raise ClientError("合成延迟：已提交，回执未到")
                        return decoy
                    if path == BASE and attempted.is_set():
                        checking.set()
                        if not release.wait(5):
                            raise AssertionError("fresh check not released")
                    return result

                stage = 0
                def drive(app):
                    nonlocal stage
                    if not app.snapshot:
                        return False
                    frame = app.panels["followups"][0]
                    if stage == 0:
                        if app.active:
                            return False
                        app.tabs.select(frame)
                        self.assertEqual(app.selected_record("followups"), a)
                        fix.click(frame, "完成所选")
                    elif stage == 1:
                        if not checking.is_set():
                            return False
                        try:
                            self.assertIn("未确认", app.status.get())
                            self.assertEqual(app.selected_record("followups"), a)
                            fix.click(frame, "完成所选")  # read check only; cannot POST again
                            self.assertEqual(confirm.call_count, 1)
                        finally:
                            release.set()
                    else:
                        if app.active:
                            return False
                        self.assertIn("已核对：跟进已完成", app.status.get())
                        self.assertEqual(app.selected_record("followups")["id"], a["id"])
                        self.assertEqual(app.selected_record("followups")["state"], "done")
                        return True
                    stage += 1
                    return False

                try:
                    with patch.object(AssistantAPI, "request", wire), patch.object(
                            messagebox, "askyesno", return_value=True) as confirm:
                        fix.run_app(db, drive)
                finally:
                    release.set()
                self.assertEqual(writes, [(BASE + "/followups", {"id": a["id"], "complete": True})])

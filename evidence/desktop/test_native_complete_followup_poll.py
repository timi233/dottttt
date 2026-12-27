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
                                     [(BASE + "/followups", {"id": a["id"], "complete": True,
                                                             "epoch": app.snapshot["memory_create_epoch"]}, "done")])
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
                writes, epochs = [], []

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
                        epochs.append(app.snapshot["memory_create_epoch"])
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
                self.assertEqual(writes, [(BASE + "/followups", {"id": a["id"], "complete": True,
                                                                 "epoch": epochs[0]})])

    def test_linked_reminder_not_actionable_while_completion_overview_is_stale(self):
        # Same-name, same-due sibling is not the plan we just completed.
        # Exercise both durable outcomes of this race (cancel before due,
        # or due tick between the old overview and completion).
        from desktop import ClientError
        from threading import current_thread, main_thread
        for fired, lost in ((False, False), (True, False), (False, True), (True, True)):
            with self.subTest(fired=fired, lost=lost), TemporaryDirectory() as folder:
                db = Path(folder).resolve() / "synthetic.sqlite"
                due = "2099-07-09T10:00:00Z"
                with closing(AssistantStore(db)) as store:
                    a, b = [store.new_followup("同名事项", "核对下周预约", due) for _ in range(2)]
                fix = native.OrdinaryMemoryNative()
                real = AssistantAPI.request
                armed, old_read, release, failed_read, allow = (Event() for _ in range(5))
                writes = []

                def wire(client, path, data=None):
                    if path == BASE and data is None and current_thread() is not main_thread() and armed.is_set():
                        if not old_read.is_set():
                            snapshot = real(client, path)
                            self.assertEqual([r["state"] for r in snapshot["reminders"]], ["scheduled", "scheduled"])
                            old_read.set()
                            self.assertTrue(release.wait(5))
                            return snapshot
                        if not allow.is_set():
                            failed_read.set()
                            raise ClientError("合成断读")
                    result = real(client, path, data)
                    if data is not None:
                        writes.append((path, data, result))
                        if lost:
                            raise ClientError("跟进已提交，合成丢弃回执")
                    return result

                def select(app, area, ident):
                    frame, _, box, detail = app.panels[area]
                    app.tabs.select(frame)
                    ids = [row["id"] for row in app.snapshot[area]]
                    box.selection_clear(0, "end")
                    box.selection_set(ids.index(ident))
                    app.panel_detail(area)
                    return frame, box, detail

                def verify(app, terminal=None):
                    rows = {r["id"]:r for r in app.snapshot["reminders"]}
                    self.assertEqual(rows[b["reminder_id"]]["state"], "fired" if terminal and fired else "scheduled")
                    frame, box, detail = select(app, "reminders", a["reminder_id"])
                    i = next(i for i,r in enumerate(app.snapshot["reminders"]) if r["id"] == a["reminder_id"])
                    if terminal:
                        self.assertIn("已提醒" if terminal == "fired" else "已取消", box.get(i))
                        self.assertEqual(rows[a["reminder_id"]]["state"], terminal)
                    else:
                        # A confirmed followup may have cancelled an untriggered
                        # plan or dismissed an already-fired alert. Do not
                        # invent the outcome from an old scheduled row.
                        self.assertIn("待核对", box.get(i))
                        self.assertNotIn("待提醒", box.get(i))
                        self.assertIn("关联跟进完成尚未确认" if lost else "关联跟进已完成",
                                      detail.get("1.0", "end-1c"))
                        self.assertEqual(next(r for r in app.snapshot["followups"] if r["id"] == a["id"])["state"],
                                         "open" if lost else "done")
                    self.assertTrue(app._cancel_plan_button.instate(["disabled"]))
                    with patch("tkinter.messagebox.askyesno", side_effect=AssertionError("duplicate cancel")):
                        fix.click(frame, "撤回所选")
                        app.cancel_reminder()  # method guard also covers an undelivered selection event
                    self.assertEqual(len(writes), 1)
                    if not terminal:
                        select(app, "reminders", b["reminder_id"])
                        self.assertTrue(app._cancel_plan_button.instate(["!disabled"]))

                stage = 0
                def drive(app):
                    nonlocal stage
                    if not app.snapshot:
                        return False
                    if stage == 0:
                        if app.active:
                            return False
                        armed.set()
                        app.refresh()
                    elif stage == 1:
                        if not old_read.is_set():
                            return False
                        if fired:
                            # No wall-clock waiting or environment time
                            # changes: the real scheduler's deterministic
                            # due tick advances these exact two records.
                            with closing(AssistantStore(db)) as store:
                                self.assertEqual(len(store.tick("2099-07-09T10:01:00Z")), 2)
                        frame, _, _ = select(app, "followups", a["id"])
                        def yes():
                            box = ".__tk__messagebox"
                            if int(app.root.tk.call("winfo", "exists", box)):
                                app.root.tk.call(box + ".yes", "invoke")
                            else:
                                app.root.after(5, yes)
                        app.root.after(5, yes)
                        fix.click(frame, "完成所选")
                    elif stage == 2:
                        if "change-followups" in app.active or not writes:
                            return False
                        self.assertEqual(writes[0][:2], (BASE + "/followups", {"id":a["id"], "complete":True,
                                                                              "epoch":app.snapshot["memory_create_epoch"]}))
                        self.assertEqual(writes[0][2]["state"], "done")
                        with closing(AssistantStore(db)) as store:
                            actual = {r["id"]:r["state"] for r in store.reminders()}
                            self.assertEqual(actual, {a["reminder_id"]:"fired" if fired else "cancelled",
                                                       b["reminder_id"]:"fired" if fired else "scheduled"})
                            self.assertNotIn(a["reminder_id"], [r["reminder_id"] for r in store.alerts()])
                        try:
                            verify(app)
                        finally:
                            release.set()
                    elif stage == 3:
                        if not failed_read.is_set() or "snapshot" in app.active:
                            return False
                        verify(app)
                        allow.set()
                        app.refresh()
                    elif stage == 4:
                        if "snapshot" in app.active:
                            return False
                        verify(app, "fired" if fired else "cancelled")
                        return True
                    stage += 1
                    return False
                try:
                    with patch.object(AssistantAPI, "request", wire):
                        fix.run_app(db, drive)
                finally:
                    release.set()
                    allow.set()

                def reopened(app):
                    if not app.snapshot:
                        return False
                    verify(app, "fired" if fired else "cancelled")
                    self.assertEqual({r["id"]:r["state"] for r in app.snapshot["followups"]},
                                     {a["id"]:"done", b["id"]:"open"})
                    self.assertEqual([r["reminder_id"] for r in app.snapshot["alerts"]],
                                     [b["reminder_id"]] if fired else [])
                    return True
                fix.run_app(db, reopened)

    def test_cancellation_confirmation_open_during_external_followup_completion(self):
        db = Path(self.enterContext(TemporaryDirectory())) / "synthetic.sqlite"
        with closing(AssistantStore(db)) as store:
            a, b = [store.new_followup("同名事项", "同一步骤", "2099-07-09T10:00:00Z") for _ in range(2)]
        fix = native.OrdinaryMemoryNative()
        real = AssistantAPI.request
        writes, dialog, shown = [], [], []
        def wire(api, path, data=None):
            if data is not None:
                writes.append((path, data))
            return real(api, path, data)

        def drive(app):
            if not app.snapshot or app.active:
                return False
            if shown:
                self.assertEqual(dialog, ["撤回提醒"])
                self.assertEqual(writes, [])
                self.assertIn("未再次撤回", shown[0])
                return True
            frame, _, box, _ = app.panels["reminders"]
            app.tabs.select(frame)
            ids = [r["id"] for r in app.snapshot["reminders"]]
            self.assertCountEqual(ids, [a["reminder_id"], b["reminder_id"]])
            box.selection_clear(0, "end")
            box.selection_set(ids.index(a["reminder_id"]))
            app.panel_detail("reminders")
            self.assertTrue(app._cancel_plan_button.instate(["!disabled"]))

            # The genuine Tk messagebox has its own event loop. Another
            # client can complete the followup while that dialog is open.
            def complete():
                path = ".__tk__messagebox"
                if not int(app.root.tk.call("winfo", "exists", path)):
                    app.root.after(5, complete)
                    return
                dialog.append(app.root.tk.call("wm", "title", path))
                self.assertEqual(real(AssistantAPI(app.api.port), BASE + "/followups",
                    {"id":a["id"], "complete":True})["state"], "done")
                app.refresh()
                def settle():
                    if "snapshot" in app.active:
                        app.root.after(5, settle)
                        return
                    self.assertEqual(next(r for r in app.snapshot["reminders"]
                                         if r["id"] == a["reminder_id"])["state"], "cancelled")
                    app.root.tk.call(path + ".yes", "invoke")
                app.root.after(5, settle)
            app.root.after(5, complete)
            timeout = app.root.after(3000, lambda: app.root.tk.call("destroy", ".__tk__messagebox"))
            try:
                fix.click(frame, "撤回所选")
            finally:
                app.root.after_cancel(timeout)
            # Wait for any wire activity to settle before proving absence.
            shown.append(app.status.get())
            return False

        with patch.object(AssistantAPI, "request", wire):
            fix.run_app(db, drive)
        with closing(AssistantStore(db)) as store:
            self.assertEqual({r["id"]:r["state"] for r in store.reminders()},
                             {a["reminder_id"]:"cancelled", b["reminder_id"]:"scheduled"})

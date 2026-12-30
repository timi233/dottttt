"""Review the exact follow-up in a real Tk modal; an observed completion voids stale consent."""
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI, BASE
from assistant_store import AssistantStore
from evidence.desktop import test_ordinary_memory_native as native

ROUTE = BASE + "/followups"


def lifetime(folder, mode):
    fix = native.OrdinaryMemoryNative()
    db = Path(folder).resolve() / "private.sqlite"
    with closing(AssistantStore(db)) as store:
        a, b = [store.new_followup("同名跟进", step, "2099-05-01T08:00:00+08:00")
                for step in ("确认第一个预约", "保留第二个预约")]
    original = AssistantAPI.request
    writes, dialog, selected, failures, epochs = [], [], [], [], []
    independent = []
    def wire(client, path, data=None, **kwargs):
        if data is not None:
            writes.append((path, data.copy()))
        return original(client, path, data, **kwargs)

    def expected_dashboard(app):
        states = {r["id"]: r["state"] for r in app.snapshot["followups"]}
        plans = {r["id"]: r["state"] for r in app.snapshot["reminders"]}
        completed = mode != "cancel"
        fix.assertEqual(states[a["id"]], "done" if completed else "open")
        fix.assertEqual(states[b["id"]], "open")
        fix.assertEqual(plans[a["reminder_id"]], "cancelled" if completed else "scheduled")
        fix.assertEqual(plans[b["reminder_id"]], "scheduled")
        fix.assertEqual(app.snapshot["alerts"], [])

    def drive(app):
        if not app.snapshot or app.active:
            return False
        if selected:
            expected_dashboard(app)
            return True
        selected.append(a["id"])
        epochs.append(app.snapshot["memory_create_epoch"])
        frame, _, box, _ = app.panels["followups"]
        app.tabs.select(frame)
        ids = [r["id"] for r in app.snapshot["followups"]]
        box.selection_clear(0, "end")
        box.selection_set(ids.index(a["id"]))
        app.panel_detail("followups")
        root = app.root
        tk = root.tk
        modal = ".__tk__messagebox"
        deadline = monotonic() + 4
        def handle():
            try:
                fix.assertLess(monotonic(), deadline, "review did not observe refreshed selection")
                if not int(tk.call("winfo", "exists", modal)):
                    root.after(10, handle)
                    return
                if not dialog:
                    dialog.append((str(tk.call(modal + ".msg", "cget", "-text")),
                                   str(tk.call(modal + ".no", "cget", "-default"))))
                    if mode != "cancel":
                        if mode == "other":
                            independent.append(original(app.api, ROUTE, {"id": a["id"], "complete": True}))
                        else:
                            # The overview reorders open rows. The same selected target remains valid.
                            independent.append(original(app.api, ROUTE, {"text":"另一个事项", "next_step":"仅插入"}))
                        app.refresh()
                if mode != "cancel" and not any(r["id"] == independent[0]["id"] and
                        r["state"] == independent[0]["state"] for r in app.snapshot["followups"]):
                    root.after(10, handle)
                    return
                tk.call(modal + (".no" if mode == "cancel" else ".yes"), "invoke")
            except Exception as exc:
                failures.append(exc)
                if int(tk.call("winfo", "exists", modal)):
                    tk.call(modal + ".no", "invoke")
        root.after(10, handle)
        fix.click(frame, "完成所选")
        if failures:
            raise failures[0]
        return False

    def reopened(app):
        if not app.snapshot or app.active:
            return False
        expected_dashboard(app)
        return True

    with patch.object(AssistantAPI, "request", wire):
        fix.run_app(db, drive)
        fix.run_app(db, reopened)
    fix.assertEqual(writes, [(ROUTE, {"id": a["id"], "complete": True, "epoch": epochs[0]})]
                    if mode == "valid" else [])
    fix.assertEqual(len(dialog), 1)
    fix.assertIn(a["text"], dialog[0][0])
    fix.assertIn(a["next_step"], dialog[0][0])
    fix.assertNotIn(b["next_step"], dialog[0][0])
    fix.assertEqual(dialog[0][1], "active")  # default action is No
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
        persisted = conn.execute("SELECT reminder_id FROM assistant_reminder_cancellations").fetchall()
        fix.assertEqual(persisted, [] if mode == "cancel" else [(a["reminder_id"],)])


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY"), "real Tk/X11 required")
class NativeFollowupCompletionReview(unittest.TestCase):
    def test_complete_review_distinguishes_equal_plans_by_due_time_across_restart(self):
        # Equal titles and next steps; the planned time (not the UUID) tells
        # the person which of two otherwise identical appointments to close.
        from assistant_desktop import reminder_plan_clock
        ui = native.OrdinaryMemoryNative()
        with TemporaryDirectory() as folder:
            db = Path(folder) / "plans.sqlite"
            with closing(AssistantStore(db)) as store:
                first, second = [store.new_followup("归还借阅本", "送到归还台", due) for due in
                                 ("2098-03-10T16:00:00+08:00", "2098-04-12T10:30:00+08:00")]
            real = AssistantAPI.request
            writes, reviews = [], []
            ambiguous = False

            def wire(api, path, data=None, **kw):
                if data is not None:
                    writes.append((path, data.copy()))
                result = real(api, path, data, **kw)
                if ambiguous and path == BASE and data is None:
                    duplicate = next(r for r in result["reminders"] if r["id"] == first["reminder_id"])
                    return {**result, "reminders": [*result["reminders"], duplicate]}
                return result

            def review(app, target, other, accept):
                frame, _, box, detail = app.panels["followups"]
                app.tabs.select(frame)
                idx = [r["id"] for r in app.snapshot["followups"]].index(target["id"])
                box.selection_clear(0, "end")
                box.selection_set(idx)
                app.panel_detail("followups")
                target_clocks = reminder_plan_clock(target["due_at"])
                self.assertIn(target_clocks[0], detail.get("1.0", "end-1c"))
                tk, modal = app.root.tk, ".__tk__messagebox"
                def respond():
                    if not int(tk.call("winfo", "exists", modal)):
                        app.root.after(5, respond)
                        return
                    text = str(tk.call(modal + ".msg", "cget", "-text"))
                    default = str(tk.call(modal + ".no", "cget", "-default"))
                    reviews.append((text, default))
                    tk.call(modal + (".yes" if accept else ".no"), "invoke")
                alarm = app.root.after(3000, lambda: tk.call("destroy", modal))
                try:
                    app.root.after(5, respond)
                    ui.click(frame, "完成所选")
                finally:
                    app.root.after_cancel(alarm)
                text, default = reviews[-1]
                self.assertEqual(default, "active")
                if ambiguous:
                    self.assertIn("关联提醒时间待核对", text)
                    for stamp in target_clocks:
                        self.assertNotIn(stamp, text)
                else:
                    for stamp in target_clocks:
                        self.assertIn(stamp, text)
                for stamp in reminder_plan_clock(other["due_at"]):
                    self.assertNotIn(stamp, text)
                self.assertIn(target["id"], text)
                self.assertNotIn(other["id"], text)
                self.assertIn("未触发的关联提醒会撤回", text)

            def settled(app):
                if not app.snapshot or app.active:
                    return False
                self.assertEqual({r["id"]:r["state"] for r in app.snapshot["followups"]},
                                 {first["id"]:"open", second["id"]:"done"})
                self.assertEqual({r["id"]:r["state"] for r in app.snapshot["reminders"]},
                                 {first["reminder_id"]:"scheduled", second["reminder_id"]:"cancelled"})
                self.assertEqual(app.snapshot["alerts"], [])
                return True

            def drive(app):
                nonlocal ambiguous
                if not app.snapshot or app.active:
                    return False
                if not reviews:
                    review(app, first, second, False)
                    self.assertEqual(writes, [])
                    ambiguous = True
                    app.refresh(True)
                elif len(reviews) == 1:
                    review(app, first, second, False)
                    self.assertEqual(writes, [])
                    ambiguous = False
                    app.refresh(True)
                elif len(reviews) == 2:
                    review(app, second, first, True)
                else:
                    return settled(app)
                return False

            with patch.object(AssistantAPI, "request", wire):
                ui.run_app(db, drive)
                ui.run_app(db, settled)
            self.assertEqual(len(reviews), 3)
            self.assertEqual([(p, d["id"], d["complete"]) for p, d in writes],
                             [(ROUTE, second["id"], True)])
            with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
                self.assertEqual(conn.execute("SELECT reminder_id FROM assistant_reminder_cancellations").fetchall(),
                                 [(second["reminder_id"],)])

    def test_fired_same_name_and_unlinked_item_show_exact_effect_before_completion(self):
        # Inspect the actual Tk modal, not the string passed to askyesno.
        driver = native.OrdinaryMemoryNative()
        with TemporaryDirectory() as folder:
            db = Path(folder) / "followups.sqlite"
            with closing(AssistantStore(db)) as store:
                target, sibling = [store.new_followup("同名待办", "核对合成清单",
                                                      "2020-01-01T00:00:00+00:00") for _ in range(2)]
                plain = store.new_followup("同名待办", "核对合成清单")
                store.tick()
            writes, reviews, errors = [], [], []
            real = AssistantAPI.request

            def observe(api, path, data=None, **kwargs):
                if data is not None:
                    writes.append((path, data.copy()))
                return real(api, path, data, **kwargs)

            def review(app, row, yes):
                frame, _, box, _ = app.panels["followups"]
                app.tabs.select(frame)
                rows = app.snapshot["followups"]
                box.selection_clear(0, "end")
                box.selection_set(next(i for i,r in enumerate(rows) if r["id"] == row["id"]))
                app.panel_detail("followups")
                tk, modal = app.root.tk, ".__tk__messagebox"
                def respond():
                    if not int(tk.call("winfo", "exists", modal)):
                        app.root.after(10, respond)
                        return
                    try:
                        reviews.append(str(tk.call(modal + ".msg", "cget", "-text")))
                        self.assertEqual(str(tk.call(modal + ".no", "cget", "-default")), "active")
                    except Exception as exc:
                        errors.append(exc)
                    tk.call(modal + (".yes" if yes and not errors else ".no"), "invoke")
                alarm = app.root.after(3000, lambda: tk.call("destroy", modal))
                try:
                    app.root.after(10, respond)
                    driver.click(frame, "完成所选")
                finally:
                    app.root.after_cancel(alarm)
                if errors:
                    raise errors[0]

            def settled(app):
                self.assertEqual({r["id"]:r["state"] for r in app.snapshot["followups"]},
                                 {target["id"]:"done", sibling["id"]:"open", plain["id"]:"open"})
                self.assertEqual([r["reminder_id"] for r in app.snapshot["alerts"]], [sibling["reminder_id"]])
                self.assertEqual(len(writes), 1)
                self.assertEqual((writes[0][0], writes[0][1]["id"], writes[0][1]["complete"]),
                                 (ROUTE, target["id"], True))
                return True

            def drive(app):
                if not app.snapshot or app.active:
                    return False
                if reviews:
                    return settled(app)
                for row in (target, sibling, plain):
                    review(app, row, False)
                    self.assertIn(row["id"], reviews[-1])
                    self.assertTrue(all(other["id"] not in reviews[-1] for other in
                                        (target, sibling, plain) if other is not row))
                    if row["reminder_id"] is not None:
                        self.assertIn("未触发", reviews[-1])
                        self.assertIn("未读通知会移出未读列表", reviews[-1])
                    else:
                        self.assertIn("未设置关联提醒", reviews[-1])
                        self.assertNotIn("移出未读列表", reviews[-1])
                self.assertEqual(writes, [])
                self.assertEqual({r["reminder_id"] for r in app.snapshot["alerts"]},
                                 {target["reminder_id"], sibling["reminder_id"]})
                review(app, target, True)
                return False

            with patch.object(AssistantAPI, "request", observe):
                driver.run_app(db, drive)
                driver.run_app(db, lambda app: bool(app.snapshot and not app.active) and settled(app))
            self.assertEqual(len(reviews), 4)

    def test_review_with_concurrent_completion_positive_reorder_and_decline(self):
        for mode in ("other", "valid", "cancel"):
            with self.subTest(mode=mode), TemporaryDirectory() as folder:
                p = subprocess.run([sys.executable, "-B", __file__, folder, mode], timeout=25,
                                   text=True, capture_output=True)
                self.assertEqual(p.returncode, 0, p.stdout + p.stderr[-1900:])


if __name__ == "__main__":
    if len(sys.argv) == 3:
        lifetime(*sys.argv[1:])
    else:
        unittest.main()

"""Cold local startup: saved but inert recurring rules need an explicit cue."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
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
FIRST, SECOND = "a"*32, "b"*32
LABEL = "同名合成周期提醒"


def seed(db):
    moment = datetime.now(timezone.utc)
    minute = (moment + timedelta(hours=3)).strftime("%H:%M")
    with closing(AssistantStore(db)) as store:
        epoch = store.recurring_rules()["epoch"]
        for ident, weekday in ((FIRST,None),(SECOND,(moment.weekday()+1)%7)):
            result=store.recurring_change({"op":"create","epoch":epoch,"id":ident,"text":LABEL,
                                           "zone":"UTC","minute":minute,"weekday":weekday})
            assert result["rule"]["active"] is True
        store.recurring_change({"op":"stop","epoch":epoch,"id":FIRST,"revision":1})
        # One had explicitly stopped, one was explicitly active before exit.
        # After cold start both are inert; do not invent why each is inactive.
        assert [r["active"] for r in store.recurring_rules()["rules"]]==[False,True]
        return epoch


@unittest.skipUnless(sys.platform=="linux" and os.getenv("DISPLAY"),
                     "requires actual owned native X11 launcher")
class NativeRecurringResumeCue(unittest.TestCase):
    def test_cold_start_surfaces_inert_count_and_only_explicit_selected_start(self):
        db=Path(self.enterContext(TemporaryDirectory())).resolve()/"resume.sqlite"
        earlier=seed(db)
        stage,posts=[],[]
        real=AssistantAPI.request
        driver=native.OrdinaryMemoryNative()
        def wire(client,path,data=None,**opts):
            if data is not None:
                posts.append((path,data.copy()))
            return real(client,path,data,**opts)
        def durable():
            with closing(sqlite3.connect(db)) as sql:
                return (sql.execute("SELECT id,revision,last_day FROM assistant_recurring_rules ORDER BY id").fetchall(),
                        sql.execute("SELECT count(*) FROM assistant_reminders").fetchone()[0],
                        sql.execute("SELECT count(*) FROM assistant_alerts").fetchone()[0])
        def descendants(widget):
            for child in widget.winfo_children():
                yield child
                yield from descendants(child)
        def cue(app,count):
            app.root.update_idletasks()
            buttons=[w for w in descendants(app.root) if w.winfo_viewable() and
                     w.winfo_class()=="TButton" and f"{count} 条周期提醒未启用" in w.cget("text")]
            self.assertEqual(len(buttons),1,
                f"cold main window gives no explicit visible cue for {count} stored inert plans; "
                f"overview count={app.snapshot.get('recurring_status')!r}")
            self.assertIn("不会触发",buttons[0].cget("text"))
            return buttons[0]
        def drive(app):
            if not app.snapshot or "snapshot" in app.active:
                return False
            if not stage:
                self.assertEqual(app.tabs.select(),str(app.chat_tab))
                app.root.geometry("700x500")
                app.root.update_idletasks()
                self.assertEqual((app.root.winfo_width(),app.root.winfo_height()),(700,500))
                rules=real(app.api,ROUTE)
                self.assertNotEqual(rules["epoch"],earlier)
                self.assertEqual([r["active"] for r in rules["rules"]],[False,False])
                self.assertEqual(durable(),([(FIRST,2,None),(SECOND,1,None)],0,0))
                self.assertEqual(posts,[])
                button=cue(app,2)
                self.assertEqual(app.snapshot["recurring_status"],{"active":0,"inactive":2})
                self.assertGreaterEqual(button.winfo_width(),button.winfo_reqwidth())
                self.assertGreaterEqual(button.winfo_height(),button.winfo_reqheight())
                self.assertLessEqual(button.winfo_rootx()-app.root.winfo_rootx()+button.winfo_width(),
                                     app.root.winfo_width())
                print(f"700×500 CJK native recurring cue {button.winfo_width()}px / "
                      f"{app.root.winfo_width()}px viewport",flush=True)
                button.invoke()  # Only opens the existing exact local plan editor.
                stage.append("opened")
                return False
            v=app._recurring_rules_view
            if v.busy:
                return False
            if stage==["opened"]:
                self.assertTrue(v.window.winfo_viewable())
                self.assertEqual(posts,[])
                self.assertEqual(v.list.selection(),())
                self.assertEqual(v.list.get_children(),(FIRST,SECOND))
                self.assertFalse(v.rows[FIRST]["active"])
                self.assertFalse(v.rows[SECOND]["active"])
                v.list.selection_set(SECOND)
                v.list.event_generate("<<TreeviewSelect>>")
                v.window.update_idletasks()
                self.assertIn("未启用时不会触发",v.plan.cget("text"))
                self.assertTrue(v.buttons["start"].instate(["!disabled"]))
                v.buttons["start"].invoke()
                stage.append("started")
                return False
            if not v.rows.get(SECOND,{}).get("active"):
                return False
            if app.snapshot.get("recurring_status")!={"active":1,"inactive":1}:
                return False
            cue(app,1)
            self.assertEqual(posts,[(ROUTE,{"op":"start","epoch":v.epoch,"id":SECOND,"revision":1})])
            self.assertFalse(v.rows[FIRST]["active"])
            self.assertEqual(durable(),([(FIRST,2,None),(SECOND,2,None)],0,0))
            return True
        def cold_again(app):
            if not app.snapshot or "snapshot" in app.active:
                return False
            cue(app,2)
            self.assertEqual(app.snapshot["recurring_status"],{"active":0,"inactive":2})
            self.assertEqual(len(posts),1)
            self.assertEqual(durable(),([(FIRST,2,None),(SECOND,2,None)],0,0))
            return True
        with patch.object(AssistantAPI,"request",wire):
            try:
                driver.run_app(db,drive)
                driver.run_app(db,cold_again)
            finally:
                gc.collect()

    def test_bad_catalog_is_unknown_in_main_window_and_rule_controls_stay_disabled(self):
        db=Path(self.enterContext(TemporaryDirectory())).resolve()/"bad-catalog.sqlite"
        with closing(AssistantStore(db)) as store:
            lone=store.schedule("合成独立一次提醒",(datetime.now(timezone.utc)+timedelta(days=2)).isoformat())
        with closing(sqlite3.connect(db)) as sql, sql:
            sql.execute("CREATE TABLE assistant_recurring_rules(bad TEXT)")
            sql.execute("INSERT INTO assistant_recurring_rules VALUES('synthetic malformed catalog')")
        real=AssistantAPI.request
        posts,stage=[],[]
        driver=native.OrdinaryMemoryNative()
        def wire(client,path,data=None,**opts):
            if data is not None:
                posts.append(path)
            return real(client,path,data,**opts)
        def drive(app):
            if not app.snapshot or "snapshot" in app.active:
                return False
            if not stage:
                self.assertIsNone(app.snapshot["recurring_status"])
                self.assertEqual([(r["id"],r["state"]) for r in app.snapshot["reminders"]],
                                 [(lone["id"],"scheduled")])
                button=app._recurring_resume_button
                app.root.update_idletasks()
                self.assertTrue(button.winfo_viewable())
                self.assertIn("状态待核对",button.cget("text"))
                self.assertNotIn("未启用",button.cget("text"))
                button.invoke()
                stage.append("opened")
                return False
            view=app._recurring_rules_view
            if view.busy:
                return False
            self.assertIsNone(view.epoch)
            self.assertEqual(view.rows,{})
            self.assertTrue(view.create_button.instate(["disabled"]))
            self.assertTrue(all(b.instate(["disabled"]) for b in view.buttons.values()))
            self.assertEqual(posts,[])
            with closing(sqlite3.connect(db)) as sql:
                self.assertEqual(sql.execute("SELECT * FROM assistant_recurring_rules").fetchall(),
                                 [("synthetic malformed catalog",)])
                self.assertEqual(sql.execute("SELECT id,state FROM assistant_reminders").fetchall(),
                                 [(lone["id"],"scheduled")])
                self.assertEqual(sql.execute("SELECT count(*) FROM assistant_alerts").fetchone()[0],0)
            return True
        with patch.object(AssistantAPI,"request",wire):
            try:
                driver.run_app(db,drive)
            finally:
                gc.collect()

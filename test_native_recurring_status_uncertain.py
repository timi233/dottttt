"""Current recurring state must not be asserted from a lost mutation reply."""
from contextlib import closing
from datetime import datetime, timezone
import gc
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI, BASE
from desktop import ClientError
from evidence.desktop import test_ordinary_memory_native as native

ROUTE=BASE+"/recurring"
RULE_IDS=tuple(f"{index:032x}" for index in range(1,13))
TARGET,SIBLING,INACTIVE=RULE_IDS[-2],RULE_IDS[0],RULE_IDS[1]
LABEL="同名合成周期提醒"


def prepare_rules(api,request):
    epoch=request(api,ROUTE)["epoch"]
    weekday=(datetime.now(timezone.utc).weekday()+2)%7
    for index,ident in enumerate(RULE_IDS):
        result=request(api,ROUTE,{"op":"create","id":ident,"epoch":epoch,"text":LABEL,
                                  "minute":"09:30","zone":"UTC+05:45","weekday":weekday})["rule"]
        if index%2:
            request(api,ROUTE,{"op":"stop","id":ident,"epoch":epoch,"revision":result["revision"]})
    return request(api,ROUTE)


def rule_rows(db):
    with closing(sqlite3.connect(db)) as sql:
        return (sql.execute("SELECT id,revision,last_day FROM assistant_recurring_rules ORDER BY id").fetchall(),
                sql.execute("SELECT id,state,due_at FROM assistant_reminders ORDER BY id").fetchall(),
                sql.execute("SELECT id,state,reminder_id FROM assistant_alerts ORDER BY id").fetchall())


@unittest.skipUnless(sys.platform=="linux" and os.getenv("DISPLAY"),"actual native X11 required")
class NativeRecurringStatusUncertain(unittest.TestCase):
    def test_real_stop_commit_lost_reply_only_target_is_uncertain(self):
        db=Path(self.enterContext(TemporaryDirectory())).resolve()/"rules.sqlite"
        real=AssistantAPI.request
        writes,reads,stages,previous=[],[],[],[]
        fixture=native.OrdinaryMemoryNative()

        def monitor(api,path,data=None,**kw):
            result=real(api,path,data,**kw)
            if path==ROUTE:
                if data is None:
                    reads.append(path)
                else:
                    writes.append(data.copy())
                    if data["op"]=="stop" and data["id"]==TARGET:
                        self.assertFalse(result["rule"]["active"])
                        raise ClientError("合成真实提交后丢失回执")
            return result

        def select(v,ident):
            v.list.selection_set(ident);v.list.see(ident);v.list.event_generate("<<TreeviewSelect>>")
            v.window.update_idletasks()
            return v.plan.cget("text")

        def fit(v):
            for w in (v.plan,v.notice,*v.buttons.values(),v.refresh_button,v.forget_button):
                self.assertTrue(w.winfo_viewable())
                self.assertLessEqual(w.winfo_rootx()+w.winfo_width(),v.window.winfo_rootx()+v.window.winfo_width())
                self.assertLessEqual(w.winfo_rooty()+w.winfo_height(),v.window.winfo_rooty()+v.window.winfo_height())
                self.assertGreaterEqual(w.winfo_width(),w.winfo_reqwidth())
                self.assertGreaterEqual(w.winfo_height(),w.winfo_reqheight())

            # A mathematically on-screen rectangle is not sufficient if a later
            # grid sibling covers it, or if only the table heading is visible.
            for w in (v.text,v.day,v.minute,v.zone,v.create_button,*v.buttons.values(),
                      v.refresh_button,v.forget_button):
                for part in (0.25, 0.5, 0.75):
                    x=w.winfo_rootx()+int(w.winfo_width()*part)
                    y=w.winfo_rooty()+int(w.winfo_height()*part)
                    self.assertIs(v.window.winfo_containing(x,y),w)
            ident,=v.list.selection()
            bounds=v.list.bbox(ident,"state")
            self.assertTrue(bounds,"Selected rule must be reachable, not hidden under its heading")
            x,y,width,height=bounds
            x,y=x+width//2,y+height//2
            self.assertEqual(v.list.identify_region(x,y),"cell")
            self.assertEqual(v.list.identify_row(y),ident)
            self.assertIs(v.window.winfo_containing(v.list.winfo_rootx()+x,v.list.winfo_rooty()+y),v.list)

        def drive(app):
            if not app.snapshot or "snapshot" in app.active:return False
            if not stages:
                rows=prepare_rules(app.api,real)
                previous.extend((rows,rule_rows(db)))
                app.tabs.select(app.panels["reminders"][0])
                fixture.click(app.panels["reminders"][0],"周期提醒…")
                stages.append("opened");return False
            v=app._recurring_rules_view
            if v.busy:return False
            if stages[-1]=="opened":
                self.assertEqual(set(v.list.get_children()),set(RULE_IDS))
                v.window.geometry("360x560");v.window.update_idletasks()
                self.assertEqual(v.window.winfo_width(),360)
                self.assertIn("已启用",select(v,TARGET))
                self.assertIn("未启用时不会触发",select(v,INACTIVE))
                self.assertIn("已启用",select(v,SIBLING))
                select(v,TARGET);fit(v)
                self.assertEqual(writes,[]);self.assertEqual(reads,[ROUTE])
                v.buttons["stop"].invoke()
                stages.append("lost");return False
            if stages[-1]=="lost":
                self.assertIsNotNone(v.pending)
                self.assertEqual([p["id"] for p in writes],[TARGET])
                self.assertIn("未确认",v.notice.cget("text"))
                current=next(r for r in real(app.api,ROUTE)["rules"] if r["id"]==TARGET)
                self.assertFalse(current["active"]);self.assertEqual(current["revision"],2)
                observed=select(v,TARGET)
                print("REAL LOST STOP: actual inactive, displayed",repr(observed),v.list.item(TARGET,"values"),flush=True)
                self.assertIn("状态待核对",observed)   # actual red: label asserts 已启用
                self.assertIn("下次实际触发时刻未核对",observed)
                self.assertNotIn("已启用",observed)
                self.assertNotIn("未启用时不会触发",observed)
                self.assertEqual(v.list.item(TARGET,"values")[0],"待核对")
                self.assertIn("已启用",select(v,SIBLING))
                self.assertIn("下次实际触发时刻未核对",v.plan.cget("text"))
                self.assertIn("未启用时不会触发",select(v,INACTIVE))
                select(v,TARGET);fit(v)
                for button in v.buttons.values():
                    self.assertTrue(button.instate(["disabled"]));button.invoke()
                self.assertEqual(len(writes),1);self.assertEqual(reads,[ROUTE])
                v.refresh_button.invoke();stages.append("verified");return False
            self.assertIsNone(v.pending)
            self.assertEqual(v.list.selection(),(TARGET,))
            self.assertIn("未启用时不会触发",v.plan.cget("text"))
            self.assertNotIn("下次实际触发时刻未核对",v.plan.cget("text"))
            self.assertEqual(v.list.item(TARGET,"values")[0],"停用")
            self.assertEqual(v.rows[TARGET]["revision"],2)
            self.assertEqual(len(writes),1);self.assertEqual(reads,[ROUTE,ROUTE]);fit(v)
            rows=real(app.api,ROUTE)["rules"]
            self.assertEqual([r for r in rows if r["id"]!=TARGET],
                             [r for r in previous[0]["rules"] if r["id"]!=TARGET])
            return True

        with patch.object(AssistantAPI,"request",monitor):
            try: fixture.run_app(db,drive)
            finally: gc.collect()
        after=rule_rows(db)
        self.assertEqual(after[1:],previous[1][1:])
        self.assertEqual(after[0],[(ident,2 if ident==TARGET else rev,last) for ident,rev,last in previous[1][0]])
        self.assertEqual(len(writes),1)

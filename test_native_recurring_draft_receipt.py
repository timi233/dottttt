"""A late real recurring-rule receipt may acknowledge but never erase a newer form."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
import os
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI, BASE
from desktop import ClientError
from evidence.desktop import test_ordinary_memory_native as native

ROUTE = BASE + "/recurring"
TEXT = "核对合成账单"
# A real scheduler runs in the fixture; do not accidentally choose the current minute.
MINUTE = (datetime.now(timezone.utc) + timedelta(hours=12)).strftime("%H:%M")


def lifetime(folder, mode):
    from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
    loopback_only_linux()
    db = Path(folder) / "synthetic.sqlite"
    ui = native.OrdinaryMemoryNative()
    real = AssistantAPI.request
    committed, release = Event(), Event()
    posts, reads, saved = [], [], {}
    phase = 0
    def wire(client, path, data=None, **kwargs):
        result = real(client, path, data, **kwargs)
        if path == ROUTE and data is not None:
            posts.append(data.copy())
            saved["row"] = result["rule"]
            committed.set()
            if not release.wait(5):
                raise AssertionError("real HTTP receipt not released by the fixture")
            if mode == "lost":
                raise ClientError("实际保存，模拟丢失回执")
        if path == ROUTE and data is None:
            reads.append(result)
        return result

    def drive(app):
        nonlocal phase
        if not app.snapshot:
            return False
        if phase == 0:
            frame = app.panels["reminders"][0]
            app.tabs.select(frame)
            ui.click(frame,"周期提醒…")
        else:
            v = app._recurring_rules_view
            if phase == 1:
                if v.busy:
                    return False
                ui.assertEqual(v.list.get_children(), ())
                v.text.insert(0,TEXT)
                v.minute.delete(0,"end")
                v.minute.insert(0,MINUTE)
                ui.click(v.window,"创建并启用")
            elif phase == 2:
                if not committed.is_set():
                    return False
                ui.assertTrue(v.busy and v.pending)
                ui.assertEqual(len(posts),1)
                # A second owner client is allowed to keep an equally named
                # rule; selection and reconciliation must stay on this ID.
                p = posts[0]
                decoy = real(app.api, ROUTE, {**p,"id":"f"*32})["rule"]
                saved["decoy"] = decoy
                if mode == "whitespace":
                    v.text.insert("end"," ")
                elif mode == "aba":
                    v.text.delete(0,"end")
                    v.text.insert(0,"整理下一份清单")
                    v.text.delete(0,"end")
                    v.text.insert(0,TEXT)
                elif mode == "field":
                    v.minute.insert("end"," ")
                elif mode == "lost":
                    v.text.insert("end"," ")
                ui.click(v.window,"创建并启用")  # pending: disabled, no second POST
                release.set()
            elif phase == 3:
                if v.busy:
                    return False
                if mode == "lost":
                    ui.assertTrue(v.pending)
                    ui.assertIn("未确认",v.notice.cget("text"))
                    ui.click(v.window,"刷新 / 核对")
                    phase += 1
                    return False
            elif phase == 4:
                if v.busy:
                    return False
            if phase == 4 or (phase == 3 and mode != "lost"):
                original = saved["row"]["id"]
                ui.assertFalse(v.pending)
                ui.assertEqual(len(posts),1)
                ui.assertEqual(v.list.selection(), (original,))
                ui.assertEqual(set(v.list.get_children()), {original,"f"*32})
                ui.assertEqual(v.selected(),saved["row"])
                ui.assertEqual(v.rows["f"*32],saved["decoy"])
                expect_text = "" if mode=="untouched" else TEXT+(" " if mode in ("lost","whitespace") else "")
                ui.assertEqual(v.text.get(), expect_text)
                ui.assertEqual(v.minute.get(), MINUTE+(" " if mode=="field" else ""))
                ui.assertEqual(len(reads),2)
                if mode != "untouched":
                    ui.assertIn("未提交", v.notice.cget("text"))
                return True
        phase += 1
        return False

    try:
        with patch.object(AssistantAPI,"request",wire):
            ui.run_app(db,drive)
    finally:
        release.set()
    # Real service restart; both legitimately created rules remain durable
    # and inactive, draft was never persisted and no reminder was added.
    from test_proposal_http import local_app
    with local_app(db) as port:
        state = real(AssistantAPI(port), ROUTE)
        ui.assertNotEqual(state["epoch"], reads[0]["epoch"])
        ui.assertEqual(len(state["rules"]),2)
        ui.assertTrue(all(r["active"] is False and r["revision"]==1 for r in state["rules"]))
    with closing(sqlite3.connect(db.as_uri()+"?mode=ro", uri=True)) as conn:
        rows = conn.execute("SELECT id,text,minute,revision FROM assistant_recurring_rules ORDER BY id").fetchall()
        ui.assertEqual(rows,sorted([(saved["row"]["id"],TEXT,MINUTE,1),("f"*32,TEXT,MINUTE,1)]))
        for table in ("followups","reminders","alerts","messages"):
            ui.assertEqual(conn.execute("SELECT count(*) FROM assistant_"+table).fetchone()[0],0)


@unittest.skipUnless(sys.platform=="linux" and os.getenv("DOT_TEST_PARENT_NETNS") and os.getenv("DISPLAY"),
                     "actual private Tk/X11 and local HTTP required")
class NativeRecurringDraftReceipt(unittest.TestCase):
    def test_late_receipt_does_not_erase_new_raw_same_value_form(self):
        for mode in ("untouched","whitespace","aba","field","lost"):
            with self.subTest(mode=mode), TemporaryDirectory() as folder:
                result = subprocess.run([sys.executable,"-B",__file__,folder,mode],
                                        timeout=25,text=True,capture_output=True)
                self.assertEqual(result.returncode,0,result.stdout+result.stderr[-1800:])


if __name__=="__main__":
    lifetime(*sys.argv[1:]) if len(sys.argv)==3 else unittest.main()

"""A hidden, idle native Workbench must learn of another client's real task.

The app uses its normal owned launcher, original Tk controls, HTTP and
SQLite. Delayed-list control only holds a completed real GET in the fixture.
"""
from contextlib import closing
import gc
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
import unittest
from unittest.mock import patch

from desktop import Desktop, LocalAPI
from evidence.desktop import test_ordinary_memory_native as native


@unittest.skipUnless(sys.platform=="linux" and os.getenv("DISPLAY"),
                     "requires native X11 Workbench and isolated loopback")
class WorkbenchRevisit(unittest.TestCase):
    def test_idle_reopen_discovers_new_client_completion_without_losing_draft(self):
        self.check_revisit(hold_old=False)

    def test_reopen_during_held_read_coalesces_exactly_one_new_overview(self):
        self.check_revisit(hold_old=True)

    def test_pending_revisit_waits_until_visible_after_old_read_settles_in_background(self):
        self.check_revisit(hold_old=True, release_hidden=True)

    def check_revisit(self,*,hold_old,release_hidden=False):
        with TemporaryDirectory() as folder:
            base=Path(folder).resolve()
            db=base/"owned.sqlite"
            src=base/"synthetic.txt"
            src.write_text("负责人：合成原文\n",encoding="utf-8")
            driver=native.OrdinaryMemoryNative()
            owner, stages={},[]
            reads, gui_posts, ticks=[],[],[]
            armed,entered,release=Event(),Event(),Event()
            original_tasks, original_request, original_tick=LocalAPI.tasks,LocalAPI.request,Desktop.tick

            def tasks(client):
                rows=original_tasks(client)
                if client is owner.get("api"):
                    reads.append(tuple((r["batch_id"],r["state"]) for r in rows))
                    if armed.is_set() and not entered.is_set():
                        entered.set()
                        if not release.wait(6):
                            raise AssertionError("fixture's actual older task list remained held")
                return rows

            def request(client,path,data=None,**opts):
                if client is owner.get("api") and data is not None:
                    gui_posts.append(path)
                return original_request(client,path,data,**opts)

            def tick(view):
                if view.api is owner.get("api"):
                    ticks.append(monotonic())
                return original_tick(view)

            # Only the second actual HTTP client creates work. No GUI
            # request is allowed to duplicate that activity.
            def create(control,label):
                created=control.create(label,1)
                ident=created["batch_id"]
                control.upload(ident,src)
                return ident

            def state(control,ident):
                result=control.task(ident)
                if result["state"]=="failed":
                    self.fail("synthetic offline work unexpectedly failed")
                return result["state"]

            def hide(app):
                app.files_window.tk.call(app.files_window.protocol("WM_DELETE_WINDOW"))
                app.root.update_idletasks()
                self.assertFalse(app.files_window.winfo_viewable())
            def reopen(app):
                driver.click(app.root,"多文件工作台 ↗")
                app.root.update_idletasks()
                self.assertTrue(app.files_window.winfo_viewable())

            def drive(app):
                if not app.snapshot:
                    return False
                if not stages:
                    owner["control"]=LocalAPI(app.api.port)
                    owner["a"]=create(owner["control"],"查原文字段：负责人")
                    stages.append("seed_a")
                    return False
                if stages[-1]=="seed_a":
                    if state(owner["control"],owner["a"])!="complete":
                        return False
                    driver.click(app.root,"多文件工作台 ↗")
                    owner["api"]=app.files_view.api
                    stages.append("opened")
                    return False
                view=app.files_view
                if stages[-1]=="opened":
                    if view.busy or owner["a"] not in view.items:
                        return False
                    self.assertEqual(view.selected,owner["a"])
                    self.assertEqual(view.items[owner["a"]]["state"],"complete")
                    self.assertEqual(len(reads),1)
                    view.prompt.insert("1.0","保留下一项未提交的合成工作")
                    view.count.insert(0,"2")
                    owner["draft"]=(view.prompt.get("1.0","end-1c"),view.count.get(),
                                    bool(view.text_only.get()))
                    owner["output"]=view.output.get("1.0","end-1c")
                    if hold_old:
                        armed.set()
                        view.refresh_btn.invoke()
                        stages.append("old_read")
                    else:
                        hide(app)
                        owner["b"]=create(owner["control"],"逐份核对字段：负责人")
                        stages.append("hidden")
                    return False
                if stages[-1]=="old_read":
                    if not entered.is_set():
                        return False
                    self.assertTrue(view.busy)
                    self.assertEqual(len(reads),2)
                    self.assertEqual(reads[-1],((owner["a"],"complete"),))
                    hide(app)
                    owner["b"]=create(owner["control"],"逐份核对字段：负责人")
                    stages.append("hidden")
                    return False
                if stages[-1]=="hidden":
                    if state(owner["control"],owner["b"])!="complete":
                        return False
                    self.assertNotIn(owner["b"],view.items)
                    before=len(reads)
                    # Opening an existing workbench must be a revisit of
                    # this very widget, not a new window or form.
                    reopen(app)
                    self.assertIs(app.files_view,view)
                    owner["opened_at"]=monotonic()
                    owner["ticks_at"]=len(ticks)
                    if hold_old:
                        self.assertTrue(view.busy)
                        self.assertEqual(len(reads),before)
                        stages.append("reopen_again")
                    else:
                        stages.append("reopened")
                    return False
                if stages[-1]=="reopen_again":
                    hide(app)
                    reopen(app)
                    self.assertIs(app.files_view,view)
                    self.assertEqual(len(reads),2,"while busy, a second revisit must not duplicate reads")
                    if release_hidden:
                        hide(app)
                    release.set()
                    stages.append("settled_hidden" if release_hidden else "reopened")
                    return False
                if stages[-1]=="settled_hidden":
                    if view.busy:
                        return False
                    self.assertFalse(app.files_window.winfo_viewable())
                    self.assertEqual(len(reads),2,"a retired hidden visit must not start another list read")
                    self.assertNotIn(owner["b"],view.items)
                    if "hidden_settled_at" not in owner:
                        owner["hidden_settled_at"]=monotonic()
                        return False
                    if monotonic()-owner["hidden_settled_at"]<.35:
                        return False
                    reopen(app)
                    owner["opened_at"]=monotonic()
                    owner["ticks_at"]=len(ticks)
                    stages.append("reopened")
                    return False
                if stages[-1]=="reopened":
                    if view.busy:
                        return False
                    if owner["b"] not in view.items:
                        # In the exact old product, idle tick runs yet cannot
                        # see this completed task. Wait for its own real timer,
                        # not an artificial direct refresh.
                        if len(ticks)<=owner["ticks_at"] and monotonic()-owner["opened_at"]<6:
                            return False
                        self.assertEqual(owner["control"].task(owner["b"])["state"],"complete")
                        self.fail("same-service terminal task missing after reopening actual native Workbench; "
                                  f"old idle timer ticks={len(ticks)}, real view GETs={len(reads)}")
                    self.assertEqual(view.items[owner["b"]]["state"],"complete")
                    self.assertTrue(view.tree.exists(owner["b"]))
                    self.assertEqual(view.selected,owner["a"])
                    self.assertEqual(view.tree.selection(),(owner["a"],))
                    self.assertEqual(view.output.get("1.0","end-1c"),owner["output"])
                    self.assertEqual((view.prompt.get("1.0","end-1c"),view.count.get(),
                                      bool(view.text_only.get())),owner["draft"])
                    self.assertEqual(len(reads),3 if hold_old else 2)
                    self.assertEqual(gui_posts,[])
                    with closing(sqlite3.connect(db)) as sql:
                        self.assertEqual(sql.execute("SELECT count(*) FROM workbench_tasks").fetchone()[0],2)
                        self.assertEqual(sql.execute("SELECT count(*) FROM assistant_task_alerts").fetchone()[0],2)
                    return True

            try:
                with patch.object(LocalAPI,"tasks",tasks),patch.object(LocalAPI,"request",request), \
                     patch.object(Desktop,"tick",tick),patch("server.ask_model",side_effect=AssertionError("no model")) as model:
                    driver.run_app(db,drive)
                    model.assert_not_called()
            finally:
                release.set()
                owner.clear()
                gc.collect()

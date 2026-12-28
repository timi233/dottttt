"""Real offline Unix launcher/Tk memory controls and SQLite across app restarts.

Run with a native display and isolated loopback: python -B -m unittest -v
evidence.desktop.test_ordinary_memory_native
Fault injection only delays or discards completed real HTTP responses.
"""
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, get_ident
from time import monotonic
import os
import sys
import traceback
import unittest
from unittest.mock import patch
from weakref import ref

from assistant_store import memory_match
from assistant_desktop import AssistantAPI, BASE
from desktop import ClientError
import unix_launcher


NOTES = BASE + "/memory"
KEEP = "SAFE-A01 未修改的合成笔记"
OLD = "SAFE-B01 原本的合成笔记"
EDITED = "SAFE-B02 改后的合成笔记"


@unittest.skipUnless(sys.platform in ("linux", "darwin") and (sys.platform == "darwin" or os.getenv("DISPLAY")),
                     "native Unix display required")
class OrdinaryMemoryNative(unittest.TestCase):
    def run_app(self, db, driver, *, argv=(), discard_verified_text=False):
        real = unix_launcher._window
        failures = []

        def attach(root, port, **kwargs):
            app = real(root, port, **kwargs)
            deadline = monotonic() + 12
            # The error hook lives on root. Never keep that interpreter alive
            # in a cycle until a later service worker happens to run GC.
            owner = ref(root)
            root.report_callback_exception = lambda *problem: (
                failures.append("".join(traceback.format_exception(*problem))), owner().quit())

            def stop():
                if not discard_verified_text:
                    root.tk.call(root.protocol("WM_DELETE_WINDOW"))
                    return
                # This fixture's caller intentionally ends with a checked,
                # unsubmitted text draft. Supply that explicit final choice
                # only at teardown, not to any earlier product confirmation.
                seen = []
                def confirm(title, message, **kwargs):
                    self.assertEqual(title, "确认退出本机服务")
                    self.assertIn("文字输入", message)
                    self.assertEqual(kwargs["default"], "no")
                    seen.append(True)
                    return True
                with patch("tkinter.messagebox.askyesno", new=confirm):
                    root.tk.call(root.protocol("WM_DELETE_WINDOW"))
                self.assertEqual(seen, [True])

            def poll():
                try:
                    self.assertLess(monotonic(), deadline, "native memory controls did not settle")
                    if driver(app):
                        stop()
                    else:
                        if callback := poll_ref():
                            root.after(25, callback)
                except Exception:
                    failures.append(traceback.format_exc())
                    # Failed fixture teardown, not an asserted owner close:
                    # do not hang on an unexpected dirty-draft modal.
                    root.quit()

            poll_ref = ref(poll)
            root.after(50, poll)
            return app

        with patch.object(unix_launcher, "_window", attach):
            self.assertEqual(unix_launcher.main(["--db", str(db), "--port", "0", *argv]), 0)
        if failures:
            self.fail(failures[0])

    def open_panel(self, app):
        frame, _, box, detail = app.panels["memory"]
        app.tabs.select(frame)
        return frame, box, detail

    def pane(self, app, expected, *, detail):
        frame, box, editor = self.open_panel(app)
        self.assertEqual(list(box.get(0, "end")), expected)
        self.assertEqual(app.tabs.tab(frame, "text"), f" 记忆 ({len(expected)}) ")
        self.assertEqual(editor.get("1.0", "end-1c"), detail)

    def click(self, frame, text):
        def descendants(widget):
            for child in widget.winfo_children():
                yield child
                yield from descendants(child)

        button, = [w for w in descendants(frame) if w.winfo_class() == "TButton" and w.cget("text") == text]
        button.invoke()

    def edit_dialog(self, app, button, *, title, default, value):
        frame, _, _ = self.open_panel(app)
        observed = []
        closed = False

        def fill():
            if closed:
                return
            dialogs = [w for w in app.root.winfo_children() if w.winfo_class() == "Toplevel" and w.title() == title]
            if not dialogs:
                app.root.after(10, fill)
                return
            dialog, = dialogs
            observed.append(dialog.entry.get())
            dialog.entry.delete(0, "end")
            dialog.entry.insert(0, value)
            # Registered native dialog handler, not a synthetic answer returned to the caller.
            dialog.ok()

        def close_unexpected_dialog():
            for child in app.root.winfo_children():
                if child.winfo_class() == "Toplevel":
                    child.destroy()

        alarm = app.root.after(2500, close_unexpected_dialog)
        try:
            app.root.after(5, fill)
            self.click(frame, button)
        finally:
            closed = True
            app.root.after_cancel(alarm)
        self.assertEqual(observed, [default])

    def delete_dialog(self, app, answer):
        frame, _, _ = self.open_panel(app)
        actual = []
        closed = False
        # X11 Tk uses a native Tk Toplevel message box. Aqua/Win system
        # message boxes cannot be driven reliably with this Tk-only harness.
        self.assertEqual(app.root.tk.call("tk", "windowingsystem"), "x11")

        def finish():
            if closed:
                return
            msg = ".__tk__messagebox"
            if not int(app.root.tk.call("winfo", "exists", msg)):
                app.root.after(10, finish)
                return
            actual.append(app.root.tk.call("wm", "title", msg))
            app.root.tk.call(msg + "." + answer, "invoke")

        timeout = app.root.after(2500, lambda: app.root.tk.call("destroy", ".__tk__messagebox"))
        try:
            app.root.after(5, finish)
            self.click(frame, "删除所选")
        finally:
            closed = True
            app.root.after_cancel(timeout)
        self.assertEqual(actual, ["删除记忆"])

    @unittest.skipUnless(sys.platform == "linux", "native X11 confirmation driver")
    def test_actual_create_edit_cancel_delete_and_reopen_no_stale_snapshot(self):
        work = TemporaryDirectory(prefix="dot-memory-native-")
        self.addCleanup(work.cleanup)
        db = Path(work.name).resolve() / "owned.sqlite"
        progress = ["start"]
        def add_edit(app):
            if not app.snapshot or {"snapshot", "change-memory"} & app.active:
                return False
            current = [r["text"] for r in app.snapshot["memory"]]
            self.assertFalse(app.snapshot["model_enabled"])
            if progress[0] == "start":
                self.pane(app, [], detail="暂无记录。")
                self.edit_dialog(app, "新增记忆", title="新增记忆", default="", value=KEEP)
                progress[0] = "keep"
            elif progress[0] == "keep" and current == [KEEP]:
                self.pane(app, [KEEP], detail=KEEP)
                self.edit_dialog(app, "新增记忆", title="新增记忆", default="", value=OLD)
                progress[0] = "old"
            elif progress[0] == "old" and current == [OLD, KEEP]:
                self.pane(app, [OLD, KEEP], detail=KEEP)
                _, box, _ = self.open_panel(app)
                box.selection_clear(0, "end")
                box.selection_set(0)
                box.event_generate("<<ListboxSelect>>")
                self.edit_dialog(app, "编辑所选", title="编辑记忆", default=OLD, value=EDITED)
                progress[0] = "edited"
            elif progress[0] == "edited" and current == [EDITED, KEEP]:
                self.pane(app, [EDITED, KEEP], detail=EDITED)
                return True
            return False
        self.run_app(db, add_edit)

        get_captured, arm, released, stale_arrived = Event(), Event(), Event(), Event()
        real_request = AssistantAPI.request
        writes = []
        main_thread = get_ident()

        def read(api, path, data=None):
            result = real_request(api, path, data)
            # Interrupt only a snapshot of the OLD, actually persisted record,
            # after HTTP completes; direct control reads bypass interposition.
            if path == BASE and data is None and arm.is_set() and not get_captured.is_set() and get_ident() != main_thread:
                self.assertEqual([r["text"] for r in result["memory"]], [EDITED, KEEP])
                get_captured.set()
                if not released.wait(6):
                    raise AssertionError("fixture did not release its captured HTTP snapshot")
                stale_arrived.set()
            if path == NOTES and data is not None:
                writes.append((data, result))
            return result

        progress[0] = "start"
        def delete(app):
            if not app.snapshot:
                return False
            if progress[0] == "start":
                self.pane(app, [EDITED, KEEP], detail=EDITED)
                self.delete_dialog(app, "no")
                self.assertEqual(writes, [])
                arm.set()
                app.refresh()
                progress[0] = "waiting"
            elif progress[0] == "waiting" and get_captured.is_set():
                self.delete_dialog(app, "yes")
                progress[0] = "deleted"
            elif progress[0] == "deleted" and writes and "change-memory" not in app.active:
                try:
                    self.assertEqual(writes[0][1], {"ok": True})
                    self.assertTrue(writes[0][0]["delete"])
                    self.assertEqual([r["text"] for r in real_request(app.api, BASE)["memory"]], [KEEP])
                    self.pane(app, [KEEP], detail=KEEP)
                    self.assertIn(app.status.get(), ("记忆已删除。", "已保存。"))
                finally:
                    released.set()
                progress[0] = "released"
            elif progress[0] == "released" and stale_arrived.is_set() and "snapshot" not in app.active:
                self.pane(app, [KEEP], detail=KEEP)
                self.assertEqual(len(writes), 1, "neither cancel nor reconciliation may repeat DELETE")
                return True
            return False
        try:
            with patch.object(AssistantAPI, "request", read):
                self.run_app(db, delete)
        finally:
            released.set()

        def reopen(app):
            if not app.snapshot:
                return False
            self.pane(app, [KEEP], detail=KEEP)
            self.assertEqual([r["text"] for r in app.snapshot["memory"]], [KEEP])
            self.assertFalse(app.snapshot["model_enabled"])
            return True
        self.run_app(db, reopen)

    @unittest.skipUnless(sys.platform == "linux", "native X11 confirmation driver")
    def test_native_lost_mutation_receipt_is_unknown_and_never_retried(self):
        work = TemporaryDirectory(prefix="dot-memory-lost-receipt-")
        self.addCleanup(work.cleanup)
        db = Path(work.name).resolve() / "owned.sqlite"
        real_request = AssistantAPI.request
        saved = []

        def seed(app):
            if not app.snapshot:
                return False
            saved.append(real_request(app.api, NOTES, {"text": EDITED}))
            return True

        self.run_app(db, seed)
        seen = []

        def lose_receipt(api, path, data=None):
            result = real_request(api, path, data)
            if path == NOTES and data is not None:
                seen.append((data, result))
                raise ClientError("合成实验丢弃了这次回执。")
            return result

        progress = ["start"]

        def check(app):
            if not app.snapshot:
                return False
            if progress[0] == "start":
                self.pane(app, [EDITED], detail=EDITED)
                self.delete_dialog(app, "yes")
                progress[0] = "unknown"
            elif progress[0] == "unknown" and "change-memory" not in app.active:
                self.assertEqual(seen, [({"id": saved[0]["id"], "delete": True,
                                          "if_match": memory_match(saved[0]["id"], EDITED),
                                          "epoch": app.snapshot["memory_create_epoch"]}, {"ok": True})])
                self.assertEqual(real_request(app.api, BASE)["memory"], [])
                self.pane(app, [EDITED], detail=EDITED)
                self.assertIn("未确认", app.status.get())
                self.assertNotIn("已删除", app.status.get())
                self.click(app.root, "刷新")
                progress[0] = "reconciled"
            elif progress[0] == "reconciled" and "snapshot" not in app.active:
                self.pane(app, [], detail="暂无记录。")
                self.assertEqual(len(seen), 1)
                return True
            return False

        with patch.object(AssistantAPI, "request", lose_receipt):
            self.run_app(db, check)

    @unittest.skipUnless(sys.platform == "linux", "native X11 confirmation driver")
    def test_other_window_edit_blocks_stale_native_edit_and_delete(self):
        db = Path(self.enterContext(TemporaryDirectory())) / "owned.sqlite"
        saved = []

        def seed(app):
            if not app.snapshot:
                return False
            saved.append(app.api.request(NOTES, {"text": OLD}))
            return True

        self.run_app(db, seed)
        key = saved[0]["id"]
        stage = ["edit"]

        def race(app):
            if not app.snapshot or {"snapshot", "change-memory"} & app.active:
                return False
            remote = AssistantAPI(app.api.port)
            if stage[0] == "edit":
                self.pane(app, [OLD], detail=OLD)
                remote.request(NOTES, {"id": key, "text": EDITED, "if_match": memory_match(key, OLD)})
                self.edit_dialog(app, "编辑所选", title="编辑记忆", default=OLD, value="stale edit")
                stage[0] = "delete"
            elif stage[0] == "delete":
                self.assertIn("未执行本次操作", app.status.get())
                self.pane(app, [EDITED], detail=EDITED)
                remote.request(NOTES, {"id": key, "text": KEEP, "if_match": memory_match(key, EDITED)})
                self.delete_dialog(app, "yes")
                stage[0] = "retry"
            elif stage[0] == "retry":
                self.assertIn("未执行本次操作", app.status.get())
                self.pane(app, [KEEP], detail=KEEP)
                self.assertEqual(remote.request(BASE)["memory"], [{**saved[0], "text": KEEP}])
                self.edit_dialog(app, "编辑所选", title="编辑记忆", default=KEEP, value="fresh edit")
                stage[0] = "done"
            else:
                self.pane(app, ["fresh edit"], detail="fresh edit")
                return True
            return False

        self.run_app(db, race)

        def reopen(app):
            if not app.snapshot:
                return False
            self.pane(app, ["fresh edit"], detail="fresh edit")
            return True

        self.run_app(db, reopen)

    @unittest.skipUnless(sys.platform == "linux", "actual X11 edit dialog and loopback")
    def test_late_edit_receipt_does_not_restore_a_superseded_or_deleted_memory(self):
        real = AssistantAPI.request
        for later in (None, "SAFE-C01 other window", OLD, EDITED):
            with self.subTest(later=later), TemporaryDirectory(prefix="late-memory-edit-") as folder:
                db = Path(folder).resolve() / "owned.sqlite"
                records = []
                def seed(app):
                    if not app.snapshot:
                        return False
                    records.extend(real(app.api, NOTES, {"text": OLD}) for _ in range(2))
                    return True
                self.run_app(db, seed)
                sibling, target = records
                # Positive control: the same newer overview may instead record
                # a sibling-only edit. The exact target receipt then remains valid.
                sibling_only = later == EDITED
                expected = ([{**target, "text": later}] if later is not None else []) + [
                    {**sibling, "text": KEEP} if sibling_only else sibling]
                detail = later if later is not None else "请选择一条记忆，再编辑或删除。"
                visible = [row["text"] for row in expected]
                if later == OLD:
                    # Returning to the original body makes two distinct records
                    # visually identical without the R116 display ordinals.
                    visible = [f"同文记忆 2 / 2    {OLD}", f"同文记忆 1 / 2    {OLD}"]
                    saved_clock = datetime.fromisoformat(target["created_at"].replace("Z", "+00:00")).astimezone().isoformat(sep=" ")
                    detail = f"同文记忆 2 / 2 · 保存于 {saved_clock}\n\n{OLD}"
                committed, release, next_poll, resume_poll = (Event() for _ in range(4))
                stage, posts = ["edit"], []
                def held(api, path, data=None):
                    result = real(api, path, data)
                    if path == NOTES and data is not None:
                        posts.append((data, result))
                        committed.set()
                        self.assertTrue(release.wait(6), "edit receipt not released")
                    elif path == BASE and data is None and release.is_set() and not next_poll.is_set():
                        next_poll.set()
                        self.assertTrue(resume_poll.wait(6), "overview not released")
                    return result

                def race(app):
                    if not app.snapshot:
                        return False
                    if stage[0] == "edit" and not app.active:
                        self.assertEqual(app.selected_record("memory")["id"], target["id"])
                        self.edit_dialog(app, "编辑所选", title="编辑记忆", default=OLD, value=EDITED)
                        stage[0] = "committed"
                    elif stage[0] == "committed" and committed.is_set():
                        request = {"id": target["id"], "if_match": memory_match(target["id"], EDITED)}
                        request.update({"delete": True} if later is None else {"text": later})
                        if sibling_only:
                            request = {"id": sibling["id"], "if_match": memory_match(sibling["id"], OLD), "text": KEEP}
                        real(AssistantAPI(app.api.port), NOTES, request)
                        app.refresh()
                        stage[0] = "observe"
                    elif stage[0] == "observe" and "snapshot" not in app.active:
                        self.assertEqual(app.snapshot["memory"], expected)
                        self.pane(app, visible, detail=detail)
                        if later == OLD:
                            self.assertEqual(app.selected_record("memory")["id"], target["id"])
                        release.set()
                        stage[0] = "late"
                    elif stage[0] == "late" and next_poll.is_set():
                        # Even if the next read is slow/offline, an old successful
                        # edit must not overwrite the newer visible value/deletion.
                        try:
                            self.assertEqual(app.snapshot["memory"], expected)
                            self.pane(app, visible, detail=detail)
                            if later == OLD:
                                self.assertEqual(app.selected_record("memory")["id"], target["id"])
                            if sibling_only:
                                self.assertEqual(app.status.get(), "记忆已更新。")
                            else:
                                self.assertIn("与列表不一致", app.status.get())
                        finally:
                            resume_poll.set()
                        stage[0] = "settled"
                    elif stage[0] == "settled" and not app.active:
                        self.assertEqual(app.snapshot["memory"], expected)
                        self.assertEqual(posts, [({"id": target["id"], "text": EDITED,
                            "if_match": memory_match(target["id"], OLD),
                            "epoch": app.snapshot["memory_create_epoch"]}, {**target, "text": EDITED})])
                        return True
                    return False
                with patch.object(AssistantAPI, "request", held):
                    try:
                        self.run_app(db, race)
                    finally:
                        release.set()
                        resume_poll.set()
                def reopen(app):
                    if not app.snapshot:
                        return False
                    self.assertEqual(app.snapshot["memory"], expected)
                    return True
                self.run_app(db, reopen)

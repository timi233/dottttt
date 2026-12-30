"""Frozen-launch dialog tests. Real Tk cases require a private graphical display."""
import contextlib
import io
import os
import sqlite3
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipIf, skipUnless
from unittest.mock import patch

import unix_frozen_dialogs as dialogs

try:
    import tkinter as tk
except ImportError:
    tk = None


@skipIf(tk is None, "Tk unavailable")
class NoDisplay(TestCase):
    def test_error_and_confirmation_fail_closed_without_stderr(self):
        with TemporaryDirectory() as folder:
            db = Path(folder) / "新工作区" / "assistant.sqlite"
            out = io.StringIO()
            with patch.object(tk, "Tk", side_effect=tk.TclError("synthetic-private-error")):
                with contextlib.redirect_stderr(out), contextlib.redirect_stdout(out):
                    self.assertIsNone(dialogs.confirm_new_workspace(db))
                    self.assertFalse(dialogs.show_startup_error("synthetic-private-error"))
            self.assertEqual(out.getvalue(), "")
            self.assertFalse(db.parent.exists())


def _widgets(root):
    for child in root.winfo_children():
        yield child
        yield from _widgets(child)


@skipUnless(tk is not None and os.environ.get("DISPLAY"), "private X11/Tk display required")
class NativeLaunchDialog(TestCase):
    def drive(self, show, click, *, setup=None):
        real_tk = tk.Tk
        failures = []
        seen = []

        from time import monotonic
        real_mainloop = real_tk.mainloop
        begin = None

        def factory(*args, **kwargs):
            nonlocal begin
            root = real_tk(*args, **kwargs)
            if setup:
                setup(root)
            begin = monotonic()
            return root

        def loop(root, *args, **kwargs):
            # Start delivering the test gestures only in the actual modal
            # loop. Preserve the original 3s budget from construction,
            # including any time already spent laying out the window.
            pending = None
            def timeout():
                failures.append(AssertionError("native dialog did not close"))
                root.quit()

            remaining = max(0, int((begin + 3 - monotonic()) * 1000))
            fallback = root.after(remaining, timeout)

            # Pass the next invocation as an argument. Closing over interact
            # itself would keep a destroyed root alive until arbitrary-thread GC.
            def interact(again):
                nonlocal pending
                pending = None
                try:
                    # The product schedules its initial cancel focus at idle.
                    # Under long startup a timer can beat that idle, clobbering
                    # an explicitly chosen button. Finish the initial idle work
                    # before any simulated choice; do not alter default focus.
                    root.update_idletasks()
                    buttons = [w for w in _widgets(root) if w.winfo_class() == "TButton"]
                    if not buttons or not all(w.winfo_ismapped() for w in buttons):
                        pending = root.after(10, again, again)
                        return
                    seen.append(root.winfo_ismapped())
                    self.assertGreater(root.winfo_width(), 200)
                    self.assertTrue(root.title().endswith(" · 小蛙"))
                    click(root, list(_widgets(root)))
                except BaseException as exc:
                    failures.append(exc)
                    root.quit()

            pending = root.after(min(remaining, max(0, int((begin + .1 - monotonic()) * 1000))),
                                 interact, interact)
            try:
                # Keep the same watchdog armed until the actual modal loop
                # returns. A lost key or non-closing choice must not hang CI.
                return real_mainloop(root, *args, **kwargs)
            finally:
                root.after_cancel(fallback)
                if pending is not None:
                    root.after_cancel(pending)

        with patch.object(tk, "Tk", side_effect=factory), patch.object(real_tk, "mainloop", loop):
            result = show()
        if failures:
            raise failures[0]
        self.assertEqual(seen, [1])
        return result

    def test_drive_bounds_missing_dialog_close_even_after_gesture(self):
        from time import monotonic

        seen = []
        start = monotonic()
        with self.assertRaisesRegex(AssertionError, "native dialog did not close"):
            self.drive(lambda: dialogs.show_startup_error("port"),
                       lambda root, _widgets: seen.append(root.winfo_ismapped()))
        self.assertEqual(seen, [1])
        self.assertLess(monotonic() - start, 6)  # CI guard includes teardown/startup overhead.

    def test_due_gesture_waits_for_initial_default_focus(self):
        # Deterministically let the gesture's 100ms due time pass before
        # deiconify; the product will still schedule its own idle focus.
        from time import sleep
        original_deiconify = tk.Tk.deiconify

        def delayed(root):
            sleep(.16)
            return original_deiconify(root)

        def choose(root, widgets):
            create = next(w for w in widgets if w.winfo_name() == "create")
            create.focus_force()
            root.event_generate("<Return>")

        with TemporaryDirectory() as folder, patch.object(tk.Tk, "deiconify", delayed):
            db = Path(folder) / "assistant.sqlite"
            self.assertIs(self.drive(lambda: dialogs.confirm_new_workspace(db), choose), True)
            self.assertEqual(list(Path(folder).iterdir()), [])

    def test_drive_releases_closed_interpreter_before_any_worker_can_collect(self):
        import gc
        from weakref import ref

        # Do not collect on a worker to test this: a regression would abort
        # the entire suite in Tcl rather than report an ordinary failure.
        owners = []
        was_enabled = gc.isenabled()
        gc.disable()
        try:
            self.assertTrue(self.drive(
                lambda: dialogs.show_startup_error("port"),
                lambda root, _widgets: root.tk.call(root.protocol("WM_DELETE_WINDOW")),
                setup=lambda root: owners.append(ref(root)),
            ))
            self.assertEqual(len(owners), 1)
            self.assertIsNone(owners[0](), "fixture retained the destroyed Tcl interpreter")
        finally:
            gc.collect()  # on the owner thread, including the failed-test path
            if was_enabled:
                gc.enable()

    def test_large_type_short_display_keeps_actions_visible_and_full_advice_readable(self):
        from tkinter import font, ttk

        def setup(root):
            ttk.Style(root)
            root.update_idletasks()
            root.tk.call("tk", "scaling", 2)
            for name in ("TkDefaultFont", "TkFixedFont", "TkHeadingFont"):
                font.nametofont(name, root=root).configure(size=24)
            # Simulate work-area limits, not geometry: actual Tk still lays out
            # and maps the controls, dispatches keys, and scrolls the text.
            root.winfo_screenwidth = lambda: 640
            root.winfo_screenheight = lambda: 480

        with TemporaryDirectory() as folder:
            db = Path(folder).joinpath(*(["长合成路径0123"] * 18), "assistant.sqlite")
            for action in ("cancel", "activate", "storage"):
                with self.subTest(action=action):
                    def interact(root, widgets):
                        buttons = {w.winfo_name(): w for w in widgets if w.winfo_class() == "TButton"}
                        self.assertEqual(set(buttons), {"cancel"} if action == "storage" else {"cancel", "create"})
                        self.assertLessEqual(root.winfo_rooty() + root.winfo_height(), 480)
                        for w in buttons.values():
                            self.assertTrue(w.winfo_ismapped())
                            self.assertGreater(w.winfo_height(), 10)
                            self.assertLessEqual(w.winfo_rooty() + w.winfo_height(), 480)
                            self.assertLessEqual(w.winfo_rootx() + w.winfo_width(), 640)
                        reader = next(w for w in widgets if w.winfo_name() == "launch_details")
                        self.assertEqual(reader.cget("state"), "disabled")
                        message = reader.get("1.0", "end-1c")
                        if action == "storage":
                            self.assertIn(dialogs._ERROR_TEXT["storage"][1], message)
                            self.assertNotIn(str(db), message)
                        else:
                            self.assertIn(str(db), message)
                            self.assertIn("不会创建工作区", message)
                        self.assertLess(reader.yview()[1], 1)
                        reader.focus_force()
                        reader.event_generate("<Next>")
                        root.update_idletasks()
                        self.assertGreater(reader.yview()[0], 0)
                        reader.event_generate("<End>")
                        root.update_idletasks()
                        self.assertGreaterEqual(reader.yview()[1], 0.999)
                        reader.event_generate("<Home>")
                        root.update_idletasks()
                        self.assertEqual(reader.yview()[0], 0)
                        reader.event_generate("<Tab>")
                        self.assertNotEqual(root.focus_get(), reader)
                        if action == "activate":
                            for _ in range(8):
                                current = root.focus_get()
                                if current == buttons["create"]:
                                    break
                                current.event_generate("<Tab>")
                            self.assertEqual(root.focus_get(), buttons["create"])
                        else:
                            reader.focus_force()  # Enter from the reader is never approval.
                        root.event_generate("<Return>")

                    def show():
                        if action == "storage":
                            return dialogs.show_startup_error("storage", linux_recovery_help=True)
                        return dialogs.confirm_new_workspace(db)

                    self.assertIs(self.drive(show, interact, setup=setup), action != "cancel")
                    self.assertEqual(list(Path(folder).iterdir()), [])

    def test_narrow_large_type_keeps_full_decision_labels_and_reader_visible(self):
        from tkinter import font, ttk
        with TemporaryDirectory() as folder:
            db = Path(folder).joinpath(*(["长合成路径0123"] * 18), "assistant.sqlite")
            for width, height, size, approve in ((320, 310, 24, False),
                                                  (360, 360, 28, True),
                                                  (320, 310, 30, False)):
                with self.subTest(width=width, height=height, size=size):
                    def setup(root):
                        ttk.Style(root)
                        root.update_idletasks()
                        root.tk.call("tk", "scaling", 2)
                        for name in ("TkDefaultFont", "TkFixedFont", "TkHeadingFont"):
                            font.nametofont(name, root=root).configure(size=size)
                        root.winfo_screenwidth = lambda: width
                        root.winfo_screenheight = lambda: height

                    def interact(root, widgets):
                        by_name = {w.winfo_name(): w for w in widgets}
                        reader, cancel, create = (by_name[k] for k in ("launch_details", "cancel", "create"))
                        self.assertLessEqual(root.winfo_rootx() + root.winfo_width(), width)
                        self.assertLessEqual(root.winfo_rooty() + root.winfo_height(), height)
                        for button in (cancel, create):
                            self.assertTrue(button.winfo_viewable())
                            # Being mapped alone is not evidence that Chinese
                            # text/padding fit: compare actual Tk theme metrics.
                            self.assertGreaterEqual(button.winfo_width(), button.winfo_reqwidth())
                            self.assertGreaterEqual(button.winfo_height(), button.winfo_reqheight())
                            self.assertLessEqual(button.winfo_rootx() + button.winfo_width(), width)
                            self.assertLessEqual(button.winfo_rooty() + button.winfo_height(), height)
                        self.assertEqual(cancel.cget("text"), "取消")
                        self.assertIn(create.cget("text"), ("创建并打开", "创建"))
                        self.assertEqual(str(cancel.cget("default")), "active")
                        self.assertTrue(reader.winfo_viewable())
                        self.assertGreaterEqual(reader.winfo_height(),
                                                font.nametofont("TkDefaultFont", root=root).metrics("linespace") + 8)
                        self.assertIn(str(db), reader.get("1.0", "end-1c"))
                        self.assertLess(reader.yview()[1], 1)
                        reader.focus_force()
                        reader.event_generate("<End>")
                        root.update_idletasks()
                        self.assertEqual(reader.yview()[1], 1)
                        reader.event_generate("<Home>")
                        root.update_idletasks()
                        self.assertEqual(reader.yview()[0], 0)
                        if approve:
                            for _ in range(8):
                                if root.focus_get() == create:
                                    break
                                root.focus_get().event_generate("<Tab>")
                            self.assertEqual(root.focus_get(), create)
                            create.event_generate("<Return>")
                        else:
                            reader.event_generate("<Return>")  # Reader never approves.

                    self.assertIs(self.drive(lambda: dialogs.confirm_new_workspace(db), interact,
                                             setup=setup), approve)
                    self.assertEqual(list(Path(folder).iterdir()), [])

    def test_impossible_native_decision_layout_refuses_instead_of_clip(self):
        from tkinter import font, ttk
        real_tk = tk.Tk

        def tiny(*args, **kwargs):
            root = real_tk(*args, **kwargs)
            ttk.Style(root)
            root.update_idletasks()
            root.tk.call("tk", "scaling", 2)
            for name in ("TkDefaultFont", "TkFixedFont", "TkHeadingFont"):
                font.nametofont(name, root=root).configure(size=56)
            root.winfo_screenwidth = lambda: 320
            root.winfo_screenheight = lambda: 200
            return root

        # Only real native metrics determine refusal, before a decision UI
        # could be mapped or a mainloop could accept anything.
        with TemporaryDirectory() as folder, patch.object(tk, "Tk", side_effect=tiny), \
                patch.object(real_tk, "deiconify", side_effect=AssertionError("clipped layout shown")):
            self.assertIsNone(dialogs.confirm_new_workspace(Path(folder) / "assistant.sqlite"))
            self.assertEqual(list(Path(folder).iterdir()), [])

    def test_normal_long_workspace_path_is_readable_by_keyboard_before_decision(self):
        # Actual Tk path reader at ordinary desktop dimensions, not the
        # small-screen details fallback. No file creation even on approval.
        def setup(root):
            root.winfo_screenwidth = lambda: 1280
            root.winfo_screenheight = lambda: 1000

        with TemporaryDirectory() as folder:
            db = Path(folder).joinpath(*(["long-synthetic-path0123"] * 24), "assistant.sqlite")
            for decision in ("cancel", "create"):
                with self.subTest(decision=decision):
                    def interact(root, widgets):
                        by_name = {w.winfo_name(): w for w in widgets}
                        path, cancel, create = (by_name[k] for k in ("workspace_path", "cancel", "create"))
                        self.assertTrue(path.winfo_viewable())
                        self.assertEqual(path.get("1.0", "end-1c"), str(db))
                        self.assertEqual(path.cget("state"), "disabled")
                        self.assertLess(path.yview()[1], 1)

                        def key(sequence, *, expected_focus=None):
                            focus = root.focus_get()
                            self.assertIsNotNone(focus)
                            focus.event_generate(sequence)
                            root.update_idletasks()
                            root.update()
                            if expected_focus is not None:
                                self.assertIs(root.focus_get(), expected_focus)

                        cancel.focus_force()
                        root.update()
                        key("<Shift-Tab>", expected_focus=path)
                        key("<Next>", expected_focus=path)
                        self.assertGreater(path.yview()[0], 0)
                        key("<End>", expected_focus=path)
                        self.assertEqual(path.yview()[1], 1)
                        key("<Prior>", expected_focus=path)
                        self.assertLess(path.yview()[1], 1)
                        key("<Home>", expected_focus=path)
                        self.assertEqual(path.yview()[0], 0)
                        key("<Tab>", expected_focus=cancel)
                        key("<Tab>", expected_focus=create)
                        if decision == "create":
                            create.event_generate("<Return>")
                        else:
                            key("<Tab>", expected_focus=path)
                            path.event_generate("<Return>")  # never approve from the reader

                    self.assertIs(self.drive(lambda: dialogs.confirm_new_workspace(db), interact,
                                             setup=setup), decision == "create")
                    self.assertEqual(list(Path(folder).iterdir()), [])

    def test_close_escape_default_and_affirmative(self):
        with TemporaryDirectory() as folder:
            db = Path(folder).joinpath(*(["很长的合成目录 123"] * 16), "assistant.sqlite")
            for action, expected in (("cancel", False), ("close", False), ("escape", False),
                                     ("return-default", False), ("create", True), ("create-key", True)):
                with self.subTest(action=action):
                    def interact(root, widgets):
                        path = next(w for w in widgets if w.winfo_name() == "workspace_path")
                        self.assertEqual(path.get("1.0", "end-1c"), str(db))
                        self.assertEqual(path.cget("state"), "disabled")
                        self.assertLessEqual(path.winfo_x() + path.winfo_width(), root.winfo_width())
                        cancel = next(w for w in widgets if w.winfo_name() == "cancel")
                        create = next(w for w in widgets if w.winfo_name() == "create")
                        self.assertEqual(str(cancel.cget("default")), "active")
                        self.assertLessEqual(create.winfo_rootx() + create.winfo_width(),
                                             root.winfo_rootx() + root.winfo_width())
                        self.assertLessEqual(create.winfo_rooty() + create.winfo_height(),
                                             root.winfo_rooty() + root.winfo_height())
                        labels = [w.cget("text") for w in widgets if w.winfo_class() == "TLabel"]
                        self.assertTrue(any("不会搜索或迁移" in line for line in labels))
                        if action == "close":
                            root.tk.call(root.protocol("WM_DELETE_WINDOW"))
                        elif action in ("cancel", "create"):
                            (cancel if action == "cancel" else create).invoke()
                        else:
                            (create if action == "create-key" else cancel).focus_force()
                            root.event_generate("<Escape>" if action == "escape" else "<Return>")

                    self.assertIs(self.drive(lambda: dialogs.confirm_new_workspace(db), interact), expected)
                    self.assertEqual(list(Path(folder).iterdir()), [], "confirmation must not touch the workspace")

    @skipUnless(sys.platform == "linux", "requires the Linux default desktop layout")
    def test_readonly_default_shows_recovery_instead_of_reinstall_and_never_adds_lock(self):
        import unix_frozen_entry as entry
        from assistant_store import AssistantStore

        with TemporaryDirectory() as folder, patch.dict(os.environ, {"HOME": str(Path(folder).resolve())}):
            db, _ = entry._default_db("linux")
            db.parent.mkdir(parents=True, mode=0o700)
            with contextlib.closing(AssistantStore(db)) as store:
                thread = store.new_thread("synthetic conversation")["id"]
            db.chmod(0o400)
            original = db.read_bytes()

            def read_dialog(root, widgets):
                self.assertEqual(root.title(), dialogs._ERROR_TEXT["access"][0] + " · 小蛙")
                joined = "\n".join(w.cget("text") for w in widgets if w.winfo_class() == "TLabel")
                self.assertIn("完整副本", joined)
                self.assertNotIn("重新安装", joined)
                self.assertNotIn(str(db), joined)
                next(w for w in widgets if w.winfo_name() == "cancel").invoke()

            with patch.object(entry, "_DEFAULT_PORT", 0):
                self.assertEqual(self.drive(lambda: entry.main([]), read_dialog), 1)
            self.assertEqual(list(db.parent.iterdir()), [db])
            self.assertEqual(db.read_bytes(), original)
            self.assertEqual(db.stat().st_mode & 0o777, 0o400)
            with contextlib.closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as con:
                self.assertEqual(con.execute("SELECT id FROM assistant_threads").fetchall(), [(thread,)])

    @skipUnless(sys.platform == "linux", "actual private Linux default native launch")
    def test_truncated_default_refuses_before_lease_and_explicit_restored_copy_reopens(self):
        import shutil
        import socket
        from time import monotonic
        import server
        import unix_frozen_entry as entry
        import unix_launcher
        from assistant_desktop import thread_path
        from assistant_store import AssistantStore

        with TemporaryDirectory() as folder, patch.dict(os.environ, {"HOME": str(Path(folder).resolve())}):
            home = Path(folder).resolve()
            db, _ = entry._default_db("linux")
            db.parent.mkdir(parents=True, mode=0o700)
            # A definitely short nonempty original, not a zero-byte new file.
            damaged = b"synthetic truncated prior data"
            db.write_bytes(damaged)
            db.chmod(0o600)
            backup_parent = home / "complete-backup"
            backup_parent.mkdir(mode=0o700)
            backup = backup_parent / db.name
            with contextlib.closing(AssistantStore(backup)) as store:
                thread = store.new_thread("retained original conversation")["id"]
                store.append(thread, "user", "完整合成原话")
                store.append(thread, "assistant", "完整原答复")
                history = store.history(thread)
            backup.chmod(0o600)
            original_backup = backup.read_bytes()
            self.assertEqual(list(backup_parent.iterdir()), [backup])
            with contextlib.closing(socket.socket()) as listener:
                listener.bind(("127.0.0.1", 0))
                port = listener.getsockname()[1]
            alerts, serve_calls, reopened, callback_errors = [], [], [], []
            actual_serve, actual_window = server.serve, unix_launcher._window

            def alert(kind, **options):
                def dismiss(root, widgets):
                    self.assertEqual(root.title(), dialogs._ERROR_TEXT["recovery"][0] + " · 小蛙")
                    labels = "\n".join(w.cget("text") for w in widgets if w.winfo_class() == "TLabel")
                    self.assertIn("保留原工作区", labels)
                    self.assertNotIn(str(db), labels)
                    self.assertNotIn(damaged.decode(), labels)
                    alerts.append(kind)
                    next(w for w in widgets if w.winfo_name() == "cancel").invoke()
                return self.drive(lambda: dialogs.show_startup_error(kind, **options), dismiss)

            def serve(*args, **kwargs):
                serve_calls.append(True)
                return actual_serve(*args, **kwargs)

            def window(root, *args, **kwargs):
                app = actual_window(root, *args, **kwargs)
                deadline = monotonic() + 8
                def check(again):
                    try:
                        visible = root.winfo_viewable() and app.snapshot and app.chat_id == thread
                        if visible and all(row["text"] in app.history.get("1.0", "end-1c") for row in history):
                            self.assertEqual(app.api.request(thread_path(thread))["messages"], history)
                            reopened.append(True)
                            root.tk.call(root.protocol("WM_DELETE_WINDOW"))
                            return
                        self.assertLess(monotonic(), deadline, "restored native history did not become visible")
                        root.after(30, again, again)
                    except BaseException as exc:
                        callback_errors.append(exc)
                        root.quit()
                root.after(30, check, check)
                return app

            with patch.object(entry, "_DEFAULT_PORT", port), \
                    patch.object(entry, "confirm_new_workspace", side_effect=AssertionError("existing workspace is not new")), \
                    patch.object(entry, "show_startup_error", side_effect=alert), \
                    patch.object(server, "serve", side_effect=serve), \
                    patch.object(unix_launcher, "_window", side_effect=window):
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(entry.main([]), 1)
                first = tuple(sorted(p.name for p in db.parent.iterdir()))
                first_calls = list(serve_calls)
                self.assertEqual(db.read_bytes(), damaged)
                with contextlib.closing(socket.socket()) as probe:
                    probe.bind(("127.0.0.1", port))
                # Explicit synthetic operator restoration from a complete
                # independent closed backup. Retain the entire damaged
                # directory; the product neither repairs nor overwrites it.
                retained = home / "retained-original"
                db.parent.rename(retained)
                db.parent.mkdir(mode=0o700)
                shutil.copy2(backup, db)
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(entry.main([]), 0)
            if callback_errors:
                raise callback_errors[0]
            self.assertEqual(alerts, ["recovery"])
            self.assertEqual(reopened, [True])
            self.assertEqual(backup.read_bytes(), original_backup)
            self.assertEqual((retained / db.name).read_bytes(), damaged)
            self.assertEqual(first, (db.name,), "failed launch added a sidecar to the untouched original")
            self.assertEqual(first_calls, [], "definitely truncated original reached SQLite service")
            self.assertEqual(serve_calls, [True])
            self.assertEqual(list(retained.iterdir()), [retained / db.name])
            with contextlib.closing(socket.socket()) as probe:
                self.assertNotEqual(probe.connect_ex(("127.0.0.1", port)), 0)

    def recovery_dialog_text(self, root, widgets, *, reader_required=False, compact=False):
        # Tk chooses the single scrollable fallback from *measured* required
        # dimensions (theme, fonts, DPI and work area), not the nominal
        # fixture size. Read the actual displayed controls in either layout.
        by_name = {w.winfo_name(): w for w in widgets}
        readers = [by_name[name] for name in ("launch_details", "working_copy_steps")
                   if name in by_name]
        if reader_required:
            self.assertEqual(len(readers), 1)
        else:
            self.assertLessEqual(len(readers), 1)
        if compact:
            self.assertEqual([w.winfo_name() for w in readers], ["launch_details"])
        labels = [w for w in widgets if w.winfo_class() == "TLabel"]
        for widget in labels + readers:
            self.assertTrue(widget.winfo_viewable())
            self.assertGreater(widget.winfo_width(), 0)
            self.assertGreater(widget.winfo_height(), 0)
            self.assertLessEqual(widget.winfo_rootx() + widget.winfo_width(),
                                 root.winfo_rootx() + root.winfo_width())
            self.assertLessEqual(widget.winfo_rooty() + widget.winfo_height(),
                                 root.winfo_rooty() + root.winfo_height())
        reader = readers[0] if readers else None
        content = "\n".join(w.cget("text") for w in labels)
        command = by_name.get("recovery_help_command")
        if command is not None:
            self.assertTrue(command.winfo_viewable())
            content += "\n" + command.get()
        if reader is not None:
            self.assertEqual(reader.cget("state"), "disabled")
            content += "\n" + reader.get("1.0", "end-1c")
            reader.focus_force()
            reader.event_generate("<Home>")
            root.update_idletasks()
            self.assertEqual(reader.yview()[0], 0)
            reader.event_generate("<End>")
            root.update_idletasks()
            self.assertGreaterEqual(reader.yview()[1], .999)
        return content, reader

    @skipUnless(sys.platform == "linux", "private Linux Tk witness of the Darwin error branch")
    def test_mac_damaged_default_offers_manual_working_copy_without_touching_original(self):
        import unix_frozen_entry as entry

        with TemporaryDirectory() as folder, patch.dict(os.environ, {"HOME": str(Path(folder).resolve())}):
            db, _ = entry._default_db("darwin")
            db.parent.mkdir(mode=0o700, parents=True)
            db.write_bytes(b"synthetic damaged original")
            db.chmod(0o600)
            for compact in (False, True):
                def setup(root):
                    if compact:
                        root.winfo_screenwidth = lambda: 360
                        root.winfo_screenheight = lambda: 320

                def inspect(root, widgets):
                    by_name = {w.winfo_name(): w for w in widgets}
                    visible, reader = self.recovery_dialog_text(
                        root, widgets, reader_required=True, compact=compact)
                    for clause in ("默认工作区", "另做一份", "不是只读", "Contents/MacOS/Dottttt",
                                   'test -f "$db"', 'test -s "$db"', '--db "$db" --port 0'):
                        self.assertIn(clause, visible)
                    self.assertNotIn("recover-chat", visible)
                    self.assertNotIn(str(db), visible)
                    self.assertEqual([w.cget("text") for w in widgets if w.winfo_class() == "TButton"], ["知道了"])
                    self.assertLessEqual(by_name["cancel"].winfo_rooty() + by_name["cancel"].winfo_height(),
                                         root.winfo_screenheight())
                    reader.event_generate("<Return>")  # dismiss; no shell action

                with self.subTest(compact=compact), patch.object(entry.sys, "platform", "darwin"):
                    self.assertEqual(self.drive(lambda: entry.main([]), inspect, setup=setup), 1)
                self.assertEqual(list(db.parent.iterdir()), [db])
                self.assertEqual(db.read_bytes(), b"synthetic damaged original")

    @skipUnless(sys.platform == "linux", "private Linux source replay, not a copied macOS app")
    def test_manual_copy_recipe_reopens_exact_history_and_does_not_start_for_missing_copy(self):
        import shlex
        import shutil
        import subprocess
        from time import monotonic
        from assistant_store import AssistantStore
        import unix_frozen_entry as entry
        import unix_launcher

        with TemporaryDirectory() as folder:
            base = Path(folder).resolve()
            # Source-only harness at the documented bundle-relative path.
            # Collect the exact quoted argv rather than assume what sh passed.
            app_bundle = base / "Copied App" / "Dottttt.app"
            exe = app_bundle / "Contents" / "MacOS" / "Dottttt"
            exe.parent.mkdir(parents=True)
            exe.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
            exe.chmod(0o700)
            dbdir = base / "保留唯一备份"
            dbdir.mkdir(mode=0o700)
            original = dbdir / "assistant.sqlite"
            with contextlib.closing(AssistantStore(original)) as store:
                thread = store.new_thread("only copied conversation")["id"]
                store.append(thread, "user", "未改动的原话")
                store.append(thread, "assistant", "合成保留答复")
                texts = [row["text"] for row in store.history(thread)]
            original.chmod(0o600)
            original_bytes = original.read_bytes()
            working = base / "工作 副本" / "assistant.sqlite"
            working.parent.mkdir(mode=0o700)

            def manual(db):
                recipe = dialogs._MAC_WORKING_COPY_STEPS.replace(
                    "'/实际位置/Dottttt.app'", shlex.quote(str(app_bundle))).replace(
                    "'/私有工作副本/assistant.sqlite'", shlex.quote(str(db)))
                out = subprocess.run(["sh", "-c", recipe], check=True, capture_output=True,
                                     text=True, timeout=5)
                return out.stdout.splitlines()

            self.assertEqual(manual(working), ["没有找到非空的工作副本，未启动。"])
            self.assertEqual(list(working.parent.iterdir()), [])
            working.touch(mode=0o600)
            self.assertEqual(manual(working), ["没有找到非空的工作副本，未启动。"])
            self.assertEqual(working.stat().st_size, 0)
            shutil.copy2(original, working)
            argv = manual(working)
            self.assertEqual(argv, ["--db", str(working), "--port", "0"])
            actual_window = unix_launcher._window
            seen = []
            errors = []

            def window(root, *args, **kwargs):
                view = actual_window(root, *args, **kwargs)
                until = monotonic() + 5

                def check(again):
                    try:
                        if (root.winfo_viewable() and view.chat_id == thread and
                                all(t in view.history.get("1.0", "end-1c") for t in texts)):
                            seen.append(thread)
                            root.tk.call(root.protocol("WM_DELETE_WINDOW"))
                            return
                        self.assertLess(monotonic(), until, "exact copied conversation not rendered")
                        root.after(25, again, again)
                    except BaseException as exc:
                        errors.append(exc)
                        root.quit()

                root.after(25, check, check)
                return view

            with patch.object(unix_launcher, "_window", side_effect=window), \
                    contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()), \
                    patch.dict(os.environ, {"HOME": str(base)}):
                self.assertEqual(entry.main(argv), 0)
            if errors:
                raise errors[0]
            self.assertEqual(seen, [thread])
            self.assertEqual(list(dbdir.iterdir()), [original])
            self.assertEqual(original.read_bytes(), original_bytes)
            self.assertFalse((base / "Library").exists())
            self.assertFalse((base / ".local").exists())

    @skipUnless(sys.platform == "linux", "private Linux Tk launch-error dialog")
    def test_can_copy_only_linux_recovery_help_command_without_running_it(self):
        # The package advertises a terminal command. On an ordinary monitor
        # it must not be trapped in an unselectable label. Exercise the real
        # keyboard selection and explicitly requested clipboard transfer.
        command = "/opt/dottttt/Dottttt recover-chat --help"

        def inspect(root, widgets):
            reader = next((w for w in widgets if w.winfo_class() == "TEntry"
                           and w.get() == command), None)
            self.assertIsNotNone(reader, "help command is not separately selectable")
            self.assertEqual(str(reader.cget("state")), "readonly")
            self.assertEqual([w.cget("text") for w in widgets if w.winfo_class() == "TButton"],
                             ["知道了"])
            self.assertEqual(root.clipboard_get(), "原剪贴板")
            root.focus_force()
            button = next(w for w in widgets if w.winfo_name() == "cancel")
            button.focus_set()
            root.update()
            button.event_generate("<Shift-Tab>")
            root.update()
            self.assertIs(root.focus_get(), reader)
            reader.event_generate("<Control-a>")
            reader.event_generate("<Control-c>")
            root.update()
            self.assertEqual(root.clipboard_get(), command)
            reader.event_generate("<Return>")  # only dismiss; never execute

        def ordinary(root):
            root.winfo_screenwidth = lambda: 1280
            root.winfo_screenheight = lambda: 1000
            root.clipboard_clear()
            root.clipboard_append("原剪贴板")

        import unix_frozen_entry as entry
        import unix_frozen_linux_entry as linux
        from assistant_store import AssistantStore

        # Run the genuine Linux package router with a synthetic, predictable
        # storage failure instead of filling a volume; retain the existing DB.
        def storage_failure(_args):
            print("启动失败：" + entry.unix_launcher._WORKSPACE_STORAGE, file=sys.stderr)
            return 1

        with TemporaryDirectory() as folder, patch.dict(os.environ, {"HOME": folder}):
            db, _ = entry._default_db("linux")
            db.parent.mkdir(mode=0o700, parents=True)
            with contextlib.closing(AssistantStore(db)):
                pass
            db.chmod(0o600)
            before = db.read_bytes()
            with patch.object(entry.unix_launcher, "main", side_effect=storage_failure) as launcher, \
                    contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(self.drive(lambda: linux.main([]), inspect, setup=ordinary), 1)
            self.assertEqual(launcher.call_count, 1)
            self.assertEqual(db.read_bytes(), before)
            self.assertEqual(list(db.parent.iterdir()), [db])

    @skipUnless(sys.platform == "linux", "private Linux Tk launch-error dialog")
    def test_compact_recovery_copies_command_without_surrounding_advice(self):
        command = "/opt/dottttt/Dottttt recover-chat --help"

        def compact(root):
            root.winfo_screenwidth = lambda: 360
            root.winfo_screenheight = lambda: 320
            root.clipboard_clear()
            root.clipboard_append("原剪贴板")

        def inspect(root, widgets):
            by_name = {w.winfo_name(): w for w in widgets}
            details = by_name["launch_details"]
            self.assertIn("不会自动恢复", details.get("1.0", "end-1c"))
            self.assertEqual(root.clipboard_get(), "原剪贴板")
            # Read the instructions, then copy just the command without a
            # mouse. An absent command stop leaves focus on the dismiss button.
            details.focus_force()
            root.update()
            details.event_generate("<Tab>")
            root.update()
            focus = root.focus_get()
            focus.event_generate("<Control-a>")
            focus.event_generate("<Control-c>")
            root.update()
            self.assertEqual(root.clipboard_get(), command)
            field = by_name["recovery_help_command"]
            self.assertIs(focus, field)
            self.assertEqual(str(field.cget("state")), "readonly")
            self.assertEqual(field.get(), command)
            self.assertTrue(field.winfo_viewable())
            self.assertGreaterEqual(field.winfo_height(), field.winfo_reqheight())
            self.assertLessEqual(field.winfo_rooty() + field.winfo_height(), root.winfo_screenheight())
            self.assertGreater(details.winfo_height(), 20)
            self.assertTrue(by_name["cancel"].winfo_viewable())
            field.event_generate("<Escape>")

        self.assertTrue(self.drive(lambda: dialogs.show_startup_error("storage", linux_recovery_help=True),
                                   inspect, setup=compact))

    def test_storage_advice_has_no_reinstall_or_implicit_recovery_and_only_linux_help(self):
        for platform, enabled, command in (("linux",True,True),("linux",False,False),("darwin",True,False)):
            with self.subTest(platform=platform, enabled=enabled), patch.object(dialogs.sys,"platform",platform):
                def interact(root,widgets):
                    self.assertEqual(root.title(), dialogs._ERROR_TEXT["storage"][0] + " · 小蛙")
                    labels, reader = self.recovery_dialog_text(
                        root, widgets, reader_required=platform == "darwin")
                    self.assertIn("完整备份副本",labels)
                    self.assertNotIn("重新安装",labels)
                    self.assertEqual("recover-chat --help" in labels,command)
                    if command:
                        self.assertIn("/opt/dottttt/Dottttt recover-chat --help",labels)
                        self.assertIn("确认查看及写入",labels)
                        self.assertIn("不会自动恢复",labels)
                    if platform == "darwin":
                        self.assertIn(dialogs._MAC_WORKING_COPY_STEPS, labels)
                        self.assertIn("打开工作副本会写入它，不是只读预览", labels)
                    buttons = [w for w in widgets if w.winfo_class()=="TButton"]
                    self.assertEqual([w.cget("text") for w in buttons],["知道了"])
                    self.assertTrue(buttons[0].winfo_viewable())
                    self.assertGreaterEqual(buttons[0].winfo_width(), buttons[0].winfo_reqwidth())
                    self.assertLessEqual(buttons[0].winfo_rooty() + buttons[0].winfo_height(),
                                         root.winfo_screenheight())
                    if reader is None:
                        buttons[0].invoke()
                    else:
                        reader.event_generate("<Return>")
                self.assertTrue(self.drive(lambda: dialogs.show_startup_error("storage", linux_recovery_help=enabled),interact))

    def test_error_copy_actionable_but_never_shows_argument_or_path(self):
        for kind, clue in (("workspace", "读写"), ("locked", "已有"), ("port", "端口"),
                           ("display", "图形桌面"), ("UNTRUSTED /home/private.sqlite", "重新打开")):
            with self.subTest(kind=kind):
                def interact(root, widgets):
                    labels = [w.cget("text") for w in widgets if w.winfo_class() == "TLabel"]
                    joined = "\n".join(labels)
                    self.assertIn(clue, joined)
                    self.assertNotIn("UNTRUSTED", joined)
                    self.assertNotIn("/home/private.sqlite", joined)
                    self.assertFalse(any(w.winfo_name() == "workspace_path" for w in widgets))
                    next(w for w in widgets if w.winfo_name() == "cancel").invoke()

                self.assertTrue(self.drive(lambda: dialogs.show_startup_error(kind), interact))

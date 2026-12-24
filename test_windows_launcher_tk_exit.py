"""Native Tk exit invariants for the Windows launcher source, no real profiles."""
from contextlib import closing
import os
from pathlib import Path
import socket
from tempfile import TemporaryDirectory
from threading import Event, get_ident
from time import monotonic
import traceback
import unittest
from unittest.mock import patch
from weakref import ref

from assistant_desktop import BASE
from assistant_store import AssistantStore
from desktop import LocalAPI
import windows_launcher as launcher


class WindowsLauncherTkExit(unittest.TestCase):
    def make_root(self):
        try:
            import tkinter as tk
        except ImportError:
            self.skipTest("native Tk is unavailable")
        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest("real native Tk display is unavailable")
        return tk, root

    def test_ordinary_hide_keeps_service_explicit_exit_releases_child_and_blocked_view(self):
        tk, root = self.make_root()
        root_ref = ref(root)
        folder = self.enterContext(TemporaryDirectory(prefix="dot-windows-native-exit-"))
        service = launcher.Backend(Path(folder).resolve() / "only-synthetic.sqlite", 0)
        release, entered, returned = Event(), Event(), Event()
        native_owner = get_ident()
        view_refs, released_by, messages, errors = [], [], [], []
        observed = {}
        request = launcher.AssistantAPI.request
        build = launcher.InstalledWindow
        build_files = launcher.Desktop
        limit = monotonic() + 6

        def variable_released(_ref):
            released_by.append(get_ident())

        def block_one_snapshot(api, path, data=None):
            if path != BASE or entered.is_set():
                return request(api, path, data)
            entered.set()
            try:
                if not release.wait(8):
                    raise AssertionError("fixture did not finish native teardown")
                return request(api, path, data)
            finally:
                returned.set()

        def attach_files(*args, **kwargs):
            files = build_files(*args, **kwargs)
            view_refs.append(ref(files.status, variable_released))
            return files

        def attach(owner, *args, **kwargs):
            view = build(owner, *args, **kwargs)
            view_refs.append(ref(view.status, variable_released))

            def lifecycle():
                try:
                    self.assertLess(monotonic(), limit, "ordinary GUI did not reach blocked I/O")
                    if not entered.is_set():
                        owner.after(15, driver())
                        return
                    control = next(child for child in owner.winfo_children()
                                   if isinstance(child, tk.Toplevel) and child.title() == launcher.CONTROL_TITLE)
                    view.open_files()
                    child = view.files_window
                    token = child.after(60000, messages.append, "should not run")
                    command = owner.tk.splitlist(owner.tk.call("after", "info", token))[0]
                    self.assertIn(command, child._tclCommands)
                    observed["token"], observed["command"] = token, command
                    # Execute the actual two distinct WM protocol callbacks.
                    owner.tk.call(owner.protocol("WM_DELETE_WINDOW"))
                    self.assertEqual(owner.state(), "withdrawn")
                    self.assertEqual(child.state(), "withdrawn")
                    self.assertEqual(control.state(), "normal")
                    self.assertFalse(LocalAPI(port).request(BASE)["model_enabled"])
                    self.assertTrue(owner.tk.call("after", "info", token))
                    observed["hidden"] = True
                    owner.tk.call(control.protocol("WM_DELETE_WINDOW"))
                except Exception:
                    errors.append(traceback.format_exc())
                    owner.quit()

            # The test's own callback must not keep a detached Tk reference cycle.
            driver = ref(lifecycle)
            owner.after(0, lifecycle)
            return view

        try:
            port = service.start()
            self.assertIs(tk._default_root, root)
            # Use plain interposers: recording Tk arguments in MagicMock
            # call histories can retain a destroyed interpreter until GC.
            with (patch.object(launcher.AssistantAPI, "request", block_one_snapshot),
                  patch.object(launcher, "InstalledWindow", new=attach),
                  patch.object(launcher, "Desktop", new=attach_files)):
                launcher.run_gui(port, root=root, phone_setup_context=service.phone_setup_context)
            if errors:
                self.fail(errors[0])
            self.assertTrue(observed["hidden"])
            self.assertTrue(entered.is_set())
            self.assertFalse(returned.is_set(), "native exit waited for unrelated HTTP work")
            self.assertIsNone(tk._default_root)
            self.assertNotIn(observed["token"], root.tk.splitlist(root.tk.call("after", "info")))
            self.assertFalse(root.tk.call("info", "commands", observed["command"]))
            self.assertEqual(messages, [])
            self.assertEqual(len(view_refs), 2)
            self.assertTrue(all(weak() is None for weak in view_refs))
            self.assertEqual(released_by, [native_owner, native_owner])
        finally:
            # Teardown still occurs on the owner thread if an assertion/test
            # fails, while retaining Tcl until blocked test work exits.
            release.set()
            if entered.is_set():
                self.assertTrue(returned.wait(4))
            if tk._default_root is root:
                root.destroy()
            service.close()
        del root
        self.assertIsNone(root_ref(), "Tk root escaped native test teardown")

    def test_service_window_explains_close_and_returns_to_same_unsent_draft(self):
        tk, root = self.make_root()
        from tkinter import messagebox, ttk

        root_ref = ref(root)
        folder = Path(self.enterContext(TemporaryDirectory(prefix="dot-service-window-"))).resolve()
        data = folder / "Dottttt" / "data"
        data.mkdir(parents=True)
        db = data / "assistant.sqlite"
        with closing(AssistantStore(db)) as store:
            original = store.new_thread("同名会话")["id"]
            other = store.new_thread("同名会话")["id"]
            store.append(original, "user", "这条才是原会话")
            store.append(other, "user", "这是另一条会话")
            expected = {identifier: store.history(identifier) for identifier in (original, other)}
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            port = free.getsockname()[1]
        local = LocalAPI(port)
        draft = "这一条还没有发送"
        errors = []
        hint = ("关闭助手窗口只会收起，Web 和提醒仍可用。\n"
                "关闭此服务窗口或点击「退出本机服务」，则停止服务。")
        phase = "select"
        build = launcher.InstalledWindow
        limit = monotonic() + 8

        waiting_for = {}

        def visible_control(box, kind, caption):
            matches = [item for item in box.winfo_children()
                       if isinstance(item, kind) and str(item.cget("text")) == caption]
            self.assertEqual(len(matches), 1, f"expected one service-window control: {caption!r}")
            item = matches[0]
            if not item.winfo_viewable():
                waiting_for[caption] = "not mapped"
                return None
            # A mapped widget may still be undersized, or clipped by an ancestor.
            w, h = item.winfo_width(), item.winfo_height()
            if w < item.winfo_reqwidth() or h < item.winfo_reqheight():
                waiting_for[caption] = f"undersized: {w}x{h}"
                return None
            for parent in (box, box.winfo_toplevel()):
                x = item.winfo_rootx() - parent.winfo_rootx()
                y = item.winfo_rooty() - parent.winfo_rooty()
                if x < 0 or y < 0 or x + w > parent.winfo_width() or y + h > parent.winfo_height():
                    waiting_for[caption] = f"clipped by {parent.winfo_class()}"
                    return None
            waiting_for.pop(caption, None)
            return item

        def drive(again, owner, view):
            nonlocal phase
            try:
                self.assertLess(monotonic(), limit, f"ordinary launcher stuck at {phase}; controls={waiting_for!r}; "
                                f"original={view.chat_id == original} {view.active!r} "
                                f"{view.threads.winfo_viewable()} {view.threads.curselection()} "
                                f"history={view.history.get('1.0', 'end')!r} status={view.status.get()!r}")
                control = next(child for child in owner.winfo_children()
                               if isinstance(child, tk.Toplevel) and child.title() == launcher.CONTROL_TITLE)
                if phase == "select" and view.threads.winfo_viewable() and not view.active and len(view.thread_rows) == 2:
                    index = next(i for i, row in enumerate(view.thread_rows) if row["id"] == original)
                    view.threads.selection_clear(0, "end")
                    view.threads.selection_set(index)
                    view.threads.event_generate("<<ListboxSelect>>")
                    phase = "hide"
                elif (phase == "hide" and view.chat_id == original and not view.active
                      and "这条才是原会话" in view.history.get("1.0", "end")):
                    view.compose.insert("1.0", draft)
                    owner.tk.call(owner.protocol("WM_DELETE_WINDOW"))
                    self.assertEqual(owner.state(), "withdrawn")
                    self.assertEqual(control.state(), "normal")
                    phase = "return"
                elif phase == "return" and control.winfo_viewable():
                    box, = control.winfo_children()
                    # A toplevel can map before its packed descendants. Invoking a
                    # hidden ttk button still fires it, unlike a real user's click.
                    label = visible_control(box, ttk.Label, hint)
                    back = visible_control(box, ttk.Button, "返回助手")
                    if label is not None and back is not None:
                        self.assertFalse(local.request(BASE)["model_enabled"])
                        self.assertEqual(local.request(BASE + "/threads/" + original)["messages"], expected[original])
                        back.invoke()
                        phase = "exit"
                elif phase == "exit" and owner.winfo_viewable() and not view.active:
                    self.assertEqual(control.state(), "withdrawn")
                    self.assertEqual(view.chat_id, original)
                    self.assertEqual(view.compose.get("1.0", "end-1c"), draft)
                    self.assertIn("这条才是原会话", view.history.get("1.0", "end"))
                    self.assertNotIn("这是另一条会话", view.history.get("1.0", "end"))
                    owner.tk.call(owner.protocol("WM_DELETE_WINDOW"))
                    self.assertEqual(control.state(), "normal")
                    phase = "stop"
                elif phase == "stop" and control.winfo_viewable():
                    box, = control.winfo_children()
                    stop = visible_control(box, ttk.Button, "退出本机服务")
                    if stop is not None:
                        phase = "exited"
                        # The test intentionally leaves the verified text
                        # draft in the hidden assistant. Select discard only
                        # for this final explicit service-stop confirmation.
                        seen = []
                        def discard(title, message, **kwargs):
                            self.assertEqual(title, "确认退出本机服务")
                            self.assertIn("文字输入", message)
                            self.assertEqual(kwargs["default"], "no")
                            seen.append(True)
                            return True
                        with patch.object(messagebox, "askyesno", new=discard):
                            stop.invoke()
                        self.assertEqual(seen, [True])
                        return
                owner.after(15, again, again, owner, view)
            except Exception:
                errors.append(traceback.format_exc())
                owner.quit()

        def attach(owner, *args, **kwargs):
            view = build(owner, *args, **kwargs)
            owner.after(0, drive, drive, owner, view)
            return view

        # Run the ordinary command entry, including the actual loopback worker
        # and shutdown, against a fresh fixture profile. Only Tk driving and
        # capture of unexpected startup errors are interposed.
        try:
            with (patch.dict(os.environ, LOCALAPPDATA=str(folder)),
                  patch.object(tk, "Tk", new=lambda: root),
                  patch.object(launcher, "InstalledWindow", new=attach),
                  patch.object(messagebox, "showerror", new=lambda *message: errors.append(repr(message)))):
                result = launcher.main(["--port", str(port)])
            self.assertIsNone(tk._default_root)
        finally:
            if tk._default_root is root:
                root.destroy()
        self.assertEqual(errors, [])
        self.assertEqual(result, 0)
        self.assertEqual(phase, "exited")
        with self.assertRaises(OSError), socket.create_connection(("127.0.0.1", port), timeout=0.5):
            self.fail("explicit native exit left the service accepting connections")
        with closing(AssistantStore(db)) as store:
            self.assertEqual({identifier: store.history(identifier) for identifier in (original, other)}, expected)
        del root
        self.assertIsNone(root_ref(), "Tk root escaped native test teardown")

    def test_trusted_timer_helper_leaves_child_command_owned_until_destroy(self):
        tk, root = self.make_root()
        child = tk.Toplevel(root)
        called = []
        timer = child.after(60000, called.append, "late")
        command = root.tk.splitlist(root.tk.call("after", "info", timer))[0]
        try:
            launcher._clear_owned_timers(root)
            self.assertNotIn(timer, root.tk.splitlist(root.tk.call("after", "info")))
            self.assertIn(command, child._tclCommands)
            self.assertTrue(root.tk.call("info", "commands", command))
            root.destroy()
            self.assertIsNone(tk._default_root)
            self.assertFalse(root.tk.call("info", "commands", command))
            self.assertEqual(called, [])
        finally:
            if tk._default_root is root:
                root.destroy()


if __name__ == "__main__":
    unittest.main()

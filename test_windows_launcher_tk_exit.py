"""Native Tk exit invariants for the Windows launcher source, no real profiles."""
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, get_ident
from time import monotonic
import traceback
import unittest
from unittest.mock import patch
from weakref import ref

from assistant_desktop import BASE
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

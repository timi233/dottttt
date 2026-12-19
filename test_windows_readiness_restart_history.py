"""Real native launcher/Tk history regression, with the HTTP boundary stubbed."""
from contextlib import ExitStack, closing
import gc
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread, current_thread
from time import monotonic
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from weakref import ref

import assistant_desktop
from assistant_store import AssistantStore
import mobile_desktop_phone_setup_dialog as dialog
from mobile_windows_private_acl import _Native
import windows_launcher as launcher


_TITLE = "fixture-original-title-not-in-readiness"
_OLD = "fixture-original-history-not-in-readiness"


class ReadinessRestartHistory(unittest.TestCase):
    def test_first_run_and_repeated_ordinary_starts_do_not_rewrite_history_or_pair(self):
        import tkinter as tk

        if os.name == "posix" and not os.environ.get("DISPLAY"):
            self.skipTest("real Tk display required for native source readiness regression")
        if sys.platform not in ("win32", "linux"):
            self.skipTest("Windows or isolated POSIX Tk required")
        home = Path(self.enterContext(TemporaryDirectory(prefix="dot-repeated-readiness-"))).resolve()
        path = home / "Dottttt" / "data" / "assistant.sqlite"
        blank = self.launch(home, path, None, [])
        self.assertEqual(blank, ["precondition", "precondition"])
        with closing(AssistantStore(path)) as store:
            self.assertEqual(store.threads(), [])
            selected = store.new_thread(_TITLE)["id"]
            alternative = store.new_thread("fixture-other")["id"]
            store.append(selected, "user", _OLD)
            store.append(selected, "assistant", "fixture preserved answer")
            store.append(alternative, "user", "fixture independent history")
            histories = {key: store.history(key) for key in (selected, alternative)}
            threads = store.threads()

        def files():
            # Only when all SQLite connections are closed; never close a raw
            # fd to a file while the same POSIX process holds SQLite locks.
            return {x.relative_to(home): x.read_bytes() for x in home.rglob("*") if x.is_file()}

        self.prepare_fixture_privacy(home, path)
        baseline = files()
        for startup in (1, 2):
            with self.subTest(startup=startup):
                self.assertEqual(self.launch(home, path, selected, histories[selected]),
                                 ["local_scope_only", "local_scope_only"])
                self.assertEqual(files(), baseline)
        with closing(AssistantStore(path)) as store:
            self.assertEqual(store.threads(), threads)
            self.assertEqual({key: store.history(key) for key in histories}, histories)

    def prepare_fixture_privacy(self, home, path):
        self.assertTrue(path.is_relative_to(home))
        if os.name == "nt":
            account = "*" + _Native().user_sid()
            icacls = Path(os.environ["SystemRoot"]) / "System32" / "icacls.exe"
            for target, inherit in ((path.parent, "(OI)(CI)"), (path, "")):
                for args in (("/setowner", account), ("/grant:r", account + ":" + inherit + "F"),
                             ("/inheritance:r",)):
                    result = subprocess.run([str(icacls), str(target), *args], capture_output=True, timeout=10)
                    self.assertEqual(result.returncode, 0, "disposable fixture ACL not private")
        else:
            path.parent.chmod(0o700)

    def launch(self, home, path, thread, history):
        import tkinter as tk
        from tkinter import messagebox

        ready, stop = Event(), Event()
        live, reports, errors, effects, display, ui_workers, native_refs = {}, [], [], [], [], [], []
        real_connect = sqlite3.connect
        init = launcher.InstalledWindow.__init__
        calls = []
        owner = current_thread()

        def forbidden(*_args, **_kwargs):
            effects.append("unexpected effect")
            raise AssertionError("ordinary readiness must not open sockets, pairing, leases, or credentials")

        def connect(db, *args, **kwargs):
            if current_thread().name != "owned-loopback-server" or Path(db) != path or calls:
                return forbidden()
            calls.append("ordinary store")
            return real_connect(db, *args, **kwargs)

        def local_store_only(db, port, model, _model_url, *, on_ready, _first_windows_data=False):
            # This fixture stubs the listener boundary; the actual bind and
            # exclusive-create ordering are exercised by startup recovery tests.
            self.assertEqual(Path(db), path)
            self.assertIsNone(model)
            self.assertIs(_first_windows_data, thread is None)
            if _first_windows_data:
                self.assertFalse(path.parent.exists())
                path.parent.mkdir(parents=True)
            with closing(AssistantStore(db)) as store:
                live["store"] = store
                on_ready(SimpleNamespace(server_port=port, assistant=SimpleNamespace(store=store),
                                         shutdown=stop.set))
                ready.set()
                self.assertTrue(stop.wait(18), "ordinary fixture did not exit")
            live.clear()

        def request(_api, route, body=None, **kwargs):
            self.assertTrue(ready.wait(2))
            self.assertIsNone(body)
            self.assertEqual(kwargs, {})
            store = live["store"]
            if route == "/api/assistant":
                return {"threads": store.threads(), "model_enabled": False}
            prefix = "/api/assistant/threads/"
            if not route.startswith(prefix):
                return forbidden()
            key, _, leaf = route[len(prefix):].partition("/")
            if leaf not in ("", "task-links", "proposals", "turns"):
                return forbidden()
            return {"messages": store.history(key) if not leaf else [], "links": [], "proposals": [], "turns": []}

        def tracked_thread(*args, **kwargs):
            worker = Thread(*args, **kwargs)
            ui_workers.append(worker)
            return worker

        def init_observed(app, root, api, **kwargs):
            init(app, root, api, **kwargs)
            native_refs.extend((ref(root), ref(app)))
            display.append(root.tk.call("tk", "windowingsystem"))
            deadline = monotonic() + 9
            phase = "select"

            def finish():
                control = next(child for child in root.winfo_children()
                               if isinstance(child, tk.Toplevel) and child.title() == launcher.CONTROL_TITLE)
                root.tk.call(control.protocol("WM_DELETE_WINDOW"))

            def drive():
                nonlocal phase
                try:
                    self.assertLess(monotonic(), deadline, "native readiness did not finish")
                    if app.mobile_button.winfo_viewable():
                        if thread is None:
                            self.assertFalse(app.thread_rows)
                            self.assertIsNone(app.chat_id)
                            self.assertIsNone(app._mobile_dialog)
                            self.assertIsNone(app._phone_setup_dialog)
                            win = root.children.get("phone_prerequisites")
                            if phase == "select" and ready.is_set() and not app.active:
                                self.assertIsNone(win)
                                app.mobile_button.focus_force()
                                phase = "focus"
                            elif phase == "focus" and root.focus_get() is app.mobile_button:
                                self.assertIsNone(win)
                                app.mobile_button.invoke()
                                phase = "notice"
                            elif phase == "notice" and win is not None and win.winfo_viewable():
                                done = win.children["done"]
                                if done.winfo_viewable() and root.focus_get() is done:
                                    self.assertEqual(win.title(), "手机续聊接入条件")
                                    self.assertIs(root.grab_current(), win)
                                    self.assertEqual(win.grab_status(), "local")
                                    self.assertIn("尚不能配对或连接真机", str(win.children["summary"].cget("text")))
                                    self.assertIn("新建会话", str(win.children["instructions"].cget("text")))
                                    self.assertEqual(str(done.cget("text")), "知道了")
                                    self.assertTrue(done.instate(["!disabled"]))
                                    native_refs.append(ref(win))
                                    phase = "dismiss"
                                    if not reports:
                                        done.invoke()
                                    else:
                                        win.tk.call(win.protocol("WM_DELETE_WINDOW"))
                            elif phase == "dismiss" and win is None and root.focus_get() is app.mobile_button:
                                self.assertIsNone(root.grab_current())
                                self.assertEqual(live["store"].threads(), [])
                                reports.append("precondition")
                                if len(reports) == 2:
                                    finish()
                                    return
                                phase = "focus"
                            root.after(15, callback())
                            return
                        if phase == "select" and len(app.thread_rows) == 2:
                            app.activate(thread)
                            self.assertEqual(live["store"].history(thread), history)
                            phase = "history"
                        if phase == "history" and _OLD in app.history.get("1.0", "end"):
                            self.assertIn("fixture preserved answer", app.history.get("1.0", "end"))
                            phase = "open"
                        if phase == "open":
                            self.assertIsNone(app._phone_setup_dialog)
                            app.mobile_button.invoke()
                            self.assertIsNotNone(app._phone_setup_dialog)
                            phase = "map"
                        panel = app._phone_setup_dialog
                        if phase == "map" and panel.window.winfo_viewable() and panel._readiness.winfo_viewable():
                            self.assertEqual(panel._readiness.cget("text"), "检查本机工作区")
                            self.assertTrue(panel._check.instate(["disabled"]))
                            self.assertFalse(panel.preview.busy)
                            panel._readiness.invoke()
                            phase = "take"
                        elif phase == "take" and not panel.preview.busy:
                            self.assertEqual(panel._heading.get(), "已核对当前会话和工作区，尚不能连接手机")
                            details = panel._detail.get()
                            self.assertIn("配对：未启动", details)
                            self.assertIn("没有可给手机使用的配对卡", details)
                            self.assertNotIn(_TITLE, details)
                            self.assertNotIn(_OLD, details)
                            self.assertNotIn(str(home), details)
                            self.assertIsNone(app._mobile_dialog)
                            native_refs.append(ref(panel.window))
                            panel.window.tk.call(panel.window.protocol("WM_DELETE_WINDOW"))
                            self.assertTrue(panel.preview.closed)
                            self.assertFalse(panel.window.winfo_exists())
                            app.close_phone_setup()
                            self.assertEqual(live["store"].history(thread), history)
                            reports.append("local_scope_only")
                            if len(reports) == 2:
                                finish()
                                return
                            phase = "open"
                    root.after(15, callback())
                except Exception as error:
                    # Fail without saving any traceback that retains Tk.
                    errors.append(f"{type(error).__name__}: {error}")
                    root.quit()

            callback = ref(drive)
            root.after(0, drive)

        with ExitStack() as patches:
            for target, attr, function in (
                (launcher, "serve", local_store_only), (launcher.InstalledWindow, "__init__", init_observed),
                (launcher.AssistantAPI, "request", request), (sqlite3, "connect", connect),
                (dialog, "Thread", tracked_thread),
                (assistant_desktop, "threading", SimpleNamespace(Thread=tracked_thread)),
                (messagebox, "showinfo", forbidden), (messagebox, "showerror", forbidden),
            ):
                patches.enter_context(patch.object(target, attr, new=function))
            patches.enter_context(patch.dict(os.environ, {"LOCALAPPDATA": str(home)}))
            for forbidden_target in (
                "socket.socket", "socket.getaddrinfo", "tkinter.filedialog.askopenfilename",
                "mobile_first_party_host.open_first_party_mobile_host",
                "mobile_pairing_dialog.MobilePairingDialog",
                "mobile_pairing_owner.OwnerMobilePairing.new_invitation",
                "mobile_native_child_supervisor.prepare_native_child_channels",
                "mobile_native_operation_authority.open_native_operation_authority",
                "windows_launcher.run_trusted_mobile_desktop", "windows_launcher.run_trusted_outbound_desktop",
            ):
                patches.enter_context(patch(forbidden_target, new=forbidden))
            self.assertEqual(launcher.main([]), 0)
        for worker in ui_workers:
            worker.join(4)
            self.assertFalse(worker.is_alive())
        self.assertIs(owner, current_thread())
        gc.collect()
        self.assertEqual(errors, [])
        self.assertEqual(effects, [])
        self.assertEqual(display, ["win32" if os.name == "nt" else "x11"])
        self.assertTrue(stop.is_set())
        self.assertEqual(live, {})
        self.assertEqual(calls, ["ordinary store"])
        self.assertIsNone(tk._default_root)
        self.assertTrue(all(reference() is None for reference in native_refs), "destroyed Tk object survived")
        return reports


if __name__ == "__main__":
    unittest.main()

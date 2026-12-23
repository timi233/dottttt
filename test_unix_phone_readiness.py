"""Actual ordinary Unix GUI, daemon and SQLite. No phone transport or provider."""
from contextlib import closing
import os
from pathlib import Path
import socket
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

import mobile_desktop_phone_setup as setup
import mobile_desktop_phone_setup_dialog as dialog
from assistant_store import AssistantStore
import unix_launcher as launcher


@unittest.skipUnless(sys.platform in {"linux", "darwin"} and
                     (sys.platform == "darwin" or os.environ.get("DISPLAY")), "requires a Unix Tk desktop")
class OrdinaryUnixReadiness(unittest.TestCase):
    def launch(self, seed, exercise):
        root_dir = Path(self.enterContext(TemporaryDirectory(prefix="dot-unix-phone-"))).resolve()
        db = root_dir / "ordinary.sqlite"
        ids = []
        if seed:
            with closing(AssistantStore(db)) as store:
                ids = [store.new_thread("same-title")["id"] for _ in range(2)]
            db.chmod(0o600)
        windows, failures, binds = [], [], []
        real_window, bind = launcher._window, socket.socket.bind

        def counted(sock, address):
            self.assertEqual(address[0], "127.0.0.1")
            binds.append(address)
            return bind(sock, address)

        def capture(root, port, **opts):
            app = real_window(root, port, **opts)
            def test():
                def wait(pred):
                    deadline = time.monotonic() + 6
                    while not pred():
                        self.assertLess(time.monotonic(), deadline, "ordinary GUI did not reach the expected state")
                        root.update()
                        time.sleep(.01)
                try:
                    wait(lambda: root.winfo_viewable() and bool(app.snapshot) and len(app.thread_rows) == len(ids))
                    self.assertEqual(app.mobile_button.cget("text"), "手机续聊设置检查")
                    self.assertFalse(hasattr(app, "_owned_window_identity"))
                    self.assertIsNone(app._outbound_ui)
                    exercise(app, ids, db, wait)
                    windows.append(True)
                except BaseException as exc:
                    failures.append(exc)
                finally:
                    root.quit()
            root.after(10, test)
            return app

        with patch.object(launcher, "_window", capture), patch.object(socket.socket, "bind", counted), \
                patch("tkinter.filedialog.askopenfilename", side_effect=AssertionError("unexpected picker")) as pick, \
                patch.object(dialog, "check_desktop_phone_setup", side_effect=AssertionError("unexpected TLS")) as tls, \
                patch("mobile_pairing_owner.OwnerMobilePairing.new_invitation", side_effect=AssertionError("no invite")) as invite:
            code = launcher.main(["--db", str(db), "--port", "0"])
            if failures:
                raise failures[0]
            self.assertEqual(code, 0)
            for spy in (pick, tls, invite):
                spy.assert_not_called()
        self.assertEqual(windows, [True])
        self.assertEqual(binds, [("127.0.0.1", 0)], "only the pre-existing ordinary service may listen")
        self.assertEqual(list(root_dir.glob(".dot-mobile-*")), [])

    def test_no_thread_no_workspace_read_or_pairing(self):
        def check(app, ids, db, wait):
            with patch.object(dialog, "check_desktop_phone_readiness") as checked:
                app.mobile_button.invoke()
                sheet = app.root.children["phone_prerequisites"]
                self.assertIn("仅限这台电脑", sheet.children["summary"].cget("text"))
                self.assertIn("＋ 新会话", sheet.children["instructions"].cget("text"))
                self.assertIsNone(app._readiness_dialog)
                sheet.children["done"].invoke()
                checked.assert_not_called()
        self.launch(False, check)

    def test_ordinary_button_checks_exact_live_store_and_same_title_reselection_retires_receipt(self):
        def check(app, ids, db, wait):
            app.activate(ids[0])
            with patch.object(dialog, "check_desktop_phone_readiness", wraps=setup.check_desktop_phone_readiness) as checked:
                app.mobile_button.invoke()
                panel = app._readiness_dialog
                app.mobile_button.invoke()
                self.assertIs(app._readiness_dialog, panel)
                self.assertFalse(panel._advanced_toggle.winfo_manager())
                checked.assert_not_called()
                panel._readiness.invoke()
                wait(lambda: panel.preview.checklist is not None)
                self.assertIn("已核对选中的会话", panel._detail.get())
                self.assertIn("手机连接：未启用", panel._detail.get())
                self.assertNotIn("Windows", panel._detail.get())
                self.assertNotIn(ids[0], panel._detail.get())
                self.assertNotIn(str(db), panel._detail.get())
                self.assertEqual(checked.call_args.kwargs["confirmed_thread_id"], ids[0])
                app.activate(ids[1])
                app.activate(ids[0])
                self.assertTrue(panel.preview.stale)
                self.assertIsNone(panel.preview.copyable_checklist())
                self.assertTrue(panel._readiness.instate(["disabled"]))
                panel.close()
        self.launch(True, check)

    def test_unproved_private_file_and_changed_identity_never_reach_conversation_read(self):
        def check(app, ids, db, wait):
            app.activate(ids[0])
            app.mobile_button.invoke()
            panel = app._readiness_dialog
            with patch.object(setup, "_current_thread_exists") as selected:
                db.chmod(0o644)
                try:
                    panel._readiness.invoke()
                    wait(lambda: panel.preview.checklist is not None)
                    self.assertIn("未检查会话", panel._detail.get())
                finally:
                    db.chmod(0o600)
                parked = db.with_name("keep-original")
                db.rename(parked)
                try:
                    db.touch(mode=0o600)
                    panel._readiness.invoke()
                    wait(lambda: panel.preview.checklist is not None)
                    self.assertIn("未检查会话", panel._detail.get())
                finally:
                    os.replace(parked, db)
                selected.assert_not_called()
            panel.close()
        self.launch(True, check)

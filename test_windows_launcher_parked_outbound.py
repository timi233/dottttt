"""Actual Windows launcher source and Tk; transport/model egress is scripted.

No production TLS/phone endpoints, keys, external inference, or packaged
Windows executable. On Windows only the disposable paths need real NTFS ACLs.
"""
from contextlib import closing
from dataclasses import replace
import errno
from hashlib import sha256
import os
from pathlib import Path
import socket
import ssl
from subprocess import run
from tempfile import TemporaryDirectory
from time import monotonic
import traceback
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, PropertyMock, patch
from uuid import uuid4
from weakref import ref

from assistant_store import AssistantStore
from mobile_loopback_text_provider import LoopbackMobileTextProvider
from mobile_outbound_https import LoopbackDesktopHTTPS, open_loopback_desktop_https
from mobile_outbound_identity import AuthenticatedChannel, OutboundIdentityPin, bind_outbound_identity
from mobile_outbound_owner import DesktopOutboundPeer
from mobile_outbound_runtime import DesktopOutboundLaunch, select_local_outbound_workspace
from server import Handler, ThreadingHTTPServer
from test_mobile_outbound_runtime import request
import windows_launcher as launcher


class WindowsParkedOutboundTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory(prefix="dot-parked-synthetic-"))).resolve()
        private = root / "workspace"
        private.mkdir(mode=0o700)
        self.db = private / "test.sqlite"

        if os.name == "nt":
            from mobile_windows_private_acl import _Native
            sid = "*" + _Native().user_sid()
            icacls = Path(os.environ["SystemRoot"]) / "System32" / "icacls.exe"

            def acl(path, *args):
                self.assertTrue(path.is_relative_to(root) and path != root)
                done = run([str(icacls), str(path), *args], capture_output=True, timeout=10)
                self.assertEqual(done.returncode, 0, "disposable Windows ACL setup failed")

            acl(private, "/setowner", sid)
            acl(private, "/grant:r", sid + ":(OI)(CI)F")
            acl(private, "/inheritance:r")
        with closing(AssistantStore(self.db)) as store:
            self.thread = store.new_thread("唯一核对的本机合成会话")["id"]
            self.other = store.new_thread("其他会话")["id"]
        if os.name == "nt":
            acl(self.db, "/setowner", sid)
        else:
            self.db.chmod(0o600)

        peer = DesktopOutboundPeer("fixture", "desktop", "phone", "session")
        origin, der = "https://isolated.invalid", b"synthetic certificate bytes, never used as TLS"
        pin = OutboundIdentityPin(peer, "workspace", origin, sha256(der).hexdigest(), port=8443)
        self.channel = AuthenticatedChannel(replace(peer), "workspace", origin, monotonic() + 90, der, port=8443)
        self.identity = bind_outbound_identity(enabled=True, expected=pin, channel=self.channel)
        self.addCleanup(self.identity.revoke)
        # Use the real identity/transport objects. Never load or dial TLS
        # assets for these Windows source/GUI tests.
        with (patch.object(ssl.SSLContext, "load_verify_locations"), patch.object(ssl.SSLContext, "load_cert_chain")):
            self.transport = open_loopback_desktop_https(
                enabled=True, identity=self.identity, channel=self.channel, port=8443,
                ca_pem="test-only", certfile="test-only", keyfile="test-only",
                verify_delivery=lambda *_: False)
        self.config = DesktopOutboundLaunch("workspace", self.identity.peer, self.transport.endpoint,
                                            self.transport, "synthetic", 18143)
        self.launch = self.select(self.thread)
        self.routes, self.backend = [], None

        def poll(_, route):
            self.routes.append(route)
            return None

        self.enterContext(patch.object(LoopbackDesktopHTTPS, "poll_verified", autospec=True, side_effect=poll))
        self.publish = self.enterContext(patch.object(LoopbackDesktopHTTPS, "publish", autospec=True))
        self.model = self.enterContext(patch.object(LoopbackMobileTextProvider, "_request", autospec=True,
                                                    side_effect=AssertionError("unexpected model request")))

    def select(self, thread):
        return select_local_outbound_workspace(enabled=True, launch=self.config, db=self.db,
                                               thread_id=thread, confirmed_thread_id=thread)

    def start(self, launch=None, *, state_change=None):
        start = launcher.Backend.start

        def capture(backend):
            self.backend = backend
            port = start(backend)
            if state_change is not None:
                state_change(backend)
            return port

        with patch.object(launcher.Backend, "start", capture):
            launcher.run_trusted_outbound_desktop(self.db, desktop_outbound=launch or self.launch, port=0)

    def assert_released(self):
        self.assertIsNotNone(self.backend)
        self.assertFalse(self.backend._thread.is_alive())
        self.assertEqual(self.backend._server.socket.fileno(), -1)
        self.assertTrue(self.channel._life.retired.is_set())
        with closing(AssistantStore(self.db)) as store:
            self.assertEqual(store.history(self.thread), [])
        self.model.assert_not_called()
        self.publish.assert_not_called()

    def need_display(self):
        try:
            import tkinter as tk
        except ImportError:
            self.skipTest("Tk is unavailable")
        try:
            test = tk.Tk()
        except tk.TclError:
            self.skipTest("real Tk display is unavailable")
        test.destroy()
        return tk

    def test_unpinned_or_callback_cannot_start_backend(self):
        callback = Mock()
        with patch.object(launcher, "Backend") as backend:
            for wrong in (self.config, replace(self.launch, on_owner_ready=callback),
                          replace(self.launch, transport=object())):
                with self.assertRaisesRegex(ValueError, "经过核对"):
                    self.start(wrong)
            backend.assert_not_called()
        callback.assert_not_called()
        self.assertEqual(self.routes, [])
        self.model.assert_not_called()

    def test_identity_loss_before_native_open_never_opens_normal_window(self):
        with patch.object(launcher, "run_gui") as gui:
            with self.assertRaisesRegex(ValueError, "未打开续聊窗口"):
                self.start(state_change=lambda _: self.channel.disconnect())
        gui.assert_not_called()
        self.assert_released()
        self.assertEqual(self.routes, [])

    def test_missing_selected_thread_never_opens_normal_window(self):
        with patch.object(launcher, "run_gui") as gui:
            with self.assertRaisesRegex(ValueError, "无法核对已选会话"):
                self.start(self.select(uuid4().hex))
        gui.assert_not_called()
        self.assert_released()
        self.assertEqual(self.routes, [])

    def test_missing_owner_never_opens_normal_window(self):
        with (patch.object(launcher, "run_gui") as gui,
              patch.object(launcher.Backend, "desktop_outbound_owner", new_callable=PropertyMock, return_value=None)):
            with self.assertRaisesRegex(ValueError, "无法核对已选会话"):
                self.start()
        gui.assert_not_called()
        self.assert_released()
        self.assertEqual(self.routes, [])

    def test_display_creation_failure_releases_only_actual_backend(self):
        import tkinter as tk
        with closing(socket.socket()) as independent:
            independent.bind(("127.0.0.1", 0))
            independent.listen()
            with patch.object(tk, "Tk", side_effect=tk.TclError("synthetic display unavailable")):
                with self.assertRaisesRegex(tk.TclError, "synthetic display unavailable"):
                    self.start()
            # Actual acceptance, portable to Darwin where querying
            # SO_ACCEPTCONN itself isn't supported.
            independent.settimeout(3)
            with closing(socket.create_connection(independent.getsockname(), timeout=3)):
                accepted, address = independent.accept()
                with closing(accepted):
                    self.assertEqual(address[0], "127.0.0.1")
        self.assert_released()
        self.assertEqual(self.routes, [])

    def test_darwin_kernel_option_unavailable_reaches_actual_desktop_entry(self):
        import tkinter as tk
        query = socket.socket.getsockopt
        option = getattr(socket, "SO_ACCEPTCONN", 2)

        def no_darwin_option(sock, level, name, *args):
            server = getattr(self.backend, "_server", None)
            if (sock is getattr(server, "socket", None)
                    and (level, name) == (socket.SOL_SOCKET, option)):
                raise OSError(errno.ENOPROTOOPT, "synthetic Darwin unsupported option")
            return query(sock, level, name, *args)

        with (patch.object(launcher, "sys", SimpleNamespace(platform="darwin"), create=True),
              patch.object(socket, "SO_ACCEPTCONN", option, create=True),
              patch.object(socket.socket, "getsockopt", no_darwin_option),
              patch.object(tk, "Tk", side_effect=tk.TclError("actual entry passed listener proof"))):
            with self.assertRaisesRegex(tk.TclError, "actual entry passed listener proof"):
                self.start()
        self.assert_released()
        self.assertEqual(self.routes, [])

    def test_scope_ends_during_native_display_start_and_cleans_owned_root(self):
        tk = self.need_display()
        real = tk.Tk

        def expire():
            root = real()
            self.channel.disconnect()
            return root

        with patch.object(tk, "Tk", expire), patch.object(launcher, "run_gui") as gui:
            with self.assertRaisesRegex(ValueError, "核对已失效"):
                self.start()
        gui.assert_not_called()
        self.assertIsNone(tk._default_root)
        self.assert_released()
        self.assertEqual(self.routes, [])

    def test_widget_build_failure_clears_native_timers_and_releases_service(self):
        tk = self.need_display()
        observed, old_timer = [], []

        def fail(root, *args, **kwargs):
            observed.append(root)
            old_timer.append(root.after(60000, lambda: None))
            raise RuntimeError("synthetic incomplete native widget")

        with patch.object(launcher, "InstalledWindow", fail):
            with self.assertRaisesRegex(RuntimeError, "synthetic incomplete native widget"):
                self.start()
        self.assertEqual(len(observed), 1)
        self.assertIsNone(tk._default_root)
        self.assertNotIn(old_timer[0], observed[0].tk.splitlist(observed[0].tk.call("after", "info")))
        observed.clear()
        self.assert_released()
        self.assertEqual(self.routes, [])

    def test_native_park_decline_approve_hide_return_cannot_resume(self):
        tk = self.need_display()
        build = launcher.InstalledWindow
        limit = monotonic() + 12
        errors, outcome = [], []

        def descendants(node):
            for child in node.winfo_children():
                yield child
                yield from descendants(child)

        def attach(root, *args, **kwargs):
            app = build(root, *args, **kwargs)
            owner = self.backend.desktop_outbound_owner
            port = self.backend._server.server_port
            self.assertEqual(self.backend._server.socket.getsockname(), ("127.0.0.1", port))
            control = next(node for node in root.winfo_children()
                           if isinstance(node, tk.Toplevel) and node.title() == launcher.CONTROL_TITLE)
            def return_to_assistant():
                next(node for node in descendants(control)
                     if isinstance(node, app.ttk.Button) and node.cget("text") == "返回助手").invoke()

            def status_texts():
                return [node.cget("text") for node in descendants(control) if isinstance(node, app.ttk.Label)]

            def driver(stage, review=None):
                try:
                    self.assertLess(monotonic(), limit, f"native stage did not finish: {stage}")
                    if stage == "wait_view":
                        if not app.thread_rows or not root.winfo_viewable():
                            root.after(20, driver_ref(), stage)
                            return
                        self.assertIsNone(owner._selection)
                        self.assertFalse(owner._approved)
                        self.assertEqual(request(port, "/api/desktop-outbound/approve", {"confirmed": True})[0], 404)
                        app.activate(self.other)
                        app.mobile_button.invoke()
                        self.assertIsNone(app._outbound_ui.dialog)
                        app.activate(self.thread)
                        app.mobile_button.invoke()
                        panel = app._outbound_ui.dialog
                        self.assertEqual(owner.state(panel._review), "pending")
                        root.after(400, driver_ref(), "parked")
                    elif stage == "parked":
                        self.assertEqual(self.routes, [])
                        self.model.assert_not_called()
                        panel = app._outbound_ui.dialog
                        pending = panel._review
                        panel._decline.invoke()
                        self.assertEqual(owner.state(pending), "ended")
                        root.tk.call(root.protocol("WM_DELETE_WINDOW"))
                        self.assertIn(launcher._OUTBOUND_PARKED, status_texts())
                        return_to_assistant()
                        root.after(30, driver_ref(), "approve")
                    elif stage == "approve":
                        app.mobile_button.invoke()
                        panel = app._outbound_ui.dialog
                        review = panel._review
                        self.assertIsNotNone(review)
                        self.assertEqual(self.routes, [])
                        self.assertEqual(panel._approve.cget("text"), "允许本次续聊")
                        panel._approve.invoke()
                        root.after(20, driver_ref(), "hide", review)
                    elif stage == "hide":
                        if not self.routes:
                            root.after(20, driver_ref(), stage, review)
                            return
                        self.assertEqual(owner.state(review), "active")
                        self.assertTrue(all(route.thread_id == self.thread for route in self.routes))
                        root.tk.call(root.protocol("WM_DELETE_WINDOW"))
                        self.assertIn(launcher._OUTBOUND_ENDED, status_texts())
                        self.assertEqual(root.state(), "withdrawn")
                        self.assertEqual(owner.state(review), "ended")
                        self.assertTrue(owner._stopped.is_set())
                        count = len(self.routes)
                        return_to_assistant()
                        self.assertTrue(app.mobile_button.instate(["disabled"]))
                        self.assertEqual(app.mobile_button.cget("text"), "手机续聊（本次已结束）")
                        app.mobile_button.invoke()
                        self.assertFalse(owner.approve(review, confirmed=True))
                        self.assertIsNone(owner.prepare_review(self.thread))
                        self.assertIsNone(app._outbound_ui.dialog)
                        self.assertEqual(request(port, "/api/assistant")[0], 200)  # Ordinary Backend still serving.
                        root.after(400, driver_ref(), "finish", count)
                    else:
                        self.assertEqual(len(self.routes), review)
                        self.assertEqual(self.backend._server.socket.getsockname(), ("127.0.0.1", port))
                        outcome.append(True)
                        root.tk.call(control.protocol("WM_DELETE_WINDOW"))
                except Exception:
                    errors.append(traceback.format_exc())
                    root.quit()

            driver_ref = ref(driver)  # No self-cycle retaining Tcl objects.
            root.after(10, driver, "wait_view")
            root.after(int(max(1, limit - monotonic()) * 1000) + 1000, root.quit)
            return app

        with patch.object(launcher, "InstalledWindow", attach):
            self.start()
        if errors:
            self.fail(errors[0])
        self.assertEqual(outcome, [True])
        self.assertIsNone(tk._default_root)
        self.assert_released()


class OwnedListeningSocketTests(unittest.TestCase):
    def test_kernel_option_is_boolean_and_only_darwin_unsupported_has_exact_fallback(self):
        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as owned:
            self.assertTrue(launcher._owns_listening_loopback(owned, owned.server_port))
            original = socket.socket.getsockopt
            option = getattr(socket, "SO_ACCEPTCONN", 2)

            def only_listener(result):
                def query(sock, level, name, *args):
                    if sock is owned.socket and (level, name) == (socket.SOL_SOCKET, option):
                        if isinstance(result, OSError):
                            raise result
                        return result
                    return original(sock, level, name, *args)
                return query

            for platform in ("darwin", "linux", "win32"):
                with (patch.object(launcher, "sys", SimpleNamespace(platform=platform)),
                      patch.object(socket, "SO_ACCEPTCONN", option, create=True)):
                    for result in (0, 2, OSError(errno.ENOPROTOOPT, "unsupported"),
                                   OSError(errno.EBADF, "closed descriptor")):
                        with self.subTest(platform=platform, result=result), patch.object(
                                socket.socket, "getsockopt", only_listener(result)):
                            if isinstance(result, OSError) and (platform != "darwin" or result.errno != errno.ENOPROTOOPT):
                                with self.assertRaises(OSError):
                                    launcher._owns_listening_loopback(owned, owned.server_port)
                            else:
                                self.assertIs(launcher._owns_listening_loopback(owned, owned.server_port),
                                              result != 0)

    def test_absent_darwin_option_never_adopts_dormant_replaced_or_closed_socket(self):
        with (ThreadingHTTPServer(("127.0.0.1", 0), Handler, bind_and_activate=False) as dormant,
              ThreadingHTTPServer(("127.0.0.1", 0), Handler) as owned,
              ThreadingHTTPServer(("127.0.0.1", 0), Handler) as foreign,
              patch.object(launcher, "sys", SimpleNamespace(platform="darwin")),
              patch.object(socket, "SO_ACCEPTCONN", None, create=True)):
            dormant.server_bind()
            self.assertFalse(launcher._owns_listening_loopback(dormant, dormant.server_port))
            self.assertTrue(launcher._owns_listening_loopback(owned, owned.server_port))
            with patch.object(owned, "socket", foreign.socket):
                self.assertFalse(launcher._owns_listening_loopback(owned, foreign.server_port))
            owned.server_close()
            with self.assertRaises(OSError):
                launcher._owns_listening_loopback(owned, owned.server_port)


if __name__ == "__main__":
    unittest.main()

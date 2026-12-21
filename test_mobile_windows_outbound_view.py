"""Offline borrowed-Backend contract; real Tk controls when a display exists.

The Backend binding snapshot and peer identity use disposable store data;
listener readiness and certificate provisioning are test stand-ins, so there
is no new socket, TLS certificate, target Windows or coordinator in this test.
"""
from contextlib import closing
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
import socket
import ssl
from tempfile import TemporaryDirectory
from time import monotonic
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
from weakref import ref

from assistant_store import AssistantStore
import mobile_outbound_workspace as workspace
from mobile_loopback_text_provider import LoopbackMobileTextProvider
from mobile_outbound_https import LoopbackDesktopHTTPS, open_loopback_desktop_https
from mobile_outbound_identity import AuthenticatedChannel, OutboundIdentityPin, bind_outbound_identity
from mobile_outbound_owner import DesktopOutboundPeer
from mobile_outbound_runtime import DesktopOutboundLaunch, DesktopOutboundRuntime, select_local_outbound_workspace
import mobile_windows_outbound_view as view
from server import ThreadingHTTPServer, Workbench
import windows_launcher as launcher


class WindowsBorrowedOutboundView(TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory(prefix="dot-view-contract-"))).resolve()
        self.db = root / "workspace.sqlite"
        self.store = self.enterContext(closing(AssistantStore(self.db)))
        self.selected = self.store.new_thread("指定的测试合成会话")
        self.other = self.store.new_thread("不应授权的测试合成会话")
        # This contract is independent of a runner's actual NTFS ACLs and
        # temp directory ownership. Keep real disposable file identities.
        def synthetic_private_file(db):
            self.assertEqual(Path(db), self.db)
            inode = self.db.stat()
            folder = self.db.parent.stat()
            return self.db, (inode.st_dev, inode.st_ino), (folder.st_dev, folder.st_ino)
        self.enterContext(patch.object(workspace, "_private_file", synthetic_private_file))
        self.enterContext(patch("mobile_outbound_runtime._private_file", synthetic_private_file))
        self.work = self.enterContext(closing(Workbench(self.db)))
        peer = DesktopOutboundPeer("fixture", "desk", "phone", "session")
        host, marker = "https://borrowed.invalid", b"synthetic-not-a-certificate"
        pin = OutboundIdentityPin(peer, "workspace", host, sha256(marker).hexdigest(), port=8443)
        self.channel = AuthenticatedChannel(replace(peer), "workspace", host, monotonic() + 90, marker, port=8443)
        identity = bind_outbound_identity(enabled=True, expected=pin, channel=self.channel)
        self.addCleanup(identity.revoke)
        with patch.object(ssl.SSLContext, "load_verify_locations"), patch.object(ssl.SSLContext, "load_cert_chain"):
            transport = open_loopback_desktop_https(
                enabled=True, identity=identity, channel=self.channel, port=8443,
                ca_pem="unused", certfile="unused", keyfile="unused", verify_delivery=lambda *_: False)
        self.transport = transport
        self.launch = select_local_outbound_workspace(
            enabled=True, launch=DesktopOutboundLaunch("workspace", identity.peer, transport.endpoint,
                 transport, "fixture", 18225), db=self.db, thread_id=self.selected["id"],
            confirmed_thread_id=self.selected["id"])
        self.port = 18765
        self.runtime = DesktopOutboundRuntime(self.launch, assistant=self.store, workbench=self.work,
            local_model=LoopbackMobileTextProvider("fixture", 18225, enabled=True), desktop_port=self.port)
        self.addCleanup(self.runtime.close)
        # Use the exact product holder classes without starting or listening.
        self.backend = launcher.Backend(self.db, self.port, desktop_outbound=self.launch)
        self.backend._thread = SimpleNamespace(is_alive=lambda: True)
        self.server = object.__new__(ThreadingHTTPServer)
        self.server.server_address, self.server.server_port = ("127.0.0.1", self.port), self.port
        self.server.workbench = self.work
        self.server.assistant = SimpleNamespace(store=self.store, model=None)
        self.server.desktop_outbound_owner = self.runtime
        self.backend._server = self.server
        self.enterContext(patch.object(view, "_windows_host", return_value=True))
        self.enterContext(patch.object(launcher, "_owns_listening_loopback",
            side_effect=lambda server, port: server is self.server and port == self.port))
        for obj, attr in ((socket, "socket"), (socket, "getaddrinfo"), (ssl.SSLContext, "load_cert_chain"),
                          (ssl.SSLContext, "load_verify_locations"), (launcher.Backend, "start"),
                          (launcher.Backend, "close"), (LoopbackMobileTextProvider, "_request")):
            self.enterContext(patch.object(obj, attr, side_effect=AssertionError("unexpected independent effect")))

    def open(self, **changes):
        return view.run_existing_windows_outbound_view(**(dict(enabled=True, confirmed=True,
            backend=self.backend, confirmed_thread_id=self.selected["id"]) | changes))

    def assert_service_survives(self):
        self.assertIs(self.backend._server, self.server)
        self.assertFalse(self.work.stop.is_set())
        self.assertTrue(self.backend._thread.is_alive())
        self.assertEqual(self.store.history(self.selected["id"]), [])
        self.assertEqual(self.store.history(self.other["id"]), [])

    def test_default_wrong_thread_ordinary_or_unverified_backend_do_not_open(self):
        with patch("tkinter.Tk", side_effect=AssertionError("no unauthorized view")) as root:
            for wrong in (
                {"enabled": False}, {"enabled": 1}, {"confirmed": False}, {"confirmed": 1},
                {"backend": None}, {"backend": object()}, {"confirmed_thread_id": self.other["id"]},
            ):
                self.assertIsNone(self.open(**wrong))
            with patch.object(self.backend, "_desktop_outbound", None):
                self.assertIsNone(self.open())
            with patch.object(self.server, "server_address", ("0.0.0.0", self.port)):
                self.assertIsNone(self.open())
            with patch.object(view, "_windows_host", return_value=False):
                self.assertIsNone(self.open())
            root.assert_not_called()
        self.assertTrue(self.runtime.owns_local_view(self.port))
        self.assertFalse(self.channel._life.retired.is_set())
        self.assert_service_survives()

    def test_exact_backend_presents_a_single_existing_view_then_only_retires_scope(self):
        root = Mock()
        root.winfo_exists.return_value = False

        def gui(root, api, *, desktop_outbound_owner):
            self.assertEqual(api.port, self.port)
            self.assertIs(desktop_outbound_owner, self.runtime)
            self.assertIsNone(self.open(), "nested UI must not open a duplicate")
            self.assertIsNone(self.runtime._selection, "opening a window cannot preapprove")
            return Mock()

        with patch("tkinter.Tk", return_value=root) as build, patch.object(launcher, "InstalledWindow", side_effect=gui):
            self.assertEqual(self.open(), "closed")
            self.assertIsNone(self.open())
            build.assert_called_once_with()
        self.assertFalse(self.runtime.owns_local_view(self.port))
        self.assertTrue(self.channel._life.retired.is_set())
        self.assert_service_survives()

    def test_expiry_during_native_view_open_retains_borrowed_backend(self):
        root = Mock()
        root.winfo_exists.return_value = True

        def expire():
            self.channel.disconnect()
            return root

        with patch("tkinter.Tk", side_effect=expire), patch.object(launcher, "InstalledWindow") as gui,              patch.object(launcher, "_clear_owned_timers") as clear:
            self.assertIsNone(self.open())
            gui.assert_not_called()
            clear.assert_called_once_with(root)
            root.destroy.assert_called_once_with()
        self.assertTrue(self.channel._life.retired.is_set())
        self.assert_service_survives()

    def test_window_construction_failure_only_closes_the_owned_view(self):
        root = Mock()
        root.winfo_exists.return_value = True
        with patch("tkinter.Tk", return_value=root), patch.object(launcher, "InstalledWindow",
                 side_effect=RuntimeError("synthetic widget failure")), \
             patch.object(launcher, "_clear_owned_timers") as clear:
            with self.assertRaisesRegex(RuntimeError, "synthetic widget failure"):
                self.open()
            clear.assert_called_once_with(root)
            root.destroy.assert_called_once_with()
        self.assertTrue(self.channel._life.retired.is_set())
        self.assert_service_survives()

    def test_real_tk_explicit_review_and_revoke_on_existing_backend(self):
        import tkinter as tk
        try:
            dummy = tk.Tk()
        except tk.TclError:
            self.skipTest("native display unavailable")
        dummy.destroy()
        actual_init = launcher.InstalledWindow.__init__
        steps, faults, native_parents = [], [], []

        def status(_api, path, data=None):
            self.assertIsNone(data)
            if path == "/api/assistant":
                return {"threads": [self.other, self.selected], "model_enabled": False}
            return {"messages": [], "links": [], "turns": [], "proposals": []}

        def init(app, root, api, **kwargs):
            actual_init(app, root, api, **kwargs)
            native_parents.append(ref(root))
            deadline = monotonic() + 6

            # Hand the retry to Tk, not to an owning self-referential closure.
            def exercise(retry):
                try:
                    self.assertLess(monotonic(), deadline)
                    if not root.winfo_viewable() or len(app.thread_rows) != 2 or not app.chat_id:
                        root.after(25, retry, retry)
                        return
                    self.assertIsNone(self.runtime._selection)
                    self.assertFalse(any(isinstance(widget, tk.Toplevel) for widget in root.winfo_children()))
                    app.activate(self.other["id"])
                    app.mobile_button.invoke()
                    self.assertIsNone(app._outbound_ui.dialog)
                    app.activate(self.selected["id"])
                    app.mobile_button.invoke()
                    dialog = app._outbound_ui.dialog
                    self.assertIsNotNone(dialog)
                    self.assertEqual(self.runtime.state(dialog._review), "pending")
                    self.assertFalse(self.runtime._approved)
                    steps.append("exact native pending")
                    dialog._approve.invoke()
                    self.assertEqual(self.runtime.state(dialog._review), "active")
                    steps.append("explicit native scope")
                    dialog._revoke_button.invoke()
                    self.assertFalse(self.runtime.owns_local_view(self.port))
                    steps.append("native revoke")
                except Exception as exc:
                    faults.append(type(exc).__name__)
                root.quit()

            root.after(25, exercise, exercise)

        with patch.object(launcher.InstalledWindow, "__init__", init),              patch.object(launcher.AssistantAPI, "request", status),              patch.object(LoopbackDesktopHTTPS, "poll_verified", return_value=None),              patch.object(LoopbackDesktopHTTPS, "publish", side_effect=AssertionError("no publication")):
            self.assertEqual(self.open(), "closed")
        self.assertEqual(faults, [])
        self.assertEqual(steps, ["exact native pending", "explicit native scope", "native revoke"])
        (native_parent,) = native_parents
        self.assertIsNone(native_parent(), "borrowed-view fixture retained its destroyed Tk parent")
        self.assertTrue(self.channel._life.retired.is_set())
        self.assert_service_survives()

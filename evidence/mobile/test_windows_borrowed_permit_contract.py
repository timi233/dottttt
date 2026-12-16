"""Offline composition of a borrowed native window and the portable permit.

Actual Tk Windows launcher widgets and real native authorization objects are
used. The existing backend, certificate trust inputs and idle poll response
are synthetic seams. No socket, certificate, mailbox, model or device is
started or validated. In CI run on native Tk; private X11 can test the wiring.
"""
import ssl
from threading import Event
from time import monotonic
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from mobile_desktop_operation_permit import DesktopOperationPermit, open_native_desktop_operation_control
from mobile_outbound_https import LoopbackDesktopHTTPS, _scope, open_loopback_desktop_https
import test_mobile_windows_outbound_view as borrowed
import windows_launcher as launcher


class BorrowedNativePermit(TestCase):
    open = borrowed.WindowsBorrowedOutboundView.open
    assert_service_survives = borrowed.WindowsBorrowedOutboundView.assert_service_survives

    def setUp(self):
        def create_portable(*, identity, channel, port, **_ignored):
            peer = identity.peer
            scope = dict(deployment=peer.deployment, desktop=peer.desktop, device=peer.device,
                         session=peer.session, workspace=identity.workspace, thread_id=self.selected["id"])
            self.control = open_native_desktop_operation_control(
                enabled=True, confirmed=True, scope=scope, origin=f"{identity.coordinator}:{port}",
                expires=monotonic() + 75)
            self.assertIsNotNone(self.control)
            seen = set()
            # Assembly-only fixture of dedicated trust metadata, never bytes
            # accepted through TLS and never files. The test denies sockets
            # and credential loading once the real adapter is constructed.
            with patch.object(ssl.SSLContext, "load_verify_locations", lambda ctx, **_: seen.add(ctx)), \
                 patch.object(ssl.SSLContext, "cert_store_stats", lambda ctx: {"x509": int(ctx in seen)}), \
                 patch.object(ssl.SSLContext, "get_ca_certs", lambda *_a, **_k: [b"Synthetic spec only"]):
                return open_loopback_desktop_https(
                    enabled=True, identity=identity, channel=channel, port=port, ca_pem="unused",
                    certfile="unused", keyfile="unused", operation_control=self.control)

        with patch.object(borrowed, "open_loopback_desktop_https", side_effect=create_portable):
            borrowed.WindowsBorrowedOutboundView.setUp(self)

    def drive(self, *, via_button):
        import tkinter as tk
        try:
            preflight = tk.Tk()
        except tk.TclError:
            self.skipTest("native Tk display unavailable")
        preflight.destroy()
        actual_init = launcher.InstalledWindow.__init__
        at_poll, resume, poll_finished = Event(), Event(), Event()
        operations, faults, routes, retained = [], [], [], []
        exact_id, synthetic_text = str(uuid4()), "Synthetic current-only portable task"

        def no_wire(transport, route, action, fields, end, *args, **kwargs):
            self.assertIs(transport, self.transport)
            self.assertEqual(action, "poll")
            self.assertEqual(fields, {"scope": _scope(route)})
            self.assertEqual(route.thread_id, self.selected["id"])
            self.assertIs(route, self.control._route)
            routes.append(route)
            at_poll.set()  # Real native adapter bound & entered worker; no network.
            try:
                self.assertTrue(resume.wait(5))
                return {"scope": _scope(route), "state": "idle"}
            finally:
                poll_finished.set()

        def projection(_api, path, data=None):
            self.assertIsNone(data)
            if path == "/api/assistant":
                return {"threads": [self.other, self.selected], "model_enabled": False}
            return {"messages": [], "links": [], "turns": [], "proposals": []}

        def attach_real_widgets(app, root, api, **kwargs):
            actual_init(app, root, api, **kwargs)
            started = monotonic()
            panel_box = []

            def exercise():
                try:
                    self.assertLess(monotonic() - started, 5)
                    if not root.winfo_viewable() or len(app.thread_rows) != 2:
                        root.after(25, exercise)
                        return
                    if not panel_box:
                        self.assertIsNone(self.control.prepare_review(operation_id=exact_id, prompt=synthetic_text))
                        app.activate(self.selected["id"])
                        app.mobile_button.invoke()
                        panel = app._outbound_ui.dialog
                        self.assertIsNotNone(panel)
                        self.assertEqual(self.runtime.state(panel._review), "pending")
                        panel_box.append(panel)
                        panel._approve.invoke()
                    if not at_poll.is_set():
                        root.after(25, exercise)
                        return
                    panel, = panel_box
                    route, = routes
                    separately_reviewed = self.control.prepare_review(operation_id=exact_id, prompt=synthetic_text)
                    self.assertIsNotNone(separately_reviewed)
                    self.assertEqual(separately_reviewed.scope, _scope(route))
                    self.assertIsNone(self.control.verify_delivery(route, exact_id, synthetic_text))
                    grant = self.control.confirm(separately_reviewed, confirmed=True,
                                                 allow_send=True, allow_original_reply=True)
                    self.assertIsNotNone(grant)
                    permit = self.control.verify_delivery(route, exact_id, synthetic_text)
                    self.assertIs(type(permit), DesktopOperationPermit)
                    self.assertIsNone(self.control.verify_delivery(route, exact_id, synthetic_text + " different"))
                    with permit.model_egress(synthetic_text) as model_handoff:
                        self.assertTrue(model_handoff)
                    with permit.egress(route, self.transport.endpoint) as original_handoff:
                        self.assertTrue(original_handoff)
                    retained.extend((route, grant, permit))
                    operations.append("independent exact native permit")
                    if via_button:
                        panel._revoke_button.invoke()
                        # The actual idle poll is still held. Hence this
                        # cutoff cannot be an incidental worker/transport exit.
                        self.assertFalse(poll_finished.is_set())
                        self.assertTrue(self.control._stopped.is_set())
                        self.assertTrue(permit._stopped.is_set())
                        self.assert_cutoff(route, permit, exact_id, synthetic_text)
                        self.assert_service_survives()
                        operations.append("explicit UI revoke before worker exit")
                        root.quit()
                    else:
                        root.tk.call(root.protocol("WM_DELETE_WINDOW"))
                except Exception as exc:
                    faults.append(type(exc).__name__)
                    root.quit()

            root.after(25, exercise)

        with patch.object(launcher.InstalledWindow, "__init__", attach_real_widgets), \
             patch.object(launcher.AssistantAPI, "request", projection), \
             patch.object(LoopbackDesktopHTTPS, "_post", no_wire), \
             patch.object(LoopbackDesktopHTTPS, "publish", side_effect=AssertionError("publication not allowed")):
            try:
                self.assertEqual(self.open(), "closed")
                self.assertEqual(faults, [])
                self.assertFalse(poll_finished.is_set())
                route, grant, permit = retained
                self.assertFalse(grant.projection_current(permit._projection))
                self.assert_cutoff(route, permit, exact_id, synthetic_text)
                self.assert_service_survives()
            finally:
                resume.set()
                if at_poll.is_set():
                    self.assertTrue(poll_finished.wait(2))
        expected = ["independent exact native permit"]
        if via_button:
            expected.append("explicit UI revoke before worker exit")
        self.assertEqual(operations, expected)

    def assert_cutoff(self, route, permit, exact_id, text):
        self.assertIsNone(self.control.verify_delivery(route, exact_id, text))
        self.assertFalse(permit.live())
        with permit.model_egress(text) as local_model:
            self.assertFalse(local_model)
        with permit.egress(route, self.transport.endpoint) as original_reply:
            self.assertFalse(original_reply)

    def test_visible_native_revoke_blocks_both_granted_handoffs_before_worker_exits(self):
        self.drive(via_button=True)

    def test_borrowed_window_close_drains_exact_grant_and_keeps_backend(self):
        self.drive(via_button=False)

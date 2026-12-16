"""Actual Unix _OwnedService, existing desktop controls and enrolled BOOT mTLS."""
from contextlib import closing
import gc
import os
import sqlite3
from time import monotonic, sleep
import tkinter as tk
import unittest

from assistant_desktop import row_id
from mobile_native_enrolled_desktop import attach_enrolled_desktop_pilot, open_enrolled_desktop_pilot
from server import LoopbackPortUnavailable, serve
import test_mobile_enrolled_conversation_scope as enrolled
from unix_launcher import _OwnedService, _window


class EnrolledDesktopPilotDefaults(unittest.TestCase):
    def test_absent_opt_in_does_not_inspect_a_backend_or_construct_tk(self):
        for disabled in (False, None, 1, "true"):
            self.assertIsNone(open_enrolled_desktop_pilot(enabled=disabled, root=object(),
                                                          service=object(), owner=object()))


class EnrolledDesktopPilotNative(enrolled.EnrolledConversationKernel):
    def setUp(self):
        # Retire any detached Tcl widget cycles on the main thread after
        # the owned roots and service workers have been cleaned up.
        self.addCleanup(gc.collect)
        enrolled.fixture.RealEnrolledPairing.setUp(self)
        app_dir = self.sessions._path.parent.parent / "app"
        app_dir.mkdir(mode=0o700)
        self.app_path = app_dir / "owner.sqlite"
        os.close(os.open(self.app_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        self.service = _OwnedService(self.app_path, 0, serve, LoopbackPortUnavailable)
        self.service.worker.start()
        self.addCleanup(self.service.close)
        self.assertTrue(self.service.available.wait(8))
        self.assertFalse(self.service.finished.is_set())
        server = self.service.server
        self.assertIsNotNone(server)
        self.assistant, self.workbench = server.assistant.store, server.workbench
        self.selected = self.assistant.new_thread("Desktop named private conversation")
        self.other = self.assistant.new_thread("Another private conversation")
        self.original = self.assistant.append(self.selected["id"], "user", "Existing original text stays on the desktop.")
        self.start()  # Existing loopback-only enrolled fixture, not a pilot startup option.
        self.owner = self.open_scope()
        self.assertIsNotNone(self.owner)
        self.addCleanup(self.owner.close)

    def make_root(self):
        previous = tk._default_root
        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest("isolated Tk display unavailable")

        def verify_lifetime():
            self._destroy_owned_root(root)
            self.assertIs(tk._default_root, previous)

        self.addCleanup(verify_lifetime)
        root.update()
        root.focus_force()
        return root

    @staticmethod
    def _destroy_owned_root(root):
        if root._tclCommands is None:
            return  # The real root already processed its destroy event.
        try:
            owned = set(root._tclCommands)
            for timer in root.tk.splitlist(root.tk.call("after", "info")):
                script = root.tk.splitlist(root.tk.call("after", "info", timer))[0]
                if script in owned:
                    # Cancel only callbacks registered on this root, without
                    # deleting a Tcl command from any widget's registry.
                    root.tk.call("after", "cancel", timer)
        finally:
            # Child dialogs cancel and unregister their own commands in
            # their real destroy methods. Always destroy this exact root.
            root.destroy()

    def clean(self, root, app):
        try:
            if app is not None and root._tclCommands is not None:
                app.close_outbound_controls()
        finally:
            try:
                self._destroy_owned_root(root)
            finally:
                if app is not None:
                    app.release_native_view()

    def pump(self, root, predicate):
        deadline = monotonic() + 5
        while monotonic() < deadline:
            root.update()
            if predicate():
                return
            sleep(.015)
        self.fail("enrolled desktop pilot did not reach expected native state")

    def select_thread(self, app, thread_id):
        index = next(i for i, row in enumerate(app.thread_rows) if row_id(row) == thread_id)
        app.threads.selection_clear(0, tk.END)
        app.threads.selection_set(index)
        app.threads.event_generate("<<ListboxSelect>>")
        self.assertEqual(app.chat_id, thread_id)

    def test_enrolled_pairing_requires_this_exact_preflighted_listener_before_constructing_the_view(self):
        from mobile_pairing_owner import OwnerMobilePairing

        root = self.make_root()
        try:
            for invalid in (OwnerMobilePairing(), True, object()):
                with self.subTest(invalid=type(invalid)):
                    with self.assertRaisesRegex(ValueError, "已登记私有连接"):
                        open_enrolled_desktop_pilot(enabled=True, root=root, service=self.service,
                                                   owner=self.owner, pairing_listener=invalid)
                    self.assertEqual(root.winfo_children(), [])
            self.assertIsNone(self.owner.phone())
        finally:
            self.clean(root, None)

    def test_actual_app_button_opens_review_and_lifecycle_retires_only_the_exact_scope(self):
        root = self.make_root()
        app = None
        try:
            app = open_enrolled_desktop_pilot(enabled=True, root=root, service=self.service, owner=self.owner)
            controls = app._outbound_ui
            self.pump(root, lambda: len(app.thread_rows) == 2 and not app.active)
            thread, other = self.selected["id"], self.other["id"]
            self.select_thread(app, thread)
            self.assertEqual(self.durable_scope(), [])
            self.assertEqual(app.mobile_button.cget("text"), "共享手机连接状态…")
            app.mobile_button.invoke()  # Pairing has not been confirmed yet.
            self.assertIsNone(controls._review)
            self.assertIn("没有共享", app.status.get())
            cookie = self.confirm()
            self.assertEqual(self.boot(cookie), b"")  # Pairing alone is insufficient.

            def review():
                app.mobile_button.invoke()
                window = controls._review
                self.assertIsNotNone(window)
                self.assertEqual(window._thread_title.cget("text"), "当前会话：" + self.selected["title"])
                return window

            self.select_thread(app, thread)
            stale = review()
            self.select_thread(app, other)
            self.select_thread(app, thread)
            self.assertTrue(stale.closed)
            self.assertIsNone(self.owner._shown)
            self.assertEqual(self.boot(cookie), b"")
            self.assertTrue(app.mobile_button.instate(["!disabled"]))

            window = review()
            self.assertEqual(self.boot(cookie), b"")
            window._approve.invoke()
            grant = controls._grant
            self.assertIs(grant, self.owner._grant)
            self.assertIsNotNone(grant)
            self.status(cookie, grant)
            root.update()
            self.assertEqual(app.mobile_button.cget("text"), "连接状态已共享")
            self.assertTrue(controls._revoke_button.winfo_viewable())

            # Match an ordinary native Listbox switch before any timer runs.
            self.select_thread(app, other)
            self.assertIsNone(controls._grant)
            self.assertEqual(self.boot(cookie), b"")
            self.select_thread(app, thread)
            root.update()
            self.assertFalse(controls._revoke_button.winfo_ismapped())
            self.assertEqual(self.boot(cookie), b"")  # Not resumed on return.

            review()._approve.invoke()
            self.assertIsNot(grant, controls._grant)
            self.status(cookie, controls._grant)
            root.withdraw()
            self.pump(root, lambda: controls._grant is None)
            self.assertEqual(self.boot(cookie), b"")
            root.deiconify()
            self.pump(root, root.winfo_viewable)
            self.assertEqual(self.boot(cookie), b"")

            review()._approve.invoke()
            self.status(cookie, controls._grant)
            controls._revoke_button.invoke()
            self.assertEqual(self.boot(cookie), b"")
            self.assertIsNotNone(self.owner.phone())  # Explicit revoke is not unpair.
            self.assertEqual(self.durable_scope(), [])

            review()._approve.invoke()
            root.destroy()
            self.assertIsNone(self.owner._grant)
            self.assertEqual(self.boot(cookie), b"")
            self.assertTrue(self.service.worker.is_alive())  # The existing launcher owns service stop.
        finally:
            self.clean(root, app)

    def test_pairing_revoke_stops_public_scope_and_clears_existing_desktop_indicator(self):
        root = self.make_root()
        app = None
        try:
            app = open_enrolled_desktop_pilot(enabled=True, root=root, service=self.service, owner=self.owner)
            controls = app._outbound_ui
            self.pump(root, lambda: len(app.thread_rows) == 2 and not app.active)
            self.select_thread(app, self.selected["id"])
            cookie = self.confirm()
            app.mobile_button.invoke()
            controls._review._approve.invoke()
            self.status(cookie, controls._grant)
            self.assertEqual(app.mobile_button.cget("text"), "连接状态已共享")
            phone = self.owner.phone()
            self.assertTrue(self.sessions.revoke(phone.device_id))
            self.assertEqual(self.boot(cookie), b"")
            self.pump(root, lambda: controls._grant is None)
            self.assertEqual(app.mobile_button.cget("text"), "共享手机连接状态…")
            self.assertFalse(controls._revoke_button.winfo_ismapped())
        finally:
            self.clean(root, app)

    def test_a_busy_workspace_displays_unknown_without_renewing_or_replacing_scope(self):
        root = self.make_root()
        app = None
        try:
            app = open_enrolled_desktop_pilot(enabled=True, root=root, service=self.service, owner=self.owner)
            controls = app._outbound_ui
            self.pump(root, lambda: len(app.thread_rows) == 2 and not app.active)
            self.select_thread(app, self.selected["id"])
            cookie = self.confirm()
            app.mobile_button.invoke()
            controls._review._approve.invoke()
            grant = controls._grant
            self.status(cookie, grant)
            with closing(sqlite3.connect(self.app_path, isolation_level=None, timeout=2)) as writer:
                writer.execute("BEGIN IMMEDIATE")
                self.pump(root, lambda: app.mobile_button.cget("text") == "共享状态待核对")
                self.assertIs(controls._grant, grant)
                self.assertTrue(controls._revoke_button.winfo_viewable())
                writer.rollback()
            self.pump(root, lambda: app.mobile_button.cget("text") == "连接状态已共享")
            self.assertIs(controls._grant, grant)
            self.status(cookie, grant)
        finally:
            self.clean(root, app)

    def test_existing_window_can_mount_only_its_already_verified_pilot_without_granting(self):
        root = self.make_root()
        app = None
        try:
            service = self.service
            server = service.server
            app = _window(root, server.server_port, _owned_service=service)
            self.pump(root, lambda: len(app.thread_rows) == 2 and not app.active)
            thread = self.selected["id"]
            self.select_thread(app, thread)
            self.pump(root, lambda: not app.active)
            before = (app.api, app.threads, app.mobile_button, app.chat_id, server.assistant.store, server.workbench)
            self.assertIsNone(app._outbound_ui)
            self.assertEqual(app.mobile_button.cget("text"), "手机与设备")
            self.assertIsNone(attach_enrolled_desktop_pilot(enabled=1, app=app, service=service, owner=object()))
            with self.assertRaises(ValueError):  # Pending device cannot mount.
                attach_enrolled_desktop_pilot(enabled=True, app=app, service=self.service, owner=self.owner)
            self.assertIsNone(app._outbound_ui)
            cookie = self.confirm()
            self.assertEqual(self.boot(cookie), b"")

            app.mobile_button.invoke()
            self.assertIn("私有连接未启用", app._mobile_dialog._status.get())
            with self.assertRaises(ValueError):  # Never displace a live dialog.
                attach_enrolled_desktop_pilot(enabled=True, app=app, service=self.service, owner=self.owner)
            app._mobile_dialog.destroy()
            with self.assertRaises(ValueError):
                attach_enrolled_desktop_pilot(enabled=True, app=app, service=service, owner=object())
            original = server.workbench
            try:
                server.workbench = object()  # This listener is not the same verified workspace.
                with self.assertRaises(ValueError):
                    attach_enrolled_desktop_pilot(enabled=True, app=app, service=self.service, owner=self.owner)
            finally:
                server.workbench = original
            self.assertIsNone(app._outbound_ui)

            controls = attach_enrolled_desktop_pilot(enabled=True, app=app, service=self.service, owner=self.owner)
            self.assertIs(app._outbound_ui, controls)
            self.assertIs(app.root, root)
            self.assertEqual(before, (app.api, app.threads, app.mobile_button, app.chat_id,
                                      server.assistant.store, server.workbench))
            self.assertIs(service.server, server)
            self.assertEqual([w for w in root.winfo_children() if isinstance(w, tk.Toplevel)], [])
            self.assertIsNone(self.owner._shown)
            self.assertIsNone(controls._pairing_listener)
            self.assertIsNone(controls._send)
            self.assertEqual(self.durable_scope(), [])
            self.assertEqual(self.boot(cookie), b"")
            with self.assertRaises(ValueError):  # No replacement owner or UI.
                attach_enrolled_desktop_pilot(enabled=True, app=app, service=self.service, owner=self.owner)
            self.assertIs(app._outbound_ui, controls)

            app.mobile_button.invoke()
            review = controls._review
            self.assertIsNotNone(review, app.status.get())
            self.assertEqual(review._thread_title.cget("text"), "当前会话：" + self.selected["title"])
            app.mobile_button.invoke()
            self.assertIs(controls._review, review)
            self.assertEqual(self.boot(cookie), b"")
            self.assertEqual(self.durable_scope(), [])

            review._approve.invoke()
            self.status(cookie, controls._grant)
            app.close_outbound_controls()
            self.assertEqual(self.boot(cookie), b"")
            self.assertEqual(self.durable_scope(), [])
            self.assertIsNotNone(self.owner.phone())  # Not unpaired on detach.
            self.assertTrue(service.worker.is_alive())
            self.assertIsNone(app._outbound_ui)
            self.assertEqual(app.mobile_button.cget("text"), "手机与设备")
            self.assertEqual(app.chat_id, thread)
        finally:
            self.clean(root, app)

    def test_existing_window_refuses_busy_pairing_without_waiting_to_mount(self):
        from threading import Event, Thread

        root = self.make_root()
        app = None
        try:
            service = self.service
            app = _window(root, service.server.server_port, _owned_service=service)
            self.pump(root, lambda: len(app.thread_rows) == 2 and not app.active)
            self.select_thread(app, self.selected["id"])
            self.pump(root, lambda: not app.active)
            cookie = self.confirm()
            locked, release, timed_out = Event(), Event(), Event()

            def occupy_pairing():
                with self.owner._pairing._lock:
                    locked.set()
                    if not release.wait(3):  # Watchdog; never leave Tk hanging on a regression.
                        timed_out.set()

            worker = Thread(target=occupy_pairing, daemon=True)
            worker.start()
            try:
                self.assertTrue(locked.wait(2))
                with self.assertRaisesRegex(ValueError, "未开启手机共享"):
                    attach_enrolled_desktop_pilot(enabled=True, app=app, service=service, owner=self.owner)
                self.assertFalse(timed_out.is_set())
            finally:
                release.set()
                worker.join(2)
            self.assertFalse(worker.is_alive())
            self.assertIsNone(app._outbound_ui)
            self.assertIsNone(self.owner._shown)
            self.assertIsNone(self.owner._grant)
            self.assertEqual(self.durable_scope(), [])
            self.assertEqual(self.boot(cookie), b"")
            self.assertTrue(service.worker.is_alive())
        finally:
            self.clean(root, app)

    def test_default_view_has_no_pilot_and_wrong_local_owner_cannot_attach(self):
        root = self.make_root()
        app = None
        try:
            # A real ready server with mismatched backend objects must not open
            # a different ordinary window pretending the pilot is available.
            server = self.service.server
            original = server.workbench
            try:
                server.workbench = object()
                with self.assertRaisesRegex(ValueError, "未打开试点窗口"):
                    open_enrolled_desktop_pilot(enabled=True, root=root, service=self.service, owner=self.owner)
            finally:
                server.workbench = original
            self.assertEqual(root.winfo_children(), [])
            self.assertIsNone(self.owner._shown)
            self.assertEqual(self.durable_scope(), [])

            app = _window(root, server.server_port)
            self.pump(root, lambda: not app.active and len(app.thread_rows) == 2)
            self.assertIsNone(app._outbound_ui)
            self.assertEqual(app.mobile_button.cget("text"), "手机与设备")
            app.mobile_button.invoke()
            self.assertIn("私有连接未启用", app._mobile_dialog._status.get())
            app._mobile_dialog.destroy()
            self.confirm()
            with self.assertRaises(ValueError):  # Proof cannot be borrowed after window construction.
                attach_enrolled_desktop_pilot(enabled=True, app=app, service=self.service, owner=self.owner)
            self.assertIsNone(app._outbound_ui)
            self.assertIsNone(self.owner._shown)
        finally:
            self.clean(root, app)


if __name__ == "__main__":
    unittest.main()

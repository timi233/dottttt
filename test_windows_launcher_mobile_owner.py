"""Packaged launch composition with synthetic workspace and real Tk/TLS on a display."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import gc
import os
from pathlib import Path
from queue import Queue
import json
from http.client import RemoteDisconnected
from shutil import which
import ssl
from subprocess import run
from tempfile import TemporaryDirectory
from threading import Event, current_thread, main_thread
from time import monotonic, sleep
import tkinter as tk
from types import SimpleNamespace
from unittest import TestCase, skipIf
from unittest.mock import patch

from assistant_desktop import AssistantAPI
from assistant_store import AssistantStore
from mobile_first_party_send_bootstrap import BOOTSTRAP_HEADER, BOOTSTRAP_ROUTE
from mobile_readonly_protocol import CLAIM_ROUTE, REDEEM_ROUTE
from server import DesktopMobileLoopback
from windows_launcher import Backend, InstalledWindow, _InstalledMobileOwner
import test_mobile_first_party_history_host as wire
import windows_launcher as launcher


def _new_mobile_fixture_directory(test, *, dir=None):
    # macOS can report TMPDIR through a symlinked system parent. Only resolve
    # this newly created, test-owned directory before creating DB/TLS files.
    # The real launcher must still reject owner-supplied paths through links.
    return Path(test.enterContext(TemporaryDirectory(prefix="dot-installed-phone-", dir=dir))).resolve(strict=True)


def _new_mobile_fixture(test, openssl):
    root = _new_mobile_fixture_directory(test)
    cert, key, db = root / "fixture.pem", root / "private.key", root / "chat.sqlite"
    conf = root / "openssl.cnf"
    conf.write_text("[req]\ndistinguished_name=dn\n[dn]\n", encoding="ascii")
    run((openssl, "req", "-new", "-x509", "-nodes", "-newkey", "rsa:2048",
         "-sha256", "-config", str(conf), "-subj", "/CN=Disposable local test",
         "-days", "1", "-addext", "subjectAltName=IP:127.0.0.1",
         "-out", str(cert), "-keyout", str(key)), check=True, capture_output=True, timeout=15)
    if os.name != "nt":
        key.chmod(0o600)
    return cert, key, db


_STARTUP_VALUE_ERROR = {
    "手机续聊拒绝链接和非普通文件。": "noncanonical-or-nonregular-file",
    "手机续聊需要绝对的本机文件路径。": "not-an-absolute-local-path",
    "手机续聊只接受本地固定磁盘路径。": "not-a-fixed-local-drive",
    "手机续聊需要已验证的私有工作区目录。": "desktop-workspace-privacy-refused",
    "手机续聊的私有工作区或 TLS 文件不可用。": "desktop-tls-or-workspace-unavailable",
    "手机续聊选中的会话不存在。": "selected-thread-missing",
    "a bounded regular TLS asset is required": "host-tls-private-file-shape",
    "private TLS certificate or key unavailable": "host-cert-or-key-unavailable",
    "private mobile directory ACL not verified": "host-workspace-acl-refused",
    "unsafe mobile database entry": "host-workspace-state-refused",
    "mobile owner conversation or workspace does not match": "native-owner-handoff-mismatch",
}


@contextmanager
def _fixture_startup(test):
    # Keep the production redaction. On a synthetic startup failure add only
    # an allowlisted category, not the original exception, path or config.
    original = launcher.startup_failure
    category = None

    def classify(error):
        nonlocal category
        if type(error) is ValueError:
            category = _STARTUP_VALUE_ERROR.get(str(error), "other-value-error")
        elif isinstance(error, ssl.SSLError):
            category = "tls-error"
        elif isinstance(error, OSError):
            category = "os-error"
        else:
            category = "other-startup-error"
        return original(error)

    with patch.object(launcher, "startup_failure", side_effect=classify):
        try:
            yield
        except launcher.StartupFailure:
            test.fail("synthetic installed mobile startup: " + (category or "unclassified"))


class InstalledMobileDefaultTest(TestCase):
    def test_plain_launcher_backend_does_not_pass_mobile_configuration(self):
        seen = object()
        stopped = Event()

        def local_only(*_args, on_ready):
            on_ready(SimpleNamespace(server_port=12321, witness=seen, shutdown=stopped.set))
            if not stopped.wait(8):
                raise AssertionError("plain launcher did not stop its server")

        with patch("windows_launcher.serve", side_effect=local_only) as serve:
            backend = Backend(Path("not-opened-in-this-test.sqlite"), 0)
            try:
                self.assertEqual(backend.start(), 12321)
            finally:
                backend.close()
        self.assertTrue(stopped.is_set())
        self.assertIsNone(backend._error)
        self.assertEqual(set(serve.call_args.kwargs), {"on_ready"})
        self.assertIs(backend._server.witness, seen)

    def test_configuration_requires_callable_and_rejects_bad_before_database_open(self):
        from server import _desktop_mobile_options
        wrong = DesktopMobileLoopback("a" * 32, "/missing", "/missing", lambda _host: None,
                                      native_history_review="not a native callback")
        with patch("server._mobile_existing_file", side_effect=AssertionError("unexpected file read")):
            with self.assertRaisesRegex(ValueError, "明确选择"):
                _desktop_mobile_options(wrong, "/missing", "synthetic", 11434)

    @skipIf(os.name == "nt", "Windows symlink creation can require elevated test privileges")
    def test_temporary_workspace_through_symlink_uses_canonical_fixture_paths(self):
        from server import _mobile_existing_file

        parent = Path(self.enterContext(TemporaryDirectory())).resolve(strict=True)
        physical = parent / "physical"
        physical.mkdir()
        alias = parent / "tmp-alias"
        alias.symlink_to(physical, target_is_directory=True)

        root = _new_mobile_fixture_directory(self, dir=alias)
        self.assertEqual(root.parent, physical)
        for name in ("chat.sqlite", "fixture.pem", "private.key"):
            trusted_fixture = root / name
            trusted_fixture.write_bytes(b"synthetic path fixture")
            self.assertEqual(_mobile_existing_file(trusted_fixture), trusted_fixture)
            with self.assertRaisesRegex(ValueError, "拒绝链接"):
                _mobile_existing_file(alias / root.name / name)

    def test_canonical_tls_fixture_reaches_real_backend_before_any_model_call(self):
        tool = which("openssl")
        if tool is None:
            self.skipTest("OpenSSL needed for disposable loopback TLS fixture")
        cert, key, db = _new_mobile_fixture(self, tool)
        app = AssistantStore(db)
        try:
            thread = app.new_thread("合成会话")["id"]
        finally:
            app.close()
        owners = Queue()
        # This is an injected, synthetic fixture trust witness on Windows,
        # not evidence of the production NTFS ACL verifier.
        config = DesktopMobileLoopback(thread, cert, key, owners.put,
                                      verify_private_directory=lambda _path: True)
        with wire._synthetic_provider(lambda _: 200) as (port, captured):
            backend = Backend(db, 0, "synthetic", f"http://127.0.0.1:{port}/v1/chat/completions",
                              mobile_loopback=config)
            try:
                with _fixture_startup(self):
                    self.assertGreater(backend.start(), 0)
                host = owners.get_nowait()
                self.assertTrue(host._ready.is_set())
                self.assertTrue(host.origin.startswith("https://127.0.0.1:"))
                self.assertEqual(captured(), ())
            finally:
                backend.close()
            self.assertFalse(host._ready.is_set())
            self.assertEqual(captured(), ())


class InstalledMobileFixtureCleanupTest(TestCase):
    def test_failed_panel_cleanup_still_destroys_only_its_own_tk_root(self):
        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest("native Tk display unavailable")

        def last_resort():
            try:
                if root.winfo_exists():
                    root.destroy()
            except tk.TclError:
                pass
        self.addCleanup(last_resort)

        def broken():
            raise RuntimeError("synthetic close failure")
        panel = SimpleNamespace(winfo_exists=lambda: True, destroy=broken)
        window = SimpleNamespace(active=set(), _mobile_dialog=panel)
        fixture = SimpleNamespace(root=root, window=window, panel=panel,
                                  pump=lambda pred: self.assertTrue(pred()))
        with self.assertRaisesRegex(RuntimeError, "synthetic close failure"):
            InstalledMobileOwnerTest._close_root(fixture)
        self.assertIsNot(tk._default_root, root)
        with self.assertRaises(tk.TclError):
            root.winfo_exists()
        self.assertIsNone(fixture.window)
        self.assertIsNone(fixture.root)


class InstalledMobileOwnerTest(TestCase):
    post = wire.NativeHistoryHostTest.post
    proof = wire.NativeHistoryHostTest.proof
    body = wire.NativeHistoryHostTest.body
    send = wire.NativeHistoryHostTest.send
    reply = wire.NativeHistoryHostTest.reply
    complete = wire.NativeHistoryHostTest.complete

    def setUp(self):
        tool = which("openssl")
        if tool is None:
            self.skipTest("OpenSSL needed for disposable loopback TLS fixture")
        try:
            self.root = tk.Tk()
        except tk.TclError:
            self.skipTest("native Tk display unavailable")
        self.addCleanup(self._close_root)
        self.root.geometry("960x600")
        self.root.update()
        self.cert, self.key, self.db = _new_mobile_fixture(self, tool)
        app = AssistantStore(self.db)
        try:
            self.thread = app.new_thread("已经选定的会话")["id"]
            self.other = app.new_thread("仅本地会话")["id"]
        finally:
            app.close()
        self.trust = ssl.create_default_context(cafile=str(self.cert))
        self.notifications = Queue()
        self.workers = self.enterContext(ThreadPoolExecutor(max_workers=2))

    def _close_root(self):
        window = getattr(self, "window", None)
        try:
            try:
                if window is not None:
                    panel = window._mobile_dialog
                    if panel is not None and panel.winfo_exists():
                        panel.destroy()
            finally:
                if window is not None:
                    window._mobile_dialog = None
                self.window = self.panel = None
                try:
                    launcher._clear_owned_timers(self.root)
                finally:
                    self.root.destroy()
        except tk.TclError:
            pass
        finally:
            # Test process creates several independent Tcl interpreters;
            # collect destroyed widget cycles while still on their Tk thread.
            self.root = window = panel = None
            gc.collect()

    def approved(self):
        return DesktopMobileLoopback(self.thread, self.cert, self.key,
            lambda host: self.notifications.put_nowait((host, current_thread())),
            verify_private_directory=lambda _path: True)

    def pump(self, predicate, seconds=2):
        until = monotonic() + seconds
        while monotonic() < until:
            self.root.update()
            result = predicate()
            if result:
                return result
            sleep(.003)
        self.fail("the expected native window/state did not appear")

    @contextmanager
    def installed(self, port, *, history=False, before_attach=None):
        self.owner = _InstalledMobileOwner(self.root, self.db, self.approved(), review_history=history)
        service = Backend(self.db, 0, "synthetic", f"http://127.0.0.1:{port}/v1/chat/completions",
                          mobile_loopback=self.owner.configuration())
        try:
            with _fixture_startup(self):
                service.start()
            self.host, startup_thread = self.notifications.get_nowait()
            self.assertIsNot(startup_thread, main_thread())
            if before_attach is not None:
                before_attach(service)
            self.owner.attach(service._server)
            self.assertIs(self.owner._assistant, service._server.assistant.store)
            self.window = InstalledWindow(self.root, AssistantAPI(service._server.server_port),
                                          mobile_owner=self.owner)
            # Wait for the actual renderer's initial snapshot before selecting.
            self.pump(lambda: self.window.thread_rows)
            self.window.activate(self.thread)
            self.window.open_mobile_devices()
            self.panel = self.window._mobile_dialog
            yield self.host, service
        finally:
            # Close approval first; drain pending renderer reads with their own
            # backend still available. Pumping after shutdown could start a
            # passive refresh against a retired test port. Do not hide a timeout.
            try:
                self.owner.close()
                window = getattr(self, "window", None)
                self.pump(lambda: (window is None or not window.active)
                          and (self.owner._history is None or self.owner._history._timer is None))
            finally:
                service.close()

    def pair_using_panel(self):
        before = {p.device_id for p in self.host.pairing.snapshot().phones}
        with patch("mobile_pairing_dialog.messagebox.askyesno", return_value=True):
            self.panel._invite_button.invoke()
        self.assertTrue(self.panel._invite_secret.get())
        status, grant, _ = self.post(self.host, CLAIM_ROUTE, {"invite": self.panel._invite_secret.get()})
        self.assertEqual(status, 200)
        self.panel._refresh()
        self.panel._phone_code.set(grant["code"])
        self.panel._approve_button.invoke()
        status, _, cookie = self.post(self.host, REDEEM_ROUTE, {"claim": grant["claim"]})
        self.assertEqual(status, 200)
        self.panel._refresh()
        phone, = [p for p in self.host.pairing.snapshot().phones if p.device_id not in before]
        return phone, cookie.split(";", 1)[0]

    def _allow(self, phone):
        with patch("mobile_pairing_dialog.messagebox.askyesno", return_value=True) as confirm:
            self.panel._share_buttons[phone.device_id].invoke()
        self.assertIn("不会允许续聊", confirm.call_args.args[1])
        self.assertEqual(self.host.owner_controls.snapshot(phone, self.thread).state, "available")
        self.panel._thread_buttons[phone.device_id].invoke()
        consent_dialog = self.panel._thread_dialog
        self.assertIsNotNone(consent_dialog)
        with patch("mobile_model_consent_dialog.messagebox.askyesno", return_value=True):
            consent_dialog._allow_button.invoke()
        self.assertEqual(self.host.owner_controls.snapshot(phone, self.thread).state, "allowed")
        return consent_dialog

    def _review(self, future):
        return self.pump(lambda: self.owner._history._dialog or
                         (self.fail("model operation returned before review") if future.done() else None))

    def _revoke_from_panel(self, phone):
        self.panel._thread_buttons[phone.device_id].invoke()
        with patch("mobile_model_consent_dialog.messagebox.askyesno", return_value=True):
            self.panel._thread_dialog._revoke_button.invoke()
        self.assertEqual(self.host.owner_controls.snapshot(phone, self.thread).state, "available")

    def test_fixture_drains_pending_view_work_while_its_backend_is_still_running(self):
        observations = []
        with self.installed(1) as (_host, service):
            # A queued Tk callback and an outstanding synthetic view key: no
            # clock race or network delay is needed to distinguish the order.
            self.window.active.add("fixture-probe")
            def complete_probe():
                observations.append(service._thread.is_alive())
                self.window.active.remove("fixture-probe")
            self.root.after_idle(complete_probe)
        self.assertEqual(observations, [True])
        self.assertFalse(service._thread.is_alive())

    def test_fixture_failed_drain_does_not_leave_backend_or_owned_tk_root(self):
        scope = self.installed(1)
        _host, service = scope.__enter__()
        root = self.root
        with patch.object(self, "pump", side_effect=AssertionError("forced view drain timeout")):
            with self.assertRaisesRegex(AssertionError, "^forced view drain timeout$"):
                scope.__exit__(None, None, None)
            self.assertFalse(service._thread.is_alive())
            # Run the actual registered cleanups now (not a mocked destroy).
            # A second attempt to pump against the stopped backend is a failure.
            self.assertTrue(self.doCleanups())
        self.assertIsNone(self.root)
        self.assertIsNot(tk._default_root, root)
        with self.assertRaises(tk.TclError):
            root.winfo_exists()

    def test_pair_share_and_send_are_separate_and_wrong_selection_is_refused(self):
        with wire._synthetic_provider(lambda _: 200) as (port, captured):
            with self.installed(port, history=False) as (host, _):
                phone, cookie = self.pair_using_panel()
                no_send = self.post(host, BOOTSTRAP_ROUTE, {}, cookie=cookie, extra={BOOTSTRAP_HEADER: "v1"})
                self.assertEqual(no_send[:2], wire.DENIED)
                self.assertIsNone(self.owner._history)

                def switch_chat_inside_modal(*_, **_kwargs):
                    self.window.activate(self.other)
                    return True

                with patch("mobile_pairing_dialog.messagebox.askyesno", side_effect=switch_chat_inside_modal):
                    self.panel._share_buttons[phone.device_id].invoke()
                self.assertEqual(host.owner_controls.snapshot(phone, self.thread).state, "not_shared")
                self.panel._thread_buttons[phone.device_id].invoke()
                self.assertIsNone(self.panel._thread_dialog)
                self.assertIsNone(self.owner.select(phone, self.other))
                self.window.activate(self.thread)
                self._allow(phone)
                self.complete(host, cookie, wire.FIRST)
                self.complete(host, cookie, wire.FOLLOWUP)
                self.assertEqual([r["messages"][-1]["content"] for _, r in captured()],
                                 [wire.FIRST, wire.FOLLOWUP])
            self.assertFalse(host._ready.is_set())
            self.assertEqual(host.pairing.snapshot().phones, ())

    def test_scoped_revoke_does_not_cancel_other_device_or_other_thread(self):
        with wire._synthetic_provider(lambda _: 200) as (port, captured):
            with self.installed(port, history=True) as (host, _):
                one, cookie = self.pair_using_panel()
                self._allow(one)
                two, _ = self.pair_using_panel()
                self._allow(two)
                self.complete(host, cookie, wire.FIRST)
                body = self.body(wire.FOLLOWUP)
                active = self.workers.submit(self.send, host, cookie, body)
                box = self._review(active)
                self._revoke_from_panel(two)
                self.assertFalse(active.done())
                self.assertFalse(self.owner._history.cancel_scope(one.device_id, self.other))
                self.assertFalse(active.done())
                box._choices[0][2].invoke()
                box._approve.invoke()
                self.assertEqual(active.result(1), (200, {"state": "complete"}))
                self.assertEqual(json.loads(captured()[-1][1]["messages"][-1]["content"]),
                                 {"prior_user_messages": [wire.FIRST], "current_request": wire.FOLLOWUP})

                denied = self.body("本次撤回不应调用模型")
                token = self.proof(host, cookie)
                active = self.workers.submit(self.send, host, cookie, denied, token)
                self._review(active)
                self._revoke_from_panel(one)
                self.assertEqual(active.result(1), wire.DENIED)
                self.assertEqual(self.reply(host, cookie, denied, token), wire.DENIED)
                self.assertEqual(len(captured()), 2)

    def test_stale_view_and_timeout_never_feed_the_installed_model(self):
        with wire._synthetic_provider(lambda _: 200) as (port, captured):
            with self.installed(port, history=True) as (host, _):
                phone, cookie = self.pair_using_panel()
                self._allow(phone)
                self.complete(host, cookie, wire.FIRST)
                with patch("mobile_first_party_context.NATIVE_HISTORY_REVIEW_SECONDS", .85):
                    body = self.body(wire.FOLLOWUP)
                    active = self.workers.submit(self.send, host, cookie, body)
                    box = self._review(active)
                    box._choices[0][2].invoke()
                    self.assertEqual(active.result(1.5), wire.DENIED)
                    box._approve.invoke()  # Even before the Tk pump hides it.
                self.assertEqual(self.reply(host, cookie, body), wire.DENIED)
                self.assertEqual(len(captured()), 1)

    def test_launcher_rejects_foreign_server_and_window_before_ui_attach(self):
        with wire._synthetic_provider(lambda _: 200) as (port, _):
            # Consume a verified worker's handoff with a wrong server identity.
            def wrong_owner(server):
                foreign = SimpleNamespace(workbench=object(), assistant=server._server.assistant,
                                          server_port=server._server.server_port)
                self.owner.attach(foreign)
            with self.assertRaisesRegex(ValueError, "this desktop service"):
                with self.installed(port, before_attach=wrong_owner):
                    self.fail("mismatched service cannot open a pairing panel")
            with self.installed(port) as (_host, service):
                with self.assertRaisesRegex(ValueError, "one Tk window"):
                    InstalledWindow(self.root, AssistantAPI(service._server.server_port),
                                    mobile_owner=self.owner)

    def test_shutdown_fences_pending_review_before_store_teardown(self):
        with wire._synthetic_provider(lambda _: 200) as (port, captured):
            with self.installed(port, history=True) as (host, _):
                phone, cookie = self.pair_using_panel()
                self._allow(phone)
                self.complete(host, cookie, wire.FIRST)
                held = self.body(wire.FOLLOWUP)
                active = self.workers.submit(self.send, host, cookie, held)
                self._review(active)
                self.assertFalse(active.done())
                self.assertTrue(host._ready.is_set())
            self.assertFalse(host._ready.is_set())
            try:
                self.assertEqual(active.result(1), wire.DENIED)
            except (ConnectionError, RemoteDisconnected):
                # While stopping, the private listener may close the socket
                # instead of replying; no reply is usable in either case.
                pass
            self.assertEqual(len(captured()), 1)
            app = AssistantStore(self.db)
            try:
                self.assertIsNone(app.turn_status(self.thread, held["operation_id"])["assistant_message"])
            finally:
                app.close()

    def test_trusted_entry_closes_adapter_before_host_and_releases_running_owner(self):
        # Deliberately exercise the public in-process entry; it creates a real
        # independent Tk root. Drive its lifecycle without an actual user.
        with wire._synthetic_provider(lambda _: 200) as (port, captured):
            opened = []
            original = launcher.run_gui

            def observe(actual_port, web=False, *, root=None, mobile_owner=None):
                host = mobile_owner._host
                opened.append((host, mobile_owner))
                root.after(80, root.quit)
                return original(actual_port, web, root=root, mobile_owner=mobile_owner)

            with _fixture_startup(self), patch.object(launcher, "run_gui", side_effect=observe):
                launcher.run_trusted_mobile_desktop(self.db, approved=self.approved(),
                    model="synthetic", model_url=f"http://127.0.0.1:{port}/v1/chat/completions",
                    port=0, review_history=True)
            self.assertEqual(len(opened), 1)
            host, owner = opened[0]
            self.assertTrue(owner._closing.is_set())
            self.assertIsNone(owner._history._timer)
            self.assertFalse(host._ready.is_set())
            self.assertEqual(host.pairing.snapshot().phones, ())
            self.assertEqual(captured(), ())

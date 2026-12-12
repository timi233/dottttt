"""Real local Tk + private TLS + SQLite; synthesize every asset and device."""
from base64 import b64encode
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from assistant_store import AssistantStore
from mobile_first_party_attachment_protocol import (
    ATTACHMENT_BOOTSTRAP_HEADER, ATTACHMENT_BOOTSTRAP_ROUTE, ATTACHMENT_RESULT_BOOTSTRAP_HEADER,
    ATTACHMENT_RESULT_BOOTSTRAP_ROUTE, ATTACHMENT_RESULT_READ_HEADER, ATTACHMENT_RESULT_READ_ROUTE,
    ATTACHMENT_UPLOAD_HEADER, ATTACHMENT_UPLOAD_ROUTE,
)
from mobile_first_party_host import LoopbackAttachmentBatch, _LoopbackAttachmentOwner, open_first_party_mobile_host
from mobile_loopback_text_provider import LoopbackMobileTextProvider
from mobile_pairing_owner import PairedPhone
from server import DesktopMobileLoopback, Workbench, serve
import test_mobile_first_party_attachments as admission_tests
import test_windows_launcher_mobile_owner as installed_tests


class NativeAttachmentOwnerGuardTest(TestCase):
    def setUp(self):
        self.native = admission_tests.NativeAttachmentAdmissionTest(
            "test_three_actual_uploads_make_one_outbox_result_and_notice_across_restart")
        self.addCleanup(self.native.doCleanups)
        self.native.setUp()
        self.intake = self.native._open()
        self.phone = self.native.pair()
        self.other = self.native.pair()
        self.task = self.native.task()
        self.owner = _LoopbackAttachmentOwner(self.intake, self.native.thread, LoopbackAttachmentBatch(self.task, 3))
        self.paired = PairedPhone(self.phone.device_id)
        self.foreign = PairedPhone(self.other.device_id)

    def test_stale_upload_and_result_generations_cannot_mutate_successor(self):
        available = self.owner.snapshot(self.paired)
        self.assertTrue(available.permits("grant"))
        self.assertFalse(available.permits("grant_result"))
        self.assertFalse(self.owner.grant(self.foreign, confirmed=True, _shown=available))
        self.assertTrue(self.owner.grant(self.paired, confirmed=True, _shown=available))
        active = self.owner.snapshot(self.paired)
        self.assertIsNone(self.owner.snapshot(self.foreign))
        self.assertTrue(self.owner.revoke(self.paired, confirmed=True, _shown=active))
        self.assertIsNone(self.owner.snapshot(self.foreign))  # empty durable reservation is still device-pinned
        self.assertFalse(self.owner.grant(self.paired, confirmed=True, _shown=available))
        renewed = self.native.grant(self.phone, self.task)
        self.assertIsNotNone(renewed)
        self.assertFalse(self.owner.revoke(self.paired, confirmed=True, _shown=active))
        for doc in admission_tests.FILES:
            self.assertIsNotNone(self.native.send(self.phone, self.task, renewed, doc=doc))
        self.native.finish(self.task)
        pending = self.owner.snapshot(self.paired)
        self.assertTrue(pending.permits("grant_result"))
        self.assertTrue(self.owner.grant_result(self.paired, confirmed=True, _shown=pending))
        shared = self.owner.snapshot(self.paired)
        self.assertTrue(self.owner.revoke_result(self.paired, confirmed=True, _shown=shared))
        self.assertTrue(self.owner.grant_result(self.paired, confirmed=True))
        self.assertFalse(self.owner.revoke_result(self.paired, confirmed=True, _shown=shared))
        self.assertEqual(self.owner.snapshot(self.paired).result, "shared")
        self.assertEqual(self.native.count(self.task), (3, 1, 1, 1))


class AttachmentConfigFenceTest(TestCase):
    def test_bad_flag_selection_or_private_lan_cannot_bind_or_initialize_storage(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        cfg = DesktopMobileLoopback("a"*32, root/"missing.pem", root/"missing.key", lambda _owner: None)
        batch = LoopbackAttachmentBatch("b"*32, 3)
        for selection in (
            replace(cfg, loopback_attachment_batch=batch),
            replace(cfg, loopback_attachment_batch=batch, confirm_loopback_attachments=1),
            replace(cfg, loopback_attachment_batch=object(), confirm_loopback_attachments=True),
            replace(cfg, confirm_loopback_attachments=True),
        ):
            with patch("server._mobile_existing_file", side_effect=AssertionError("unexpected storage read")), \
                 patch("server.ThreadingHTTPServer", side_effect=AssertionError("unexpected bind")):
                with self.assertRaisesRegex(ValueError, "明确选择本会话"):
                    serve(root/"missing.sqlite", 0, "fixture", mobile_loopback=selection)
        with patch("mobile_first_party_host._Server", side_effect=AssertionError("unexpected bind")):
            with self.assertRaisesRegex(ValueError, "literal loopback"):
                open_first_party_mobile_host(enabled=True, thread_id=cfg.thread_id,
                    local_model=LoopbackMobileTextProvider("fixture", 1, enabled=True),
                    loopback_attachment_batch=batch, confirm_loopback_attachments=True,
                    private_network=object(), confirm_private_network=True)

    def test_actual_foreign_link_is_refused_in_readonly_preflight_before_initialization(self):
        tool = installed_tests.which("openssl")
        if tool is None:
            self.skipTest("OpenSSL needed for disposable TLS")
        cert, key, db = installed_tests._new_mobile_fixture(self, tool)
        app = AssistantStore(db)
        selected = app.new_thread("本次会话")["id"]
        foreign = app.new_thread("另一会话")["id"]
        app.close()
        wb = Workbench(db)
        task = wb.new({"instruction": admission_tests.COMMAND, "expected": 3})["batch_id"]
        wb.link_chat_task(foreign, {"task_id": task})
        wb.close()
        old = db.read_bytes()
        cfg = DesktopMobileLoopback(selected, cert, key, lambda _owner: None, verify_private_directory=lambda _path: True,
                                    loopback_attachment_batch=LoopbackAttachmentBatch(task, 3),
                                    confirm_loopback_attachments=True)
        with patch("server.ThreadingHTTPServer", side_effect=AssertionError("unexpected bind")):
            with self.assertRaisesRegex(ValueError, "不属于当前会话"):
                serve(db, 0, "fixture", mobile_loopback=cfg)
        self.assertEqual(db.read_bytes(), old)


class InstalledAttachmentOwnerTkTest(TestCase):
    setUp = installed_tests.InstalledMobileOwnerTest.setUp
    _close_root = installed_tests.InstalledMobileOwnerTest._close_root
    installed = installed_tests.InstalledMobileOwnerTest.installed
    pump = installed_tests.InstalledMobileOwnerTest.pump
    pair_using_panel = installed_tests.InstalledMobileOwnerTest.pair_using_panel
    post = installed_tests.InstalledMobileOwnerTest.post

    def approved(self):
        config = installed_tests.InstalledMobileOwnerTest.approved(self)
        return (replace(config, loopback_attachment_batch=LoopbackAttachmentBatch(self.batch, 3),
                        confirm_loopback_attachments=True) if hasattr(self, "batch") else config)

    def prepare(self):
        wb = Workbench(self.db)
        try:
            self.batch = wb.new({"instruction": admission_tests.COMMAND, "expected": 3})["batch_id"]
            wb.link_chat_task(self.thread, {"task_id": self.batch})
        finally:
            wb.close()

    def show(self, phone):
        self.panel._attachment_buttons[phone.device_id].invoke()
        return self.panel._attachment_dialog

    def share_status(self, phone):
        with patch("mobile_pairing_dialog.messagebox.askyesno", return_value=True):
            self.panel._share_buttons[phone.device_id].invoke()

    def click(self, dialog, name, *, approve=True):
        with patch("mobile_attachment_owner_dialog.messagebox.askyesno", return_value=approve) as confirm:
            dialog._buttons[name].invoke()
        return confirm

    def send_trio(self, host, cookie, workbench, *, proof=None):
        if proof is None:
            status, body, _ = self.post(host, ATTACHMENT_BOOTSTRAP_ROUTE, {}, cookie=cookie,
                                       extra={ATTACHMENT_BOOTSTRAP_HEADER: "v1"})
            self.assertEqual(status, 200)
            proof = body["upload_proof"]
        for i, (name, data) in enumerate(admission_tests.FILES, 1):
            status, out, _ = self.post(host, ATTACHMENT_UPLOAD_ROUTE,
                {"event_id": str(uuid4()), "filename": name, "data": b64encode(data).decode("ascii")},
                cookie=cookie, extra={ATTACHMENT_UPLOAD_HEADER: proof})
            self.assertEqual((status, out["received"]), (200, i))
        self.pump(lambda: workbench.status(self.batch)["state"] == "complete")

    def result(self, host, cookie):
        return self.post(host, ATTACHMENT_RESULT_BOOTSTRAP_ROUTE, {}, cookie=cookie,
                         extra={ATTACHMENT_RESULT_BOOTSTRAP_HEADER: "v1"})

    def test_default_trusted_host_keeps_no_attachment_entry_or_routes(self):
        with self.installed(1) as (host, _):
            phone, cookie = self.pair_using_panel()
            self.share_status(phone)
            self.assertEqual(self.panel._attachment_buttons, {})
            self.assertIsNone(self.panel._attachment_dialog)
            self.assertIsNone(host.attachment_controls)
            self.assertEqual(self.post(host, ATTACHMENT_BOOTSTRAP_ROUTE, {}, cookie=cookie,
                                      extra={ATTACHMENT_BOOTSTRAP_HEADER: "v1"})[0], 403)
            self.assertEqual(self.result(host, cookie)[0], 403)

    def test_installed_native_confirmations_separate_receive_and_result_with_real_tls(self):
        self.prepare()
        with patch("server.ask_model", side_effect=AssertionError("no model")), \
             patch("tkinter.Misc.clipboard_append", side_effect=AssertionError("no clipboard write")), \
             patch("tkinter.Misc.clipboard_clear", side_effect=AssertionError("no clipboard clear")):
            with self.installed(1) as (host, backend):
                phone, cookie = self.pair_using_panel()
                self.assertIsNone(self.show(phone))
                self.share_status(phone)
                dialog = self.show(phone)
                self.assertIsNotNone(dialog)
                self.assertIn("第 1 台设备", dialog._summary.get())
                self.assertIn("已经选定的会话", dialog._summary.get())
                self.assertTrue(dialog._buttons["grant_result"].instate(["disabled"]))
                self.assertTrue(self.click(dialog, "grant", approve=False).called)
                self.assertEqual(host.attachment_controls.snapshot(phone).receive, "available")
                confirm = self.click(dialog, "grant")
                message = confirm.call_args.args[1]
                self.assertIn("不会共享处理结果", message)
                for forbidden in (self.batch, self.thread, phone.device_id, phone.label, admission_tests.COMMAND):
                    self.assertNotIn(forbidden, message + dialog._summary.get())
                self.assertEqual(self.result(host, cookie)[0], 403)
                dialog.withdraw()
                self.root.update()
                dialog.deiconify()
                dialog.refresh_scope()
                self.assertEqual(dialog._view.receive, "receiving")
                dialog.destroy()
                dialog = self.show(phone)
                self.assertEqual(dialog._view.receive, "receiving")
                self.assertTrue(dialog._buttons["grant_result"].instate(["disabled"]))
                self.send_trio(host, cookie, backend._server.workbench)
                dialog.refresh_scope()
                self.assertIn("3 / 3", dialog._summary.get())
                self.assertEqual(self.result(host, cookie)[0], 403)
                self.assertTrue(self.click(dialog, "grant_result").called)
                status, proof, _ = self.result(host, cookie)
                self.assertEqual(status, 200)
                status, result, _ = self.post(host, ATTACHMENT_RESULT_READ_ROUTE, {}, cookie=cookie,
                    extra={ATTACHMENT_RESULT_READ_HEADER: proof["result_proof"]})
                self.assertEqual(status, 200)
                self.assertEqual([row["value"] for row in result["fields"]], ["A001", "甲", "周五"])
                dialog.destroy()
                dialog = self.show(phone)
                self.assertEqual(dialog._view.result, "shared")
                self.assertTrue(dialog._buttons["grant_result"].instate(["disabled"]))

                self.assertTrue(self.click(dialog, "revoke_result").called)
                self.assertEqual(self.result(host, cookie)[0], 403)
                self.assertEqual(host.attachment_controls.snapshot(phone).receive, "received")
                self.assertTrue(self.click(dialog, "grant_result").called)
                self.assertTrue(self.click(dialog, "revoke").called)
                self.assertEqual(self.result(host, cookie)[0], 403)
                dialog.refresh_scope()
                self.assertTrue(all(button.instate(["disabled"]) for button in dialog._buttons.values()))
                self.assertEqual(backend._server.workbench.status(self.batch)["state"], "complete")

    def test_attempt_to_switch_to_an_unavailable_second_device_closes_old_dialog(self):
        self.prepare()
        with self.installed(1) as (host, _):
            first, _ = self.pair_using_panel()
            second, _ = self.pair_using_panel()
            self.share_status(first)
            self.share_status(second)
            dialog = self.show(first)
            self.assertTrue(self.click(dialog, "grant").called)
            self.assertIsNone(self.show(second))
            self.assertTrue(dialog._closed)
            self.assertIsNone(dialog._summary)  # Released explicitly on the Tk thread.
            self.assertIsNone(host.attachment_controls.snapshot(second))
            self.assertEqual(host.attachment_controls.snapshot(first).receive, "receiving")

    def test_chat_aba_and_elapsed_result_consent_during_native_confirmation_fail_closed(self):
        self.prepare()
        with self.installed(1) as (host, backend):
            phone, cookie = self.pair_using_panel()
            self.share_status(phone)
            dialog = self.show(phone)

            def switch_then_return(*_args, **_kwargs):
                self.window.activate(self.other)
                self.assertFalse(self.panel._attachment_buttons[phone.device_id].winfo_manager())
                self.window.activate(self.thread)
                return True

            with patch("mobile_attachment_owner_dialog.messagebox.askyesno", side_effect=switch_then_return):
                dialog._buttons["grant"].invoke()
            self.assertTrue(dialog._stale)
            self.assertEqual(host.attachment_controls.snapshot(phone).receive, "available")
            dialog = self.show(phone)
            self.assertTrue(self.click(dialog, "grant").called)
            self.send_trio(host, cookie, backend._server.workbench)
            dialog.refresh_scope()
            sessions = host._workspace._sessions
            now = [sessions._read_clock()]
            expires = host.attachment_controls.snapshot(phone).expires_at

            def expire_in_modal(*_args, **_kwargs):
                now[0] = expires
                return True

            with patch.object(sessions, "_now", side_effect=lambda: now[0]), \
                 patch("mobile_attachment_owner_dialog.messagebox.askyesno", side_effect=expire_in_modal):
                dialog._buttons["grant_result"].invoke()
                self.assertEqual(self.result(host, cookie)[0], 403)
                self.assertTrue(all(button.instate(["disabled"]) for button in dialog._buttons.values()))

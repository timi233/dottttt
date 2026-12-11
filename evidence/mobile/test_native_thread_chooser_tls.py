"""Actual desktop widgets + mobile-sized Chromium + disposable loopback TLS.

PYTHONPATH=. CHROME=/path/to/chromium xvfb-run -a python3 -B evidence/mobile/test_native_thread_chooser_tls.py

Only the static HTML document is supplied by the test. All pairing and consent
status requests pass through a real open loopback TLS connection. No real
device, provider, SEND proof, remote access, or deployed app is represented.
"""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import gc
import os
import time
import tkinter as tk
import unittest
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from assistant_desktop import AssistantWindow
from assistant_store import AssistantStore
from mobile_model_browser_bootstrap import BOOTSTRAP, STATUS
from mobile_native_thread_access import open_native_thread_access
from mobile_readonly_protocol import CLAIM_ROUTE, REDEEM_ROUTE, COOKIE_NAME
from server import Workbench
import test_mobile_browser_proof_bootstrap_tls as existing
import test_mobile_pairing_ui_tls as shell


class NativeChooserBrowserTLS(unittest.TestCase):
    post = existing.MobileModelBrowserProofTLS.post
    issue = existing.MobileModelBrowserProofTLS.issue

    def test_real_pair_allow_and_revoke_across_native_and_browser(self):
        # A release gate: lack of display, Chromium or OpenSSL is not a pass.
        exe = os.environ.get("CHROME")
        self.assertTrue(exe and Path(exe).is_file(), "CHROME must point to verified Chromium")
        self.assertTrue(existing.OPENSSL, "OpenSSL is required for isolated TLS")
        root = tk.Tk()
        self.addCleanup(gc.collect)
        self.addCleanup(root.destroy)
        directory = Path(self.enterContext(TemporaryDirectory(prefix="dot-native-phone-")))
        cert, key, pin = existing._make_tls_assets(directory)
        db = directory / "fixture.sqlite"
        data = AssistantStore(db)
        self.addCleanup(data.close)
        work = Workbench(db)
        self.addCleanup(work.close)
        shared = data.new_thread("本地合成的周末计划")
        private = data.new_thread("不应出现在权限框中")
        playwright = self.enterContext(sync_playwright())
        browser = playwright.chromium.launch(executable_path=exe, args=[
            "--disable-background-networking", "--disable-quic",
            f"--ignore-certificate-errors-spki-list={pin}"])
        self.addCleanup(browser.close)
        with existing._listen(cert, key, data, work, shared["id"], lambda: int(time.time())) as host:
            access = open_native_thread_access(enabled=True, assistant=data, controls=host.controls)
            with patch.object(root, "after"):
                app = AssistantWindow(root, SimpleNamespace(port=1), mobile_thread_access=access)
            # Exercise normal Listbox selection without making unrelated desktop
            # requests to a synthetic, non-running desktop HTTP server.
            app.thread_rows = [shared, private]
            for row in app.thread_rows:
                app.threads.insert("end", row["title"])
            def choose(index):
                app.threads.selection_clear(0, "end")
                app.threads.selection_set(index)
                with patch.object(app, "load_history"), patch.object(app, "load_chat_proposals"), \
                     patch.object(app, "load_tracked_turn"):
                    app.select_thread()
                self.assertEqual(app.chat_id, app.thread_rows[index]["id"])
            choose(0)
            app.mobile_button.invoke()
            panel = app._mobile_dialog
            stable = root.winfo_children()
            app.mobile_button.invoke()
            self.assertEqual(root.winfo_children(), stable)
            context = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True,
                                          has_touch=True, service_workers="block")
            context.add_init_script(shell.INIT.replace(shell.CLAIM, CLAIM_ROUTE).replace(shell.REDEEM, REDEEM_ROUTE))
            page = context.new_page()
            static_url = host.origin + "/fixture/owner-pairing-presentation"
            page.route(static_url, lambda route: route.fulfill(status=200,
                content_type="text/html; charset=utf-8", body=shell.HTML))
            page.goto(static_url)
            # Start the invitation only once the browser document has loaded.
            with patch("mobile_pairing_dialog.messagebox.askyesno", return_value=True):
                panel._invite_button.invoke()
            page.get_by_label("邀请码", exact=True).fill(panel._invite_secret.get())
            page.get_by_role("button", name="发送配对请求").tap()
            expect(page.get_by_role("heading", name="请在电脑上核对")).to_be_visible()
            panel._refresh()
            code = page.locator("#pairCode").inner_text()
            self.assertTrue(panel._desk_code.get() == "本机显示：" + code)
            panel._phone_code.set(code)
            # The waiting page polls automatically. After native approval it
            # can redeem and hide the retry button before Playwright can tap it.
            # Wait for the actual successful browser request instead.
            with page.expect_response(lambda response: response.url == host.origin + REDEEM_ROUTE
                                      and response.status == 200, timeout=15000):
                panel._approve_button.invoke()
            expect(page.get_by_role("heading", name="测试配对已完成")).to_be_visible()
            cookie, = context.cookies([host.origin])
            self.assertEqual((cookie["name"], cookie["httpOnly"], cookie["secure"]), (COOKIE_NAME, True, True))
            panel._refresh()
            phone, = host.workspace.pairing.snapshot().phones
            manage = panel._thread_buttons[phone.device_id]
            host.new_key()
            denied = (403, {"status": "denied"})
            manage.invoke()
            self.assertIsNone(panel._thread_dialog)
            self.assertEqual(self.post(page, BOOTSTRAP), denied)
            # Already separately authorized status scope. The chooser never
            # populates it; status sharing is not a consent to use the model.
            self.assertTrue(host.workspace.replace_status_scope(phone.device_id,
                            thread_ids=frozenset({shared["id"]}), confirmed=True))
            manage.invoke()
            old = panel._thread_dialog
            self.assertEqual(old._target.thread_label, shared["title"])
            choose(1)
            manage.invoke()
            self.assertFalse(old.winfo_exists())
            self.assertIsNone(panel._thread_dialog)
            self.assertEqual(self.post(page, BOOTSTRAP), denied)
            choose(0)
            manage.invoke()
            dialog = panel._thread_dialog
            with patch("mobile_model_consent_dialog.messagebox.askyesno", return_value=False):
                dialog._allow_button.invoke()
            self.assertEqual(self.post(page, BOOTSTRAP), denied)
            def switch_while_confirming(*args, **kwargs):
                choose(1)
                return True
            with patch("mobile_model_consent_dialog.messagebox.askyesno", side_effect=switch_while_confirming):
                dialog._allow_button.invoke()
            self.assertEqual(self.post(page, BOOTSTRAP), denied)
            self.assertTrue(dialog._allow_button.instate(["disabled"]))
            choose(0)
            manage.invoke()
            dialog = panel._thread_dialog
            with patch("mobile_model_consent_dialog.messagebox.askyesno", return_value=True) as confirm:
                dialog._allow_button.invoke()
            self.assertEqual(confirm.call_args.kwargs["default"], "no")
            self.assertIn(shared["title"], confirm.call_args.args[1])
            self.assertNotIn(private["title"], confirm.call_args.args[1])
            proof = self.issue(page)
            self.assertEqual(self.post(page, STATUS, proof=proof), (200, {"status": "ready"}))
            with patch("mobile_model_consent_dialog.messagebox.askyesno", return_value=True):
                dialog._revoke_button.invoke()
            self.assertEqual(self.post(page, STATUS, proof=proof), denied)
            self.assertEqual(self.post(page, BOOTSTRAP), denied)
            self.assertEqual(host.controls.snapshot(phone, shared["id"]).state, "available")
            self.assertEqual(host.controls.snapshot(phone, private["id"]).state, "not_shared")
            self.assertEqual(host.workspace.pairing.snapshot().phones, (phone,))
            self.assertTrue(page.evaluate("document.cookie === '' && !localStorage.length && !sessionStorage.length"))
            self.assertTrue(page.evaluate("document.documentElement.scrollWidth<=innerWidth"))
            panel.destroy()
            context.close()


if __name__ == "__main__":
    unittest.main()

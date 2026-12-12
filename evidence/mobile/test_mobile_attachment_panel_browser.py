"""Actual Chromium gestures on the explicitly opted-in loopback phone panel.

CHROME=/usr/bin/chromium PYTHONPATH=. python -B evidence/mobile/test_mobile_attachment_panel_browser.py
No browser credentials injected; all files, TLS material, and model replies are synthetic.
"""
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from playwright.sync_api import expect

import mobile_first_party_host as listener
from mobile_first_party_attachment_protocol import ATTACHMENT_BOOTSTRAP_ROUTE, ATTACHMENT_UPLOAD_ROUTE
from mobile_first_party_host import LoopbackAttachmentBatch
import test_mobile_first_party_attachment_host_tls as mounted
import test_mobile_first_party_host_tls as secured


PICKED = tuple({"name": name, "mimeType": "text/plain", "buffer": body}
               for name, body in mounted.FILES)


class PhoneAttachmentPanelBrowser(unittest.TestCase):
    setUp = secured.FirstPartyListenerTLS.setUp
    open = secured.FirstPartyListenerTLS.open
    browser = secured.FirstPartyListenerTLS.browser
    post = secured.FirstPartyListenerTLS.post
    pair = secured.FirstPartyListenerTLS.pair
    send = secured.FirstPartyListenerTLS.send
    raw = secured.FirstPartyListenerTLS.raw
    port = staticmethod(secured.FirstPartyListenerTLS.port)
    task = mounted.BrowserAttachmentHostTLS.task
    task_counts = mounted.BrowserAttachmentHostTLS.task_counts
    finished = mounted.BrowserAttachmentHostTLS.finished

    def mounted(self, port, task):
        return self.open(port, loopback_attachment_batch=LoopbackAttachmentBatch(task, 3),
                         confirm_loopback_attachments=True)

    @staticmethod
    def card(page):
        return page.locator("#attachment-panel")

    @staticmethod
    def status(page):
        return page.locator("#attachment-status")

    def ready(self, host, width):
        context, page = self.browser(host, width)
        expect(self.card(page)).to_be_hidden()
        phone = self.pair(host, page, context, allow=False)
        expect(self.card(page)).to_be_hidden()
        self.assertIs(host.attachment_controls.grant(phone, confirmed=True), True)
        page.get_by_role("button", name="检查连接", exact=True).tap()
        expect(self.card(page)).to_be_visible()
        expect(self.card(page).get_by_role("heading", name="发送附件", exact=True)).to_be_visible()
        expect(self.card(page).get_by_text("0 / 3 已收到", exact=True)).to_be_visible()
        return context, page, phone

    def pick(self, page, payloads):
        with page.expect_file_chooser() as chooser:
            self.card(page).get_by_role("button", name="选择附件", exact=True).tap()
        chooser.value.set_files(list(payloads))

    def send_selected(self, page):
        self.card(page).get_by_role("button", name="上传 3 个附件", exact=True).tap()

    def viewport(self, page, width):
        sizes = page.evaluate("""() => ({width: innerWidth, content: document.documentElement.scrollWidth,
          card: document.querySelector('#attachment-panel').getBoundingClientRect().width,
          touch: [...document.querySelectorAll('#attachment-panel button:not([hidden])')]
            .map(e => e.getBoundingClientRect().height)})""")
        self.assertEqual(sizes["width"], width)
        self.assertLessEqual(sizes["content"], width)
        self.assertLessEqual(sizes["card"], width)
        self.assertTrue(all(value >= 44 for value in sizes["touch"]))

    def snapshot(self, page, name):
        output = os.environ.get("DOT_ATTACHMENT_EVIDENCE_DIR")
        if output:
            self.card(page).screenshot(path=Path(output) / (name + ".png"), animations="disabled")

    def test_default_page_has_no_attachment_probe_or_panel(self):
        with self.open(1) as host:
            _, page = self.browser(host, 390)
            observed = []

            def track(request):
                if request.url.endswith((ATTACHMENT_BOOTSTRAP_ROUTE, ATTACHMENT_UPLOAD_ROUTE)):
                    observed.append(request.url)

            page.on("request", track)
            with page.expect_response(lambda r: r.url.endswith("/api/mobile/chat/bootstrap")):
                page.reload(wait_until="domcontentloaded")
            expect(self.card(page)).to_be_hidden()
            self.assertEqual(observed, [])

    def test_missing_browser_lock_is_unavailable_without_any_write(self):
        task = self.task()
        with self.mounted(1, task) as host:
            context, page = self.browser(host, 390)
            context.add_init_script("Object.defineProperty(navigator, 'locks', {value: undefined})")
            page.reload(wait_until="domcontentloaded")
            phone = self.pair(host, page, context, allow=False)
            self.assertIs(host.attachment_controls.grant(phone, confirmed=True), True)
            page.get_by_role("button", name="检查连接", exact=True).tap()
            expect(self.status(page)).to_contain_text("此浏览器无法锁定本次上传")
            expect(self.card(page).get_by_role("button", name="选择附件", exact=True)).to_be_hidden()
            expect(self.card(page).get_by_role("button", name="上传 3 个附件", exact=True)).to_be_hidden()
            self.assertEqual(self.task_counts(task), (0, 0, 1, 0))

    def test_320px_cancel_then_choose_three_and_send_once_using_actual_controls(self):
        task = self.task()
        with secured._synthetic_provider(lambda _: 200) as (port, model), self.mounted(port, task) as host:
            _, page, phone = self.ready(host, 320)
            self.viewport(page, 320)
            odd = {"name": '<img src=x onerror=alert(1)>.txt', "mimeType": "text/plain", "buffer": b"literal"}
            self.pick(page, (*PICKED[:1], odd))
            expect(self.status(page)).to_contain_text("还需选择 1 个")
            self.assertEqual(page.locator("#attachment-files img").count(), 0)
            expect(self.card(page).get_by_text(odd["name"], exact=True)).to_be_visible()
            expect(self.card(page).get_by_role("button", name="上传 3 个附件", exact=True)).to_be_hidden()
            self.card(page).get_by_role("button", name="取消选择", exact=True).tap()
            expect(self.card(page).get_by_role("button", name="选择附件", exact=True)).to_be_focused()
            expect(self.card(page).get_by_role("list", name="本页所选文件")).to_be_hidden()
            self.assertEqual(self.task_counts(task), (0, 0, 1, 0))

            self.pick(page, PICKED)
            listed = self.card(page).get_by_role("list", name="本页所选文件")
            expect(listed.get_by_role("listitem")).to_have_count(3)
            expect(self.card(page).get_by_role("button", name="上传 3 个附件", exact=True)).to_be_focused()
            self.viewport(page, 320)
            self.snapshot(page, "320-selected")
            self.send_selected(page)
            expect(self.status(page)).to_contain_text("电脑已收齐 3 个附件")
            expect(self.status(page)).to_be_focused()
            expect(listed).to_be_hidden()
            self.assertEqual(self.finished(task)["mode"], "literal-fields")
            self.assertEqual(self.task_counts(task), (3, 1, 1, 1))
            self.assertEqual(model(), ())
            self.assertTrue(page.evaluate("document.cookie === '' && !localStorage.length && !sessionStorage.length"))
            self.assertEqual(page.locator("#attachment-picker").input_value(), "")
            self.viewport(page, 320)
            self.snapshot(page, "320-received")

            self.assertEqual(host.owner_controls.allow(phone, self.shared, confirmed=True).state, "allowed")
            page.get_by_role("button", name="检查连接", exact=True).tap()
            expect(page.get_by_role("textbox", name="想接着说点什么？")).to_be_enabled()
            self.send(page, "同一页面的普通聊天仍然可用。")
            expect(page.locator("[data-el=reply]")).to_have_text(secured._ANSWER)
            self.assertEqual(len(model()), 1)

    def test_390px_lost_receipt_retries_same_id_and_reloaded_partial_does_not_allow_mixing(self):
        task = self.task()
        with self.mounted(1, task) as host:
            context, page, _ = self.ready(host, 390)
            attempts, dropped, browser_requests = [], [], []
            page.on("request", lambda request: browser_requests.append(
                "upload" if request.url.endswith(ATTACHMENT_UPLOAD_ROUTE) else "boot")
                if request.url.endswith((ATTACHMENT_UPLOAD_ROUTE, ATTACHMENT_BOOTSTRAP_ROUTE)) else None)
            native = host.attachment_controls._admission._browser_receive
            original_send = listener._send

            def observe(port, session, proof, event, filename, data):
                attempts.append(event)
                return native(port, session, proof, event, filename, data)

            def lose_first_ack(connection, reply):
                if reply.status == 200 and ("Content-Type", "application/json") in reply.headers:
                    payload = json.loads(reply.body)
                    if type(payload) is dict and set(payload) == {"expected", "received", "state", "duplicate"}:
                        if payload["received"] == 1 and not payload["duplicate"] and not dropped:
                            dropped.append(True)
                            return  # Real socket closes with no receipt; app already committed.
                return original_send(connection, reply)

            with patch.object(host.attachment_controls._admission, "_browser_receive", side_effect=observe), patch(
                    "mobile_first_party_host._send", side_effect=lose_first_ack):
                self.pick(page, PICKED)
                self.send_selected(page)
                retry = self.card(page).get_by_role("button", name="重试未确认的附件", exact=True)
                expect(retry).to_be_focused()
                self.assertEqual(self.task_counts(task), (1, 0, 1, 0))
                self.assertEqual(len(attempts), 1)
                self.viewport(page, 390)
                self.snapshot(page, "390-retry")

                reloaded = context.new_page()
                try:
                    reloaded.goto(host.origin + secured.PAGE, wait_until="domcontentloaded")
                    reloaded.reload(wait_until="domcontentloaded")
                    expect(self.status(reloaded)).to_contain_text("请回到原页面继续")
                    expect(self.card(reloaded).get_by_text("1 / 3 已收到", exact=True)).to_be_visible()
                    expect(self.card(reloaded).get_by_role("button", name="选择附件", exact=True)).to_be_hidden()
                    expect(self.card(reloaded).get_by_role("button", name="上传 3 个附件", exact=True)).to_be_hidden()
                finally:
                    reloaded.close()
                page.bring_to_front()
                expect(retry).to_be_visible()
                retry.tap()
                try:
                    expect(self.status(page)).to_contain_text("电脑已收齐 3 个附件")
                except AssertionError as exc:
                    raise AssertionError(f"retry milestones: attempts={len(attempts)}, "
                                         f"request kinds={browser_requests}, task counts={self.task_counts(task)}") from exc
                self.assertEqual(self.finished(task)["mode"], "literal-fields")
                self.assertEqual(self.task_counts(task), (3, 1, 1, 1))
                self.assertEqual(attempts[:2], [attempts[0]] * 2)
                self.assertEqual(len(set(attempts)), 3)
                self.assertEqual(len(attempts), 4)

    def test_430px_stale_selection_cannot_cross_grant_change_or_revocation(self):
        task = self.task()
        with self.mounted(1, task) as host:
            _, page, phone = self.ready(host, 430)
            owner = host.attachment_controls
            choose = self.card(page).get_by_role("button", name="选择附件", exact=True)
            self.pick(page, PICKED)
            self.viewport(page, 430)
            self.assertIs(owner.revoke(phone, confirmed=True), True)
            self.assertIs(owner.grant(phone, confirmed=True), True)
            self.send_selected(page)
            expect(choose).to_be_visible()
            self.assertEqual(self.task_counts(task), (0, 0, 1, 0))
            expect(self.card(page).get_by_text(mounted.FILES[0][0], exact=True)).to_have_count(0)

            self.pick(page, PICKED)
            self.assertIs(owner.revoke(phone, confirmed=True), True)
            self.send_selected(page)
            expect(self.card(page)).to_be_hidden()
            self.assertEqual(self.task_counts(task), (0, 0, 1, 0))
            self.assertEqual(page.locator("#attachment-picker").input_value(), "")


if __name__ == "__main__":
    unittest.main(verbosity=2)

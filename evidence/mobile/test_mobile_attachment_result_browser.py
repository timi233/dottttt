"""Real Chromium + isolated private TLS; no handset, external model or account."""
from contextlib import closing, contextmanager
import os
from pathlib import Path
from threading import local
from time import monotonic, sleep
from unittest import TestCase, main
from unittest.mock import patch

from playwright.sync_api import expect

from mobile_first_party_attachment_protocol import (
    ATTACHMENT_RESULT_BOOTSTRAP_HEADER, ATTACHMENT_RESULT_BOOTSTRAP_ROUTE,
    ATTACHMENT_RESULT_READ_HEADER, ATTACHMENT_RESULT_READ_ROUTE,
)
from server import Problem
import test_mobile_attachment_panel_browser as panel
import test_mobile_first_party_host_tls as secured


class SamePairedConversationResult(TestCase):
    setUp = panel.PhoneAttachmentPanelBrowser.setUp
    open = panel.PhoneAttachmentPanelBrowser.open
    browser = panel.PhoneAttachmentPanelBrowser.browser
    post = panel.PhoneAttachmentPanelBrowser.post
    pair = panel.PhoneAttachmentPanelBrowser.pair
    send = panel.PhoneAttachmentPanelBrowser.send
    raw = panel.PhoneAttachmentPanelBrowser.raw
    port = staticmethod(panel.PhoneAttachmentPanelBrowser.port)
    task = panel.PhoneAttachmentPanelBrowser.task
    task_counts = panel.PhoneAttachmentPanelBrowser.task_counts
    finished = panel.PhoneAttachmentPanelBrowser.finished
    mounted = panel.PhoneAttachmentPanelBrowser.mounted
    card = staticmethod(panel.PhoneAttachmentPanelBrowser.card)
    status = staticmethod(panel.PhoneAttachmentPanelBrowser.status)
    ready = panel.PhoneAttachmentPanelBrowser.ready
    pick = panel.PhoneAttachmentPanelBrowser.pick
    send_selected = panel.PhoneAttachmentPanelBrowser.send_selected
    viewport = panel.PhoneAttachmentPanelBrowser.viewport

    @staticmethod
    def output(page):
        return page.locator("#attachment-result")

    def check(self, page):
        page.get_by_role("button", name="检查连接", exact=True).tap()

    def open_result(self, page):
        self.output(page).get_by_role("button", name="查看结果", exact=True).tap()

    def record(self, page):
        records = []
        page.on("request", lambda request: records.append(request.url) if request.url.endswith((
            ATTACHMENT_RESULT_BOOTSTRAP_ROUTE, ATTACHMENT_RESULT_READ_ROUTE)) else None)
        return records

    def test_320_actual_separate_approval_click_shows_one_result_in_same_conversation(self):
        task = self.task()
        with secured._synthetic_provider(lambda _: 200) as (port, model), self.mounted(port, task) as host:
            owner = host.attachment_controls
            _, page, phone = self.ready(host, 320)
            calls = self.record(page)
            self.assertFalse(owner.grant_result(phone, confirmed=True))
            expect(self.output(page)).to_be_hidden()
            self.pick(page, panel.PICKED)
            self.send_selected(page)
            expect(self.status(page)).to_contain_text("收齐不代表处理完成")
            self.assertEqual(self.finished(task)["mode"], "literal-fields")
            self.assertFalse(owner.grant_result(phone))
            self.assertEqual(self.post(page, ATTACHMENT_RESULT_BOOTSTRAP_ROUTE, {},
                                      {ATTACHMENT_RESULT_BOOTSTRAP_HEADER: "v1"}), (403, secured.DENIED))
            expect(self.output(page)).to_be_hidden()
            self.assertEqual(self.app.history(self.shared), [])
            self.assertEqual(model(), ())
            self.assertTrue(owner.grant_result(phone, confirmed=True))
            self.check(page)
            expect(self.output(page)).to_be_visible()
            self.assertFalse(any(url.endswith(ATTACHMENT_RESULT_READ_ROUTE) for url in calls))
            fields = self.output(page).get_by_role("list", name="已授权的字段核对结果")
            expect(fields).to_be_hidden()
            self.open_result(page)
            expect(fields.get_by_role("listitem")).to_have_count(3)
            expect(fields.get_by_text("本地-003", exact=True)).to_be_visible()
            expect(fields.get_by_text("附件 1 · 第 1 行", exact=True)).to_be_visible()
            expect(fields.get_by_text("甲", exact=True)).to_be_visible()
            expect(fields.get_by_text("周二", exact=True)).to_be_visible()
            expect(self.output(page).get_by_role("heading")).to_be_focused()
            self.assertFalse(any(name in fields.inner_text() for name in ("第一份", ".log", "SHA", "原文：")))
            self.assertEqual(self.app.history(self.shared), [])
            self.assertEqual(self.task_counts(task), (3, 1, 1, 1))
            self.assertTrue(page.evaluate("document.cookie === '' && !localStorage.length && !sessionStorage.length"))
            self.viewport(page, 320)
            output = os.environ.get("DOT_ATTACHMENT_RESULT_IMAGES")
            if output:
                self.card(page).screenshot(path=Path(output) / "320-attachment-result.png", animations="disabled")

            self.assertEqual(host.owner_controls.allow(phone, self.shared, confirmed=True).state, "allowed")
            self.check(page)
            expect(page.get_by_role("textbox", name="想接着说点什么？")).to_be_enabled()
            self.send(page, "附件任务没写进聊天。")
            expect(page.locator("[data-el=reply]")).to_have_text(secured._ANSWER)
            self.assertEqual(len(model()), 1)
            self.assertEqual(len(self.app.history(self.shared)), 2)
            self.assertEqual(fields.get_by_role("listitem").count(), 3)

    def test_offline_batch_result_refresh_explains_desktop_actions_without_disclosure(self):
        task = self.task()
        with self.mounted(1, task) as host:
            context, page, phone = self.ready(host, 320)
            self.pick(page, panel.PICKED)
            self.send_selected(page)
            expect(self.status(page)).to_contain_text("收齐不代表处理完成")
            context.set_offline(True)
            self.assertEqual(self.finished(task)["mode"], "literal-fields")
            self.assertTrue(host.attachment_controls.grant_result(phone, confirmed=True))
            seen = []
            page.on("request", lambda request: seen.append(request.url))
            context.set_offline(False)
            page.reload()
            output = self.output(page)
            expect(output.get_by_role("button", name="查看结果", exact=True)).to_be_visible()
            fields = output.get_by_role("list", name="已授权的字段核对结果")
            expect(fields).to_be_hidden()
            self.assertFalse(any(url.endswith(ATTACHMENT_RESULT_READ_ROUTE) for url in seen))
            self.open_result(page)
            expect(fields.get_by_role("listitem")).to_have_count(3)
            expect(fields.get_by_text("本地-003", exact=True)).to_be_visible()
            expect(output.get_by_text("附件 1 · 第 1 行", exact=True)).to_be_visible()
            expect(output).to_contain_text("在电脑上打开同一项任务")
            expect(output).to_contain_text("「原始附件」")
            expect(output).to_contain_text("「查看原文」")
            expect(output).to_contain_text("「下载结果与来源（Markdown）」")
            self.assertEqual(output.locator("a, [download]").count(), 0)
            self.assertFalse(any(f["name"] in output.inner_text() for f in panel.PICKED))
            self.assertEqual(sum(url.endswith(ATTACHMENT_RESULT_READ_ROUTE) for url in seen), 1)
            self.assertFalse(any(url.endswith(panel.ATTACHMENT_UPLOAD_ROUTE) or "/api/tasks/" in url
                                 for url in seen))
            self.assertEqual(self.app.history(self.shared), [])
            self.assertEqual(self.task_counts(task), (3, 1, 1, 1))
            self.viewport(page, 320)

        # Follow the named actions on the real desktop route, in a separate context
        # without the phone cookie. Reopen the same disposable DB after the owner stops.
        self.work.close()
        self.app.close()
        from evidence.browser.test_chat_attachment_batches_browser import service
        with service(self.db, "") as (port, _), closing(context.browser.new_context()) as desktop:
            tab = desktop.new_page()
            origin = f"http://127.0.0.1:{port}"
            tab.goto(origin + "/assistant")
            # The workbench opens in a separate, opener-free tab so that a
            # user's chat and drafts stay on their original page.
            # The fresh context owns just this chat; capture its new page
            # even when rel=noopener disconnects the browser's popup opener.
            deadline = monotonic() + 30
            with desktop.expect_page(timeout=30_000) as opened:
                tab.get_by_role("link", name="多附件工作台", exact=False).click()
            workbench = opened.value
            try:
                remaining = (deadline - monotonic()) * 1000
                self.assertGreater(remaining, 0, "workbench page missed its original navigation budget")
                workbench.wait_for_url(origin + "/", wait_until="domcontentloaded", timeout=remaining)
                self.assertEqual(workbench.url, origin + "/")
                self.assertTrue(workbench.evaluate("window.opener === null"))
                self.assertEqual(tab.url, origin + "/assistant")
                expect(tab.locator("#chat")).to_be_visible()
                workbench.locator("#list").get_by_role("button", name=panel.mounted.COMMAND, exact=False).click()
                workbench.locator("#hashes summary").click()
                for file in panel.PICKED:
                    workbench.get_by_role("button", name="查看原文：" + file["name"], exact=True).click()
                    expect(workbench.locator("#sourceBody")).to_have_text(file["buffer"].decode(), use_inner_text=False)
                with workbench.expect_download() as saved:
                    workbench.get_by_role("link", name="下载结果与来源（Markdown）", exact=True).click()
                self.assertEqual(saved.value.suggested_filename, "workbench-result.md")
                exported = saved.value.path().read_text(encoding="utf-8")
                self.assertTrue(all(file["name"] in exported for file in panel.PICKED))
                self.assertIn("本地-003", exported)
                self.assertEqual(tab.url, origin + "/assistant")
            finally:
                workbench.close()

    def test_390_revoke_between_native_read_and_reply_then_fresh_regrant_and_revoke(self):
        task = self.task()
        with self.mounted(1, task) as host:
            _, page, phone = self.ready(host, 390)
            owner = host.attachment_controls
            self.pick(page, panel.PICKED)
            self.send_selected(page)
            expect(self.status(page)).to_contain_text("电脑已收齐 3 个附件")
            self.finished(task)
            self.assertTrue(owner.grant_result(phone, confirmed=True))
            self.check(page)
            expect(self.output(page)).to_be_visible()
            received = local()
            admission = owner._admission
            native_section, native_read = admission._section, admission._read_completed_result
            revoked = []

            def read_pending(*args):
                rows = native_read(*args)
                if rows is not None:
                    received.value = True
                return rows

            @contextmanager
            def revoke_after_read():
                if getattr(received, "value", False):
                    received.value = False
                    revoked.append(owner.revoke_result(phone, confirmed=True))
                with native_section() as section:
                    yield section

            with patch.object(admission, "_section", new=revoke_after_read), \
                 patch.object(admission, "_read_completed_result", new=read_pending):
                with page.expect_response(lambda r: r.url.endswith(ATTACHMENT_RESULT_READ_ROUTE),
                                          timeout=6000) as result:
                    self.open_result(page)
                # The page deliberately aborts the fetch as soon as it
                # sees a denial. Do not await its cancelled body; the
                # protocol regression separately checks fixed denial bytes.
                self.assertEqual(result.value.status, 403)
            self.assertEqual(revoked, [True])
            expect(self.output(page)).to_be_hidden()
            expect(self.output(page).get_by_text("周二")).to_have_count(0)

            self.assertTrue(owner.grant_result(phone, confirmed=True))
            self.check(page)
            expect(self.output(page)).to_be_visible()
            self.open_result(page)
            expect(self.output(page).get_by_text("周二", exact=True)).to_be_visible()
            self.assertTrue(owner.revoke_result(phone, confirmed=True))
            self.check(page)
            expect(self.output(page)).to_be_hidden()
            expect(self.output(page).get_by_text("周二")).to_have_count(0)
            self.assertEqual(self.task_counts(task), (3, 1, 1, 1))

    def test_430_failed_batch_does_not_display_result_or_claim_completion(self):
        task = self.task()
        with self.mounted(1, task) as host:
            _, page, phone = self.ready(host, 430)
            self.pick(page, panel.PICKED)
            with patch.object(self.work.core, "read_bytes", side_effect=Problem(500, "synthetic-secret")):
                self.send_selected(page)
                expect(self.status(page)).to_contain_text("收齐不代表处理完成")
                deadline = monotonic() + 5
                while self.work.status(task)["state"] != "failed" and monotonic() < deadline:
                    sleep(.01)
                self.assertEqual(self.work.status(task)["state"], "failed")
            self.assertFalse(host.attachment_controls.grant_result(phone, confirmed=True))
            self.check(page)
            expect(self.output(page)).to_be_hidden()
            self.assertNotIn("synthetic-secret", page.locator("body").inner_text())
            self.viewport(page, 430)

    def test_default_listener_does_not_probe_or_mount_result(self):
        with self.open(1) as host:
            self.assertIsNone(host.attachment_controls)
            context, page = self.browser(host, 390)
            calls = self.record(page)
            self.pair(host, page, context, allow=False)
            self.check(page)
            expect(self.output(page)).to_be_hidden()
            self.assertEqual(calls, [])
            for route, header in ((ATTACHMENT_RESULT_BOOTSTRAP_ROUTE, ATTACHMENT_RESULT_BOOTSTRAP_HEADER),
                                  (ATTACHMENT_RESULT_READ_ROUTE, ATTACHMENT_RESULT_READ_HEADER)):
                self.assertEqual(self.post(page, route, {}, {header: "v1"}), (403, secured.DENIED))


if __name__ == "__main__":
    main(verbosity=2)

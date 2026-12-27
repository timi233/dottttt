"""From one saved conversation, compare three existing source affordances.

All documents/downloads are synthetic and stay on the loopback-only fixture.
Only the preexisting local file handlers are exercised; no Office app opens.
"""
from contextlib import contextmanager
from hashlib import sha256
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest import TestCase, skipUnless
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright

from assistant_desktop import AssistantAPI, BASE, ChatAttachmentBatch, read_chat_attachments, submit_chat_attachments, thread_path
from evidence.browser.test_chat_attachment_batches_browser import service
from evidence.browser.test_proactive_crash_browser import open_notice_task
from evidence.browser.test_xlsx_filter_browser import QUERY as EXCEL_QUERY, ordinary_sheet
from test_docx_evidence import QUERY as WORD_QUERY, document


TITLE = "合成原会话 · 原件核对"
DECOY = "合成其他会话"
WORD = "负责人：WORD-PARAGRAPH-SYNTHETIC"
TEXT = "负责人：TEXT-ANSWER-SYNTHETIC\n备注：TEXT-ORIGINAL-ONLY\n"
TEXT_SECOND = "备注：SECOND-SAME-NAME-SYNTHETIC\n"
CASES = (
    ("word", "交接正文.docx", WORD_QUERY,
     document(*(f"说明 {i:02d}：合成段落" for i in range(1, 45)), WORD)),
    ("excel", "项目清单.xlsx", EXCEL_QUERY, ordinary_sheet()),
    ("text", "原始记录.txt", "查原文字段：负责人", TEXT.encode()),
)


@skipUnless(os.environ.get("CHROME"), "requires an existing Chromium binary")
class SavedConversationSourceActions(TestCase):
    def stored_tasks(self, port, home):
        # Seed exactly the normal local desktop receipt protocol, not SQL.
        api = AssistantAPI(port)
        other, owner = [api.request(BASE + "/threads", {"title": title})["id"] for title in (DECOY, TITLE)]
        self.assertIs(api.request(BASE)["model_enabled"], False)
        records = {}
        for kind, filename, query, raw in CASES:
            path = home / filename
            path.write_bytes(raw)
            paths = [path]
            if kind == "text":
                second = home / "same-name" / filename
                second.parent.mkdir()
                second.write_text(TEXT_SECOND, encoding="utf-8")
                paths.append(second)
            batch = ChatAttachmentBatch(owner, query, uuid4().hex, read_chat_attachments(paths, ()))
            key, _ = submit_chat_attachments(api, batch, [])
            deadline = monotonic() + 7
            while (row := api.task(key))["state"] not in {"complete", "failed"} and monotonic() < deadline:
                sleep(.02)
            self.assertEqual(row["state"], "complete", row.get("error"))
            records[kind] = key, row["result"]
        self.assertEqual(api.request(thread_path(owner))["messages"], [])
        self.assertEqual(api.request(thread_path(other) + "/task-links"), {"tasks": []})
        return records, owner, other

    def transfer(self, page, control, name):
        with page.expect_download() as event:
            control.click()
        artefact = event.value
        self.assertIsNone(artefact.failure())
        self.assertEqual(artefact.suggested_filename, name)
        return Path(artefact.path()).read_bytes()

    @contextmanager
    def from_conversation(self, page, origin, key, query):
        page.goto(origin + "/assistant")
        page.locator("#threads").get_by_role("button", name=DECOY, exact=True).click()
        expect(page.locator("#linkedTaskTray")).to_be_hidden()
        page.locator("#threads").get_by_role("button", name=TITLE, exact=True).click()
        expect(page.locator("#chatTitle")).to_have_text(TITLE)
        card = page.locator(f'#linkedTaskList [data-inline-batch="{key}"]')
        expect(card).to_contain_text(query)
        handle = card.get_by_role("link", name="原件与导出（新标签页）", exact=True)
        expect(handle).to_have_attribute("href", "/#task=" + key)
        with open_notice_task(page, handle, origin + "/#task=" + key) as workbench:
            expect(workbench.locator("#state")).to_have_text("已完成")
            expect(workbench.locator("#instruction")).to_have_text(query)
            yield workbench

    def check_word(self, page, filename):
        jump = page.get_by_role("button", name="查看附件 1 · 正文第 45 段", exact=True)
        expect(jump).to_be_visible()
        jump.press("Enter")
        mark = page.locator("#sourceBody mark")
        expect(mark).to_have_text("正文第 45 段：" + WORD)
        expect(mark).to_be_focused()
        expect(page.locator("#sourceStatus")).to_contain_text("定位到 Word 正文第 45 段")
        self.assertGreater(page.locator("#sourceBody").evaluate("(el)=>el.scrollTop"), 0)
        page.locator("#sourceClose").click()
        expect(jump).to_be_focused()
        page.get_by_role("button", name="查看原文：" + filename, exact=True).click()
        expect(page.locator("#sourceStatus")).to_contain_text("不是排版预览")
        expect(page.locator("#sourceBody")).to_contain_text("正文第 1 段：说明 01")
        expect(mark).to_have_count(0)
        expect(page.locator("#sources button")).to_have_count(1)
        expect(page.locator("#sources button")).to_have_text("查看原文")

    def check_excel(self, page, filename, raw):
        text = page.locator("#result").text_content()
        for literal in ("项目!A3", "T01", "项目!B3", "项目!A4", "T02", "项目!B4", "通过"):
            self.assertIn(literal, text)
        self.assertNotIn("NEVER-OTHER-SHEET", text)
        expect(page.locator("#wordCitationLinks")).to_be_hidden()
        page.locator("#hashes summary").click()
        expect(page.locator("#sheetSourceHelp")).to_contain_text("表格下载后不会自动打开")
        expect(page.locator("#sources button")).to_have_count(1)
        expect(page.locator("#sources button")).to_have_text("下载原始表格")
        downloaded = self.transfer(page, page.get_by_role("button", name="下载原始表格：" + filename, exact=True), filename)
        self.assertEqual(downloaded, raw)
        expect(page.locator("#sourceStatus")).to_contain_text("未打开表格")
        expect(page.locator("#sourceBody")).to_be_hidden()
        return sha256(downloaded).hexdigest()

    def check_text(self, page, filename):
        expect(page.locator("#wordCitationLinks")).to_be_hidden()
        page.locator("#hashes summary").click()
        expect(page.locator("#sources button")).to_have_count(2)
        original = page.get_by_role("button", name="查看原文：附件 1 · " + filename, exact=True)
        second = page.get_by_role("button", name="查看原文：附件 2 · " + filename, exact=True)
        body, preview = page.locator("#sourceBody"), page.locator("#sourcePreview")
        original.press("Enter")
        expect(page.locator("#sourceStatus")).to_have_text("已核对原始字节的 SHA-256。")
        expect(body).to_be_focused()
        self.assertEqual(body.text_content(), TEXT)
        expect(body.locator("mark")).to_have_count(0)
        self.assertNotIn("TEXT-ORIGINAL-ONLY", page.locator("#result").text_content())

        line_number = page.get_by_role("textbox", name="原文行号")
        line_number.fill("2")
        line_number.press("Enter")
        mark = body.locator("mark")
        expect(mark).to_be_focused()
        expect(mark).to_have_text("备注：TEXT-ORIGINAL-ONLY")
        mark.dispatch_event("keydown", {"key": "Escape", "isComposing": True, "bubbles": True})
        expect(preview).to_be_visible()
        expect(mark).to_be_focused()
        page.keyboard.press("Escape")
        expect(preview).to_be_hidden()
        expect(original).to_be_focused()
        expect(original).to_have_attribute("aria-expanded", "false")
        expect(body).to_be_empty()

        second.press("Space")
        expect(body).to_be_focused()
        self.assertEqual(body.text_content(), TEXT_SECOND)
        page.keyboard.press("Escape")
        expect(preview).to_be_hidden()
        expect(second).to_be_focused()
        expect(original).not_to_be_focused()
        expect(second).to_have_attribute("aria-expanded", "false")

        # The same-origin response arrives after keyboard focus has moved away.
        route_pattern = "**/sources/0"
        anchor = page.locator("#downloadResult")
        moved = []
        def move_before_response(route):
            anchor.focus()
            moved.append(route.request.url)
            route.fallback()
        page.route(route_pattern, move_before_response)
        try:
            original.press("Enter")
            expect(body).to_be_visible()
            self.assertEqual(body.text_content(), TEXT)
            self.assertEqual(len(moved), 1)
            expect(anchor).to_be_focused()
            page.keyboard.press("Escape")
            expect(preview).to_be_visible()
            expect(anchor).to_be_focused()
        finally:
            page.unroute(route_pattern, move_before_response)

    def test_existing_receipts_preserve_supported_source_actions_after_cold_service_restart(self):
        pw = self.enterContext(sync_playwright())
        with TemporaryDirectory() as folder:
            home = Path(folder)
            db = home / "local.sqlite"
            browser = pw.chromium.launch(
                executable_path=os.environ["CHROME"], args=["--no-sandbox", "--no-proxy-server",
                    "--disable-background-networking", "--disable-component-update",
                    "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"])
            self.addCleanup(browser.close)
            exports, pids = {}, []
            for fresh in (True, False):
                with service(db, "") as (port, pid):
                    pids.append(pid)
                    api, origin = AssistantAPI(port), f"http://127.0.0.1:{port}"
                    if fresh:
                        records, owner, other = self.stored_tasks(port, home)
                    self.assertIs(api.request(BASE)["model_enabled"], False)
                    context = browser.new_context(accept_downloads=True, viewport={"width": 390 if not fresh else 1280, "height": 780})
                    unexpected, errors = [], []

                    def restrict(route):
                        call = route.request
                        if (not call.url.startswith(origin + "/")
                                or call.method == "POST" and "/sources/" not in call.url):
                            unexpected.append(call.url)
                            return route.abort()
                        return route.continue_()

                    context.route("**/*", restrict)
                    context.on("page", lambda tab: tab.on("pageerror", lambda error: errors.append(str(error))))
                    chat = context.new_page()
                    self.assertEqual({row["task_id"] for row in api.request(thread_path(owner) + "/task-links")["tasks"]},
                                     {pair[0] for pair in records.values()})
                    self.assertEqual(api.request(thread_path(other) + "/task-links"), {"tasks": []})
                    try:
                        for kind, filename, query, raw in CASES:
                            key, result = records[kind]
                            with self.subTest(kind=kind, restarted=not fresh), self.from_conversation(chat, origin, key, query) as page:
                                expect(page.locator("#hint")).to_have_text("原文字段核对 · 未调用模型")
                                self.assertEqual(api.task(key)["result"], result)
                                self.assertEqual(page.locator("#result").text_content(), result["text"])
                                if kind == "word":
                                    self.check_word(page, filename)
                                elif kind == "excel":
                                    self.assertEqual(self.check_excel(page, filename, raw), sha256(raw).hexdigest())
                                else:
                                    self.check_text(page, filename)
                                download = page.get_by_role("link", name="下载结果与来源（Markdown）", exact=True)
                                markdown = self.transfer(page, download, "workbench-result.md")
                                self.assertIn(result["text"].encode(), markdown)
                                self.assertIn(sha256(raw).hexdigest().encode(), markdown)
                                if kind == "text":
                                    self.assertNotIn(b"TEXT-ORIGINAL-ONLY", markdown)
                                if fresh:
                                    exports[kind] = markdown
                                else:
                                    self.assertEqual(markdown, exports[kind])
                                self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"))
                        self.assertEqual((unexpected, errors), ([], []))
                        self.assertEqual(len(api.tasks()), 3)
                        self.assertEqual(api.request(thread_path(owner))["messages"], [])
                    finally:
                        context.close()
            self.assertNotEqual(*pids)
            print("Three saved receipts, two processes: Word verified paragraph; Excel cells plus original-file download;"
                  " TXT full preview and separate Markdown export. No new work, model or external request.")

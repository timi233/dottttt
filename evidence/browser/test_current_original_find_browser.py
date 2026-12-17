"""The visible original, not the question or another attachment, is searched."""
from pathlib import Path
import os
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from desktop import LocalAPI
from evidence.office.xlsx_fixture import synthetic_workbook
from test_docx_evidence import document, item
from test_server import live
from test_word_check_reuse import wait_complete


PROMPT = "请总结这三份附件并判断 S-017 是否回访完成。"
WORD_NAME = "现场回单.docx"
WORD = document("S-017 已记录", "", "复核 S-017 🗂；小写 s-017 不同", "其他字段")
LOG = ("回访台账\r\n另一案号\r\nS-017 计划回访\r\n" + "x" * 130).encode()
FIND_LABEL = "在当前原文中查找"


@skipUnless(os.environ.get("CHROME"), "requires an existing Chromium")
class CurrentOriginalFindBrowser(TestCase):
    def test_find_only_current_verified_word_or_log_and_clear_without_requests(self):
        with TemporaryDirectory() as tmp, patch("server.ask_model", side_effect=AssertionError) as provider:
            db = Path(tmp) / "find.sqlite"
            pw = self.enterContext(sync_playwright())
            browser = pw.chromium.launch(executable_path=os.environ["CHROME"], args=[
                "--no-sandbox", "--no-proxy-server", "--disable-background-networking",
                "--disable-component-update", "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"])
            self.addCleanup(browser.close)
            page = browser.new_context(viewport={"width": 390, "height": 780}, accept_downloads=True).new_page()
            page.set_default_timeout(5000)
            requests, outside, errors, searched_requests = [], [], [], []
            page.on("pageerror", lambda error: errors.append(str(error)))

            def route(gate):
                req = gate.request
                if not req.url.startswith(origin + "/"):
                    outside.append(req.url)
                    return gate.abort()
                if req.method == "POST":
                    requests.append((req.url.removeprefix(origin), req.post_data))
                if any(term in req.url for term in ("S-017", "s-017", "正文第", "请总结")):
                    searched_requests.append(req.url)
                return gate.continue_()

            page.route("**/*", route)

            def find(term):
                field = page.get_by_role("textbox", name=FIND_LABEL)
                field.fill(term)
                field.press("Enter")
                return field

            def word_check():
                opener = page.get_by_role("button", name="查看原文：" + WORD_NAME)
                opener.press("Enter")
                expect(page.get_by_role("textbox", name=FIND_LABEL)).to_be_visible()
                original = page.locator("#sourceBody").text_content()
                count = len(requests)
                field = find("S-017")
                expect(field).to_be_focused()
                expect(page.locator("#sourceBody mark")).to_have_text("S-017")
                expect(page.locator("#sourceFindStatus")).to_have_text("第 1 处 · Word 正文第 1 段 · 共 2 处。")
                expect(page.get_by_role("button", name="上一处")).to_be_disabled()
                page.get_by_role("button", name="下一处").press("Enter")
                expect(page.locator("#sourceFindStatus")).to_have_text("第 2 处 · Word 正文第 3 段 · 共 2 处。")
                expect(page.get_by_role("button", name="下一处")).to_be_disabled()
                page.get_by_role("button", name="上一处").press("Enter")
                expect(page.locator("#sourceFindStatus")).to_have_text("第 1 处 · Word 正文第 1 段 · 共 2 处。")
                find("正文第 2 段：")  # The generated prefix is not original content.
                expect(page.locator("#sourceFindStatus")).to_have_text("当前原文中没有匹配。")
                find("s-017")
                expect(page.locator("#sourceFindStatus")).to_have_text("第 1 处 · Word 正文第 3 段 · 共 1 处。")
                page.get_by_role("button", name="清除查找").press("Enter")
                expect(field).to_be_focused()
                expect(field).to_have_value("")
                expect(page.locator("#sourceBody mark")).to_have_count(0)
                self.assertEqual((page.locator("#sourceBody").text_content(), len(requests)), (original, count))
                # Manual paragraph navigation still uses and retains the
                # original, even after a separate unsuccessful word lookup.
                page.get_by_role("textbox", name="Word 正文段号").fill("3")
                page.get_by_role("button", name="定位", exact=True).press("Enter")
                expect(page.locator("#sourceBody mark")).to_contain_text("正文第 3 段：")
                find("请总结")  # The task prompt contains this, but the selected source does not.
                expect(page.locator("#sourceBody mark")).to_contain_text("正文第 3 段：")
                expect(page.locator("#sourceFindStatus")).to_have_text("当前原文中没有匹配。")
                self.assertEqual((page.locator("#sourceBody").text_content(), len(requests)), (original, count))
                self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"))
                page.locator("#sourceClose").press("Enter")
                expect(opener).to_be_focused()

            for first in (True, False):
                with live(db, model="unused" if first else None) as port:
                    origin = f"http://127.0.0.1:{port}"
                    api = LocalAPI(port)
                    if first:
                        key = api.create(PROMPT, 3)["batch_id"]
                        for i, (name, raw) in enumerate((
                                ("工单.xlsx", synthetic_workbook()), (WORD_NAME, WORD), ("回访.log", LOG)), 1):
                            api.request(api.path(key) + "/files", item(name, raw, i))
                        wait_complete(api, key)
                        duplicate = api.create(PROMPT, 1)["batch_id"]
                        api.request(api.path(duplicate) + "/files", item(WORD_NAME, document("同名另一任务"), 1))
                        wait_complete(api, duplicate)
                    page.goto(origin + "/#task=" + key)
                    expect(page.locator("#hint")).to_have_text("附件问答 · 未给出结论")
                    expect(page.locator("#result")).to_be_hidden()
                    expect(page.locator("#wordCitationLinks")).to_be_hidden()
                    word_check()
                    log = page.get_by_role("button", name="查看原文：回访.log")
                    log.press("Enter")
                    expect(page.get_by_role("textbox", name=FIND_LABEL)).to_have_value("")
                    find("S-017")
                    expect(page.locator("#sourceFindStatus")).to_have_text("第 1 处 · 原文第 3 行 · 共 1 处。")
                    find("x")
                    expect(page.locator("#sourceFindStatus")).to_have_text("第 1 处 · 原文第 4 行 · 只显示前 100 处，可缩小查找范围。")

                    page.locator(f'li[data-task-id="{duplicate}"] button').click()
                    expect(page.get_by_role("textbox", name=FIND_LABEL)).to_be_hidden()
                    page.get_by_role("button", name="查看原文：" + WORD_NAME).click()
                    expect(page.get_by_role("textbox", name=FIND_LABEL)).to_have_value("")
                    find("S-017")
                    expect(page.locator("#sourceFindStatus")).to_have_text("当前原文中没有匹配。")
                    expect(page.locator("#sourceBody")).to_have_text("正文第 1 段：同名另一任务")
                    page.locator(f'li[data-task-id="{key}"] button').click()
                    with page.expect_download() as downloaded:
                        page.get_by_role("button", name="下载原始表格：工单.xlsx").click()
                    self.assertIsNone(downloaded.value.failure())
                    expect(page.get_by_role("textbox", name=FIND_LABEL)).to_be_hidden()
                    expect(page.locator("#hint")).to_have_text("附件问答 · 未给出结论")
                    expect(page.locator("#result")).to_be_hidden()
                    self.assertEqual(len(api.tasks()), 2)
            self.assertTrue(all(path.startswith("/api/tasks/") and "/sources/" in path and payload == "{}"
                                for path, payload in requests))
            self.assertEqual((outside, errors, searched_requests), ([], [], []))
            provider.assert_not_called()

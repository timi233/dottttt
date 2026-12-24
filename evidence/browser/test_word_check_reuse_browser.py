"""Use the saved original Word batch from the real keyboard-accessible Workbench."""
from contextlib import contextmanager
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from test_server import live
from test_word_check_reuse import BLUR, MANIFEST, ORIGINALS, VALUES


@skipUnless(os.environ.get("CHROME"), "requires an existing Chromium")
class WordCheckReuseBrowser(TestCase):
    def test_recheck_three_same_name_word_sources_without_reupload(self):
        files = [dict(name="同名.docx", buffer=data,
                      mimeType="application/vnd.openxmlformats-officedocument.wordprocessingml.document")
                 for data in ORIGINALS]
        with TemporaryDirectory() as tmp, patch("server.ask_model", side_effect=AssertionError) as provider:
            pw = self.enterContext(sync_playwright())
            db = Path(tmp) / "qa.sqlite"
            browser = pw.chromium.launch(executable_path=os.environ["CHROME"], args=[
                "--no-sandbox", "--no-proxy-server", "--disable-background-networking",
                "--disable-component-update", "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"])
            self.addCleanup(browser.close)
            context = browser.new_context(viewport={"width": 390, "height": 780}, accept_downloads=True)
            self.addCleanup(context.close)
            outside, errors, writes = [], [], []

            @contextmanager
            def page_for(port):
                # Each document has real scheduled GETs. Keep its loopback
                # origin immutable and close it *before* stopping its service;
                # never recast a late read from an old page as a new origin.
                origin = f"http://127.0.0.1:{port}"
                page = context.new_page()
                page.on("pageerror", lambda error: errors.append(str(error)))

                def route(gate):
                    request = gate.request
                    if not request.url.startswith(origin + "/"):
                        outside.append(request.url)
                        return gate.abort()
                    if request.method == "POST":
                        writes.append(request.url)
                    return gate.continue_()

                page.route("**/*", route)
                try:
                    yield page, origin
                finally:
                    page.close()

            with live(db, model="not-used") as port, page_for(port) as (page, origin):
                page.goto(origin + "/")
                page.locator("#prompt").fill(BLUR)
                page.locator("#count").fill("3")
                with page.expect_response(lambda response: response.url == origin + "/api/tasks"
                                          and response.request.method == "POST") as created:
                    page.locator("#create").click()
                source = created.value.json()["batch_id"]
                # A 201 reaches Playwright before the page consumes it and clears
                # the picker. A hidden file input is still enabled and settable.
                current = page.locator(f'li[data-task-id="{source}"] button')
                expect(current).to_have_attribute("aria-current", "true")
                expect(page.locator("#counts")).to_have_text("已就绪 0 / 3")
                expect(page.locator("#picker")).to_be_visible()
                expect(page.locator("#picker")).to_be_enabled()
                page.locator("#picker").set_input_files(files)
                page.locator("#upload").click()
                expect(page.locator("#hint")).to_have_text("附件问答 · 未给出结论")
                expect(page.locator("#wordCheck")).to_be_visible()
                expect(page.locator("#wordCheckSubmit")).to_be_disabled()
                expect(page.locator("#instruction")).to_have_text(BLUR)
                expect(page.locator("#result")).to_be_hidden()
                self.assertEqual(sum(url.endswith("/files") for url in writes), 3)

            with live(db, model="not-used") as port, page_for(port) as (page, origin):
                page.goto(origin + "/#task=" + source)
                field = page.get_by_role("textbox", name="原文字段名")
                field.focus()
                field.press_sequentially("负责人")
                expect(page.locator("#wordCheckPreview")).to_contain_text("逐份查 Word 原文字段：「负责人」")
                expect(page.locator("#instruction")).to_have_text(BLUR)
                self.assertFalse(any(url.endswith("/word-check") for url in writes))
                self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"))
                field.press("Tab")
                button = page.get_by_role("button", name="确认新建核对")
                expect(button).to_be_focused()
                with page.expect_response(lambda response: response.url.endswith("/word-check")) as checked:
                    button.press("Enter")
                self.assertEqual(checked.value.status, 200)
                child = checked.value.json()["batch_id"]
                self.assertNotEqual(source, child)
                expect(page.locator("#state")).to_have_text("已完成")
                expect(page.locator("#counts")).to_have_text("已就绪 3 / 3")
                expect(page.locator("#result")).to_contain_text(VALUES[1])
                expect(page.locator("#wordCheckOrigin")).to_be_focused()
                self.assertEqual(sum(url.endswith("/files") for url in writes), 3)
                self.assertEqual(sum(url.endswith("/word-check") for url in writes), 1)
                self.assertEqual(checked.value.request.post_data_json,
                                 {"field": "负责人", "files": MANIFEST})
                page.locator("#wordCitationLinks button").nth(1).press("Enter")
                expect(page.locator("#sourceBody mark")).to_have_text(f"正文第 3 段：{VALUES[1]}")
                expect(page.locator("#sourceName")).to_contain_text("附件 2")
                page.locator("#sourceClose").press("Enter")
                page.locator("#wordCheckOrigin").press("Enter")
                expect(page.locator("#instruction")).to_have_text(BLUR)
                expect(page.locator("#result")).to_be_hidden()

            with live(db) as port, page_for(port) as (page, origin):
                page.goto(origin + "/#task=" + child)
                expect(page.locator("#result")).to_contain_text(VALUES[1])
                expect(page.locator("#wordCheckOrigin")).to_have_attribute("href", "#task=" + source)
                with page.expect_download() as downloaded:
                    page.locator("#downloadResult").click()
                self.assertIn(VALUES[1].encode(), Path(downloaded.value.path()).read_bytes())
                self.assertEqual(sum(url.endswith("/api/tasks") for url in writes), 1)
                self.assertEqual(sum(url.endswith("/files") for url in writes), 3)
                self.assertEqual(sum(url.endswith("/word-check") for url in writes), 1)
            self.assertEqual((outside, errors), ([], []))
            provider.assert_not_called()

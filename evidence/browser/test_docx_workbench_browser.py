"""Verify the real local Workbench picker, batch, paragraph preview and export."""
from hashlib import sha256
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from openqa_publication import ATTACHMENT_WITHHELD_LABEL, ATTACHMENT_WITHHELD_MODE
from desktop import LocalAPI
from test_docx_evidence import LONG_PROSE, QUERY, document
from test_server import live


@skipUnless(os.environ.get("CHROME"), "requires an existing Chromium binary")
class DocxWorkbenchBrowser(TestCase):
    def test_upload_three_and_verify_exact_output_after_restart(self):
        with TemporaryDirectory() as tmp, patch("server.ask_model", side_effect=AssertionError) as provider:
            source_dir = os.environ.get("SYNTHETIC_DOCX_FIXTURE_DIR")
            if source_dir:
                blobs = [Path(source_dir, f"{i}.docx").read_bytes() for i in range(1, 4)]
            else:
                blobs = [
                    document(LONG_PROSE, "", "负责人：松岭"),
                    document("旧负责人：不应回答"),
                    document("负责人：柏林", "负责人：待核实"),
                ]
            db = Path(tmp, "isolated.db")
            browser = self.enterContext(sync_playwright()).chromium.launch(
                executable_path=os.environ["CHROME"],
                args=["--no-sandbox", "--no-proxy-server", "--disable-background-networking",
                      "--disable-component-update", "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"],
            )
            self.addCleanup(browser.close)
            context = browser.new_context(accept_downloads=True, viewport={"width": 390, "height": 780})
            page = context.new_page()
            outside, errors, uploads = [], [], []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("response", lambda response: uploads.append((response.url, response.status))
                    if response.request.method == "POST" and response.url.endswith("/files") else None)

            def restrict(route):
                if route.request.url.startswith(origin + "/"):
                    return route.continue_()
                outside.append(route.request.url)
                return route.abort()

            context.route("**/*", restrict)
            files = [dict(name="同名.docx",
                          mimeType="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                          buffer=blob) for blob in blobs]

            def download():
                with page.expect_download() as event:
                    page.locator("#downloadResult").click()
                self.assertIsNone(event.value.failure())
                return Path(event.value.path()).read_bytes()

            with live(db, model="unused") as port:
                origin = f"http://127.0.0.1:{port}"
                page.goto(origin + "/")
                page.locator("#wordGuide summary").click()
                page.locator("#useWord").click()
                expect(page.locator("#prompt")).to_have_value(QUERY)
                page.locator("#count").fill("3")
                with page.expect_response(lambda response: response.url == origin + "/api/tasks"
                                          and response.request.method == "POST") as created:
                    page.locator("#create").click()
                self.assertEqual(created.value.status, 201)
                key = created.value.json()["batch_id"]
                endpoint = f"{origin}/api/tasks/{key}/files"
                expect(page.locator("#instruction")).to_have_text(QUERY)
                expect(page.locator("#counts")).to_have_text("已就绪 0 / 3")
                picker = page.locator("#picker")
                # The accept attribute is already present on the hidden
                # picker. Selecting there can race with create clearing it.
                expect(picker).to_be_visible()
                expect(picker).to_be_enabled()
                expect(page.locator("#upload")).to_be_enabled()
                expect(picker).to_have_attribute("accept", ".txt,.md,.csv,.tsv,.json,.log,.xlsx,.docx")
                picker.set_input_files(files[:2])
                page.locator("#upload").click()
                expect(page.locator("#counts")).to_have_text("已就绪 2 / 3")
                self.assertEqual(uploads, [(endpoint, 200)] * 2)
                expect(page.locator("#result")).to_be_hidden()
                expect(picker).to_be_enabled()
                expect(page.locator("#upload")).to_be_enabled()
                picker.set_input_files(files[2])
                page.locator("#upload").click()
                expect(page.locator("#state")).to_have_text("已完成")
                self.assertEqual(uploads, [(endpoint, 200)] * 3)
                expect(page.locator("#hint")).to_have_text("原文字段核对 · 未调用模型")
                result = page.locator("#result").text_content()
                self.assertIn("正文第 3 段\n原文段落：负责人：松岭", result)
                self.assertIn("附件 2 · 同名.docx · 正文段落未找到该精确字段", result)
                self.assertIn("核对正文第 1、2 段", result)
                self.assertNotIn("不应回答", result)
                self.assertNotIn("不应混入", result)
                self.assertNotIn("柏林", result)
                for blob in blobs:
                    self.assertIn(sha256(blob).hexdigest(), result)
                self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"))
                exported = download()
                self.assertIn(result.encode(), exported)
                self.assertEqual(page.locator("#downloadResult").get_attribute("href"),
                                 f"/api/tasks/{key}/result.md")

            with live(db) as port:
                origin = f"http://127.0.0.1:{port}"
                page.goto(origin + "/#task=" + key)
                expect(page.locator("#state")).to_have_text("已完成")
                self.assertEqual(page.locator("#result").text_content(), result)
                self.assertEqual(download(), exported)
                page.locator("#hashes summary").click()
                for i, paragraph in enumerate(("正文第 3 段：负责人：松岭", "正文第 1 段：旧负责人：不应回答",
                                               "正文第 2 段：负责人：待核实"), 1):
                    page.get_by_role("button", name=f"查看原文：附件 {i} · 同名.docx").click()
                    expect(page.locator("#sourceStatus")).to_contain_text("Word 主正文的原始段落")
                    preview = page.locator("#sourceBody").text_content()
                    self.assertIn(paragraph, preview)
                    if i == 1 and not source_dir:
                        self.assertIn(LONG_PROSE, preview)
                    page.get_by_role("button", name="关闭原文").click()
            self.assertEqual((outside, errors), ([], []))
            provider.assert_not_called()

    def test_open_question_shows_no_office_analysis_and_puts_originals_first(self):
        question = "请总结这三份 Word 附件的风险并推荐后续处理人"
        original = "负责人：SYNTHETIC-ORIGINAL-"
        files = [dict(name="同名.docx",
                      mimeType="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                      buffer=document(original + str(pos))) for pos in range(1, 4)]
        with TemporaryDirectory() as tmp, patch("server.ask_model", side_effect=AssertionError) as provider:
            db = Path(tmp, "isolated.db")
            chromium = self.enterContext(sync_playwright()).chromium
            browser = chromium.launch(executable_path=os.environ["CHROME"],
                                      args=["--no-sandbox", "--no-proxy-server", "--disable-background-networking",
                                            "--disable-component-update",
                                            "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"])
            self.addCleanup(browser.close)
            page = browser.new_page(viewport={"width": 390, "height": 780}, accept_downloads=True)
            page.route("**/*", lambda route: route.continue_()
                       if route.request.url.startswith(origin + "/") else route.abort())
            saved = None
            for model in ("unused", None):
                with live(db, model=model) as port:
                    origin = f"http://127.0.0.1:{port}"
                    api = LocalAPI(port)
                    if model:
                        page.goto(origin + "/")
                        page.locator("#prompt").fill(question)
                        page.locator("#count").fill("3")
                        page.locator("#create").click()
                        expect(page.locator("#counts")).to_have_text("已就绪 0 / 3")
                        expect(page.locator("#picker")).to_be_enabled()
                        page.locator("#picker").set_input_files(files)
                        page.locator("#upload").click()
                    else:
                        page.goto("about:blank")
                        page.goto(origin + "/#task=" + saved[0])
                    expect(page.locator("#state")).to_have_text("已完成")
                    expect(page.locator("#hint")).to_have_text(ATTACHMENT_WITHHELD_LABEL)
                    expect(page.locator("#withheldNote")).to_be_visible()
                    expect(page.locator("#result")).to_be_hidden()
                    expect(page.locator("#hashes")).to_have_attribute("open", "")
                    expect(page.locator("#detail #wordGuide")).to_be_visible()
                    expect(page.locator("#sourcePreview")).to_be_hidden()
                    self.assertNotIn("SYNTHETIC-ORIGINAL-", page.locator("#detail").text_content())
                    download = page.locator("#downloadResult")
                    key = download.get_attribute("href").split("/")[-2]
                    row = api.task(key)
                    self.assertEqual(row["result"]["mode"], ATTACHMENT_WITHHELD_MODE)
                    self.assertEqual(len(row["result"]["files"]), 3)
                    with page.expect_download() as event:
                        download.click()
                    artifact = Path(event.value.path()).read_bytes()
                    self.assertIn(ATTACHMENT_WITHHELD_LABEL.encode(), artifact)
                    self.assertNotIn(b"SYNTHETIC-ORIGINAL-", artifact)
                    if saved:
                        self.assertEqual((key, artifact), saved)
                    saved = key, artifact
                    source = page.get_by_role("button", name="查看原文：附件 2 · 同名.docx")
                    source.press("Enter")
                    expect(page.locator("#sourceBody")).to_contain_text(original + "2")
                    page.get_by_role("button", name="关闭原文").press("Enter")
                    expect(source).to_be_focused()
                    page.locator("#wordGuide summary").click()
                    page.locator("#useWord").click()
                    expect(page.locator("#prompt")).to_have_value(QUERY)
                    expect(page.locator("#picker")).to_be_hidden()
                    self.assertEqual(len(api.tasks()), 1)
            provider.assert_not_called()

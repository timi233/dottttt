"""Actual Chromium attachment authoring and safe download, using synthetic XLSX only."""
from hashlib import sha256
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from playwright.sync_api import Error, expect, sync_playwright

from desktop import LocalAPI
from evidence.office.xlsx_fixture import synthetic_workbook
from server import ThreadingHTTPServer
from test_server import live


EXAMPLE = "在工作表「项目」中筛选 B 列等于「通过」，列出 A 列"
NAME = "筛选验收.XLSX"


@skipUnless(os.environ.get("CHROME"), "set CHROME in an isolated loopback-only environment")
class XlsxWorkbenchUI(TestCase):
    def test_explicit_sample_and_binary_only_verified_download(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        provider = self.enterContext(patch("server.ask_model", side_effect=AssertionError("no model")))
        api = LocalAPI(self.enterContext(live(folder / "tasks.db", model="synthetic",
                                              http_server=ThreadingHTTPServer)))
        origin = f"http://127.0.0.1:{api.port}"
        browser = self.enterContext(sync_playwright()).chromium.launch(
            executable_path=os.environ["CHROME"],
            args=["--no-sandbox", "--no-proxy-server", "--disable-background-networking",
                  "--disable-component-update", "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"])
        self.addCleanup(browser.close)
        page = browser.new_page(viewport={"width": 320, "height": 568}, accept_downloads=True)
        errors, posts, held, downloads = [], [], [], []
        state = "real"
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("download", lambda download: downloads.append(download))

        def route_local(route):
            req = route.request
            if not req.url.startswith(origin + "/"):
                errors.append(req.url)
                return route.abort()
            if req.method == "POST":
                posts.append(req.url)
            if req.url.endswith("/download"):
                if state == "tamper":
                    return route.fulfill(status=200, content_type="application/octet-stream", body=b"bad bytes")
                if state == "oversize":
                    return route.fulfill(status=200, content_type="application/octet-stream", body=b"x" * (256 * 1024 + 1))
                if state == "hold":
                    held.append(route)
                    return
            route.continue_()

        page.route("**/*", route_local)
        page.goto(origin)
        node = page.locator
        prompt, picker, count = node("#prompt"), node("#picker"), node("#count")
        data = synthetic_workbook(flat=True)

        def build(task, use_picker=True):
            expect(prompt).to_have_value(task)
            count.fill("1")
            node("#create").click()
            expect(node("#counts")).to_have_text("已就绪 0 / 1")
            expect(node("#canPickWorkbook")).to_be_visible()
            expect(node("#canPickWord")).to_be_visible()
            # Match the supported suffixes exactly, independent of the accept attribute order.
            self.assertCountEqual((picker.get_attribute("accept") or "").split(","),
                                  (".txt", ".md", ".csv", ".tsv", ".json", ".log", ".xlsx", ".docx"))
            self.assertEqual(picker.evaluate("e => e.files.length"), 0)
            if use_picker:
                picker.set_input_files(dict(name=NAME, mimeType="application/octet-stream", buffer=data))
                node("#upload").click()
                expect(node("#state")).to_have_text("已完成")

        node("#sheetGuide summary").click()
        sample = node("#useSheet")
        for width in (320, 390, 1280):
            page.set_viewport_size({"width": width, "height": 640})
            self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
            if width < 700:
                self.assertGreaterEqual(sample.bounding_box()["height"], 44)
        prompt.fill("保留草稿  ")
        count.fill("2")
        node("#textOnly").check()
        sample.click()
        expect(prompt).to_have_value("保留草稿  ")
        expect(count).to_have_value("2")
        expect(node("#textOnly")).to_be_checked()
        self.assertEqual(posts, [])
        prompt.fill("")
        sample.focus()
        sample.press("Enter")
        expect(prompt).to_have_value(EXAMPLE)
        expect(prompt).to_be_focused()
        self.assertEqual(prompt.evaluate("e => e.value.slice(e.selectionStart,e.selectionEnd)"), "项目")
        expect(node("#textOnly")).not_to_be_checked()
        self.assertEqual(posts, [])
        page.set_viewport_size({"width": 320, "height": 568})
        build(EXAMPLE)
        expect(node("#result")).to_contain_text("项目!A3")
        cells = page.get_by_role("combobox", name="结果中的单元格")
        expect(cells.locator("option")).to_have_text(["项目!A3", "项目!B3", "项目!A4", "项目!B4"])
        self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
        key = api.tasks()[0]["batch_id"]
        orig = f"{origin}/api/tasks/{key}/sources/0"
        self.assertNotIn(orig, posts)
        self.assertNotIn(orig + "/download", posts)
        node("#hashes summary").click()
        button = page.get_by_role("button", name="下载原始表格：" + NAME, exact=True)
        self.assertGreaterEqual(button.bounding_box()["height"], 44)

        cells.select_option("A4")
        with page.expect_request(orig + "/cell") as check:
            page.get_by_role("button", name="核对原单元格", exact=True).click()
        self.assertEqual(check.value.post_data_json, {"cell": "A4"})
        expect(page.get_by_label("单元格原值")).to_have_text("T02")
        expect(node("#sourceStatus")).to_contain_text("仅显示 项目!A4 的常量原值")
        self.assertEqual(downloads, [])
        node("#sourceClose").click()

        for problem in ("tamper", "oversize"):
            state = problem
            button.click()
            expect(node("#sourceStatus")).to_contain_text("无法核对")
            expect(node("#sourceBody")).to_be_hidden()
            self.assertEqual(downloads, [])

        state = "real"
        with page.expect_download() as event:
            button.click()
        item = event.value
        self.assertEqual(item.suggested_filename, NAME)
        self.assertIsNone(item.failure())
        self.assertEqual(Path(item.path()).read_bytes(), data)
        self.assertIn(sha256(data).hexdigest(), node("#sources").text_content())
        expect(node("#sourceStatus")).to_contain_text("未打开表格")
        expect(node("#sourceBody")).to_be_hidden()

        state = "hold"
        with page.expect_request(orig + "/download"):
            button.click()
        expect(node("#sourceStatus")).to_contain_text("正在核对")
        node("#new").click()
        self.assertTrue(held)
        try:
            held.pop().fulfill(status=200, content_type="application/octet-stream", body=data)
        except Error:
            pass  # The old request was already aborted on selection change.
        state = "real"
        prompt.fill("总结这份表格并给出建议。")
        build("总结这份表格并给出建议。")
        # An open-ended request must not present an unsupported Excel answer
        # or citations. The original and the optional, user-triggered example remain.
        expect(node("#hint")).to_have_text("附件问答 · 未给出结论")
        expect(node("#withheldNote")).to_contain_text("尚不能核实附件能否支持这个问题")
        expect(node("#result")).to_be_hidden()
        expect(node("#result")).to_be_empty()
        expect(node("#xlsxCitationLinks")).to_be_hidden()
        expect(button).to_be_visible()
        self.assertIn(sha256(data).hexdigest(), node("#sources").text_content())
        expect(node("#sheetGuide")).to_be_visible()
        self.assertTrue(node("#hashes").evaluate(
            "el => !!(el.compareDocumentPosition(document.querySelector('#sheetGuide')) & 4)"))
        expect(node("#sourceBody")).to_be_hidden()
        before = list(posts)
        sample.click()
        expect(prompt).to_have_value(EXAMPLE)
        expect(count).to_have_value("")
        self.assertEqual(posts, before)
        self.assertEqual(len(downloads), 1)
        self.assertNotIn(orig, posts)
        self.assertEqual(errors, [])
        provider.assert_not_called()

"""Real Chromium evidence for a neutral old task's non-promissory next step."""
from base64 import b64encode
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from desktop import LocalAPI
from server import ThreadingHTTPServer
from test_server import live


PROMPT = "请判断三个记录里哪一项更应该继续，以及可能的后果。"
EXAMPLE = "每份附件的负责人是谁？"
DOCS = (("一.txt", "负责人：合成甲\n"), ("二.log", "负责人：合成乙\n"), ("三.md", "负责人：合成丙\n"))


@skipUnless(os.environ.get("CHROME"), "requires existing Chromium")
class WithheldNextStep(TestCase):
    def test_readable_guidance_and_executable_example_leave_old_receipt_unchanged(self):
        db = Path(self.enterContext(TemporaryDirectory())) / "fixture.sqlite"
        provider = self.enterContext(patch("server.ask_model", side_effect=AssertionError("no provider needed")))
        pw = self.enterContext(sync_playwright())
        browser = pw.chromium.launch(executable_path=os.environ["CHROME"], args=[
            "--no-sandbox", "--no-proxy-server", "--disable-background-networking", "--disable-component-update",
            "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
        ])
        self.addCleanup(browser.close)

        with live(db, model="no-dispatch", http_server=ThreadingHTTPServer) as port:
            api = LocalAPI(port)
            old = api.create(PROMPT, 3)["batch_id"]
            for n, (name, data) in enumerate(DOCS):
                api.request(api.path(old) + "/files", {"event_id": f"fixture-{n}", "filename": name,
                                                      "data": b64encode(data.encode()).decode("ascii")})
            page = browser.new_page()
            try:
                page.goto(f"http://127.0.0.1:{port}/#task={old}")
                expect(page.locator("#hint")).to_have_text("附件问答 · 未给出结论")
            finally:
                page.close()
            old_result = api.task(old)["result"]

        old_downloads = []
        with live(db, model="no-dispatch", http_server=ThreadingHTTPServer) as port:
            api, origin = LocalAPI(port), f"http://127.0.0.1:{port}"
            for width, height in ((320, 568), (1280, 850)):
                with self.subTest(width=width):
                    context = browser.new_context(viewport={"width": width, "height": height}, accept_downloads=True,
                                                  is_mobile=width == 320, has_touch=width == 320)
                    try:
                        outside, errors, writes = [], [], []
                        def fence(route):
                            if not route.request.url.startswith(origin + "/"):
                                outside.append(route.request.url)
                                return route.abort()
                            if route.request.method == "POST":
                                writes.append(route.request.url)
                            return route.continue_()
                        context.route("**/*", fence)
                        page = context.new_page()
                        page.on("pageerror", lambda error: errors.append(str(error)))
                        page.goto(origin + "/#task=" + old)
                        expect(page.locator("#counts")).to_have_text("已就绪 3 / 3")
                        expect(page.locator("#hint")).to_have_text("附件问答 · 未给出结论")
                        expect(page.locator("#withheldNote")).to_have_text(old_result["text"])
                        guide = page.locator("#withheldNextStep")
                        expect(guide).to_be_visible(timeout=2000)
                        for copy in ("不代表原件里没有答案", "原始附件", "＋ 新任务", "TXT、LOG 或 MD",
                                     "字段：值", EXAMPLE, "不作推断"):
                            expect(guide).to_contain_text(copy)
                        expect(page.locator("#sourceHeading")).to_have_text("原始附件（3 份）")
                        expect(page.locator("#result")).to_be_hidden()
                        expect(page.locator("#sourcePreview")).to_be_hidden()
                        layout = guide.evaluate("""el => {
                          const r = document.createRange(); r.selectNodeContents(el);
                          return [...r.getClientRects()].every(x => x.left >= 0 && x.right <= innerWidth)
                            && document.documentElement.scrollWidth <= innerWidth
                            && parseFloat(getComputedStyle(el).fontSize) >= 13;
                        }""")
                        self.assertTrue(layout, "wrapped guidance should remain readable without horizontal scrolling")
                        example = guide.locator("strong").text_content()
                        self.assertEqual(writes, [], "guidance must not send requests to retrieve originals or create a task")
                        old_downloads.append(self.download(page))
                        self.assertNotIn(EXAMPLE.encode(), old_downloads[-1])
                        self.assertEqual(api.task(old)["result"], old_result)

                        # Follow the exact suggestion from the display through the real Workbench form.
                        page.get_by_role("button", name="＋ 新任务", exact=True).click()
                        expect(guide).to_be_hidden()
                        page.locator("#prompt").fill(example)
                        page.locator("#count").fill("3")
                        page.locator("#create").click()
                        expect(page.locator("#instruction")).to_have_text(example)
                        page.locator("#picker").set_input_files([
                            {"name": name, "mimeType": "text/plain", "buffer": data.encode()} for name, data in DOCS
                        ])
                        page.locator("#upload").click()
                        expect(page.locator("#state")).to_have_text("已完成")
                        expect(page.locator("#hint")).to_have_text("原文字段核对 · 未调用模型")
                        expect(guide).to_be_hidden()
                        for original in ("负责人：合成甲", "负责人：合成乙", "负责人：合成丙"):
                            expect(page.locator("#result")).to_contain_text(original)
                        self.assertEqual(len(writes), 4)  # one new task and the three explicit uploads
                        self.assertEqual(api.task(old)["result"], old_result)
                        self.assertEqual((outside, errors), ([], []))
                    finally:
                        context.close()
        self.assertEqual(len(set(old_downloads)), 1)
        provider.assert_not_called()
        print(f"Chromium {browser.version}: 320x568 and desktop guidance fits; example verifies all 3 files; "
              "old neutral saved result/export unchanged.", flush=True)

    def download(self, page):
        with page.expect_download() as observed:
            page.locator("#downloadResult").click()
        item = observed.value
        self.assertEqual(item.suggested_filename, "workbench-result.md")
        self.assertIsNone(item.failure())
        return Path(item.path()).read_bytes()

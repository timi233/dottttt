"""Loopback-only Workbench UI check for exact field coverage, no model calls."""
from hashlib import sha256
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from test_server import live


PROMPT = "哪些附件缺少「负责人」字段？"
FIXTURES = (
    ("\ufeff旧负责人：不引用甲\r\n备注：这里提到负责人", "缺少字段"),
    ("负责人：不引用乙\r\n负责人：不引用丙", "文件内有冲突"),
    ("负责人：不引用丁\r\n普通段落", "格式不支持"),
)
SECOND = (
    ("原负责人：不引用戊", "缺少字段"),
    ("负责人：待核实", "为空值、占位或过长"),
    ("编号：不引用己\r\n负责人：不引用庚", "字段存在"),
)

BLANK_SOURCE = (
    ("旧负责人：不引用辛", "缺少字段"),
    ("\ufeff  \r\n\t", "没有正文，请补传有正文的原件"),
    ("负责人：不引用癸", "字段存在"),
)


@skipUnless(os.environ.get("CHROME"), "requires an existing Chromium binary")
class FieldCoverageBrowser(TestCase):
    def test_real_picker_web_ui_exact_batch_export_and_originals_survive_restart(self):
        with TemporaryDirectory() as folder, patch("server.ask_model", side_effect=AssertionError) as provider:
            db = Path(folder) / "task.sqlite"
            browser = self.enterContext(sync_playwright()).chromium.launch(
                executable_path=os.environ["CHROME"],
                args=["--no-sandbox", "--no-proxy-server", "--disable-background-networking",
                      "--disable-component-update", "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"],
            )
            self.addCleanup(browser.close)
            context = browser.new_context(accept_downloads=True)
            page = context.new_page()
            failed, outside, receipts = [], [], []
            page.on("pageerror", lambda error: failed.append(str(error)))

            def restrict(route):
                if route.request.url.startswith(origin + "/"):
                    return route.continue_()
                outside.append(route.request.url)
                return route.abort()

            context.route("**/*", restrict)

            def export():
                with page.expect_download() as download:
                    page.locator("#downloadResult").click()
                self.assertIsNone(download.value.failure())
                return Path(download.value.path()).read_bytes()

            with live(db, model="unused") as port:
                origin = f"http://127.0.0.1:{port}"
                for size, fixtures in ((320, FIXTURES), (1280, SECOND), (390, BLANK_SOURCE)):
                    page.set_viewport_size({"width": size, "height": 780})
                    page.goto(origin + "/")
                    expect(page.locator("#modeBadge")).to_have_text("本机模型 · unused")
                    page.locator("summary").get_by_text("只想从附件里找原文字段？", exact=True).click()
                    example = page.get_by_role("button", name="查缺字段")
                    prompt = page.locator("#prompt")
                    prompt.fill("保留原任务")
                    example.click()
                    expect(prompt).to_have_value("保留原任务")
                    prompt.fill("")
                    page.locator("#textOnly").check()
                    example.press("Enter")
                    expect(prompt).to_have_value(PROMPT)
                    expect(page.locator("#textOnly")).not_to_be_checked()
                    page.locator("#count").fill("3")
                    page.locator("#create").click()
                    expect(page.locator("#instruction")).to_have_text(PROMPT)
                    picker = page.locator("#picker")
                    files = [dict(name="交接.txt", mimeType="text/plain", buffer=text.encode())
                             for text, _ in fixtures]
                    picker.set_input_files(files[:2])
                    page.locator("#upload").click()
                    expect(page.locator("#counts")).to_have_text("已就绪 2 / 3")
                    expect(page.locator("#result")).to_be_hidden()
                    picker.set_input_files(files[2])
                    page.locator("#upload").click()
                    expect(page.locator("#state")).to_have_text("已完成")
                    expect(page.locator("#hint")).to_have_text("原文字段核对 · 未调用模型")
                    result = page.locator("#result").text_content()
                    self.assertTrue(result.startswith("缺少「负责人」字段：附件 1。"))
                    blocks = result.split("\n\n")[2:]
                    self.assertEqual(len(blocks), 3)
                    for pos, ((original, kind), block) in enumerate(zip(fixtures, blocks), 1):
                        self.assertIn(kind, block)
                        self.assertIn(f"附件 {pos} · 交接.txt", block)
                        self.assertIn("SHA-256：" + sha256(original.encode()).hexdigest(), block)
                    self.assertNotIn("不引用", result)
                    self.assertNotIn("待核实", result)
                    self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"))
                    raw = export()
                    self.assertIn(result.encode(), raw)
                    url = page.locator("#downloadResult").get_attribute("href")
                    receipts.append((url.split("/")[-2], result, raw, fixtures))
            with live(db) as port:
                origin = f"http://127.0.0.1:{port}"
                for key, result, raw, fixtures in receipts:
                    page.goto("about:blank")
                    page.goto(origin + "/#task=" + key)
                    expect(page.locator("#state")).to_have_text("已完成")
                    self.assertEqual(page.locator("#result").text_content(), result)
                    self.assertEqual(export(), raw)
                    page.locator("#hashes summary").click()
                    for pos, (original, _) in enumerate(fixtures, 1):
                        page.get_by_role("button", name=f"查看原文：附件 {pos} · 交接.txt").click()
                        expect(page.locator("#sourceStatus")).to_have_text("已核对原始字节的 SHA-256。")
                        self.assertEqual(page.locator("#sourceBody").text_content(), original.removeprefix("\ufeff"))
                        page.get_by_role("button", name="关闭原文").click()
            self.assertEqual((failed, outside), ([], []))
            provider.assert_not_called()

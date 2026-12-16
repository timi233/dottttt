"""Default open-ended attachment flow in real Chromium, with synthetic inputs only."""
from hashlib import sha256
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from desktop import LocalAPI
from server import ThreadingHTTPServer
from test_server import live


PROMPT = "请根据这三份材料判断试点要不要继续，说明理由和备选方案。"
LABEL = "附件问答 · 未给出结论"
EXPLANATION = "这次没有给出结论：尚不能核实附件能否支持这个问题。"
SHARED_NAME = "阶段记录-" + "a" * 72 + ".txt"
SOURCES = (
    (SHARED_NAME, "\ufeff合成测试：第一阶段完成。\r\n证据标记：ORIGINAL-X141\r\n".encode()),
    (SHARED_NAME, "另一期还在排队。\n证据标记：ORIGINAL-Y292\n".encode()),
    ("方案备选.md", '候选计划，仅供核对。\n证据标记：ORIGINAL-Z483\n<img src="https://fixture.invalid/not-a-preview">\n'.encode()),
)
TOKENS = ("ORIGINAL-X141", "ORIGINAL-Y292", "ORIGINAL-Z483")


@skipUnless(os.environ.get("CHROME"), "requires an existing Chromium executable")
class OpenEndedAttachmentWorkbench(TestCase):
    def test_no_public_unsupported_claim_but_exact_originals_and_neutral_export(self):
        db = Path(self.enterContext(TemporaryDirectory())) / "synthetic.sqlite"
        ask_model = self.enterContext(patch("server.ask_model",
                                           side_effect=AssertionError("unexpected provider dispatch")))
        chromium = self.enterContext(sync_playwright()).chromium
        browser = chromium.launch(executable_path=os.environ["CHROME"], args=[
            "--no-sandbox", "--no-proxy-server", "--disable-background-networking", "--disable-component-update",
            "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
        ])
        self.addCleanup(browser.close)
        manifest = [{"filename": name, "sha256": sha256(data).hexdigest()} for name, data in SOURCES]
        key = previous = None

        for first, width in ((True, 1280), (False, 390)):
            with live(db, model="synthetic-no-dispatch", http_server=ThreadingHTTPServer) as port:
                origin = f"http://127.0.0.1:{port}"
                context = browser.new_context(viewport={"width": width, "height": 850}, accept_downloads=True,
                                              is_mobile=not first, has_touch=not first)
                try:
                    page = context.new_page()
                    previews, external, errors = [], [], []
                    unavailable = set()

                    def local_only(route):
                        req = route.request
                        if not req.url.startswith(origin + "/"):
                            external.append(req.url)
                            return route.abort()
                        if req.method == "POST" and "/sources/" in req.url:
                            previews.append(req.url)
                        return route.abort("failed") if req.url in unavailable else route.continue_()

                    context.route("**/*", local_only)
                    page.on("pageerror", lambda error: errors.append(str(error)))
                    page.goto(origin + ("/" if first else "/#task=" + key))
                    if first:
                        expect(page.locator("#modeBadge")).to_have_text("本机模型 · synthetic-no-dispatch")
                        page.locator("#prompt").fill(PROMPT)
                        page.locator("#count").fill("3")
                        page.locator("#create").click()
                        expect(page.locator("#instruction")).to_have_text(PROMPT)
                        uploads = [{"name": name, "mimeType": "text/plain", "buffer": data} for name, data in SOURCES]
                        for selection, count in ((uploads[:2], 2), (uploads[2:], 3)):
                            page.locator("#picker").set_input_files(selection)
                            page.locator("#upload").click()
                            expect(page.locator("#counts")).to_have_text(f"已就绪 {count} / 3")
                            if count == 2:
                                expect(page.locator("#state")).to_have_text("收集中")
                                expect(page.locator("#downloadResult")).to_be_hidden()
                                expect(page.locator("#hashes")).to_be_hidden()

                    expect(page.locator("#state")).to_have_text("已完成")
                    expect(page.locator("#hint")).to_have_text(LABEL)
                    expect(page.locator("#withheldNote")).to_contain_text(EXPLANATION)
                    expect(page.locator("#result")).to_be_empty()
                    expect(page.locator("#result")).to_be_hidden()
                    for selector in ("#draftNote", "#wordCitationLinks", "#xlsxCitationLinks", "#sourcePreview"):
                        expect(page.locator(selector)).to_be_hidden()
                    expect(page.locator("#hashes")).to_have_js_property("open", True)
                    expect(page.locator("#sourceHeading")).to_have_text("原始附件（3 份）")
                    expect(page.locator("#sources button")).to_have_count(3)
                    for token in TOKENS:
                        self.assertNotIn(token, page.locator("body").inner_text())
                    self.assertEqual(previews, [])

                    receipt = page.locator("#downloadResult")
                    href = receipt.get_attribute("href")
                    if first:
                        key = href.split("/")[-2]
                    self.assertEqual(href, f"/api/tasks/{key}/result.md")
                    result = LocalAPI(port).task(key)["result"]
                    self.assertEqual(result, {"mode": "attachment-withheld", "files": manifest,
                                             "text": page.locator("#withheldNote").text_content()})
                    with page.expect_download() as event:
                        receipt.click()
                    artifact = event.value
                    self.assertIsNone(artifact.failure())
                    self.assertEqual(artifact.suggested_filename, "workbench-result.md")
                    export = Path(artifact.path()).read_bytes()
                    markdown = export.decode("utf-8")
                    self.assertIn("处理方式：" + LABEL, markdown)
                    self.assertIn("## 处理说明", markdown)
                    self.assertIn(EXPLANATION, markdown)
                    for (name, raw), proof, token in zip(SOURCES, manifest, TOKENS):
                        self.assertIn(f"{name}\t{len(raw)}\t{proof['sha256']}", markdown)
                        self.assertNotIn(token, markdown)
                    self.assertEqual(previews, [])
                    if first:
                        previous = export
                    else:
                        self.assertEqual(export, previous)

                    for position, (name, raw) in enumerate(SOURCES, start=1):
                        trigger = page.get_by_role("button", name=f"查看原文：附件 {position} · {name}", exact=True)
                        trigger.click() if first else trigger.tap()
                        expect(page.locator("#sourceStatus")).to_have_text("已核对原始字节的 SHA-256。")
                        self.assertEqual(page.locator("#sourceBody").text_content(), raw.decode("utf-8-sig"))
                        expect(page.locator("#sourceBody img")).to_have_count(0)
                        self.assertEqual(previews[-1], origin + f"/api/tasks/{key}/sources/{position - 1}")
                        if position < len(SOURCES):
                            page.locator("#sourceClose").click()
                            expect(page.locator("#sourceBody")).to_be_empty()

                    # Leave the third preview open. A different failed request must
                    # replace it with an error, never keep the old bytes or fake new ones.
                    blocked = origin + f"/api/tasks/{key}/sources/1"
                    unavailable.add(blocked)
                    second = page.get_by_role("button", name=f"查看原文：附件 2 · {SHARED_NAME}", exact=True)
                    second.click() if first else second.tap()
                    expect(page.locator("#sourceStatus")).to_have_text(
                        f"无法核对或读取「附件 2 · {SHARED_NAME}」，未显示原文。可重试这份原件，或打开其他原件。",
                        timeout=3000)
                    expect(page.locator("#sourceBody")).to_be_empty()
                    expect(page.locator("#sourceBody")).to_be_hidden()
                    self.assertEqual(len(previews), 4)
                    self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"))

                    # Same-name siblings stay selectable, and opening one clears the failed state.
                    first_original = page.get_by_role("button", name=f"查看原文：附件 1 · {SHARED_NAME}", exact=True)
                    first_original.click() if first else first_original.tap()
                    expect(page.locator("#sourceStatus")).to_have_text("已核对原始字节的 SHA-256。")
                    self.assertEqual(page.locator("#sourceBody").text_content(), SOURCES[0][1].decode("utf-8-sig"))
                    self.assertEqual(previews[-1], origin + f"/api/tasks/{key}/sources/0")
                    unavailable.remove(blocked)
                    second.click() if first else second.tap()
                    expect(page.locator("#sourceStatus")).to_have_text("已核对原始字节的 SHA-256。")
                    self.assertEqual(page.locator("#sourceBody").text_content(), SOURCES[1][1].decode("utf-8-sig"))
                    self.assertEqual(previews[-1], blocked)
                    self.assertEqual(len(previews), 6)
                    expect(page.locator("#hint")).to_have_text(LABEL)
                    expect(page.locator("#result")).to_be_empty()
                    self.assertEqual(LocalAPI(port).task(key)["result"], result)
                    with page.expect_download() as recovered:
                        receipt.click()
                    self.assertEqual(Path(recovered.value.path()).read_bytes(), export)
                    self.assertEqual((external, errors), ([], []))
                    ask_model.assert_not_called()
                finally:
                    context.close()

        print(f"Chromium {browser.version}: actual browser uploads at 1280px, 390px touch reopen, "
              "ten exact original opens, two named failed previews, same-name recovery, unchanged neutral Markdown, zero model calls.")

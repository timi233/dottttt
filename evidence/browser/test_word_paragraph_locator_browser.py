"""Manual paragraph anchors for one checked DOCX, not inferred citations."""
from contextlib import closing
from hashlib import sha256
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from desktop import LocalAPI
from evidence.office.xlsx_fixture import synthetic_workbook
from test_docx_evidence import document, item
from test_server import live
from test_word_check_reuse import wait_complete


QUESTION = "请对照这三份原件，判断回访是否确认并说明原因。"
WORD_NAME = "现场回单.docx"
SECOND = "S-017｜执行组：北辰｜合成修订 R2 🗂"
WORD = document("", SECOND, "同一原件最后一段")
LOG = "回访台账\n其他项\nS-017｜复核组：北辰｜合成记录\n".encode()


@skipUnless(os.environ.get("CHROME"), "requires an existing Chromium")
class WordParagraphLocatorBrowser(TestCase):
    def test_mixed_abstention_manual_word_and_log_anchors_remain_source_local(self):
        with TemporaryDirectory() as tmp, patch("server.ask_model", side_effect=AssertionError) as provider:
            db = Path(tmp) / "anchors.sqlite"
            pw = self.enterContext(sync_playwright())
            browser = pw.chromium.launch(executable_path=os.environ["CHROME"], args=[
                "--no-sandbox", "--no-proxy-server", "--disable-background-networking",
                "--disable-component-update", "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"])
            self.addCleanup(browser.close)
            page = browser.new_page(viewport={"width": 390, "height": 780})
            page.set_default_timeout(5000)
            requests, outside, errors = [], [], []
            substitute = None
            page.on("pageerror", lambda error: errors.append(str(error)))

            def route(gate):
                nonlocal substitute
                req = gate.request
                if not req.url.startswith(origin + "/"):
                    outside.append(req.url)
                    return gate.abort()
                if req.method == "POST":
                    requests.append(req.url.removeprefix(origin))
                    if req.url.endswith("/sources/1") and substitute is not None:
                        reply, substitute = substitute, None
                        return gate.fulfill(status=200, json=reply)
                return gate.continue_()

            page.route("**/*", route)

            def locate(number):
                page.locator("#sourceLineNumber").fill(number)
                page.get_by_role("button", name="定位", exact=True).press("Enter")

            original = None
            for first in (True, False):
                with live(db, model="unused" if first else None) as port:
                    origin = f"http://127.0.0.1:{port}"
                    api = LocalAPI(port)
                    if first:
                        key = api.create(QUESTION, 3)["batch_id"]
                        for i, (name, blob) in enumerate((
                            ("工单.xlsx", synthetic_workbook()), (WORD_NAME, WORD), ("回访.log", LOG)), 1):
                            api.request(api.path(key) + "/files", item(name, blob, i))
                        wait_complete(api, key)
                        other = api.create(QUESTION, 1)["batch_id"]
                        api.request(api.path(other) + "/files", item(WORD_NAME, document("同名但其他任务"), 1))
                        wait_complete(api, other)
                    page.goto(origin + "/#task=" + key)
                    expect(page.locator("#hint")).to_have_text("附件问答 · 未给出结论")
                    expect(page.locator("#result")).to_be_hidden()
                    expect(page.locator("#wordCitationLinks")).to_be_hidden()
                    expect(page.locator("#xlsxCitationLinks")).to_be_hidden()
                    word_button = page.get_by_role("button", name="查看原文：" + WORD_NAME)
                    log_button = page.get_by_role("button", name="查看原文：回访.log")

                    word_button.press("Enter")
                    expect(page.get_by_role("textbox", name="Word 正文段号")).to_be_visible()
                    expect(page.locator("#sourceBody mark")).to_have_count(0)
                    body = page.locator("#sourceBody").text_content()
                    expected = "正文第 1 段：\n\n正文第 2 段：" + SECOND + "\n\n正文第 3 段：同一原件最后一段"
                    self.assertEqual(body, expected)
                    opened_calls = len(requests)
                    locate("1")
                    expect(page.locator("#sourceBody mark")).to_have_text("正文第 1 段：")
                    locate("2")
                    expect(page.locator("#sourceBody mark")).to_have_text("正文第 2 段：" + SECOND)
                    expect(page.locator("#sourceBody mark")).to_be_focused()
                    locate("4")
                    expect(page.locator("#sourceLineStatus")).to_have_text("这份 Word 正文没有第 4 段。")
                    expect(page.locator("#sourceBody mark")).to_have_text("正文第 2 段：" + SECOND)
                    self.assertEqual((page.locator("#sourceBody").text_content(), len(requests)), (body, opened_calls))
                    self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"))
                    page.locator("#sourceClose").press("Enter")
                    expect(word_button).to_be_focused()

                    if first:
                        # Same filename, genuine bytes and receipt but wrong source task.
                        substitute = api.request(api.path(other) + "/sources/0", {}, source_preview=True)
                        word_button.click()
                        expect(page.locator("#sourceStatus")).to_have_text("无法核对当前 Word 原件的段号信息，未显示原文。")
                        expect(page.locator("#sourceLineForm")).to_be_hidden()
                        expect(page.locator("#sourceBody")).to_be_hidden()
                        original = api.request(api.path(key) + "/sources/1", {}, source_preview=True)
                        self.assertEqual(original["word_locator"],
                            {"task_id": key, "attachment": 2, "sha256": sha256(WORD).hexdigest(), "paragraph_count": 3})
                        # A mislabeled ordinal in an otherwise tied response cannot produce a misleading anchor.
                        substitute = {**original, "text": original["text"].replace("第 2 段", "第 1 段")}
                        word_button.click()
                        expect(page.locator("#sourceStatus")).to_have_text("无法核对当前 Word 原件的段号信息，未显示原文。")
                        expect(page.locator("#sourceLineForm")).to_be_hidden()
                        page.locator("#sourceClose").click()

                    # A Word reply delivered late must not replace a newly chosen log or its navigator.
                    page.evaluate("""(path) => {
                        const originalFetch=window.fetch;
                        window.fetch=async (url, opts) => {
                          const response=await originalFetch(url, opts);
                          if(url!==path)return response;
                          const payload=await response.text();
                          document.body.dataset.wordReadHeld='yes';
                          await new Promise(resolve=>window.resumeLateWord=resolve);
                          const held=new Response(payload,{status:200,headers:{'Content-Type':'application/json'}});
                          const parse=held.json.bind(held);
                          held.json=async()=>{
                            const value=await parse();
                            requestAnimationFrame(()=>document.body.dataset.wordReadFinished='yes');
                            return value;
                          };
                          return held;
                        };
                    }""", api.path(key) + "/sources/1")
                    word_button.click()
                    expect(page.locator("body")).to_have_attribute("data-word-read-held", "yes")
                    log_button.click()
                    expect(page.get_by_role("textbox", name="原文行号")).to_be_visible()
                    locate("3")
                    expect(page.locator("#sourceBody mark")).to_have_text("S-017｜复核组：北辰｜合成记录")
                    page.evaluate("window.resumeLateWord()")
                    expect(page.locator("body")).to_have_attribute("data-word-read-finished", "yes")
                    expect(page.get_by_role("textbox", name="原文行号")).to_be_visible()
                    expect(page.locator("#sourceBody mark")).to_have_text("S-017｜复核组：北辰｜合成记录")
                    page.locator("#sourceClose").click()
                    expect(log_button).to_be_focused()
                    expect(page.locator("#hint")).to_have_text("附件问答 · 未给出结论")

            damaged = bytes([WORD[0] ^ 1]) + WORD[1:]
            with closing(sqlite3.connect(db)) as corrupt:
                corrupt.execute("UPDATE files SET content=? WHERE batch_id=? AND event_id='2'", (damaged, key))
                corrupt.commit()
            with live(db) as port:
                origin = f"http://127.0.0.1:{port}"
                api = LocalAPI(port)
                page.goto(origin + "/#task=" + key)
                with page.expect_response(lambda response: response.url.endswith("/sources/1")) as reply:
                    page.get_by_role("button", name="查看原文：" + WORD_NAME).click()
                self.assertEqual(reply.value.status, 409)
                expect(page.locator("#sourceLineForm")).to_be_hidden()
                expect(page.locator("#sourceBody")).to_be_hidden()
                self.assertEqual(len(api.tasks()), 2)
            self.assertEqual((outside, errors), ([], []))
            provider.assert_not_called()

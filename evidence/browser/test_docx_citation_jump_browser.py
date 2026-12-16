"""Follow a real native receipt into the local Workbench's exact Word quote."""
import json
from hashlib import sha256
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from assistant_desktop import AssistantAPI, BASE
from test_docx_evidence import QUERY, document
import test_native_chat_docx as native_fixture
from test_task_alerts import running_service


@skipUnless(os.environ.get("CHROME") and os.environ.get("DISPLAY"), "requires private Tk plus existing Chromium")
class DocxCitationJump(TestCase):
    native_window = native_fixture.TestNativeChatDocx.visible_app
    wait_native = native_fixture.TestNativeChatDocx.wait

    def test_native_receipt_to_matching_word_paragraph_and_clear_cancel(self):
        field = "负责人：本机已核对 ORIGINAL-01"
        docs = (
            document(*(f"说明 {i:02d}：原文核对材料" for i in range(1, 45)), "", field),
            document("说明", "负责人：本机已核对 ORIGINAL-02", "负责人：本机已核对 ORIGINAL-02"),
            document("负责人：不得代选 BAD-01", "负责人：不得代选 BAD-02"),
        )
        with TemporaryDirectory() as storage, patch("server.ask_model", side_effect=AssertionError) as provider:
            home = Path(storage)
            files = []
            for i, raw in enumerate(docs):
                path = home / str(i) / "同名.docx"
                path.parent.mkdir()
                path.write_bytes(raw)
                files.append(str(path))
            db = home / "native.sqlite"
            with running_service(db) as port, sync_playwright() as pw:
                control = AssistantAPI(port)
                owner = control.request(BASE + "/threads", {"title": "原文段落回查合成会话"})["id"]
                with self.native_window(port) as (tk, app, observer):
                    self.wait_native(tk, lambda: app.chat_id == owner and not app.active, "native conversation")
                    with patch("tkinter.filedialog.askopenfilenames", return_value=tuple(files)) as chooser:
                        app.attach_button.invoke()
                        chooser.assert_called_once()
                    self.wait_native(tk, lambda: app.attachment_list.size() == 3 and not app.active, "native draft")
                    app.compose.insert("1.0", QUERY)
                    app.send_button.invoke()
                    self.wait_native(tk, lambda: app.attachment_links.get(owner, ("", ""))[1] == "complete"
                                     and not app.active, "native receipt")
                    task, _ = app.attachment_links[owner]
                    self.assertEqual(len(observer.receipts), 4)
                    with patch("assistant_desktop.webbrowser.open", return_value=True) as opener:
                        app.attachment_link.invoke()
                        opener.assert_called_once_with(f"http://127.0.0.1:{port}/#task={task}", new=2)
                        receipt_url = opener.call_args.args[0]
                self.assertEqual(control.task(task)["result"]["word_citations"], {
                    "task_id": task, "sources": [
                        {"attachment": 1, "paragraph": 46, "quote": field, "sha256": sha256(docs[0]).hexdigest()},
                        {"attachment": 2, "paragraph": 2, "quote": "负责人：本机已核对 ORIGINAL-02",
                         "sha256": sha256(docs[1]).hexdigest()},
                    ]})

                browser = pw.chromium.launch(
                    executable_path=os.environ["CHROME"], args=["--no-sandbox", "--no-proxy-server",
                        "--disable-background-networking", "--disable-component-update",
                        "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"])
                try:
                    page = browser.new_page(viewport={"width": 390, "height": 780})
                    origin = f"http://127.0.0.1:{port}"
                    outside, errors, posts = [], [], []
                    change_reply = False
                    strip_typed_proof = False

                    def restricted(route):
                        url = route.request.url
                        if not url.startswith(origin + "/"):
                            outside.append(url)
                            return route.abort()
                        if strip_typed_proof and url == origin + "/api/tasks":
                            original = route.fetch()
                            data = original.json()
                            for task_row in data["tasks"]:
                                if task_row.get("result"):
                                    task_row["result"].pop("word_citations", None)
                            return route.fulfill(response=original, json=data)
                        if "/sources/" in url:
                            posts.append(url)
                            if change_reply:
                                return route.fulfill(status=200, content_type="application/json", body=json.dumps(
                                    {"kind": "docx", "text": "正文第 46 段：来源不吻合"}))
                        return route.continue_()

                    page.route("**/*", restricted)
                    page.on("pageerror", lambda error: errors.append(str(error)))
                    page.goto(receipt_url)
                    expect(page.locator("#state")).to_have_text("已完成")
                    links = page.locator("#wordCitationLinks button")
                    expect(links).to_have_count(2)  # No jump for conflicting source 3.
                    head, second = links.nth(0), links.nth(1)
                    expect(head).to_have_text("查看附件 1 · 正文第 46 段")
                    expect(second).to_have_text("查看附件 2 · 正文第 2 段")
                    expect(page.locator("#sourcePreview")).to_be_hidden()
                    self.assertEqual(posts, [])
                    self.assertGreaterEqual(head.bounding_box()["height"], 44)

                    head.press("Enter")
                    mark = page.locator("#sourceBody mark")
                    expect(mark).to_have_text("正文第 46 段：" + field)
                    expect(mark).to_be_focused()
                    expect(page.locator("#sourceStatus")).to_contain_text("定位到 Word 正文第 46 段")
                    self.assertGreater(page.locator("#sourceBody").evaluate("(el)=>el.scrollTop"), 0)
                    self.assertEqual(posts, [origin + f"/api/tasks/{task}/sources/0"])
                    page.locator("#sourceClose").click()
                    expect(head).to_be_focused()

                    change_reply = True
                    second.press("Enter")
                    expect(page.locator("#sourceStatus")).to_contain_text("无法核对结果所指的正文段落")
                    expect(page.locator("#sourceBody")).to_be_hidden()
                    expect(mark).to_have_count(0)
                    page.locator("#sourceClose").click()
                    expect(second).to_be_focused()
                    change_reply = False

                    # Original list remains available for unresolved sources without claiming a match.
                    page.get_by_role("button", name="查看原文：附件 3 · 同名.docx").click()
                    expect(page.locator("#sourceBody")).to_contain_text("不得代选 BAD-02")
                    expect(mark).to_have_count(0)
                    self.assertEqual(posts[-2:], [origin + f"/api/tasks/{task}/sources/{i}" for i in (1, 2)])
                    # A legacy (text-only) receipt still exposes originals,
                    # but cannot confer a single active jump from its text.
                    strip_typed_proof = True
                    page.goto("about:blank")
                    page.goto(receipt_url)
                    expect(page.locator("#result")).to_contain_text("正文第 46 段")
                    expect(links).to_have_count(0)
                    page.locator("#hashes summary").click()
                    page.get_by_role("button", name="查看原文：附件 1 · 同名.docx").click()
                    expect(page.locator("#sourceBody")).to_contain_text(field)
                    expect(mark).to_have_count(0)
                    self.assertEqual((outside, errors), ([], []))
                finally:
                    browser.close()
            provider.assert_not_called()

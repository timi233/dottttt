"""Recover or decline one exact saved Word check via one explicit browser GET."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from desktop import LocalAPI
from test_docx_evidence import item
from test_server import live
from test_word_check_receipt import INSTRUCTION, tag
from test_word_check_reuse import BLUR, ORIGINALS, REQUEST, VALUES, request, wait_complete


@skipUnless(os.environ.get("CHROME"), "requires an existing Chromium")
class WordCheckReceiptBrowser(TestCase):
    def test_uncertain_and_forged_then_confirmed_once_without_upload_replay(self):
        with TemporaryDirectory() as tmp, patch("server.ask_model", side_effect=AssertionError) as provider:
            pw = self.enterContext(sync_playwright())
            browser = pw.chromium.launch(executable_path=os.environ["CHROME"], args=[
                "--no-sandbox", "--no-proxy-server", "--disable-background-networking",
                "--disable-component-update", "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"])
            self.addCleanup(browser.close)
            page = browser.new_context(viewport={"width": 390, "height": 780}).new_page()
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            with live(Path(tmp) / "receipt.sqlite", model="unused") as port:
                api = LocalAPI(port)

                def sources():
                    key = api.create(BLUR, 3)["batch_id"]
                    for slot, raw in enumerate(ORIGINALS, 1):
                        api.request(api.path(key) + "/files", item("同名.docx", raw, slot))
                    self.assertTrue(wait_complete(api, key)["word_check_available"])
                    return key

                missing, source, other = sources(), sources(), sources()
                code, existing = request(port, api.path(other) + "/word-check", REQUEST)
                self.assertEqual(code, 200)
                other_result = wait_complete(api, existing["batch_id"])
                origin = f"http://127.0.0.1:{port}"
                writes, reads, outside, exact = [], [], [], []
                forged = True

                def route(gate):
                    nonlocal forged
                    r = gate.request
                    if not r.url.startswith(origin + "/"):
                        outside.append(r.url)
                        return gate.abort()
                    route_key = r.url.removeprefix(origin)
                    if r.method == "POST":
                        writes.append(route_key)
                        if route_key == api.path(source) + "/word-check":
                            result = gate.fetch()
                            self.assertEqual(result.status, 200)
                            exact.append(result.json()["batch_id"])
                        return gate.abort()
                    reads.append(route_key)
                    if route_key == api.path(source) + "/word-check":
                        self.assertEqual(r.headers.get("x-word-check-receipt"), tag(source))
                        if forged:
                            forged = False
                            return gate.fulfill(status=200, json=other_result)
                    return gate.continue_()

                page.route("**/*", route)

                def submit_unknown(key):
                    if page.url == "about:blank":
                        page.goto(origin + "/#task=" + key)
                    else:
                        page.locator(f'li[data-task-id="{key}"] button').click()
                    field = page.get_by_role("textbox", name="原文字段名")
                    field.fill("负责人")
                    page.get_by_role("button", name="确认新建核对").press("Enter")
                    expect(page.locator("#notice")).to_contain_text("核对回执未确认")
                    expect(page.get_by_role("button", name="查找刚才的核对")).to_be_focused()
                    expect(page.locator("#instruction")).to_have_text(BLUR)
                    expect(field).to_be_disabled()
                    self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"))

                def neutral():
                    page.get_by_role("button", name="查找刚才的核对").press("Enter")
                    expect(page.locator("#notice")).to_have_text("尚未能确认这次核对已保存。没有重新提交。")
                    expect(page.locator("#instruction")).to_have_text(BLUR)
                    expect(page.locator("#result")).to_be_hidden()

                submit_unknown(missing)
                neutral()  # POST never reached storage, no fabricated check.
                self.assertEqual(reads.count(api.path(missing) + "/word-check"), 1)
                self.assertEqual(writes.count(api.path(missing) + "/word-check"), 1)

                submit_unknown(source)
                self.assertNotIn(api.path(source) + "/word-check", reads)
                neutral()  # A forged response points to a real task from the wrong original.
                self.assertEqual(reads.count(api.path(source) + "/word-check"), 1)
                self.assertNotIn(api.path(other_result["batch_id"]), reads)
                # Changing selected workbench task must not carry the exact
                # pending receipt into another otherwise eligible Word task.
                page.locator(f'li[data-task-id="{other}"] button').click()
                expect(page.get_by_role("button", name="查找刚才的核对")).to_be_hidden()
                page.locator(f'li[data-task-id="{source}"] button').click()
                expect(page.get_by_role("button", name="查找刚才的核对")).to_be_visible()

                page.get_by_role("button", name="查找刚才的核对").press("Enter")
                expect(page.locator("#instruction")).to_have_text(INSTRUCTION)
                expect(page.locator("#result")).to_contain_text(VALUES[1])
                expect(page.locator("#wordCheckOrigin")).to_have_attribute("href", "#task=" + source)
                self.assertEqual(reads.count(api.path(source) + "/word-check"), 2)
                self.assertEqual(len(exact), 1)
                self.assertNotIn(api.path(exact[0]), reads)  # No auto-follow request.
                self.assertEqual(writes, [api.path(missing) + "/word-check", api.path(source) + "/word-check"])
                self.assertEqual(len(api.tasks()), 5)

                fresh = page.context.new_page()
                fresh.goto(origin + "/#task=" + missing)
                expect(fresh.get_by_role("button", name="查找刚才的核对")).to_be_hidden()
                self.assertEqual(fresh.evaluate(
                    "() => [sessionStorage,localStorage].flatMap(s => Object.keys(s).filter(k => k.includes('word')))"
                ), [])
                self.assertEqual((outside, errors), ([], []))
            provider.assert_not_called()

"""Real Chromium regression for a delayed, verified multi-Word citation read."""
from contextlib import closing
import json
import os
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from desktop import LocalAPI
from test_docx_evidence import QUERY, document
from test_server import live


# Once held by the page, this still uses the actual local Workbench response;
# no replacement body, external URL, server sleep or fixture-only product mode.
_GATE = """path => {
 const original = window.fetch.bind(window);
 const gate = {armed:true, release:null};
 gate.status = new Promise(resolve => {gate.received = resolve;});
 window.__wordFocusGate = gate;
 window.fetch = async (input, init) => {
  const response = await original(input, init);
  if (gate.armed && input === path && init?.method === 'POST') {
   gate.armed = false;
   await new Promise(resolve => {
    gate.release = resolve;
    gate.received(response.status);
   });
  }
  return response;
 };
}"""


# Wait on the gate's observed response without CSP-sensitive eval polling.
_WAIT = """() => Promise.race([window.__wordFocusGate.status,
  new Promise(resolve => setTimeout(() => resolve(null), 5000))])"""


@unittest.skipUnless(os.environ.get("CHROME"), "requires an existing Chromium binary")
class WordCitationFocusBrowser(unittest.TestCase):
    def test_delayed_verified_paragraph_does_not_steal_keyboard_focus(self):
        same_name = "交接.docx"
        docs = [
            document("编号：北", "负责人：北组"),
            document("编号：南", "", "负责人：南组"),
            document("编号：复核", "", "负责人：南组"),
        ]
        inputs = [dict(name=same_name, buffer=blob,
                       mimeType="application/vnd.openxmlformats-officedocument.wordprocessingml.document")
                  for blob in docs]
        with TemporaryDirectory() as tmp, patch("server.ask_model", side_effect=AssertionError) as provider:
            with live(Path(tmp, "isolated.db"), model="unused") as port:
                origin = f"http://127.0.0.1:{port}"
                browser = self.enterContext(sync_playwright()).chromium.launch(
                    executable_path=os.environ["CHROME"],
                    args=["--no-sandbox", "--no-proxy-server", "--disable-background-networking",
                          "--disable-component-update",
                          "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"],
                )
                self.addCleanup(browser.close)
                page = browser.new_page(viewport={"width": 390, "height": 780})
                outside, errors = [], []
                page.on("pageerror", lambda e: errors.append(str(e)))

                def only_workbench(route):
                    if route.request.url.startswith(origin + "/"):
                        route.continue_()
                    else:
                        outside.append(route.request.url)
                        route.abort()

                page.route("**/*", only_workbench)
                page.goto(origin + "/")
                page.locator("#prompt").fill(QUERY)
                page.locator("#count").fill("3")
                with page.expect_response(lambda r: r.url == origin + "/api/tasks"
                                          and r.request.method == "POST") as created:
                    page.locator("#create").click()
                self.assertEqual(created.value.status, 201)
                batch = created.value.json()["batch_id"]
                expect(page.locator("#counts")).to_have_text("已就绪 0 / 3")
                expect(page.locator("#picker")).to_be_enabled()
                page.locator("#picker").set_input_files(inputs)
                page.locator("#upload").click()
                expect(page.locator("#state")).to_have_text("已完成")
                expect(page.locator("#hint")).to_have_text("原文字段核对 · 未调用模型")
                citations = page.locator("#wordCitationLinks")
                first = citations.get_by_role("button", name="查看附件 1 · 正文第 2 段", exact=True)
                second = citations.get_by_role("button", name="查看附件 2 · 正文第 3 段", exact=True)
                expect(first).to_be_visible()
                expect(second).to_be_visible()
                path = f"/api/tasks/{batch}/sources/1"

                # Two originals have exactly the same filename, cited quote
                # and paragraph. Substitute a genuine response for the other
                # slot; the surrounding text must not be presented as verified.
                third = citations.get_by_role("button", name="查看附件 3 · 正文第 3 段", exact=True)
                third_url = origin + f"/api/tasks/{batch}/sources/2"
                other = LocalAPI(port).request(path, {}, source_preview=True)
                self.assertEqual(other["word_locator"]["attachment"], 2)
                page.route(third_url, lambda route: route.fulfill(json=other), times=1)
                third.press("Enter")
                expect(page.locator("#sourceStatus")).to_have_text("无法核对当前 Word 原件的段号信息，未显示原文。")
                expect(page.locator("#sourceBody")).to_be_hidden()
                expect(page.locator("#sourceBody")).to_have_text("")
                expect(page.locator("#sourceBody mark")).to_have_count(0)
                page.locator("#sourceClose").press("Enter")
                third.press("Enter")
                expect(page.locator("#sourceBody mark")).to_have_text("正文第 3 段：负责人：南组")
                expect(page.locator("#sourceBody")).to_contain_text("编号：复核")
                expect(page.locator("#sourceBody")).not_to_contain_text("编号：南")
                page.locator("#sourceClose").press("Enter")

                page.evaluate(_GATE, path)
                second.focus()
                with page.expect_request(lambda req: req.url == origin + path and req.method == "POST"):
                    second.press("Enter")
                self.assertEqual(page.evaluate(_WAIT), 200)
                expect(page.locator("#sourceStatus")).to_have_text("正在核对本机原文…")
                page.keyboard.press("Shift+Tab")
                expect(first).to_be_focused()
                page.evaluate("window.__wordFocusGate.release()")
                mark = page.locator("#sourceBody mark")
                expect(mark).to_have_text("正文第 3 段：负责人：南组")
                expect(page.locator("#sourceName")).to_have_text("附件 2 · 交接.docx")
                expect(first).to_be_focused()

                page.locator("#sourceClose").press("Enter")
                expect(second).to_be_focused()
                expect(page.locator("#sourcePreview")).to_be_hidden()
                # Gate is one-shot: if focus stays on the next invocation,
                # moving it onto the verified paragraph is still intentional.
                second.press("Enter")
                expect(mark).to_be_focused()
                page.locator("#sourceClose").press("Enter")
                expect(second).to_be_focused()
                # Same task and files, but a later snapshot has only a
                # legacy, text-only receipt. No changed source response:
                # the ordinary server still verifies the original BLOB.
                with closing(sqlite3.connect(Path(tmp, "isolated.db"))) as db:
                    saved, = db.execute("SELECT result FROM workbench_tasks WHERE id=?", (batch,)).fetchone()
                    legacy = json.loads(saved)
                    del legacy["word_citations"]

                    def publish(result):
                        with db:
                            db.execute("UPDATE workbench_tasks SET result=? WHERE id=?", (result, batch))
                        page.evaluate("() => refresh()")

                    second.press("Enter")
                    expect(mark).to_be_focused()
                    publish(saved)
                    expect(mark).to_be_focused()
                    publish(json.dumps(legacy))
                    expect(citations).to_be_hidden()
                    expect(page.locator("#sourcePreview")).to_be_hidden()
                    expect(page.locator("#sourceStatus")).to_be_empty()
                    expect(mark).to_have_count(0)
                    originals = page.locator("#sources button")
                    expect(originals.nth(1)).to_have_attribute("aria-expanded", "false")

                    # Manual original review has no dependency on the proof.
                    originals.nth(1).press("Enter")
                    expect(page.locator("#sourceBody")).to_contain_text("负责人：南组")
                    publish(saved)
                    expect(second).to_be_visible()
                    expect(page.locator("#sourceBody")).to_contain_text("负责人：南组")
                    expect(mark).to_have_count(0)

                    page.evaluate(_GATE, path)
                    second.press("Enter")
                    self.assertEqual(page.evaluate(_WAIT), 200)
                    publish(json.dumps(legacy))
                    expect(citations).to_be_hidden()
                    page.evaluate("window.__wordFocusGate.release()")
                    expect(page.locator("#sourcePreview")).to_be_hidden()
                    expect(page.locator("#sourceStatus")).to_be_empty()
                    expect(mark).to_have_count(0)
                self.assertEqual((outside, errors), ([], []))
            provider.assert_not_called()


if __name__ == "__main__":
    unittest.main()

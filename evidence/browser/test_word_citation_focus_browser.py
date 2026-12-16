"""Real Chromium regression for a delayed, verified multi-Word citation read."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from test_docx_evidence import QUERY, document
from test_server import live


# Once held by the page, this still uses the actual local Workbench response;
# no replacement body, external URL, server sleep or fixture-only product mode.
_GATE = """path => {
 const original = window.fetch.bind(window);
 const gate = {ready:false, armed:true, status:null, release:null};
 window.__wordFocusGate = gate;
 window.fetch = async (input, init) => {
  const response = await original(input, init);
  if (gate.armed && input === path && init?.method === 'POST') {
   gate.armed = false;
   gate.status = response.status;
   await new Promise(resolve => {
    gate.release = resolve;
    gate.ready = true;
   });
  }
  return response;
 };
}"""


@unittest.skipUnless(os.environ.get("CHROME"), "requires an existing Chromium binary")
class WordCitationFocusBrowser(unittest.TestCase):
    def test_delayed_verified_paragraph_does_not_steal_keyboard_focus(self):
        same_name = "交接.docx"
        docs = [
            document("编号：北", "负责人：北组"),
            document("编号：南", "", "负责人：南组"),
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
                page.locator("#count").fill("2")
                with page.expect_response(lambda r: r.url == origin + "/api/tasks"
                                          and r.request.method == "POST") as created:
                    page.locator("#create").click()
                self.assertEqual(created.value.status, 201)
                batch = created.value.json()["batch_id"]
                expect(page.locator("#counts")).to_have_text("已就绪 0 / 2")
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

                page.evaluate(_GATE, path)
                second.focus()
                with page.expect_request(lambda req: req.url == origin + path and req.method == "POST"):
                    second.press("Enter")
                page.wait_for_function("window.__wordFocusGate.ready")
                self.assertEqual(page.evaluate("window.__wordFocusGate.status"), 200)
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
                self.assertEqual((outside, errors), ([], []))
            provider.assert_not_called()


if __name__ == "__main__":
    unittest.main()

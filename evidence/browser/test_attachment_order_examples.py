"""Exercise the Workbench's explicit, file-free way out of a withheld result."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from desktop import LocalAPI
from server import ThreadingHTTPServer
from test_server import live


@skipUnless(os.environ.get("CHROME"), "set CHROME in an isolated loopback-only environment")
class AttachmentOrderExamples(TestCase):
    def test_withheld_to_new_task_never_carries_a_source_or_overwrites_a_draft(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("no model")))
        api = LocalAPI(self.enterContext(live(folder / "tasks.db", model="synthetic",
                                              http_server=ThreadingHTTPServer)))
        origin = f"http://127.0.0.1:{api.port}"
        browser = self.enterContext(sync_playwright()).chromium.launch(
            executable_path=os.environ["CHROME"],
            args=["--no-sandbox", "--no-proxy-server", "--disable-background-networking",
                  "--disable-component-update", "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"])
        self.addCleanup(browser.close)
        page = browser.new_page()
        errors, posts = [], []
        page.on("pageerror", lambda error: errors.append(str(error)))

        def restrict(route):
            request = route.request
            if not request.url.startswith(origin + "/"):
                errors.append(request.url)
                return route.abort()
            if request.method == "POST":
                posts.append(request.url)
            route.continue_()

        page.route("**/*", restrict)
        page.goto(origin)
        node = page.locator
        prompt, count, picker = node("#prompt"), node("#count"), node("#picker")
        guide = node("#orderGuide")
        date = node('[data-order-example="date"]')
        version = node('[data-order-example="version"]')
        changes = node('[data-order-example="changes"]')

        def upload(bodies):
            expect(picker).to_be_enabled()
            picker.set_input_files([dict(name="交接.txt", mimeType="text/plain", buffer=body.encode())
                                    for body in bodies])
            node("#upload").click()
            expect(node("#state")).to_have_text("已完成")

        def check_layout():
            for width in (320, 390, 430, 1280):
                page.set_viewport_size({"width": width, "height": 640})
                self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                for control in (guide.locator("summary"), date, version, changes):
                    box = control.bounding_box()
                    self.assertGreaterEqual(box["x"], 0)
                    self.assertLessEqual(box["x"] + box["width"], width)
                    if width < 700:
                        self.assertGreaterEqual(box["height"], 44)
            page.set_viewport_size({"width": 320, "height": 568})

        page.set_viewport_size({"width": 320, "height": 568})
        prompt.fill("总结这两份记录，判断下一步应该找谁。")
        count.fill("2")
        node("#create").click()
        upload(("备注：OLD-RIVER", "备注：OLD-HILL"))
        expect(node("#withheldNote")).to_be_visible()
        original, = api.tasks()
        self.assertTrue(node("#hashes").evaluate(
            "el => el.open && !!(el.compareDocumentPosition(document.querySelector('#orderGuide')) & 4)"))
        guide.locator("summary").click()
        check_layout()

        node("#new").click()
        prompt.fill("保留这份草稿  ")
        count.fill("3")
        node("#textOnly").check()
        node("#list button").first.click()
        for number, body in enumerate(("备注：OLD-RIVER", "备注：OLD-HILL"), 1):
            title = f"附件 {number} · 交接.txt"
            page.get_by_role("button", name="查看原文：" + title, exact=True).click()
            expect(node("#sourceName")).to_have_text(title)
            expect(node("#sourceBody")).to_have_text(body)
        before = list(posts)
        changes.click()
        expect(prompt).to_have_value("保留这份草稿  ")
        expect(node("#textOnly")).to_be_checked()
        expect(count).to_have_value("3")
        expect(node("#notice")).to_contain_text("未替换")
        expect(node("#sourceBody")).to_have_text("")
        check_layout()
        self.assertEqual(posts, before)

        prompt.fill("")
        count_expected = "3"
        for button, question, bodies, verdict in (
            (date, "按日期排序", ("日期：2024-02-29", "Date: 2023-03-01"), "最晚日期 · 2024-02-29：附件 1"),
            (version, "按版本号排序", ("版本号：1.2", "Version: 1.10"), "最高版本 · 1.10：附件 2"),
            (changes, "按版本比较这些附件的「负责人」",
             ("版本号：1.10\n值班人：青竹", "Version: 1.2\n值班人：晴岚"),
             "1.2 → 1.10：变化"),
        ):
            node("#list button").last.click()
            expect(node("#withheldNote")).to_be_visible()
            before = list(posts)
            button.focus()
            button.press("Enter")
            expect(prompt).to_have_value(question)
            expect(prompt).to_be_focused()
            if button == changes:
                self.assertEqual(prompt.evaluate("el => el.value.slice(el.selectionStart, el.selectionEnd)"), "负责人")
                page.keyboard.insert_text("值班人")
                expect(prompt).to_have_value("按版本比较这些附件的「值班人」")
            expect(count).to_have_value(count_expected)
            expect(node("#textOnly")).not_to_be_checked()
            self.assertEqual(posts, before)
            count.fill("2")
            node("#create").click()
            expect(node("#counts")).to_have_text("已就绪 0 / 2")
            self.assertEqual(picker.evaluate("el => el.files.length"), 0)
            self.assertEqual(api.tasks()[0]["files"], [])
            upload(bodies)
            expect(node("#result")).to_contain_text(verdict)
            expect(node("#orderGuide")).to_be_hidden()
            expect(node("#detail")).not_to_contain_text("OLD-RIVER")
            count_expected = ""
            node("#new").click()

        self.assertEqual(len(api.tasks()), 4)
        self.assertEqual(api.task(original["batch_id"]), original)
        self.assertEqual(errors, [])
        model.assert_not_called()

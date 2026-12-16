"""Chromium evidence: bounded desktop chronology format hints, not inferred answers."""
from base64 import b64encode
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest import TestCase, skipUnless
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from desktop import LocalAPI
from server import ThreadingHTTPServer
from test_server import live


D = (("一.txt", "日期：2025-01-01\n说明：这只是备注中的日期 2099-01-01\n"),
     ("二.log", "日期：2025-02-01\n"), ("三.md", "日期：2025-01-15\n"))
V = (("一.txt", "版本号：1.1\n说明：备注不参与比较\n"),
     ("二.log", "版本号：1.2\n"), ("三.md", "版本号：1.3\n"))
CASES = (
    ("按日期排序", D[:2] + (("三.csv", "日期,说明\n2025-02-01,普通表格\n"),), "日期：2026-06-18"),
    ("按版本号排序", V[:2] + (("三.md", "# 列表不是字段行\n版本号：1.3\n"),), "版本号：1.10"),
    ("按日期排序", D[:2] + (("三.txt", "日期：2025-01-15\n日期：2025-01-16\n"),), None),
    ("按版本号排序", V[:2] + (("三.txt", "版本号：1.3\n版本号：1.4\n"),), None),
    ("按日期排序", D, None),
    ("按版本号排序", V, None),
    ("按版本号排序并推荐最适合使用的文件 SYNTHETIC-QUESTION", V, None),
)


@skipUnless(os.environ.get("CHROME"), "requires an existing Chromium binary")
class ChronologyFormatHint(TestCase):
    def test_only_known_format_declines_get_fixed_example_and_saved_result_is_unchanged(self):
        db = Path(self.enterContext(TemporaryDirectory())) / "fixture.sqlite"
        provider = self.enterContext(patch("server.ask_model", side_effect=AssertionError("no model is needed")))
        pw = self.enterContext(sync_playwright())
        browser = pw.chromium.launch(executable_path=os.environ["CHROME"], args=[
            "--no-sandbox", "--no-proxy-server", "--disable-background-networking", "--disable-component-update",
            "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
        ])
        self.addCleanup(browser.close)
        with live(db, http_server=ThreadingHTTPServer) as port:
            api = LocalAPI(port)
            saved = []
            for question, originals, example in CASES:
                key = api.create(question, 3)["batch_id"]
                for i, (name, raw) in enumerate(originals):
                    api.request(api.path(key) + "/files", {"event_id": f"fixture-{i}", "filename": name,
                                                          "data": b64encode(raw.encode()).decode("ascii")})
                deadline = monotonic() + 6
                while (row := api.task(key))["state"] not in ("complete", "failed") and monotonic() < deadline:
                    sleep(.02)
                self.assertEqual(row["state"], "complete", row.get("error"))
                if question == "按日期排序" and originals == D:
                    self.assertTrue(row["result"]["text"].startswith("日期顺序（从早到晚）"))
                    self.assertNotIn("2099-01-01", row["result"]["text"])
                if question == "按版本号排序" and originals == V:
                    self.assertTrue(row["result"]["text"].startswith("版本顺序（从低到高）"))
                saved.append((key, row["result"], example))
        downloads = {}
        with live(db, http_server=ThreadingHTTPServer) as port:
            api, origin = LocalAPI(port), f"http://127.0.0.1:{port}"
            for width, height in ((320, 568), (1280, 850)):
                context = browser.new_context(viewport={"width": width, "height": height},
                                              is_mobile=width == 320, has_touch=width == 320,
                                              accept_downloads=True)
                outside, posts, errors = [], [], []
                try:
                    def fence(route):
                        if not route.request.url.startswith(origin + "/"):
                            outside.append(route.request.url)
                            return route.abort()
                        if route.request.method == "POST":
                            posts.append(route.request.url)
                        return route.continue_()
                    context.route("**/*", fence)
                    page = context.new_page()
                    page.on("pageerror", lambda error: errors.append(str(error)))
                    for key, receipt, example in saved:
                        with self.subTest(width=width, key=key, example=example):
                            page.goto("about:blank")
                            page.goto(origin + "/#task=" + key)
                            expect(page.locator("#state")).to_have_text("已完成")
                            expect(page.locator("#counts")).to_have_text("已就绪 3 / 3")
                            expect(page.locator("#result")).to_have_js_property("textContent", receipt["text"])
                            help_panel = page.locator("#chronologyFormatHelp")
                            if example:
                                expect(help_panel).to_be_visible(timeout=2000)
                                expect(help_panel).to_contain_text("每个非空行写一个「字段：值」")
                                expect(help_panel).to_contain_text("说明可省略，不参与排序")
                                expect(help_panel).to_contain_text("示例不是附件里的值")
                                expect(help_panel.locator("pre")).to_have_js_property(
                                    "textContent", example + "\n说明：仅记录备注")
                                expect(page.locator("#result")).to_contain_text("不对部分附件排序")
                                self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                                self.assertNotIn("SYNTHETIC-QUESTION", help_panel.inner_text())
                                with page.expect_download() as captured:
                                    page.locator("#downloadResult").click()
                                item = captured.value
                                self.assertIsNone(item.failure())
                                raw = Path(item.path()).read_bytes()
                                self.assertIn(receipt["text"].encode(), raw)
                                self.assertNotIn("示例不是附件里的值".encode(), raw)
                                self.assertEqual(downloads.setdefault(key, raw), raw)
                            else:
                                expect(help_panel).to_be_hidden()
                            self.assertEqual(api.task(key)["result"], receipt)

                    # A selection in the same page must clear any prior example.
                    bad_date, good_date = saved[0][0], saved[4][0]
                    page.goto("about:blank")
                    page.goto(origin + "/#task=" + bad_date)
                    expect(page.locator("#chronologyFormatHelp")).to_be_visible()
                    page.locator(f'#list li[data-task-id="{good_date}"] button').click()
                    expect(page.locator("#result")).to_contain_text("日期顺序（从早到晚）")
                    expect(page.locator("#chronologyFormatHelp")).to_be_hidden()
                    expect(page.locator("#chronologyFormatExample")).to_be_empty()
                    self.assertEqual((outside, posts, errors), ([], [], []))
                finally:
                    context.close()
        provider.assert_not_called()
        print("Chromium: 320px and desktop, 2 format tips + 5 controls at each width; identical saved results and exports.",
              flush=True)

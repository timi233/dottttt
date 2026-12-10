"""Real Chromium checks for the inert phone shell; no service or credentials."""
import json
import os
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright


SHELL = Path(__file__).resolve().parents[2] / "mobile_shell.html"
PRIVATE_FIXTURE = "MUST_NOT_ECHO_DESKTOP_SOURCE"
FIXTURE = {"connection": "ready", "task": {"state": "collecting", "received": 2,
                                          "expected": 3, "title": PRIVATE_FIXTURE,
                                          "content": f'<img src="https://fixture.invalid/{PRIVATE_FIXTURE}">'}}


def scenario(browser, width, query="", fixture=None, expected=None):
    context = browser.new_context(viewport={"width": width, "height": 850},
                                  is_mobile=True, has_touch=True, locale="zh-CN")
    try:
        if fixture is not None:
            context.add_init_script(script="window.dotMobileSyntheticFixture = " + json.dumps(fixture))
        page = context.new_page()
        requests, errors = [], []
        page.on("request", lambda req: requests.append(req.url))
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(SHELL.as_uri() + query)
        expect(page.get_by_role("heading", name="手机工作台")).to_be_visible()
        action = page.get_by_role("button", name="打开对话")
        expect(action).to_be_disabled()
        help_link = page.locator("#connectionHelp")
        for control in (action, help_link):
            box = control.bounding_box()
            assert min(box["width"], box["height"]) >= 44, (width, box)
        layout = page.evaluate("() => [document.documentElement.clientWidth, document.documentElement.scrollWidth]")
        assert layout == [width, width], (width, layout)
        page.keyboard.press("Tab")
        expect(help_link).to_be_focused()
        assert help_link.evaluate("e => getComputedStyle(e).outlineStyle") == "solid"
        page.keyboard.press("Enter")
        expect(page.get_by_text("以后需要在桌面端主动发起配对。", exact=False)).to_be_visible()
        help_link.tap()
        expect(page.get_by_text("以后需要在桌面端主动发起配对。", exact=False)).to_be_hidden()
        if expected is None:
            expect(page.locator("#previewLabel")).to_be_hidden()
            expect(page.locator("#connectionLabel")).to_have_text("未连接")
            expect(page.locator("#taskDetail")).to_have_text("未连接时不读取任务或附件。")
            expect(page.locator("#taskProgress")).to_be_hidden()
        else:
            expect(page.locator("#previewLabel")).to_have_text("合成预览 · 未连接任何设备")
            for id_, text in expected.items():
                expect(page.locator("#" + id_)).to_have_text(text)
            if expected.get("taskState") == "收集中":
                expect(page.locator("#taskProgress")).to_be_visible()
                assert page.locator("#taskProgress").evaluate("p => [p.value, p.max]") == [2, 3]
            else:
                expect(page.locator("#taskProgress")).to_be_hidden()
        assert PRIVATE_FIXTURE not in page.locator("body").inner_text()
        assert not page.locator("img").count()
        assert not [u for u in requests if urlsplit(u).scheme in ("http", "https", "ws", "wss")], requests
        assert not errors, errors
    finally:
        context.close()


def main():
    executable = os.environ.get("DOT_CHROMIUM_EXECUTABLE")
    options = {"executable_path": executable} if executable else {}
    with sync_playwright() as p:
        browser = p.chromium.launch(**options)
        try:
            for width in (320, 390, 430):
                scenario(browser, width)
                # A global fixture alone cannot accidentally enable the preview.
                scenario(browser, width, fixture=FIXTURE)
                scenario(browser, width, "?fixture=synthetic")
                scenario(browser, width, "?fixture=synthetic", FIXTURE, {
                    "connectionLabel": "已配对 · 示例", "taskState": "收集中", "taskDetail": "已收 2 / 3 份附件",
                })
            scenario(browser, 320, "?fixture=synthetic", {"connection": "waiting", "task": FIXTURE["task"]}, {
                "connectionLabel": "等待配对 · 示例", "taskDetail": "未连接时不读取任务或附件。",
            })
            scenario(browser, 320, "?fixture=synthetic",
                     {"connection": "ready", "task": dict(FIXTURE["task"], received=999)}, {
                         "connectionLabel": "已配对 · 示例", "taskDetail": "没有可显示的任务状态。",
                     })
            scenario(browser, 390, "?fixture=synthetic",
                     {"connection": "ready", "task": {"state": "complete", "received": 3, "expected": None}}, {
                         "connectionLabel": "已配对 · 示例", "taskState": "已完成", "taskDetail": "已收到 3 份附件",
                     })
            scenario(browser, 430, "?fixture=synthetic",
                     {"connection": "ready", "task": {"state": "failed", "received": 0, "expected": None}}, {
                         "connectionLabel": "已配对 · 示例", "taskState": "未完成", "taskDetail": "已收到 0 份附件",
                     })
        finally:
            browser.close()
    print("16 Chromium cases passed: 320/390/430 touch, keyboard and focus, inert default, filtered demo, zero network.")


if __name__ == "__main__":
    main()

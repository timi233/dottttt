"""Offline Chromium check: real projected rows -> browser module -> mobile shell."""
from pathlib import Path
import base64
from hashlib import sha256
import os
import re
import shutil

from playwright.sync_api import expect, sync_playwright
from mobile_projection import MobileProjectionScope
from test_mobile_status_view_adapter import A, B, PRIVATE, THREAD, group

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "mobile_status_view_adapter.mjs"
HTML = (ROOT / "mobile_shell.html").read_text(encoding="utf-8")
SHELL = "https://mobile-fixture.invalid/"
# The ordinary page keeps its strict CSP. The intercepted synthetic fixture
# embeds the exact module as an inline module; it never fetches it.
ADAPTER = SOURCE.read_text(encoding="utf-8") + "\nwindow.fixtureAdapter=createMobileStatusViewAdapter();"
assert "</script" not in ADAPTER.lower()
fixture_hash = base64.b64encode(sha256(ADAPTER.encode("utf-8")).digest()).decode("ascii")
FIXTURE_HTML = re.sub(r"(script-src 'sha256-[^']+')",
                      lambda match: match[1] + " 'sha256-" + fixture_hash + "'",
                      HTML, count=1).replace("</body>", '<script type="module">' + ADAPTER +
                                             '</script></body>')
FIRST = group(MobileProjectionScope(True, frozenset({THREAD}), frozenset({A})), A)
SECOND = group(MobileProjectionScope(True, task_ids=frozenset({B})), B)

with sync_playwright() as pw:
    executable = os.environ.get("CHROME") or shutil.which("chromium")
    browser = pw.chromium.launch(executable_path=executable)
    try:
        for width in (320, 390, 430):
            context = browser.new_context(viewport={"width": width, "height": 844},
                                          has_touch=True, is_mobile=True, service_workers="block")
            requests = []
            def intercept(route):
                requests.append(route.request.url)
                if route.request.url in (SHELL, SHELL + "?fixture=synthetic"):
                    body = HTML if route.request.url == SHELL else FIXTURE_HTML
                    route.fulfill(status=200, content_type="text/html; charset=utf-8", body=body)
                else:
                    route.abort()
            context.route("**/*", intercept)
            page = context.new_page()
            page.goto(SHELL)
            assert page.evaluate("typeof window.dotMobileRenderSyntheticFixture") == "undefined"
            expect(page.locator("#taskBadge")).to_be_hidden()
            page.goto(SHELL + "?fixture=synthetic")
            page.wait_for_function("Boolean(window.fixtureAdapter)")
            page.evaluate("""({id, replies}) => {
              const adapter = window.fixtureAdapter;
              window.dotMobileRenderSyntheticFixture(adapter.commit(adapter.begin(id), replies));
            }""", {"id": A, "replies": FIRST})
            expect(page.locator("#taskState")).to_have_text("已完成")
            expect(page.locator("#taskDetail")).to_have_text("已收 1 / 2 份附件")
            expect(page.locator("#taskProgress")).to_be_visible()
            page.evaluate("""({id, replies}) => {
              const a = window.fixtureAdapter;
              window.dotMobileRenderSyntheticFixture(a.commit(a.begin(id), replies));
            }""", {"id": B, "replies": SECOND})
            expect(page.locator("#taskState")).to_have_text("处理中")
            expect(page.locator("#taskProgress")).to_be_hidden()
            page.evaluate("""({id, replies}) => {
              const a = window.fixtureAdapter;
              const old = a.begin(id);
              a.disconnect();
              window.dotMobileRenderSyntheticFixture(a.commit(old, replies));
            }""", {"id": A, "replies": FIRST})
            expect(page.locator("#taskBadge")).to_be_hidden()
            expect(page.locator("#taskProgress")).to_be_hidden()
            expect(page.locator("#taskState")).to_be_empty()
            expect(page.locator("#taskDetail")).to_have_text("未连接时不读取任务或附件。")
            assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
            for hidden in (A, B, THREAD, PRIVATE):
                assert hidden not in page.locator("body").inner_text()
            assert requests == [SHELL, SHELL + "?fixture=synthetic"], requests
            context.close()
            print(f"{width}px projected state, scope switch and late reply: passed")
    finally:
        browser.close()

"""Real Chromium check for the isolated mobile pairing presentation.

PYTHONPATH=. CHROME=/path/to/chromium python3 -B evidence/mobile/test_mobile_pairing_ui_browser.py

All responses are fulfilled in Playwright interception; no endpoint actually
exists. It is UX evidence, not a real pairing service or device test.
"""
from pathlib import Path
import os
import unittest
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright


SHELL = "https://pairing-ui.invalid/"
HTML = Path(__file__).with_name("pairing_ui_rehearsal.html").read_text(encoding="utf-8")
INVITE = "i" * 43
CLAIM = "c" * 43
CODE = "042815"
PROBE = """() => ({
  url: location.href, session: sessionStorage.length, local: localStorage.length,
  cookie: document.cookie, invite: document.getElementById('invite').value,
  actualCode: document.getElementById('pairCode').textContent,
  overflow: document.documentElement.scrollWidth > innerWidth
})"""
FIXTURE_TRANSPORT = """
(() => {
  const action = async (path, body, signal) => {
    const reply = await fetch(path, {method:'POST', headers:{'Content-Type':'application/json'},
      body:JSON.stringify(body), cache:'no-store', redirect:'error', signal});
    if (!reply.ok) throw new Error('fixture rejected');
    return reply.json();
  };
  window.dotPairingFixtureTransport = Object.freeze({
    claim: (invite, signal) => action('/fixture/pair/claim', {invite}, signal),
    redeem: (claim, signal) => action('/fixture/pair/redeem', {claim}, signal),
    disconnect: () => action('/fixture/pair/disconnect', {}),
  });
})();
"""


class LocalOnlyTransport:
    def __init__(self):
        self.authorized = False
        self.offer = "claimed"
        self.final = None
        self.ttl = 30000
        self.calls = []
        self.unexpected = []
        self.redeem_count = 0
        self.disconnected = False

    def route(self, route):
        request = route.request
        url = request.url
        if url == SHELL and request.method == "GET":
            route.fulfill(status=200, content_type="text/html; charset=utf-8", body=HTML)
            return
        path = urlsplit(url)
        if path.query or path.fragment or url != SHELL[:-1] + path.path or request.method != "POST":
            self.unexpected.append((request.method, url))
            route.abort()
            return
        data = request.post_data_json
        if path.path == "/fixture/pair/claim" and data == {"invite": INVITE}:
            self.calls.append("claim")
            value = {"outcome": self.offer}
            if self.offer == "claimed":
                value.update(claim=CLAIM, code=CODE, expiresInMs=self.ttl)
        elif path.path == "/fixture/pair/redeem" and data == {"claim": CLAIM}:
            self.calls.append("redeem")
            self.redeem_count += 1
            if self.final == "transport_failure":
                route.fulfill(status=503)
                return
            outcome = self.final or ("paired" if self.authorized else "waiting")
            value = {"outcome": outcome}
        elif path.path == "/fixture/pair/disconnect" and data == {}:
            self.calls.append("disconnect")
            self.disconnected = True
            value = {"outcome": "disconnected"}
        else:
            self.unexpected.append((request.method, url))
            route.abort()
            return
        route.fulfill(status=200, json=value, headers={"Cache-Control": "no-store"})


class NativeMobileBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        playwright = sync_playwright().start()
        cls.addClassCleanup(playwright.stop)
        cls.browser = playwright.chromium.launch(executable_path=os.environ.get("CHROME") or None)
        cls.addClassCleanup(cls.browser.close)

    def fixture(self, width=390, height=844, *, connected=True, mobile=True):
        context = self.browser.new_context(viewport={"width":width,"height":height},
                                           is_mobile=mobile, has_touch=mobile, service_workers="block")
        self.addCleanup(context.close)
        transport = LocalOnlyTransport()
        context.route("**/*", transport.route)
        if connected:
            context.add_init_script(script=FIXTURE_TRANSPORT)
        page = context.new_page()
        console, failures = [], []
        page.on("console", lambda message: console.append(message.text))
        page.on("pageerror", lambda error: failures.append(str(error)))
        self.addCleanup(lambda: self.assertEqual(failures, []))
        self.addCleanup(lambda: self.assertFalse(any(x in msg for x in (INVITE,CLAIM,CODE) for msg in console)))
        self.addCleanup(lambda: self.assertEqual(transport.unexpected, []))
        page.goto(SHELL)
        return page, transport

    def assert_private(self, page, *, code=""):
        view = page.evaluate(PROBE)
        self.assertEqual(view["invite"], "")
        self.assertEqual(view["actualCode"], code)
        self.assertEqual((view["session"], view["local"], view["cookie"]), (0, 0, ""))
        self.assertFalse(view["overflow"])
        self.assertEqual(view["url"], SHELL)
        body = page.locator("body").inner_text()
        self.assertNotIn(INVITE, body)
        self.assertNotIn(CLAIM, body)
        if not code:
            self.assertNotIn(CODE, body)

    def claim(self, page):
        page.get_by_label("邀请码", exact=True).fill(INVITE)
        page.get_by_role("button", name="发送配对请求").click()
        expect(page.get_by_role("heading", name="请在电脑上核对")).to_be_focused()
        expect(page.locator("#step2")).to_have_attribute("aria-current", "step")
        self.assert_private(page, code=CODE)

    def test_default_does_not_connect_or_accept_invitation(self):
        page, fixture = self.fixture(connected=False)
        expect(page.get_by_role("button",name="发送配对请求")).to_be_disabled()
        expect(page.get_by_role("status")).to_contain_text("未配置")
        self.assert_private(page)
        self.assertEqual(fixture.calls, [])

    def test_three_widths_pair_and_disconnect_without_overflow(self):
        for width in (320, 390, 430):
            with self.subTest(width=width):
                page, fixture = self.fixture(width)
                self.claim(page)
                expect(page.get_by_role("heading",name="测试配对已完成")).to_be_hidden()
                for name in ("电脑上已确认", "取消配对"):
                    self.assertGreaterEqual(page.get_by_role("button",name=name).bounding_box()["height"], 44)
                fixture.authorized = True
                expect(page.get_by_role("heading",name="测试配对已完成")).to_be_focused(timeout=4500)
                expect(page.locator("#step3")).to_have_attribute("aria-current", "step")
                self.assert_private(page)
                page.get_by_role("button",name="断开测试连接").tap()
                expect(page.get_by_role("heading",name="输入一次性邀请码")).to_be_focused()
                expect(page.get_by_role("status")).to_contain_text("不保留配对信息")
                self.assert_private(page)
                self.assertEqual(fixture.calls[0], "claim")
                self.assertEqual(fixture.calls[-1], "disconnect")
                self.assertTrue(fixture.calls[1:-1])
                self.assertTrue(all(x == "redeem" for x in fixture.calls[1:-1]))

    def test_keyboard_validation_denial_and_retry(self):
        page, fixture = self.fixture(mobile=False)
        page.keyboard.press("Tab")
        invite = page.get_by_label("邀请码", exact=True)
        expect(invite).to_be_focused()
        page.keyboard.insert_text("too short")
        page.keyboard.press("Enter")
        expect(invite).to_have_attribute("aria-invalid", "true")
        expect(page.get_by_role("status")).to_contain_text("格式不对")
        self.assertEqual(fixture.calls, [])
        self.assert_private(page)
        fixture.offer = "denied"
        page.keyboard.insert_text(INVITE)
        page.keyboard.press("Enter")
        expect(page.get_by_role("status")).to_contain_text("邀请码不可用")
        expect(invite).to_be_focused()
        self.assert_private(page)
        fixture.offer = "claimed"
        page.keyboard.insert_text(INVITE)
        page.keyboard.press("Enter")
        expect(page.get_by_role("heading",name="请在电脑上核对")).to_be_focused()
        # The step's first focusable control follows the programmatically
        # focused heading in sequential native keyboard movement.
        page.keyboard.press("Tab")
        expect(page.get_by_role("button",name="电脑上已确认")).to_be_focused()
        fixture.final = "denied"
        page.keyboard.press("Enter")
        expect(page.get_by_role("status")).to_contain_text("未获同意")
        expect(page.get_by_role("heading",name="输入一次性邀请码")).to_be_focused()
        self.assert_private(page)
        self.assertEqual(fixture.calls, ["claim","claim","redeem"])

    def test_expiry_and_pagehide_clear_pairing_material(self):
        page, fixture = self.fixture()
        fixture.ttl = 1000
        self.claim(page)
        expect(page.get_by_role("status")).to_contain_text("已过期",timeout=3500)
        self.assert_private(page)
        self.assertEqual(fixture.calls, ["claim"])
        fixture.ttl = 30000
        self.claim(page)
        page.evaluate("dispatchEvent(new Event('pagehide'))")
        expect(page.get_by_role("status")).to_contain_text("没有保留")
        expect(page.get_by_role("heading",name="请在电脑上核对")).to_be_hidden()
        self.assert_private(page)
        self.assertEqual(fixture.calls, ["claim","claim"])

    def test_transport_failure_pauses_and_manual_check_recovers(self):
        page, fixture = self.fixture()
        self.claim(page)
        fixture.final = "transport_failure"
        page.get_by_role("button",name="电脑上已确认").tap()
        expect(page.get_by_role("status")).to_contain_text("暂时无法核实")
        page.wait_for_timeout(1850)  # greater than the first automatic interval
        self.assertEqual(fixture.calls, ["claim","redeem"])
        self.assert_private(page, code=CODE)
        fixture.final = None
        fixture.authorized = True
        page.get_by_role("button",name="电脑上已确认").tap()
        expect(page.get_by_role("heading",name="测试配对已完成")).to_be_focused()
        self.assert_private(page)


if __name__ == "__main__":
    unittest.main(verbosity=2)

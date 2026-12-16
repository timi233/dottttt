"""Opt-in phone-sized Chromium evidence; route interception only, no listener.

Run inside a sealed Linux network namespace with cached CHROME and Playwright.
This checks the fixture DOM/controller and fetch contract, not real handset
pairing, service authentication, TLS certificates or a production route.
The focus/background events themselves are synthetic in headless Chromium;
clicks, touches, keyboard input and back navigation use browser actions.
"""
import os
from pathlib import Path
import re
from time import time
import unittest
from urllib.parse import urlsplit

from playwright.sync_api import Error, expect, sync_playwright

from evidence.mobile.outbound_tls_roundtrip_fixture import require_isolation


ROOT = Path(__file__).resolve().parents[2]
UI = Path(__file__).with_name("scope_readiness_ui")
ORIGIN = "https://scope-ui.invalid:9443"
BASE = "/_fixture/scope/"
PAGE = ORIGIN + BASE
AWAY = ORIGIN + "/_fixture/away/"
CLAIM_ROUTE = "/api/mobile/pair/claim"
REDEEM_ROUTE = "/api/mobile/pair/redeem"
CONFIRM_ROUTE = "/api/mobile/pair/confirm"
BOOT = "/api/mobile/enrolled/chat/bootstrap"
SEND, REPLY = "/api/mobile/enrolled/chat/send", "/api/mobile/enrolled/chat/reply"
INVITE, CLAIM, CODE = "i" * 43, "c" * 43, "071043"
ATTEMPT, SCOPE = "a" * 32, "b" * 32
FRESH_INVITE, FRESH_CLAIM, FRESH_CODE, FRESH_ATTEMPT = "j" * 43, "f" * 43, "082154", "6" * 32
GRANT, NEW_GRANT, NEW_SCOPE = "c" * 32, "d" * 32, "e" * 32
PROMPT, ANSWER = "帮我看看这条合成消息。", "这条合成消息已经收到。"
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")
ASSETS = {
    BASE: (UI / "index.html", "text/html; charset=utf-8"),
    BASE + "view.mjs": (UI / "view.mjs", "text/javascript; charset=utf-8"),
    BASE + "pair.css": (ROOT / "mobile_first_party_pair.css", "text/css; charset=utf-8"),
    BASE + "text.css": (UI / "text.css", "text/css; charset=utf-8"),
    BASE + "mobile_enrolled_text_turn.mjs": (ROOT / "mobile_enrolled_text_turn.mjs", "text/javascript; charset=utf-8"),
    BASE + "mobile_enrolled_conversation_readiness.mjs": (
        ROOT / "mobile_enrolled_conversation_readiness.mjs", "text/javascript; charset=utf-8"),
    BASE + "mobile_enrolled_pairing_completion.mjs": (
        ROOT / "mobile_enrolled_pairing_completion.mjs", "text/javascript; charset=utf-8"),
}
CONNECTOR = """
Object.defineProperty(window, 'dotEnrolledScopeFixture', {
  value: Object.freeze({
    async run(command, signal) {
      const request = new Request(command.url, {...command.options, signal});
      if (request.method !== 'POST' || request.mode !== 'same-origin' ||
          request.credentials !== 'same-origin' || request.cache !== 'no-store' ||
          request.redirect !== 'error')
        throw new Error('incorrect enrolled controller request mode');
      const response = await fetch(request);
      if (response.status !== 200 || response.type !== 'basic' ||
          response.headers.get('Cache-Control') !== 'no-store')
        return null;
      return {url: response.url, status: response.status, body: await response.json()};
    },
    onInvalidation(callback) {
      window.addEventListener('mock-enrolled-invalidate', event => callback(event.detail));
    },
  }),
});
"""


class LocalConnector:
    def __init__(self):
        self.post = []
        self.unexpected = []
        self.pc_confirmed = False
        self.pc_shared = False
        self.phase = "new"
        self.hold = False
        self.pending = None
        self.ttl = 30
        self.text_allowed = False
        self.grant = GRANT
        self.scope = SCOPE
        self.operation = None
        self.admitted = []
        self.published = []
        self.text_requests = []
        self.lost_send = False
        self.text_done = False
        self.invite, self.claim, self.code, self.attempt = INVITE, CLAIM, CODE, ATTEMPT
        self.relay_phase = None
        self.read_offline = False

    def restart_fixture(self):
        # Simulated coordinator lifetime loss, not a product reconnect.
        # Keep test-side offer/publication counters for assertions only. An
        # admitted relay offer is not proof of a saved desktop turn.
        self.invite, self.claim, self.code, self.attempt = FRESH_INVITE, FRESH_CLAIM, FRESH_CODE, FRESH_ATTEMPT
        self.phase = "new"
        self.pc_confirmed = self.pc_shared = self.text_allowed = False
        self.lost_send = self.text_done = self.read_offline = False
        self.relay_phase = self.operation = None
        self.scope, self.grant = NEW_SCOPE, NEW_GRANT

    def respond(self, route, packet, status=200):
        route.fulfill(status=status, json=packet, headers={"Cache-Control": "no-store"})

    def route(self, route):
        request = route.request
        path = urlsplit(request.url).path
        if request.url == ORIGIN + path and request.method == "GET" and path in ASSETS:
            source, content_type = ASSETS[path]
            route.fulfill(status=200, body=source.read_bytes(), content_type=content_type,
                          headers={"Cache-Control": "no-store"})
            return
        if request.url == AWAY and request.method == "GET":
            route.fulfill(status=200, body="<h1>另一页</h1>", content_type="text/html; charset=utf-8")
            return
        if (request.url == ORIGIN + path and request.method == "POST"
                and path in (CLAIM_ROUTE, REDEEM_ROUTE, CONFIRM_ROUTE, BOOT, SEND, REPLY)):
            headers = request.all_headers()
            marker = ("x-dot-mobile-enrolled-text" if path in (SEND, REPLY) else
                      "x-dot-mobile-enrolled-bootstrap" if path == BOOT else None)
            # Chromium interception is before browser-generated Fetch Metadata
            # is sent on the wire. The mock separately enforces Request.mode;
            # no headers are spoofed and the real listener guards are unchanged.
            if (headers.get("origin") == ORIGIN and headers.get("sec-fetch-site") in (None, "same-origin")
                    and headers.get("sec-fetch-mode") in (None, "same-origin")
                    and headers.get("content-type") == "application/json"
                    and {k for k in headers if k.startswith("x-dot-")} == ({marker} if marker else set())
                    and (marker is None or headers.get(marker) == "v1")):
                body = request.post_data_json
                if path == CLAIM_ROUTE and body in ({"invite": INVITE}, {"invite": FRESH_INVITE}):
                    self.post.append(path)
                    if self.phase != "new" or body != {"invite": self.invite}:
                        route.abort("failed")
                    else:
                        self.phase = "claimed"
                        self.respond(route, {"claim": self.claim, "code": self.code, "attempt": self.attempt})
                    return
                if (path == REDEEM_ROUTE and body == {"claim": self.claim}
                        and self.phase == "claimed" and self.pc_confirmed):
                    self.post.append(path)
                    self.phase = "reserved"
                    self.respond(route, {"state": "provisional", "attempt": self.attempt})
                    return
                if path == CONFIRM_ROUTE and body == {"attempt": self.attempt} and self.phase == "reserved":
                    self.post.append(path)
                    self.phase = "confirmed"
                    self.respond(route, {"state": "paired", "attempt": self.attempt})
                    return
                if (path == BOOT and self.phase == "confirmed" and request.post_data == "{}"
                        and headers.get("x-dot-mobile-enrolled-bootstrap") == "v1"):
                    self.post.append(path)
                    if not self.pc_shared:
                        route.abort("failed")
                    elif self.hold:
                        self.pending = route
                    else:
                        self.ready(route)
                    return
                if path == REPLY and body == {} and self.phase == "confirmed":
                    self.post.append(path)
                    self.text_requests.append((path, {}))
                    if not self.pc_shared or not self.text_allowed:
                        route.abort("failed")
                    elif not self.operation:
                        self.respond(route, {"state": "send_ready", "expires_at": int(time()) + self.ttl,
                                             "grant": self.grant})
                    else:
                        self.respond(route, self.project(named=False))
                    return
                if (path == SEND and isinstance(body, dict) and self.phase == "confirmed"
                        and set(body) == {"operation_id", "text", "grant"}
                        and isinstance(body["operation_id"], str) and UUID.fullmatch(body["operation_id"])
                        and body["text"] == PROMPT):
                    self.post.append(path)
                    self.text_requests.append((path, body))
                    if not self.pc_shared or not self.text_allowed or self.operation or body["grant"] != self.grant:
                        route.abort("failed")
                    else:
                        self.operation = body["operation_id"]
                        self.admitted.append((self.operation, self.scope, body["text"]))
                        if self.lost_send:
                            route.abort("failed")  # already admitted; only the phone receipt is lost
                        else:
                            self.respond(route, self.project(named=False))
                    return
                if (path == REPLY and isinstance(body, dict) and self.phase == "confirmed"
                        and set(body) == {"operation_id"} and isinstance(body["operation_id"], str)
                        and UUID.fullmatch(body["operation_id"])):
                    self.post.append(path)
                    self.text_requests.append((path, body))
                    if not self.text_allowed or self.read_offline or not self.admitted or self.operation is None or (
                        body["operation_id"], self.scope
                    ) != self.admitted[-1][:2]:
                        route.abort("failed")
                    else:
                        self.respond(route, self.project(named=True))
                    return
        fields = request.headers
        self.unexpected.append((request.method, request.url, self.phase,
                                tuple(fields.get(k) for k in ("origin", "sec-fetch-site", "sec-fetch-mode",
                                                              "content-type", "x-dot-mobile-enrolled-bootstrap"))))
        route.abort()

    def ready(self, route):
        self.respond(route, {"state": "scope_ready", "thread_id": self.scope, "expires_at": int(time()) + self.ttl})

    def project(self, *, named):
        # Mirrors the enrolled mailbox adapter's existing wire projection;
        # prepared/waiting/unconfirmed are broker-only, not new wire states.
        state = ({
            "prepared": "pending", "waiting": "pending", "unconfirmed": "pending",
            "unknown": "unknown", "reply": "complete",
        }[self.relay_phase] if self.relay_phase else "complete" if self.text_done else "pending")
        if self.relay_phase == "reply" and (self.operation, self.scope) not in self.published:
            state = "unknown"
        result = {"state": state, "operation_id": self.operation}
        if state == "complete" and named:
            result["text"] = ANSWER
        return result

    def publish_fixture_reply(self):
        assert self.operation is not None and self.admitted[-1][:2] == (self.operation, self.scope)
        self.published.append((self.operation, self.scope))
        self.relay_phase = "reply"

    def deliver_late(self):
        pending, self.pending = self.pending, None
        if pending is not None:
            try:
                self.ready(pending)
            except Error:
                pass  # A real abort may already have retired the mock response.


class EnrolledScopeBrowser(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        require_isolation()
        playwright = cls.enterClassContext(sync_playwright())
        cls.browser = playwright.chromium.launch(executable_path=os.environ["CHROME"])
        cls.addClassCleanup(cls.browser.close)

    def fixture(self, width=390, *, mobile=True, connected=True):
        context = self.browser.new_context(viewport={"width": width, "height": 568},
                                           is_mobile=mobile, has_touch=mobile, service_workers="block")
        self.addCleanup(context.close)
        connector = LocalConnector()
        context.route("**/*", connector.route)
        if connected:
            context.add_init_script(CONNECTOR)
        page = context.new_page()
        page.set_default_timeout(4500)
        errors = []
        page.on("pageerror", lambda event: errors.append(str(event)))
        self.addCleanup(lambda: self.assertEqual(errors, []))
        self.addCleanup(lambda: self.assertEqual(connector.unexpected, []))
        page.goto(PAGE)
        expect(page.get_by_role("heading", name="检查电脑分享")).to_be_visible()
        return page, connector

    def private(self, page):
        fields = page.evaluate("""() => ({
          overflow: document.documentElement.scrollWidth > innerWidth,
          invite: document.getElementById('invite').value,
          stored: [sessionStorage.length, localStorage.length, document.cookie],
        })""")
        self.assertEqual(fields, {"overflow": False, "invite": "", "stored": [0, 0, ""]})
        self.assertEqual(page.url, PAGE)
        dom = page.content()
        for hidden in (INVITE, CLAIM, ATTEMPT, FRESH_INVITE, FRESH_CLAIM, FRESH_ATTEMPT, SCOPE, NEW_SCOPE, GRANT, NEW_GRANT,
                       "/mobile/chat/", "/api/mobile/chat/send"):
            self.assertNotIn(hidden, dom)
        expect(page.locator("textarea")).to_be_hidden()
        expect(page.locator("textarea")).to_have_value("")
        self.assertEqual(page.locator("a").count(), 0)

    def pair(self, page, connector):
        before = len(connector.post)
        page.get_by_label("电脑上的演练邀请").fill(connector.invite)
        page.get_by_role("button", name="核对邀请").click()
        expect(page.get_by_role("heading", name="在电脑上核对配对码")).to_be_focused()
        expect(page.locator("#code")).to_have_text(connector.code)
        connector.pc_confirmed = True
        page.get_by_role("button", name="电脑已确认，完成配对").click()
        expect(page.get_by_role("heading", name="电脑选定的会话")).to_be_focused()
        expect(page.locator("#code")).to_be_empty()
        self.assertEqual(connector.post[before:], [CLAIM_ROUTE, REDEEM_ROUTE, CONFIRM_ROUTE])

    def test_default_inert_without_connector(self):
        page, connector = self.fixture(connected=False)
        expect(page.get_by_role("status")).to_have_text("未配置演练连接。")
        expect(page.get_by_role("button", name="核对邀请")).to_be_disabled()
        expect(page.get_by_role("button", name="检查电脑分享")).to_be_hidden()
        self.assertEqual(connector.post, [])
        self.private(page)

    def test_touch_320_390_430_and_explicit_retry(self):
        for width in (320, 390, 430):
            with self.subTest(width=width):
                page, connector = self.fixture(width)
                self.pair(page, connector)
                self.private(page)
                check = page.get_by_role("button", name="检查电脑分享")
                check.evaluate("(button) => button.click()")
                self.assertEqual(connector.post.count(BOOT), 0)  # no synthetic button invocation
                box = check.bounding_box()
                self.assertGreaterEqual(box["height"], 44)
                self.assertGreaterEqual(box["width"], 44)
                self.assertLessEqual(box["y"] + box["height"], 568)
                check.tap()
                expect(page.get_by_role("status")).to_contain_text("没能确认")
                connector.pc_shared = True
                check.tap()
                expect(page.get_by_role("status")).to_have_text(
                    "本次检查确认了电脑选定的会话。发送文字需要电脑另行允许。")
                self.assertEqual(connector.post, [CLAIM_ROUTE, REDEEM_ROUTE, CONFIRM_ROUTE, BOOT, BOOT])
                self.private(page)

    def test_keyboard_from_invite_through_check_and_local_exit(self):
        page, connector = self.fixture(mobile=False)
        page.keyboard.press("Tab")
        expect(page.get_by_label("电脑上的演练邀请")).to_be_focused()
        page.keyboard.insert_text(INVITE)
        page.keyboard.press("Enter")
        expect(page.get_by_role("heading", name="在电脑上核对配对码")).to_be_focused()
        connector.pc_confirmed = connector.pc_shared = True
        page.keyboard.press("Tab")
        expect(page.get_by_role("button", name="电脑已确认，完成配对")).to_be_focused()
        page.keyboard.press("Space")
        expect(page.get_by_role("heading", name="电脑选定的会话")).to_be_focused()
        page.keyboard.press("Tab")
        check = page.get_by_role("button", name="检查电脑分享")
        expect(check).to_be_focused()
        page.keyboard.press("Enter")
        expect(page.get_by_role("status")).to_contain_text("本次检查确认")
        expect(check).to_be_focused()
        page.keyboard.press("Tab")
        expect(page.get_by_role("button", name="检查文字权限")).to_be_focused()
        page.keyboard.press("Tab")
        expect(page.get_by_role("button", name="退出演练")).to_be_focused()
        page.keyboard.press("Enter")
        expect(page.get_by_role("status")).to_contain_text("演练已退出")
        expect(check).to_be_hidden()
        self.assertEqual(connector.post, [CLAIM_ROUTE, REDEEM_ROUTE, CONFIRM_ROUTE, BOOT])
        self.private(page)

    def test_simulated_blur_and_refocus_clear_result_until_manual_check(self):
        page, connector = self.fixture()
        self.pair(page, connector)
        connector.pc_shared = True
        check = page.get_by_role("button", name="检查电脑分享")
        check.click()
        expect(page.get_by_role("status")).to_contain_text("本次检查确认")
        page.evaluate("window.dispatchEvent(new FocusEvent('blur'))")
        expect(page.get_by_role("status")).to_have_text("在电脑上选定并分享一条会话后，再来检查。")
        page.evaluate("window.dispatchEvent(new FocusEvent('focus'))")
        expect(page.get_by_role("status")).to_have_text("在电脑上选定并分享一条会话后，再来检查。")
        self.assertEqual(connector.post.count(BOOT), 1)
        check.click()
        expect(page.get_by_role("status")).to_contain_text("本次检查确认")
        self.assertEqual(connector.post.count(BOOT), 2)
        self.private(page)

    def test_simulated_background_clears_pending_check_and_ignores_a_late_receipt(self):
        page, connector = self.fixture()
        self.pair(page, connector)
        connector.pc_shared = connector.hold = True
        with page.expect_request(lambda req: req.url == ORIGIN + BOOT):
            page.get_by_role("button", name="检查电脑分享").click()
        expect(page.get_by_role("status")).to_contain_text("正在检查")
        self.assertIsNotNone(connector.pending)
        page.evaluate("""() => {
          Object.defineProperty(document, 'hidden', {value:true, configurable:true});
          document.dispatchEvent(new Event('visibilitychange'));
        }""")
        connector.deliver_late()
        page.evaluate("""() => {
          delete document.hidden;
          document.dispatchEvent(new Event('visibilitychange'));
          window.dispatchEvent(new FocusEvent('focus'));
        }""")
        expect(page.get_by_role("status")).to_have_text("在电脑上选定并分享一条会话后，再来检查。")
        self.assertEqual(connector.post.count(BOOT), 1)
        self.private(page)

    def test_real_navigation_and_back_do_not_restore_a_positive_view(self):
        page, connector = self.fixture()
        self.pair(page, connector)
        connector.pc_shared = True
        page.get_by_role("button", name="检查电脑分享").click()
        expect(page.get_by_role("status")).to_contain_text("本次检查确认")
        page.goto(AWAY)
        page.go_back()
        expect(page.get_by_role("button", name="检查电脑分享")).to_be_hidden()
        expect(page.get_by_role("status")).not_to_contain_text("本次检查确认")
        self.assertEqual(connector.post.count(BOOT), 1)
        self.private(page)

    def test_exit_during_delayed_receipt_then_back_navigation(self):
        page, connector = self.fixture()
        self.pair(page, connector)
        connector.pc_shared = connector.hold = True
        with page.expect_request(lambda req: req.url == ORIGIN + BOOT):
            page.get_by_role("button", name="检查电脑分享").click()
        expect(page.get_by_role("status")).to_contain_text("正在检查")
        page.get_by_role("button", name="退出演练").click()
        connector.deliver_late()
        expect(page.get_by_role("status")).to_contain_text("演练已退出")
        expect(page.get_by_role("button", name="检查电脑分享")).to_be_hidden()
        self.assertEqual(connector.post.count(BOOT), 1)
        self.private(page)
        page.goto(AWAY)
        page.go_back()
        expect(page.get_by_role("button", name="检查电脑分享")).to_be_hidden()
        self.assertEqual(connector.post.count(BOOT), 1)
        self.private(page)

    def test_display_deadline_only_rerenders_never_polls(self):
        page, connector = self.fixture()
        self.pair(page, connector)
        connector.pc_shared, connector.ttl = True, 2
        page.get_by_role("button", name="检查电脑分享").click()
        expect(page.get_by_role("status")).to_contain_text("本次检查确认")
        expect(page.get_by_role("status")).to_contain_text("本次检查结果已过期", timeout=4000)
        self.assertEqual(connector.post.count(BOOT), 1)
        self.private(page)

    def text_gate(self, page, connector, *, allowed=True, mobile=False):
        self.pair(page, connector)
        connector.pc_shared = True
        connector.text_allowed = allowed
        check = page.get_by_role("button", name="检查电脑分享")
        (check.tap if mobile else check.click)()
        expect(page.get_by_role("status")).to_contain_text("本次检查确认")
        expect(page.get_by_label("发给电脑的一条消息")).to_be_hidden()
        self.assertEqual(connector.text_requests, [])
        permit = page.get_by_role("button", name="检查文字权限")
        (permit.tap if mobile else permit.click)()
        if allowed:
            expect(page.get_by_label("发给电脑的一条消息")).to_be_focused()
            expect(page.get_by_role("status")).to_contain_text("电脑已允许这次发送")
        else:
            expect(page.get_by_role("status")).to_contain_text("没能确认文字发送权限")
            expect(page.get_by_label("发给电脑的一条消息")).to_be_hidden()
        self.assertEqual(connector.text_requests, [(REPLY, {})])

    def test_text_touch_normal_320_390_430_and_preview_stays_within_first_screen(self):
        for width in (320, 390, 430):
            with self.subTest(width=width):
                page, connector = self.fixture(width)
                self.text_gate(page, connector, mobile=True)
                input_box = page.get_by_label("发给电脑的一条消息")
                send = page.get_by_role("button", name="发送这一条")
                for node in (input_box, send, page.get_by_role("status")):
                    box = node.bounding_box()
                    self.assertGreaterEqual(box["y"], 0)
                    self.assertLessEqual(box["y"] + box["height"], 568)
                    self.assertGreaterEqual(box["width"], 44)
                self.assertGreaterEqual(send.bounding_box()["height"], 44)
                expect(send).to_be_disabled()
                input_box.tap()
                page.keyboard.insert_text(PROMPT)
                expect(send).to_be_enabled()
                send.evaluate("(button) => button.click()")
                self.assertEqual(connector.post.count(SEND), 0)
                send.tap()
                expect(page.get_by_role("status")).to_contain_text("尚未确认送达")
                expect(input_box).to_be_hidden()
                expect(input_box).to_have_value("")
                read = page.get_by_role("button", name="查看这条消息")
                read.tap()
                expect(page.get_by_role("status")).to_contain_text("尚未确认送达")
                connector.text_done = True
                read.tap()
                expect(page.get_by_text(ANSWER, exact=True)).to_have_count(1)
                expect(page.get_by_role("status")).to_contain_text("已收到这条消息的回复")
                expect(read).to_be_hidden()
                self.assertEqual(connector.admitted, [(connector.operation, SCOPE, PROMPT)])
                self.assertEqual(connector.text_requests, [
                    (REPLY, {}), (SEND, {"operation_id": connector.operation, "text": PROMPT, "grant": GRANT}),
                    (REPLY, {"operation_id": connector.operation}), (REPLY, {"operation_id": connector.operation}),
                ])
                self.assertNotIn(connector.operation, page.content())
                self.private(page)

    def test_text_keyboard_obeys_separate_desktop_allow_and_explicit_send_read(self):
        page, connector = self.fixture(mobile=False)
        self.text_gate(page, connector, allowed=False)
        connector.text_allowed = True
        permit = page.get_by_role("button", name="检查文字权限")
        expect(permit).to_be_focused()
        page.keyboard.press("Enter")
        expect(page.get_by_label("发给电脑的一条消息")).to_be_focused()
        page.keyboard.insert_text(PROMPT)
        page.keyboard.press("Enter")  # inserts a newline, never sends
        expect(page.get_by_label("发给电脑的一条消息")).to_have_value(PROMPT + "\n")
        self.assertEqual(connector.post.count(SEND), 0)
        page.keyboard.press("Backspace")
        page.keyboard.press("Tab")
        expect(page.get_by_role("button", name="发送这一条")).to_be_focused()
        page.keyboard.press("Space")
        expect(page.get_by_role("status")).to_contain_text("尚未确认送达")
        expect(page.get_by_role("button", name="查看这条消息")).to_be_focused()
        connector.text_done = True
        page.keyboard.press("Enter")
        expect(page.get_by_role("heading", name="电脑的回复")).to_be_focused()
        expect(page.get_by_text(ANSWER, exact=True)).to_have_count(1)
        self.assertEqual(connector.post.count(SEND), 1)
        self.private(page)

    def test_text_lost_send_receipt_recovers_one_named_reply_and_real_back_clears_it(self):
        page, connector = self.fixture(320)
        self.text_gate(page, connector, mobile=True)
        connector.lost_send = True
        page.get_by_label("发给电脑的一条消息").fill(PROMPT)
        page.get_by_role("button", name="发送这一条").tap()
        expect(page.get_by_role("status")).to_contain_text("尚未确认这条消息是否送达")
        expect(page.get_by_label("发给电脑的一条消息")).to_be_hidden()
        expect(page.get_by_text(ANSWER, exact=True)).to_have_count(0)
        self.assertEqual(connector.admitted, [(connector.operation, SCOPE, PROMPT)])
        self.assertEqual(len(connector.text_requests), 2)  # no automatic read/replay
        connector.text_done = True
        page.get_by_role("button", name="查看这条消息").tap()
        expect(page.get_by_text(ANSWER, exact=True)).to_have_count(1)
        expect(page.get_by_role("button", name="查看这条消息")).to_be_hidden()
        self.assertEqual(connector.text_requests[-1], (REPLY, {"operation_id": connector.operation}))
        self.assertEqual(connector.post.count(SEND), 1)
        page.goto(AWAY)
        page.go_back()
        expect(page.get_by_text(ANSWER, exact=True)).to_have_count(0)
        expect(page.get_by_label("发给电脑的一条消息")).to_be_hidden()
        self.assertEqual(len(connector.text_requests), 3)
        self.private(page)

    def test_text_mock_known_revoke_or_scope_change_clears_editor(self):
        for reason in ("revoked", "scope_changed"):
            with self.subTest(reason=reason):
                page, connector = self.fixture(320)
                self.text_gate(page, connector)
                input_box = page.get_by_label("发给电脑的一条消息")
                input_box.fill(PROMPT)
                expect(page.get_by_role("button", name="发送这一条")).to_be_enabled()
                connector.text_allowed = False
                if reason == "scope_changed":
                    connector.scope, connector.grant = NEW_SCOPE, NEW_GRANT
                page.evaluate(
                    "(reason) => dispatchEvent(new CustomEvent('mock-enrolled-invalidate', {detail:reason}))", reason,
                )
                expect(input_box).to_be_hidden()
                expect(input_box).to_have_value("")
                expect(page.get_by_role("button", name="发送这一条")).to_be_hidden()
                expect(page.get_by_role("status")).to_contain_text(
                    "撤回这次权限" if reason == "revoked" else "再来检查")
                self.assertEqual(connector.post.count(SEND), 0)
                self.private(page)

    def test_text_silent_scope_change_rejects_old_grant_instead_of_sending_to_new_conversation(self):
        page, connector = self.fixture(320)
        self.text_gate(page, connector)
        # No live notification is asserted. The server-side mock verifies
        # that an old editor can never place the message in the newer scope.
        connector.scope, connector.grant = NEW_SCOPE, NEW_GRANT
        page.get_by_label("发给电脑的一条消息").fill(PROMPT)
        page.get_by_role("button", name="发送这一条").click()
        expect(page.get_by_role("status")).to_contain_text("尚未确认这条消息是否送达")
        expect(page.get_by_label("发给电脑的一条消息")).to_be_hidden()
        expect(page.get_by_text(ANSWER, exact=True)).to_have_count(0)
        self.assertEqual(connector.text_requests[-1][1]["grant"], GRANT)
        self.assertEqual(connector.admitted, [])
        self.assertEqual(connector.post.count(SEND), 1)
        self.private(page)

    def test_relay_broker_pending_and_unconfirmed_are_not_delivery_or_completion(self):
        page, connector = self.fixture(320)
        self.text_gate(page, connector)
        connector.relay_phase = "prepared"
        page.get_by_label("发给电脑的一条消息").fill(PROMPT)
        page.get_by_role("button", name="发送这一条").tap()
        status = page.get_by_role("status")
        expect(status).to_contain_text("尚未确认送达")
        read = page.get_by_role("button", name="查看这条消息")
        for phase in ("waiting", "unconfirmed"):
            connector.relay_phase = phase
            read.tap()
            expect(status).to_contain_text("尚未确认送达")
            expect(status).not_to_contain_text("电脑已接收")
            expect(page.get_by_text(ANSWER, exact=True)).to_have_count(0)
            expect(page.get_by_label("发给电脑的一条消息")).to_be_hidden()
        connector.relay_phase = "unknown"
        read.tap()
        expect(status).to_contain_text("尚未确认处理结果")
        expect(page.get_by_text(ANSWER, exact=True)).to_have_count(0)
        self.assertEqual(connector.published, [])
        connector.publish_fixture_reply()
        read.tap()
        expect(status).to_contain_text("已收到这条消息的回复")
        expect(page.get_by_text(ANSWER, exact=True)).to_have_count(1)
        self.assertEqual(connector.post.count(SEND), 1)
        self.assertEqual(connector.text_requests[-4:], [(REPLY, {"operation_id": connector.operation})] * 4)
        self.private(page)

    def test_same_page_interrupted_relay_read_requires_manual_same_operation(self):
        page, connector = self.fixture(320)
        self.text_gate(page, connector)
        connector.relay_phase, connector.lost_send = "unconfirmed", True
        page.get_by_label("发给电脑的一条消息").fill(PROMPT)
        page.get_by_role("button", name="发送这一条").tap()
        status = page.get_by_role("status")
        expect(status).to_contain_text("尚未确认这条消息是否送达")
        read = page.get_by_role("button", name="查看这条消息")
        connector.read_offline = True
        read.tap()
        expect(status).to_contain_text("暂时无法查看")
        expect(page.get_by_text(ANSWER, exact=True)).to_have_count(0)
        before = len(connector.text_requests)
        connector.publish_fixture_reply()
        connector.read_offline = False
        # This is a simulated focus lifecycle. A new network request still
        # requires a real button tap from the Chromium keyboard/touch surface.
        page.evaluate("window.dispatchEvent(new FocusEvent('focus'))")
        self.assertEqual(len(connector.text_requests), before)
        expect(page.get_by_text(ANSWER, exact=True)).to_have_count(0)
        read.tap()
        expect(page.get_by_text(ANSWER, exact=True)).to_have_count(1)
        self.assertEqual(connector.post.count(SEND), 1)
        self.assertEqual(connector.text_requests[-2:], [(REPLY, {"operation_id": connector.operation})] * 2)
        self.private(page)

    def test_relay_read_button_goes_away_at_expiry_after_simulated_refocus(self):
        page, connector = self.fixture(320)
        page.clock.install()
        self.text_gate(page, connector)
        connector.relay_phase = "waiting"
        page.get_by_label("发给电脑的一条消息").fill(PROMPT)
        page.get_by_role("button", name="发送这一条").tap()
        status = page.get_by_role("status")
        expect(status).to_contain_text("尚未确认送达")
        page.evaluate("""() => {
          window.dispatchEvent(new FocusEvent('blur'));
          window.dispatchEvent(new FocusEvent('focus'));
        }""")
        expect(status).to_contain_text("暂时无法查看")
        read = page.get_by_role("button", name="查看这条消息")
        expect(read).to_be_visible()
        before = list(connector.text_requests)
        # The scope receipt and its repaint timer were cleared by the focus
        # lifecycle; the single operation needs its own remaining UI lifetime.
        page.clock.fast_forward(31_000)
        expect(status).to_contain_text("本页已无法继续查看这条消息")
        expect(read).to_be_hidden()
        expect(status).not_to_contain_text("撤回")
        expect(page.get_by_text(ANSWER, exact=True)).to_have_count(0)
        self.assertEqual(connector.text_requests, before)
        self.private(page)

    def test_real_reload_and_tab_reopen_require_fresh_pair_after_fixture_restart(self):
        for close_tab in (False, True):
            with self.subTest(close_tab=close_tab):
                page, connector = self.fixture(320)
                page.clock.install()
                self.text_gate(page, connector)
                connector.relay_phase, connector.lost_send = "unconfirmed", True
                page.get_by_label("发给电脑的一条消息").fill(PROMPT)
                page.get_by_role("button", name="发送这一条").tap()
                expect(page.get_by_role("status")).to_contain_text("尚未确认这条消息是否送达")
                page.clock.fast_forward(31_000)
                expect(page.get_by_role("status")).to_contain_text("本页已无法继续查看这条消息")
                expect(page.get_by_role("button", name="查看这条消息")).to_be_hidden()
                original_audit = list(connector.admitted)
                wire_count = len(connector.post)
                connector.restart_fixture()
                if close_tab:
                    context = page.context
                    page.close()
                    page = context.new_page()
                    page.goto(PAGE)
                else:
                    page.reload()
                status = page.get_by_role("status")
                expect(status).to_contain_text("重新打开不会恢复配对，也不会重发消息")
                expect(page.get_by_role("button", name="核对邀请")).to_be_enabled()
                expect(page.get_by_role("button", name="查看这条消息")).to_be_hidden()
                expect(page.get_by_role("button", name="检查文字权限")).to_be_hidden()
                self.assertEqual(len(connector.post), wire_count)
                invite = page.get_by_label("电脑上的演练邀请")
                invite.fill(INVITE)  # explicitly trying the spent old invite still fails
                page.get_by_role("button", name="核对邀请").tap()
                expect(status).to_contain_text("没能核对这个邀请码")
                self.pair(page, connector)  # fresh native comparison, never recovered automatically
                expect(status).to_contain_text("在电脑上选定并分享")
                expect(page.get_by_text(ANSWER, exact=True)).to_have_count(0)
                self.assertEqual(connector.post[wire_count:], [CLAIM_ROUTE, CLAIM_ROUTE, REDEEM_ROUTE, CONFIRM_ROUTE])
                self.assertEqual(connector.admitted, original_audit)
                self.assertEqual(connector.post.count(SEND), 1)
                self.private(page)


if __name__ == "__main__":
    unittest.main()

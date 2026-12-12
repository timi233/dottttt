"""Real DOM actions through enrolled Chromium, pinned mTLS and durable SQLite."""
from contextlib import closing
from http.client import HTTPSConnection
import ssl
import unittest
from time import monotonic, sleep
from unittest.mock import patch

from playwright.sync_api import expect

from evidence.mobile import test_outbound_enrolled_durable_browser as joint
from evidence.mobile.outbound_enrollment_fixture import _IdentityHandler, isolated_enrollment
from evidence.mobile.outbound_enrollment_presentation import TITLE, UI, VIEW
from mobile_first_party_chat import REPLY_ROUTE, SEND_ROUTE
from mobile_readonly_protocol import CLAIM_ROUTE, REDEEM_ROUTE


MESSAGE = "Continue only this selected weekend conversation."


class HumanFlow(joint.DurableHarness, unittest.TestCase):
    def mount(self):
        self.sequence += 1
        home = self.root / f"fixture-{self.sequence}"
        home.mkdir()
        return self.enterContext(isolated_enrollment(enabled=True, room=home, certificate=self.cert,
            key=self.server_key, client_ca=self.desktop_ca, desktop_certificate=self.clients[0][0], presentation=True))

    def ui(self, width):
        context = self.enterContext(closing(self.browser.new_context(
            ignore_https_errors=False, service_workers="block", viewport={"width": width, "height": 844},
            is_mobile=True, has_touch=True)))
        page = context.new_page()
        self.addCleanup(self.close_page, page)
        traffic, blocked = [], []

        def gate(route):
            url = route.request.url
            if url in {self.phone.origin + path for path in
                       (UI, UI + "flow.mjs", UI + "style.css", VIEW, CLAIM_ROUTE, REDEEM_ROUTE, SEND_ROUTE, REPLY_ROUTE)}:
                traffic.append((route.request.method, url.removeprefix(self.phone.origin)))
                route.continue_()
            else:
                blocked.append(True)
                route.abort()

        page.route("**/*", gate)
        doc = page.goto(self.phone.origin + UI, wait_until="domcontentloaded")
        self.assertEqual(doc.status, 200)
        self.assertTrue(TITLE not in doc.text(), "the unpaired shell disclosed a selected conversation")
        self.assertEqual(doc.headers.get("cache-control"), "no-store")
        self.state(page, "先配对，不会自动发送任何消息。")
        return context, page, traffic, blocked

    def condition(self, page, predicate, *, arg=None, label, timeout=6):
        # Only a bool crosses test diagnostics; this avoids logging an ARIA
        # snapshot of a still-visible ephemeral comparison code on failures.
        until = monotonic() + timeout
        while monotonic() < until:
            if page.evaluate(predicate, arg):
                return
            sleep(.03)
        self.fail(label)

    def state(self, page, text):
        self.condition(page, "(text) => document.getElementById('status').textContent === text",
                       arg=text, label="missing specific visible status: " + text)

    def absent_conversation(self, page):
        expect(page.get_by_role("heading", name=TITLE)).to_have_count(0)
        expect(page.locator("#conversation-title")).to_have_text("")
        expect(page.locator("#reply")).to_have_text("")

    def viewport(self, page, width, selectors):
        self.assertEqual(page.evaluate("() => [innerWidth, document.documentElement.scrollWidth]"), [width, width])
        for selector in selectors:
            bounds = page.locator(selector).bounding_box()
            self.assertTrue(bounds is not None and min(bounds["width"], bounds["height"]) >= 44,
                            "visible interaction target is below the touch minimum")

    def pairing_controls(self, page, *, keyboard=False, premature=True):
        ticket = self.identity.invite(self.owner, confirmed=True)
        self.assertIsNotNone(ticket)
        invite = page.get_by_role("textbox", name="电脑邀请")
        invite.fill(ticket.secret)
        if keyboard:
            invite.press("Enter")
        else:
            page.get_by_role("button", name="核对邀请").tap()
        self.condition(page, "() => document.activeElement?.id === 'compare-title'",
                       label="the comparison title did not receive keyboard focus")
        self.assertTrue(page.locator("#invite").input_value() == "", "invite was retained in a hidden field")
        shown = self.identity.comparison(self.owner)
        self.assertIsNotNone(shown)
        code = page.locator("#code").text_content()
        self.assertTrue(code == shown.code, "the displayed comparison code did not match the owner view")
        redeem = page.get_by_role("button", name="电脑已确认")
        if premature:
            redeem.tap()
            self.state(page, "还不能完成配对。请先在电脑确认；如果邀请已失效，请使用新邀请。")
            self.assertTrue(page.locator("#conversation").is_hidden(), "comparison leaked the selected conversation")
        self.assertTrue(self.identity.approve(self.owner, shown, code, confirmed=True))
        if keyboard:
            redeem.focus()
            redeem.press("Enter")
        else:
            redeem.tap()
        self.state(page, "已配对，等待电脑授权这条会话。")
        expect(page.locator("#code")).to_have_text("")
        self.absent_conversation(page)
        current = self.identity.phones(self.owner)
        return current

    def prepare(self, width, keyboard):
        context, handset, traffic, blocked = self.ui(width)
        self.viewport(handset, width, ("#invite", "#claim", "#already"))
        _, stranger, other_traffic, other_blocked = self.ui(width)
        if keyboard:
            invite = handset.get_by_role("textbox", name="电脑邀请")
            invite.fill("123456")
            invite.press("Enter")
            self.state(handset, "请粘贴完整的电脑邀请，不是六位配对码。")
            expect(invite).to_be_focused()
            expect(invite).to_have_value("")
            self.assertNotIn(("POST", CLAIM_ROUTE), traffic)
        phone, = self.pairing_controls(handset, keyboard=keyboard)
        second, = (item for item in self.pairing_controls(stranger, premature=False) if item != phone)
        self.assertTrue(self.identity.share(self.owner, second, self.identity.thread, confirmed=True))
        self.assertTrue(self.identity.share(self.owner, phone, self.identity.thread, confirmed=True))
        self.assertTrue(self.identity.grant(self.owner, phone, self.identity.thread, confirmed=True))
        self.state(handset, "正在等待电脑连接，未排队发送。")
        expect(handset.get_by_role("heading", name=TITLE)).to_be_focused()
        expect(handset.get_by_role("button", name="发送到这条会话")).to_be_disabled()
        self.state(stranger, "已配对，等待电脑授权这条会话。")
        self.absent_conversation(stranger)
        self.denied(self.desk("connect", cert=1))
        self.assertEqual(self.retained(), ([], [], []))
        worker = joint.PinnedWorker(self, MESSAGE, joint.ANSWER)
        worker.worker.start()
        self.addCleanup(worker.close)
        self.assertEqual(worker.events.get(timeout=8), "desktop-connected")
        self.state(handset, "电脑已连接，可以发送。")
        self.viewport(handset, width, ("#message", "#send", "#refresh"))
        cookies = context.cookies()
        self.assertTrue(len(cookies) == 1 and all(cookie["httpOnly"] and cookie["secure"] and cookie["expires"] == -1
                            for cookie in cookies), "a browser cookie was missing or not protected and session-only")
        return handset, stranger, worker, phone, traffic, other_traffic, blocked, other_blocked

    def send_controls(self, handset, worker, *, keyboard=False):
        field = handset.get_by_role("textbox", name="发给电脑")
        action = handset.get_by_role("button", name="发送到这条会话")
        field.press_sequentially(MESSAGE)
        expect(field).to_have_value(MESSAGE)
        expect(action).to_be_enabled()
        if keyboard:
            field.press("Enter")
            expect(field).to_have_value(MESSAGE + "\n")
            self.assertEqual(self.retained(), ([], [], []), "Enter in the composer unexpectedly sent a message")
        with handset.expect_response(lambda response: response.url == self.phone.origin + SEND_ROUTE) as sent:
            if keyboard:
                field.press("Tab")
                expect(action).to_be_focused()
                action.press("Enter")
            else:
                action.tap()
        self.assertEqual(sent.value.status, 200)
        self.state(handset, "已提交，等待电脑确认是否收到。")
        self.assertEqual(self.retained(), ([], [], []), "the UI reported success before desktop persistence")
        worker.poll.set()
        self.assertEqual(worker.events.get(timeout=8), "provider-held")
        self.state(handset, "电脑已确认保存，正在处理。")
        expect(handset.locator("#composer")).to_be_hidden()

    def success(self, width, keyboard):
        handset, stranger, worker, _phone, traffic, other, blocked, other_blocked = self.prepare(width, keyboard)
        self.send_controls(handset, worker, keyboard=keyboard)
        worker.continue_provider.set()
        self.assertEqual(worker.events.get(timeout=8), ("finished", "complete", 200, True))
        self.state(handset, "已收到电脑回执。")
        expect(handset.get_by_role("heading", name="电脑的回执")).to_be_visible()
        expect(handset.locator("#reply")).to_have_text(joint.ANSWER)
        expect(handset.get_by_role("heading", name=TITLE)).to_be_visible()
        self.absent_conversation(stranger)
        self.assertEqual(traffic.count(("POST", SEND_ROUTE)), 1)
        self.assertEqual(traffic.count(("POST", REPLY_ROUTE)), 1)
        self.assertNotIn(("POST", SEND_ROUTE), other)
        self.assertNotIn(("POST", REPLY_ROUTE), other)
        self.assertEqual((blocked, other_blocked), ([], []))
        self.assert_reopened(worker, ([("user", MESSAGE), ("assistant", joint.ANSWER)],
                                      [(self.identity.turn, "complete", 1)], [(self.identity.turn,)]))
        for page in (handset, stranger):
            self.assertTrue(page.evaluate("document.cookie === '' && !localStorage.length && !sessionStorage.length"))
            self.assertTrue("?" not in page.url and "#" not in page.url)

    def test_320_keyboard_invite_wait_send_and_exact_receipt(self):
        self.success(320, keyboard=True)

    def test_390_touch_invite_wait_send_and_exact_receipt(self):
        self.success(390, keyboard=False)

    def test_430_late_wire_receipt_after_revoke_cannot_reappear(self):
        handset, stranger, worker, phone, traffic, _other, blocked, other_blocked = self.prepare(430, False)
        self.send_controls(handset, worker)
        late = []

        send_actual_bytes = _IdentityHandler._write

        def revoke_after_read(handler, response):
            # Let Chromium authenticate and read along the real HTTPS path.
            # Change native authority only after the genuine 200 is ready
            # but before those same bytes are written. No proxy/log of keys.
            if handler.server is self.phone and handler.path == REPLY_ROUTE and response.status == 200:
                late.append((response.status, self.identity.revoke(
                    self.owner, phone, self.identity.thread, confirmed=True)))
            return send_actual_bytes(handler, response)

        with patch.object(_IdentityHandler, "_write", revoke_after_read):
            worker.continue_provider.set()
            self.assertEqual(worker.events.get(timeout=8), ("finished", "complete", 200, True))
            self.state(handset, "续聊权限已取消或过期。此页的草稿与回复已清除。")
        self.assertEqual(late, [(200, True)], "the test did not deliver a genuine now-stale receipt")
        self.absent_conversation(handset)
        self.absent_conversation(stranger)
        expect(handset.locator("#message")).to_have_value("")
        expect(handset.locator("#status")).to_be_focused()
        handset.get_by_role("button", name="检查授权和电脑").tap()
        self.absent_conversation(handset)
        self.assertEqual(traffic.count(("POST", SEND_ROUTE)), 1)
        self.assertEqual((blocked, other_blocked), ([], []))
        self.assert_reopened(worker, ([("user", MESSAGE), ("assistant", joint.ANSWER)],
                                      [(self.identity.turn, "complete", 1)], [(self.identity.turn,)]))

    def test_regrant_does_not_restore_or_send_an_unsent_old_draft(self):
        handset, stranger, worker, phone, traffic, _other, _blocked, _other_blocked = self.prepare(430, False)
        field = handset.get_by_role("textbox", name="发给电脑")
        field.press_sequentially(MESSAGE)
        expect(field).to_have_value(MESSAGE)
        self.assertTrue(self.identity.revoke(self.owner, phone, self.identity.thread, confirmed=True))
        self.state(handset, "续聊权限已取消或过期。此页的草稿与回复已清除。")
        self.absent_conversation(handset)
        expect(handset.locator("#message")).to_have_value("")
        self.assertTrue(self.identity.grant(self.owner, phone, self.identity.thread, confirmed=True))
        handset.get_by_role("button", name="检查授权和电脑").tap()
        self.state(handset, "正在等待电脑连接，未排队发送。")
        expect(field).to_have_value("")
        expect(handset.get_by_role("button", name="发送到这条会话")).to_be_disabled()
        self.absent_conversation(stranger)
        self.assertNotIn(("POST", SEND_ROUTE), traffic)
        self.assertEqual(worker.calls, 0)
        self.assertEqual(self.retained(), ([], [], []))

    def test_idle_desktop_lease_expires_in_real_time_without_another_request_from_desktop(self):
        handset, _stranger, worker, _phone, traffic, _other, _blocked, _other_blocked = self.prepare(390, False)
        self.condition(handset, "(text) => document.getElementById('status').textContent === text",
                       arg="正在等待电脑连接，未排队发送。", label="a stale desktop lease appeared online",
                       timeout=14)
        expect(handset.get_by_role("button", name="发送到这条会话")).to_be_disabled()
        self.assertNotIn(("POST", SEND_ROUTE), traffic)
        self.assertEqual(worker.calls, 0)
        self.assertEqual(self.retained(), ([], [], []))

    def test_shell_and_bound_view_are_not_mounted_without_presentation_opt_in(self):
        folder = self.root / "default-only"
        folder.mkdir()
        result = self.enterContext(isolated_enrollment(enabled=True, room=folder, certificate=self.cert,
            key=self.server_key, client_ca=self.desktop_ca, desktop_certificate=self.clients[0][0]))
        phone = result[2]
        trust = ssl.create_default_context(cafile=str(self.server_ca))
        cases = (("GET", UI, None, {}), ("POST", VIEW, b"{}", {
            "Origin": phone.origin, "Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "same-origin",
            "Sec-Fetch-Dest": "empty", "Content-Type": "application/json", "X-Dot-Mobile-Chat-Bootstrap": "v1",
        }))
        for method, target, body, headers in cases:
            with closing(HTTPSConnection("127.0.0.1", phone.server_port, context=trust, timeout=4)) as wire:
                wire.request(method, target, body, headers)
                response = wire.getresponse()
                self.assertEqual(response.status, 403)
                self.assertTrue(TITLE not in response.read().decode("utf-8"), "unmounted view disclosed a title")

    def test_locally_expired_invite_erases_code_and_does_not_redeem(self):
        _, page, traffic, _blocked = self.ui(390)
        page.clock.install()
        invitation = self.identity.invite(self.owner, confirmed=True)
        page.get_by_role("textbox", name="电脑邀请").fill(invitation.secret)
        page.get_by_role("button", name="核对邀请").tap()
        self.condition(page, "() => !document.getElementById('comparison').hidden",
                       label="the native comparison panel did not open")
        page.clock.fast_forward(116_000)
        self.state(page, "邀请已过期。请在电脑生成新邀请，并在新的独立浏览会话粘贴。")
        expect(page.locator("#code")).to_have_text("")
        expect(page.get_by_role("button", name="电脑已确认")).to_have_count(0)
        self.assertNotIn(("POST", REDEEM_ROUTE), traffic)
        self.assertEqual(self.retained(), ([], [], []))

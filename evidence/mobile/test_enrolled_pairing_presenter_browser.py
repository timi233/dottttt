"""Browser behavior against intercepted synthetic replies, never direct mTLS."""
import json
import os
from pathlib import Path
import unittest

from playwright.sync_api import expect, sync_playwright

from evidence.mobile.outbound_tls_roundtrip_fixture import require_isolation
from mobile_enrolled_pairing_assets import _load_pairing_assets
from mobile_readonly_protocol import TrustedMobileEndpoint


ORIGIN = "https://presenter.test.invalid:9443"
BASE = "/mobile/enrolled/pair/"
HOME, AWAY = ORIGIN + BASE, ORIGIN + "/fixture-away"
INVITE, CLAIM, ATTEMPT, CODE = "i"*43, "c"*43, "a"*32, "018243"
P, R, C = ("/api/mobile/pair/" + step for step in ("claim", "redeem", "confirm"))
COOKIE = "__Host-dot-mobile-enrolled=" + "s"*43 + "; Path=/; Secure; HttpOnly; SameSite=Strict"


class LocalInterception:
    def __init__(self, configured, failure):
        self.configured, self.failure = configured, failure
        self.bundle = _load_pairing_assets(TrustedMobileEndpoint(ORIGIN))
        self.calls, self.denied = [], []
        self.handoff = None

    def reply(self, route, value, *, cookie=False):
        packet = json.dumps(value, separators=(",", ":")).encode("ascii")
        headers = {"Content-Type":"application/json","Cache-Control":"no-store","Content-Length":str(len(packet))}
        if cookie:
            headers["Set-Cookie"] = COOKIE
        route.fulfill(status=200, body=packet, headers=headers)

    def intercept(self, route):
        req = route.request
        path = req.url.removeprefix(ORIGIN)
        if req.method == "GET" and path == "/fixture-away":
            route.fulfill(status=200, body="other page")
            return
        if req.method == "GET" and path in self.bundle:
            found = self.bundle[path].reply
            body = found.body
            if path == BASE and not self.configured:
                body = (Path(__file__).resolve().parents[2] / "mobile_enrolled_pairing_presenter.html").read_bytes()
            headers = dict(found.headers) | {"Content-Length":str(len(body))}
            route.fulfill(status=200, body=body, headers=headers)
            return
        headers = req.all_headers()
        if (req.method == "POST" and path in (P, R, C) and headers.get("origin") == ORIGIN
                and headers.get("content-type") == "application/json"):
            data = req.post_data_json
            self.calls.append((path, data))
            if path == P and data == {"invite":INVITE}:
                self.reply(route, {"claim":CLAIM,"code":CODE,"attempt":ATTEMPT})
                return
            if path == R and data == {"claim":CLAIM}:
                if self.failure == "redeem":
                    route.abort("failed")
                else:
                    self.reply(route, {"state":"provisional","attempt":ATTEMPT}, cookie=True)
                return
            if path == C and data == {"attempt":ATTEMPT}:
                if self.failure == "confirm":
                    self.failure = None
                    route.abort("failed")
                elif self.failure == "hold":
                    self.handoff = route
                else:
                    self.reply(route, {"state":"paired","attempt":ATTEMPT})
                return
        self.denied.append((req.method, req.url))
        route.abort()


class Presenter(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        require_isolation()
        driver = cls.enterClassContext(sync_playwright())
        cls.browser = driver.chromium.launch(executable_path=os.environ["CHROME"])
        cls.addClassCleanup(cls.browser.close)

    def fixture(self, width=320, *, configured=True, failure=None, touch=True):
        ctx = self.browser.new_context(viewport={"width":width,"height":568}, is_mobile=touch, has_touch=touch,
                                      service_workers="block")
        self.addCleanup(ctx.close)
        wire = LocalInterception(configured, failure)
        ctx.route("**/*", wire.intercept)
        self.addCleanup(lambda: self.assertEqual(wire.denied, []))
        page = ctx.new_page()
        page.goto(HOME)
        return page, wire

    def compare(self, page, wire, *, keyboard=False):
        invite = page.get_by_label("电脑上的一次性邀请")
        invite.fill(INVITE)
        self.assertEqual(wire.calls, [])
        if keyboard:
            page.keyboard.press("Enter")
        else:
            page.get_by_role("button", name="核对邀请").tap()
        expect(page.get_by_role("heading", name="回电脑核对这六位配对码")).to_be_focused()
        expect(page.locator("#code")).to_have_text(CODE)
        self.assertEqual(wire.calls, [(P, {"invite":INVITE})])

    def test_full_invitation_is_never_silently_truncated(self):
        page, wire = self.fixture()
        invite = page.get_by_label("电脑上的一次性邀请")
        invite.fill(INVITE + "x")
        page.locator("#start").tap()
        expect(invite).to_have_value("")
        expect(page.locator("#status")).to_contain_text("完整邀请", timeout=1200)
        self.assertEqual(wire.calls, [])
        # The clipboard may include whitespace surrounding the invitation.
        invite.fill("  " + INVITE + "  ")
        page.locator("#start").tap()
        expect(page.locator("#code")).to_have_text(CODE)
        self.assertEqual(wire.calls, [(P, {"invite": INVITE})])

    def test_suspended_comparison_clears_without_redeem(self):
        for wake in ("resume", "tap"):
            with self.subTest(wake=wake):
                page, wire = self.fixture()
                page.clock.set_fixed_time("2026-01-01T01:00:00Z")
                self.compare(page, wire)
                # Device sleep: only wall time advances, not the active timer.
                page.clock.set_fixed_time("2026-01-01T01:02:01Z")
                if wake == "resume":
                    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
                else:
                    page.locator("#redeem").tap()
                expect(page.locator("#code")).to_have_text("", timeout=1200)
                expect(page.locator("#status")).to_contain_text("核对时限", timeout=1200)
                expect(page.locator("#invitation")).to_be_enabled()
                expect(page.locator("#invitation")).not_to_be_focused()
                expect(page.locator("#confirm-again")).to_be_hidden()
                self.assertEqual(wire.calls, [(P, {"invite": INVITE})])

    def test_unconfigured_is_inert(self):
        page, wire = self.fixture(configured=False)
        expect(page.get_by_role("status")).to_have_text("此配对入口未启用。")
        expect(page.get_by_role("button", name="核对邀请")).to_be_disabled()
        self.assertEqual(wire.calls, [])

    def test_three_widths_provisional_never_counts_as_paired(self):
        for width in (320,390,430):
            with self.subTest(width=width):
                page, wire = self.fixture(width, failure="hold")
                self.compare(page, wire)
                step = page.get_by_role("button", name="电脑已同意，在手机上确认")
                box = step.bounding_box()
                self.assertGreaterEqual(box["height"], 44)
                self.assertLessEqual(box["y"] + box["height"], 568)
                with page.expect_request(lambda req:req.url == ORIGIN + C):
                    step.tap()
                expect(page.get_by_role("status")).to_contain_text("还没有完成配对")
                done = page.get_by_role("heading", name="这次配对已确认")
                expect(done).to_be_hidden()
                self.assertIsNotNone(wire.handoff)
                wire.reply(wire.handoff, {"state":"paired","attempt":ATTEMPT})
                expect(done).to_be_focused()
                self.assertEqual([p for p,_ in wire.calls], [P,R,C])
                self.assertEqual(page.eval_on_selector("#code", "(n) => n.textContent"), "")
                self.assertEqual(page.evaluate("() => [localStorage.length, sessionStorage.length, document.cookie]"),
                                 [0,0,""])

    def test_keyboard_lost_confirmation_only_rechecks_exact_attempt(self):
        page, wire = self.fixture(touch=False, failure="confirm")
        self.compare(page, wire, keyboard=True)
        page.keyboard.press("Tab")
        page.keyboard.press("Space")
        expect(page.get_by_role("status")).to_contain_text("还不能确认结果")
        expect(page.get_by_role("button", name="继续确认这次配对")).to_be_focused()
        page.keyboard.press("Enter")
        expect(page.get_by_role("heading", name="这次配对已确认")).to_be_focused()
        self.assertEqual(wire.calls, [(P,{"invite":INVITE}),(R,{"claim":CLAIM}),
                                      (C,{"attempt":ATTEMPT}),(C,{"attempt":ATTEMPT})])

    def test_uncertain_pair_can_switch_to_new_invite_without_replay(self):
        # An uncertain REDEEM or CONFIRM may already have changed the desktop.
        # Dropping the local attempt must neither undo it nor send anything.
        for failure, width in (("redeem", 320), ("confirm", 390)):
            with self.subTest(failure=failure):
                page, wire = self.fixture(width, failure=failure)
                self.compare(page, wire)
                page.locator("#redeem").tap()
                expect(page.locator("#confirm-again")).to_be_focused()
                before = [(P, {"invite": INVITE}), (R, {"claim": CLAIM})]
                if failure == "confirm":
                    before.append((C, {"attempt": ATTEMPT}))
                self.assertEqual(wire.calls, before)
                cookies = page.context.cookies()
                replace = page.get_by_role("button", name="使用新邀请")
                expect(replace).to_be_visible(timeout=1000)
                replace.tap()
                invite = page.get_by_label("电脑上的一次性邀请")
                expect(invite).to_be_focused()
                expect(invite).to_have_value("")
                expect(page.locator("#status")).to_contain_text("不会撤销电脑端")
                expect(page.locator("#confirm-again")).to_be_hidden()
                expect(page.locator("#code")).to_have_text("")
                expect(page.locator("#paired")).to_be_hidden()
                self.assertEqual(page.context.cookies(), cookies)
                self.assertEqual(wire.calls, before)
                # No automatic retry even after leaving an entirely new invite
                # in the field; the next request requires another explicit tap.
                new = "n" * 43
                invite.fill(new)
                self.assertEqual(wire.calls, before)
                def refuse_new(route):
                    self.assertEqual(route.request.post_data_json, {"invite": new})
                    wire.calls.append((P, route.request.post_data_json))
                    route.abort()
                page.route(ORIGIN + P, refuse_new, times=1)
                page.locator("#start").tap()
                expect(page.locator("#status")).to_contain_text("没能核对")
                self.assertEqual(wire.calls, before + [(P, {"invite": new})])

    def test_unknown_redeem_and_real_back_never_resume_or_redeem(self):
        page, wire = self.fixture(failure="redeem")
        self.compare(page, wire)
        page.get_by_role("button", name="电脑已同意，在手机上确认").tap()
        expect(page.get_by_role("status")).to_contain_text("还不能确认结果")
        self.assertEqual([p for p,_ in wire.calls], [P,R])
        page.goto(AWAY)
        page.go_back()
        expect(page.get_by_role("button", name="继续确认这次配对")).to_be_hidden()
        expect(page.get_by_role("heading", name="这次配对已确认")).to_be_hidden()
        self.assertEqual([p for p,_ in wire.calls], [P,R])


if __name__ == "__main__":
    unittest.main()

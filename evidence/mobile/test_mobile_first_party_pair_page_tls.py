"""Actual host TLS + shipped pairing page + Chromium; no fixture-issued cookie.

CHROME=/path/to/verified/chromium PYTHONPATH=. python3 -B evidence/mobile/test_mobile_first_party_pair_page_tls.py
Only isolated literal loopback, a disposable cert/model, and synthetic data.
"""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import unittest

from playwright.sync_api import Error as BrowserError, TimeoutError as BrowserTimeout, expect, sync_playwright

from mobile_first_party_send_bootstrap import BOOTSTRAP_HEADER, BOOTSTRAP_ROUTE
from mobile_readonly_protocol import CLAIM_ROUTE, COOKIE_NAME, REDEEM_ROUTE
import test_mobile_first_party_host_tls as host_evidence
from test_mobile_local_provider_composed import _synthetic_provider


ROOT = Path(__file__).resolve().parents[2]
PAIR = "/mobile/pair/"
CHAT = "/mobile/chat/"
DENIED = {"status": "denied"}


class ActualPairingPageTLS(unittest.TestCase):
    setUp = host_evidence.FirstPartyListenerTLS.setUp
    open = host_evidence.FirstPartyListenerTLS.open
    port = staticmethod(host_evidence.FirstPartyListenerTLS.port)
    raw = host_evidence.FirstPartyListenerTLS.raw
    post = host_evidence.FirstPartyListenerTLS.post

    def chromium(self):
        chrome = os.environ.get("CHROME")
        self.assertTrue(chrome and Path(chrome).is_file(), "CHROME must name verified Chromium")
        runtime = self.enterContext(sync_playwright())
        browser = runtime.chromium.launch(executable_path=chrome, args=[
            "--disable-background-networking", "--disable-quic",
            f"--ignore-certificate-errors-spki-list={self.pin}",
        ])
        self.addCleanup(browser.close)
        return browser

    def mobile(self, browser, host, width, height):
        context = self.enterContext(closing(browser.new_context(
            viewport={"width": width, "height": height}, is_mobile=True, has_touch=True,
            service_workers="block")))
        page = context.new_page()
        page.set_default_timeout(8_000)
        visited, page_errors, requests, console = [], [], [], []
        page.on("framenavigated", lambda frame: visited.append(frame.url))
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        page.on("console", lambda message: console.append(message.text))
        context.on("request", lambda request: requests.append(request))
        response = page.goto(host.origin + PAIR, wait_until="domcontentloaded")
        self.assertEqual(response.status, 200)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertIn("frame-ancestors 'none'", response.headers["content-security-policy"])
        expect(page.get_by_role("heading", name="连接你的电脑")).to_be_visible()
        expect(page.locator("#invite")).to_be_enabled()
        return context, page, visited, page_errors, requests, console

    def press_claim(self, page, host, token):
        page.locator("#invite").fill(token)
        target = host.origin + CLAIM_ROUTE
        stage, started, status, network, script_error = "tap", 0, None, "none", False

        def matches(request):
            return request.url == target and request.method == "POST"

        def on_request(request):
            nonlocal started
            if matches(request):
                started += 1

        def on_response(response):
            nonlocal status
            if matches(response.request):
                status = response.status

        def on_failed(request):
            nonlocal network
            if matches(request):
                reason = request.failure or ""
                network = reason if host_evidence._NET_ERROR.fullmatch(reason) else "request-failed"

        def on_page_error(_error):
            nonlocal script_error
            script_error = True

        observers = (("request", on_request), ("response", on_response),
                     ("requestfailed", on_failed), ("pageerror", on_page_error))
        for name, listener in observers:
            page.on(name, listener)
        try:
            with page.expect_response(lambda r: r.url == target) as response:
                page.get_by_role("button", name="下一步：核对配对码").tap()
                stage = "response"
        except BrowserTimeout:
            # Only fixed phases, scalar status/counts, and Chromium error classes.
            # The original TimeoutError may include the browser's call details.
            phases = {
                "正在向电脑核对邀请…": "checking",
                "没能确认邀请是否有效。它可能已经用过，请生成新邀请再试。": "unavailable",
                "邀请无法使用。如果原配对已失效，可以先清除再试；已配对则可直接打开续聊。": "denied",
            }
            try:
                phase = phases.get(page.locator("#pair-status").text_content(timeout=300), "other")
            except BrowserError:
                phase = "unreadable"
            raise AssertionError(f"pair claim stage={stage}; phase={phase}; started={started}; "
                                 f"status={status}; network={network}; script_error={script_error}") from None
        finally:
            for name, listener in observers:
                page.remove_listener(name, listener)
        result = response.value
        self.assertEqual(result.headers["cache-control"], "no-store")
        expect(page.locator("#invite")).to_have_value("")
        return result.status, result.json() if result.ok else None

    def press_redeem(self, page, host):
        with page.expect_response(lambda r: r.url == host.origin + REDEEM_ROUTE) as response:
            page.get_by_role("button", name="电脑已确认，完成配对").tap()
        self.assertEqual(response.value.headers["cache-control"], "no-store")
        return response.value.status

    def no_local_trace(self, page, context, host, visited, requests, console, secrets):
        self.assertTrue(page.evaluate("""document.cookie === '' && localStorage.length === 0 &&
                         sessionStorage.length === 0 && history.state === null"""))
        self.assertEqual(context.storage_state()["origins"], [])
        self.assertEqual(context.pages, [page])
        self.assertTrue(all(req.url.startswith(host.origin + "/") for req in requests))
        surfaces = "\n".join(visited + [req.url for req in requests] + console + [page.content()])
        for secret in secrets:
            self.assertNotIn(secret, surfaces)

    def replay(self, host, route, field, secret):
        body = json.dumps({field:secret}, separators=(",", ":")).encode("ascii")
        status, headers, response = self.raw(host, "POST", route, (("Origin", host.origin),
              ("Content-Type", "application/json"), ("Content-Length", str(len(body)))), body)
        self.assertEqual((status, json.loads(response)), (403, DENIED))
        self.assertNotIn("Set-Cookie", headers)

    def layout(self, page, selector):
        dims = page.locator(selector).evaluate("""el => {
            const r = el.getBoundingClientRect();
            return {fit:r.left>=0 && r.right<=innerWidth && r.top>=0 && r.bottom<=innerHeight,
                    itemHeight:r.height, overflow:document.documentElement.scrollWidth > innerWidth};
        }""")
        self.assertTrue(dims["fit"])
        self.assertFalse(dims["overflow"])
        self.assertGreaterEqual(dims["itemHeight"], 44)

    @staticmethod
    def restore_cached_page(page):
        # Exercise production lifecycle handlers. This does not assert that
        # a no-store page actually enters a particular browser's cache.
        page.evaluate("""() => {
            for (const type of ['pagehide', 'pageshow']) {
                dispatchEvent(new PageTransitionEvent(type, {persisted: true}));
            }
        }""")

    def test_unsupported_secure_browser_cannot_use_invite_before_usable_chat(self):
        with _synthetic_provider(lambda _: 200) as (port, calls):
            browser = self.chromium()
            with self.open(port) as host:
                invite = host.pairing.new_invitation(confirmed=True)
                for target, attribute in (("globalThis.crypto", "randomUUID"), ("Object", "hasOwn"),
                                          ("globalThis", "TextEncoder")):
                    with self.subTest(missing=attribute), browser.new_context(
                        viewport={"width": 320, "height": 568}, is_mobile=True, has_touch=True,
                        service_workers="block",
                    ) as context:
                        context.add_init_script(f"Object.defineProperty({target}, '{attribute}', {{value: undefined}})")
                        page = context.new_page()
                        requests, errors = [], []
                        context.on("request", lambda request: requests.append((request.method, request.url)))
                        page.on("pageerror", lambda error: errors.append(str(error)))
                        response = page.goto(host.origin + PAIR, wait_until="domcontentloaded")
                        self.assertEqual(response.status, 200)
                        self.assertTrue(page.evaluate("isSecureContext"))
                        expect(page.locator("#pair-status")).to_contain_text("当前浏览器不能续聊")
                        expect(page.locator("#pair-status")).to_contain_text("手机的系统浏览器")
                        expect(page.locator("#invite")).to_be_disabled()
                        expect(page.locator("#claim-action")).to_be_disabled()
                        expect(page.locator("#compare-step")).to_be_hidden()
                        self.restore_cached_page(page)
                        expect(page.locator("#pair-status")).to_contain_text("当前浏览器不能续聊")
                        response = page.goto(host.origin + CHAT, wait_until="domcontentloaded")
                        self.assertEqual(response.status, 200)
                        expect(page.locator("#connection-title")).to_have_text("当前浏览器不能续聊")
                        expect(page.locator("#connection-detail")).to_contain_text("手机的系统浏览器")
                        expect(page.locator("#connection-action")).to_be_disabled()
                        expect(page.locator("#connection-pair")).to_be_hidden()
                        expect(page.locator("[data-el=draft]")).to_be_disabled()
                        self.restore_cached_page(page)
                        expect(page.locator("#connection-title")).to_have_text("当前浏览器不能续聊")
                        self.assertTrue(requests)
                        self.assertTrue(all(method == "GET" and url.startswith(host.origin + "/")
                                            for method, url in requests))
                        self.assertEqual(context.storage_state(), {"cookies": [], "origins": []})
                        self.assertEqual(errors, [])
                context, page, _, errors, _, _ = self.mobile(browser, host, 390, 844)
                self.assertEqual(self.press_claim(page, host, invite.secret)[0], 200)
                self.assertEqual(context.cookies(), [])
                self.assertEqual(errors, [])
                self.assertEqual(calls(), ())

    def test_real_page_requires_exact_desktop_approval_replays_denied_and_chat_stays_ungranted(self):
        with _synthetic_provider(lambda _: 200) as (port, calls), self.open(port) as host:
            browser = self.chromium()
            context, page, visited, errors, requests, console = self.mobile(browser, host, 320, 568)
            invite = host.pairing.new_invitation(confirmed=True)
            self.layout(page, "#claim-action")
            status, claim = self.press_claim(page, host, invite.secret)
            self.assertEqual(status, 200)
            comparison = host.pairing.snapshot().comparison
            expect(page.locator("#comparison-code")).to_have_text(comparison.code)
            self.layout(page, "#redeem-action")
            self.assertNotIn(claim["claim"], page.content())
            self.assertEqual(context.cookies([host.origin]), [])
            self.replay(host, CLAIM_ROUTE, "invite", invite.secret)
            # A mismatched desktop code cannot approve the pending phone.
            bad = str((int(comparison.code) + 1) % 1_000_000).zfill(6)
            self.assertFalse(host.pairing.approve(comparison, bad))
            self.assertEqual(self.press_redeem(page, host), 403)
            expect(page.get_by_role("status")).to_contain_text("先在电脑上确认")
            expect(page.locator("#comparison-code")).to_have_text(comparison.code)
            self.assertEqual(host.pairing.snapshot().phones, ())
            self.assertEqual(context.cookies([host.origin]), [])

            self.assertTrue(host.pairing.approve(comparison, comparison.code))
            self.assertEqual(self.press_redeem(page, host), 200)
            page.wait_for_url(host.origin + CHAT)
            expect(page.get_by_text("未获得续聊权限", exact=True)).to_be_visible()
            self.assertEqual(self.post(page, BOOTSTRAP_ROUTE, {}, {BOOTSTRAP_HEADER:"v1"}), (403, DENIED))
            cookie, = context.cookies([host.origin])
            self.assertEqual((cookie["name"], cookie["httpOnly"], cookie["secure"], cookie["sameSite"]),
                             (COOKIE_NAME, True, True, "Strict"))
            self.assertEqual(cookie["expires"], -1)
            self.assertEqual(len(host.pairing.snapshot().phones), 1)
            self.replay(host, REDEEM_ROUTE, "claim", claim["claim"])
            self.assertEqual(len(host.pairing.snapshot().phones), 1)
            self.no_local_trace(page, context, host, visited, requests, console,
                                (invite.secret, claim["claim"], cookie["value"]))
            self.assertEqual(errors, [])
            # location.replace() does not leave the live pairing step behind.
            page.go_back(wait_until="domcontentloaded")
            self.assertNotEqual(page.url, host.origin + PAIR)
            self.assertEqual(calls(), ())
            self.assertEqual(self.app.history(self.shared), [])

    def test_suspended_comparison_clears_without_redeem_and_can_pair_again(self):
        with _synthetic_provider(lambda _: 200) as (port, calls), self.open(port) as host:
            browser = self.chromium()
            context, page, visited, errors, requests, console = self.mobile(browser, host, 320, 568)
            page.clock.set_fixed_time("2026-01-01T01:00:00Z")
            invite = host.pairing.new_invitation(confirmed=True)
            status, first = self.press_claim(page, host, invite.secret)
            self.assertEqual(status, 200)
            expect(page.locator("#comparison-code")).to_have_text(first["code"])
            # The elapsed wall time simulates a sleeping phone without advancing
            # JS timers. This is not evidence of actual device suspend behaviour.
            page.clock.set_fixed_time("2026-01-01T01:02:01Z")
            page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
            expect(page.locator("#comparison-code")).to_have_text("", timeout=1200)
            expect(page.locator("#compare-step")).to_be_hidden()
            expect(page.locator("#invite")).to_be_enabled()
            expect(page.locator("#invite")).not_to_be_focused()
            expect(page.locator("#pair-status")).to_contain_text("核对时限")
            self.assertEqual([r.url for r in requests if r.method == "POST"], [host.origin + CLAIM_ROUTE])
            self.assertEqual(context.cookies(), [])
            self.assertEqual(host.pairing.snapshot().phones, ())
            fresh = host.pairing.new_invitation(confirmed=True)
            status, second = self.press_claim(page, host, fresh.secret)
            self.assertEqual(status, 200)
            comparison = host.pairing.snapshot().comparison
            expect(page.locator("#comparison-code")).to_have_text(comparison.code)
            self.assertTrue(host.pairing.approve(comparison, comparison.code))
            self.assertEqual(self.press_redeem(page, host), 200)
            page.wait_for_url(host.origin + CHAT)
            expect(page.locator("#connection-title")).to_have_text("未获得续聊权限")
            self.assertEqual(len(host.pairing.snapshot().phones), 1)
            self.assertEqual(len([r for r in requests if r.url == host.origin + REDEEM_ROUTE]), 1)
            self.no_local_trace(page, context, host, visited, requests, console,
                                (invite.secret, first["claim"], fresh.secret, second["claim"]))
            self.assertEqual((errors, calls()), ([], ()))

    def test_real_approved_claim_expires_browser_clears_code_and_accepts_new_invite(self):
        with _synthetic_provider(lambda _: 200) as (port, calls), self.open(port) as host:
            browser = self.chromium()
            context, page, visited, errors, requests, console = self.mobile(browser, host, 390, 844)
            invite = host.pairing.new_invitation(confirmed=True)
            self.layout(page, "#claim-action")
            status, claim = self.press_claim(page, host, invite.secret)
            self.assertEqual(status, 200)
            comparison = host.pairing.snapshot().comparison
            expect(page.locator("#comparison-code")).to_have_text(comparison.code)
            self.layout(page, "#redeem-action")
            self.assertTrue(host.pairing.approve(comparison, comparison.code))
            # Deterministically pass the real persisted expiry without waiting
            # two minutes. Browser, TLS wire, and session admission are real.
            with closing(sqlite3.connect(host._workspace._sessions._path)) as db, db:
                self.assertEqual(db.execute("UPDATE mobile_pair SET expires_at=0 WHERE one=1").rowcount, 1)
            self.assertEqual(self.press_redeem(page, host), 403)
            expect(page.get_by_role("status")).to_contain_text("使用新邀请")
            self.assertEqual(context.cookies([host.origin]), [])
            self.assertEqual(host.pairing.snapshot().phones, ())
            page.get_by_role("button", name="使用新邀请").tap()
            expect(page.locator("#comparison-code")).to_have_text("")
            expect(page.locator("#compare-step")).to_be_hidden()
            expect(page.locator("#invite")).to_be_focused()
            fresh = host.pairing.new_invitation(confirmed=True)
            fresh_status, fresh_claim = self.press_claim(page, host, fresh.secret)
            self.assertEqual(fresh_status, 200)
            # Leave/return without sending the claim to the computer. Reload
            # cannot recover the memory-only code or accidentally submit it.
            page.reload(wait_until="domcontentloaded")
            expect(page.locator("#invite")).to_be_enabled()
            expect(page.locator("#invite")).to_have_value("")
            expect(page.locator("#comparison-code")).to_have_text("")
            expect(page.locator("#compare-step")).to_be_hidden()
            self.no_local_trace(page, context, host, visited, requests, console,
                                (invite.secret, claim["claim"], fresh.secret, fresh_claim["claim"]))
            self.assertEqual(errors, [])
            self.assertEqual(calls(), ())

    def test_stale_cookie_fails_closed_fresh_private_window_can_claim(self):
        with _synthetic_provider(lambda _: 200) as (port, calls), self.open(port) as host:
            browser = self.chromium()
            original, page, visited, errors, requests, console = self.mobile(browser, host, 430, 932)
            old = host.pairing.new_invitation(confirmed=True)
            status, _ = self.press_claim(page, host, old.secret)
            self.assertEqual(status, 200)
            comparison = host.pairing.snapshot().comparison
            self.assertTrue(host.pairing.approve(comparison, comparison.code))
            self.assertEqual(self.press_redeem(page, host), 200)
            page.wait_for_url(host.origin + CHAT)
            phone, = host.pairing.snapshot().phones
            self.assertTrue(host.pairing.revoke(phone, confirmed=True))
            stale, = original.cookies([host.origin])
            self.assertTrue(stale["httpOnly"])
            page.goto(host.origin + PAIR, wait_until="domcontentloaded")
            expect(page.locator("#invite")).to_be_enabled()
            new = host.pairing.new_invitation(confirmed=True)
            self.assertEqual(self.press_claim(page, host, new.secret), (403, None))
            expect(page.get_by_role("status")).to_contain_text("邀请无法使用")
            expect(page.get_by_role("link", name="已经配对？打开续聊")).to_be_visible()
            self.assertIsNone(host.pairing.snapshot().comparison)
            expect(page.locator("#comparison-code")).to_have_text("")
            page.get_by_text("配对遇到问题", exact=True).tap()
            expect(page.get_by_text("邀请很快失效", exact=False)).to_contain_text("新的无痕窗口")

            clean, fresh, more_urls, more_errors, more_requests, more_console = self.mobile(browser, host, 430, 932)
            self.assertEqual(clean.cookies([host.origin]), [])
            self.layout(fresh, "#claim-action")
            self.assertEqual(self.press_claim(fresh, host, new.secret)[0], 200)
            self.layout(fresh, "#redeem-action")
            self.assertEqual(errors + more_errors, [])
            self.assertEqual(calls(), ())
            self.no_local_trace(page, original, host, visited, requests, console, (new.secret, stale["value"]))
            self.no_local_trace(fresh, clean, host, more_urls, more_requests, more_console, (new.secret,))

    def test_static_routes_are_exact_and_network_failure_does_not_retain_invite(self):
        with _synthetic_provider(lambda _: 200) as (port, calls), self.open(port) as host:
            files = {
                PAIR: "mobile_first_party_pair.html",
                PAIR + "mobile_first_party_pair.mjs": "mobile_first_party_pair.mjs",
                PAIR + "mobile_first_party_pair.css": "mobile_first_party_pair.css",
            }
            for route, file in files.items():
                status, headers, body = self.raw(host, "GET", route)
                self.assertEqual(status, 200)
                self.assertEqual(body, (ROOT / file).read_bytes())
                self.assertEqual(headers["Cache-Control"], "no-store")
                self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
                self.assertNotIn("Set-Cookie", headers)
            for route in (PAIR[:-1], PAIR + "?candidate=secret", PAIR + "../README.md", PAIR + "README.md"):
                status, headers, body = self.raw(host, "GET", route)
                self.assertEqual((status, json.loads(body)), (403, DENIED))
                self.assertNotIn("Set-Cookie", headers)
            browser = self.chromium()
            context, page, visited, errors, requests, console = self.mobile(browser, host, 320, 568)
            page.locator("#invite").fill("123456")
            page.get_by_role("button", name="下一步：核对配对码").tap()
            expect(page.get_by_role("status")).to_contain_text("不是六位配对码")
            self.assertEqual(len([req for req in requests if req.method == "POST"]), 0)
            expect(page.locator("#invite")).to_have_value("")
            invite = host.pairing.new_invitation(confirmed=True)
            page.route("**" + CLAIM_ROUTE, lambda route: route.abort("failed"))
            page.locator("#invite").fill(invite.secret)
            page.get_by_role("button", name="下一步：核对配对码").tap()
            expect(page.get_by_role("status")).to_contain_text("没能确认邀请是否有效")
            expect(page.locator("#invite")).to_have_value("")
            expect(page.locator("#comparison-code")).to_have_text("")
            self.no_local_trace(page, context, host, visited, requests, console, (invite.secret,))
            self.assertIsNone(host.pairing.snapshot().comparison)
            self.assertEqual(errors, [])
            self.assertEqual(calls(), ())


if __name__ == "__main__":
    unittest.main()

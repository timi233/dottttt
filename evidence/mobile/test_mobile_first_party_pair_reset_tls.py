"""Real first-party stale-cookie repair and one-use store bounds.

CHROME=/path/to/verified/chromium PYTHONPATH=. python3 -B evidence/mobile/test_mobile_first_party_pair_reset_tls.py
All connections are isolated loopback. Only disposable workspaces/certs/models.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from playwright.sync_api import expect

from assistant_store import AssistantStore
from mobile_first_party_send_bootstrap import BOOTSTRAP_HEADER, BOOTSTRAP_ROUTE
from mobile_readonly_protocol import CLAIM_ROUTE, COOKIE_NAME, CLEAR_INVALID_HEADER, CLEAR_INVALID_ROUTE
from mobile_sessions import IDLE_SESSION_TTL_S, MAX_COOKIE_RESET_PROOFS, MobileSessionStore
from server import Workbench
import test_mobile_first_party_pair_page_tls as pair_test
from test_mobile_local_provider_composed import _synthetic_provider


class ActualInvalidCookieReset(unittest.TestCase):
    setUp = pair_test.ActualPairingPageTLS.setUp
    open = pair_test.ActualPairingPageTLS.open
    port = staticmethod(pair_test.ActualPairingPageTLS.port)
    raw = pair_test.ActualPairingPageTLS.raw
    post = pair_test.ActualPairingPageTLS.post
    chromium = pair_test.ActualPairingPageTLS.chromium
    mobile = pair_test.ActualPairingPageTLS.mobile
    press_claim = pair_test.ActualPairingPageTLS.press_claim
    press_redeem = pair_test.ActualPairingPageTLS.press_redeem
    no_local_trace = pair_test.ActualPairingPageTLS.no_local_trace
    layout = pair_test.ActualPairingPageTLS.layout

    def finish_pair(self, page, context, host):
        comparison = host.pairing.snapshot().comparison
        self.assertIsNotNone(comparison)
        expect(page.locator("#comparison-code")).to_have_text(comparison.code)
        self.assertTrue(host.pairing.approve(comparison, comparison.code))
        self.assertEqual(self.press_redeem(page, host), 200)
        page.wait_for_url(host.origin + pair_test.CHAT)
        session, = context.cookies([host.origin])
        self.assertEqual((session["name"], session["secure"], session["httpOnly"]),
                         (COOKIE_NAME, True, True))
        phone, = host.pairing.snapshot().phones
        return phone, session

    def route(self, host, cookie, *, change=None, remove=(), suffix="", body=b"{}"):
        headers = {"Origin": host.origin, "Cookie": f"{COOKIE_NAME}={cookie}",
                   "Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "same-origin",
                   "Sec-Fetch-Dest": "empty", CLEAR_INVALID_HEADER: "v1",
                   "Content-Type": "application/json", "Content-Length": str(len(body))}
        headers.update(change or {})
        for key in remove:
            del headers[key]
        return self.raw(host, "POST", CLEAR_INVALID_ROUTE + suffix, tuple(headers.items()), body)

    def assert_denied(self, result):
        code, headers, body = result
        self.assertEqual((code, json.loads(body)), (403, pair_test.DENIED))
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertNotIn("Set-Cookie", headers)

    def click_clear(self, page, host, expect_code):
        button = page.get_by_role("button", name="清除失效配对")
        expect(button).to_be_visible()
        with page.expect_response(lambda r: r.url == host.origin + CLEAR_INVALID_ROUTE) as reply:
            button.tap()
        self.assertEqual(reply.value.status, expect_code)
        self.assertEqual(reply.value.headers["cache-control"], "no-store")
        if expect_code == 200:
            self.assertEqual(reply.value.json(), {"state":"cleared"})
        return reply.value

    def test_revoked_cookie_repaired_in_same_window_and_replay_cannot_clear_new_pair(self):
        with _synthetic_provider(lambda _: 200) as (port, calls), self.open(port) as host:
            context, page, visits, errors, requests, console = self.mobile(self.chromium(), host, 320, 568)
            original = host.pairing.new_invitation(confirmed=True)
            status, _ = self.press_claim(page, host, original.secret)
            self.assertEqual(status, 200)
            phone, stale = self.finish_pair(page, context, host)
            self.assertTrue(host.pairing.revoke(phone, confirmed=True))
            self.assertEqual(host.pairing.snapshot().phones, ())

            # Every negative must precede the successful genuine user action:
            # they neither expire a cookie nor spend its one-use stale proof.
            token = stale["value"]
            for request in (
                    {"change":{"Origin":"https://another.invalid", "Sec-Fetch-Site":"cross-site"}},
                    {"change":{"Sec-Fetch-Site":"same-site"}},
                    {"change":{"Sec-Fetch-Mode":"cors"}},
                    {"remove":("Sec-Fetch-Dest",)}, {"remove":(CLEAR_INVALID_HEADER,)},
                    {"change":{"x-dot-mobile-read":"v1"}},
                    {"change":{"Cookie":f"{COOKIE_NAME}={token}; other=example"}},
                    {"change":{"Cookie":f"{COOKIE_NAME}=invalid"}},
                    {"remove":("Cookie",)}, {"body":b"[]"}, {"suffix":"?extra=1"}):
                self.assert_denied(self.route(host, token, **request))
            self.assertEqual(context.cookies([host.origin]), [stale])

            page.goto(host.origin + pair_test.PAIR, wait_until="domcontentloaded")
            expect(page.get_by_role("button", name="清除失效配对")).to_be_hidden()
            invitation = host.pairing.new_invitation(confirmed=True)
            self.assertEqual(self.press_claim(page, host, invitation.secret), (403, None))
            self.assertIsNone(host.pairing.snapshot().comparison)
            self.assertEqual([req for req in requests if req.url.endswith(CLEAR_INVALID_ROUTE)], [])
            self.layout(page, "#clear-invalid-action")
            denied_store = sqlite3.OperationalError("synthetic unavailable session store")
            with patch.object(host._workspace._sessions, "consume_invalid_browser_cookie_reset", side_effect=denied_store):
                self.click_clear(page, host, 403)
                expect(page.get_by_role("status")).to_contain_text("电脑没有清除配对")
                self.assertEqual(context.cookies([host.origin]), [stale])
            self.assertEqual(self.press_claim(page, host, invitation.secret), (403, None))
            cleared = self.click_clear(page, host, 200)
            self.assertEqual(cleared.header_value("set-cookie"), f"{COOKIE_NAME}=; Path=/; Max-Age=0; "
                "Expires=Thu, 01 Jan 1970 00:00:00 GMT; Secure; HttpOnly; SameSite=Strict")
            expect(page.get_by_role("status")).to_contain_text("已清除失效配对")
            self.assertEqual(context.cookies([host.origin]), [])
            expect(page.locator("#invite")).to_have_value("")
            self.assertEqual(self.press_claim(page, host, invitation.secret)[0], 200)
            self.assertEqual(self.press_redeem(page, host), 403)
            expect(page.get_by_role("status")).to_contain_text("先在电脑上确认")
            replacement, active = self.finish_pair(page, context, host)
            self.assertNotEqual(active["value"], token)
            self.assertNotEqual(replacement.device_id, phone.device_id)
            self.assert_denied(self.route(host, token))  # Exact old cookie, not just missing-cookie denial.
            self.assert_denied(self.route(host, active["value"]))
            self.assertEqual(context.cookies([host.origin]), [active])
            self.assertEqual(self.post(page, BOOTSTRAP_ROUTE, {}, {BOOTSTRAP_HEADER:"v1"}), (403, pair_test.DENIED))
            self.no_local_trace(page, context, host, visits, requests, console,
                                (original.secret, invitation.secret, token, active["value"]))
            self.assertEqual(errors, [])
            self.assertEqual(calls(), ())

    def test_foreign_port_cannot_clear_live_cookie_for_same_hostname(self):
        with _synthetic_provider(lambda _: 200) as (port, calls), self.open(port) as host:
            browser = self.chromium()
            context, page, _, _, _, _ = self.mobile(browser, host, 390, 844)
            invite = host.pairing.new_invitation(confirmed=True)
            self.assertEqual(self.press_claim(page, host, invite.secret)[0], 200)
            device, active = self.finish_pair(page, context, host)
            self.assertTrue(host.allow_status_for_thread(device, confirmed=True))
            self.assertEqual(host.owner_controls.allow(device, self.shared, confirmed=True).state, "allowed")
            self.assertEqual(self.post(page, BOOTSTRAP_ROUTE, {}, {BOOTSTRAP_HEADER:"v1"})[0], 200)
            other_app = self.enterContext(closing(AssistantStore(self.db.with_name("other.sqlite"))))
            other_work = self.enterContext(closing(Workbench(self.db.with_name("other.sqlite"))))
            other_thread = other_app.new_thread("合成测试：单独工作区")['id']
            with self.open(port, assistant=other_app, workbench=other_work, thread_id=other_thread) as other:
                self.assertNotEqual(other.origin, host.origin)
                self.assertEqual(context.cookies([other.origin]), [active])  # Cookies lack port isolation.
                next_page = context.new_page()
                next_page.goto(other.origin + pair_test.PAIR, wait_until="domcontentloaded")
                offered = other.pairing.new_invitation(confirmed=True)
                self.assertEqual(self.press_claim(next_page, other, offered.secret), (403, None))
                self.click_clear(next_page, other, 403)
                expect(next_page.get_by_role("status")).to_contain_text("电脑没有清除配对")
                self.assert_denied(self.route(other, active["value"]))
                self.assertEqual(context.cookies([host.origin]), [active])
                self.assertEqual(other.pairing.snapshot().phones, ())
                self.assertIsNone(other.pairing.snapshot().comparison)
            self.assertEqual(host.pairing.snapshot().phones, (device,))
            self.assertEqual(self.post(page, BOOTSTRAP_ROUTE, {}, {BOOTSTRAP_HEADER:"v1"})[0], 200)
            self.assertEqual(calls(), ())

    def test_restart_same_workspace_can_repair_from_chat_link(self):
        with _synthetic_provider(lambda _: 200) as (port, calls):
            browser = self.chromium()
            with self.open(port) as original:
                context, page, _, errors, requests, _ = self.mobile(browser, original, 320, 568)
                invite = original.pairing.new_invitation(confirmed=True)
                self.assertEqual(self.press_claim(page, original, invite.secret)[0], 200)
                old, stale = self.finish_pair(page, context, original)
                expect(page.get_by_text("未获得续聊权限", exact=True)).to_be_visible()
                self.assertTrue(original.allow_status_for_thread(old, confirmed=True))
                self.assertEqual(original.owner_controls.allow(old, self.shared, confirmed=True).state, "allowed")
                page.get_by_role("button", name="检查连接", exact=True).tap()
                expect(page.get_by_text("已核对当前会话", exact=True)).to_be_visible()
                setup_guide = page.get_by_role("region", name="先在电脑上操作")
                expect(setup_guide).to_be_hidden()
                expect(page.get_by_role("link", name="打开配对页")).to_be_hidden()

            # The original listener really stopped. Before the desktop can
            # give us its current link, explain offline instead of pairing.
            page.get_by_role("button", name="断开此页", exact=True).tap()
            page.get_by_role("button", name="检查连接", exact=True).tap()
            expect(page.get_by_text("暂时联系不上电脑", exact=True)).to_be_visible()
            expect(page.locator("#connection-detail")).to_contain_text("使用电脑给你的最新地址")
            expect(setup_guide).to_be_hidden()
            expect(page.get_by_role("link", name="打开配对页")).to_be_hidden()

            with self.open(port) as restarted:
                self.assertEqual(restarted.pairing.snapshot().phones, ())
                self.assertTrue(context.cookies([restarted.origin]) == [stale], "old cookie not carried to new origin")
                before = len(requests)
                with page.expect_response(lambda r: r.url == restarted.origin + BOOTSTRAP_ROUTE) as check:
                    page.goto(restarted.origin + pair_test.CHAT, wait_until="domcontentloaded")
                self.assertEqual(check.value.status, 403)
                expect(page.get_by_text("未获得续聊权限", exact=True)).to_be_visible()
                expect(page.locator("#connection-detail")).to_contain_text("这台手机暂不能发消息")
                expect(setup_guide).to_be_visible()
                expect(setup_guide.get_by_text("还未配对，或原配对失效", exact=True)).to_be_visible()
                expect(setup_guide.get_by_text("已经配对", exact=True)).to_be_visible()
                expect(page.get_by_role("textbox", name="想接着说点什么？")).to_be_disabled()
                pairing = page.get_by_role("link", name="打开配对页", exact=True)
                expect(pairing).to_have_attribute("href", pair_test.PAIR)
                self.layout(page, "#connection-pair")
                self.assertEqual(page.url, restarted.origin + pair_test.CHAT)
                pairing.tap()
                page.wait_for_url(restarted.origin + pair_test.PAIR)
                expect(page.get_by_role("heading", name="连接你的电脑")).to_be_visible()
                expect(page.get_by_role("button", name="清除失效配对")).to_be_hidden()
                destructive = {restarted.origin + route for route in (CLAIM_ROUTE, CLEAR_INVALID_ROUTE)}
                self.assertFalse(any(req.url in destructive for req in requests[before:]))
                self.assertTrue(context.cookies([restarted.origin]) == [stale], "navigation changed old cookie")
                new = restarted.pairing.new_invitation(confirmed=True)
                self.assertEqual(self.press_claim(page, restarted, new.secret), (403, None))
                self.assertTrue(context.cookies([restarted.origin]) == [stale], "denied claim changed old cookie")
                self.click_clear(page, restarted, 200)
                expect(page.get_by_role("status")).to_contain_text("已清除失效配对")
                self.assertEqual(context.cookies([restarted.origin]), [])
                self.assertEqual(self.press_claim(page, restarted, new.secret)[0], 200)
                self.assertEqual(self.press_redeem(page, restarted), 403)
                phone, replacement = self.finish_pair(page, context, restarted)
                self.assertNotEqual(phone.device_id, old.device_id)
                self.assertTrue(replacement["value"] != stale["value"], "pair reused the previous session")
                expect(page.get_by_text("未获得续聊权限", exact=True)).to_be_visible()
                expect(page.get_by_role("textbox", name="想接着说点什么？")).to_be_disabled()
                self.assertEqual(calls(), ())
                self.assertEqual(errors, [])


class StaleCookieProofBounds(unittest.TestCase):
    def setUp(self):
        directory = Path(self.enterContext(TemporaryDirectory(prefix="dot-cookie-reset-proofs-")))
        self.db = directory / "sessions.sqlite"
        self.clock = 1_700_000_000
        self.store = MobileSessionStore(self.db, "cookie-reset-workspace", now=lambda: self.clock)

    def pair(self):
        claim = self.store.claim_invite(self.store.new_invite())
        self.assertTrue(self.store.approve_pair(self.store.pending_pair().pair_id, claim.comparison_code))
        value = self.store.redeem_claim(claim.claim_secret)
        self.assertIsNotNone(value)
        return value

    def test_idle_expiry_resets_without_renewal_deletion_or_second_use(self):
        context = self.pair()
        self.assertFalse(self.store.consume_invalid_browser_cookie_reset(context.session_secret))
        self.clock += IDLE_SESSION_TTL_S + 1
        with closing(sqlite3.connect(self.db)) as db:
            before = db.execute("SELECT * FROM mobile_device").fetchall()
        self.assertTrue(self.store.consume_invalid_browser_cookie_reset(context.session_secret))
        self.assertFalse(self.store.consume_invalid_browser_cookie_reset(context.session_secret))
        self.assertIsNone(self.store.authorize_read(context.session_secret))
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT * FROM mobile_device").fetchall(), before)
        # Other device maintenance discards the expired device, not the
        # fact its proof was spent; a tombstone cannot re-enable that cookie.
        self.pair()
        self.assertFalse(self.store.consume_invalid_browser_cookie_reset(context.session_secret))

    def test_same_stale_proof_can_win_only_once_under_concurrency(self):
        device = self.pair()
        self.assertTrue(self.store.revoke(device.device_id))
        with ThreadPoolExecutor(max_workers=4) as workers:
            results = list(workers.map(self.store.consume_invalid_browser_cookie_reset,
                                       [device.session_secret] * 4))
        self.assertEqual(sorted(results), [False, False, False, True])

    def test_digest_only_bounded_retention_and_clock_rollback(self):
        prior = []
        for _ in range(MAX_COOKIE_RESET_PROOFS + 5):
            device = self.pair()
            prior.append(device)
            self.assertTrue(self.store.revoke(device.device_id))
        with closing(sqlite3.connect(self.db)) as db:
            size, min_digest, max_digest, horizon = db.execute("""SELECT count(*),min(length(session_digest)),
                max(length(session_digest)),max(retain_until) FROM mobile_cookie_reset""").fetchone()
            self.assertLessEqual(size, MAX_COOKIE_RESET_PROOFS)
            self.assertEqual((min_digest, max_digest, horizon), (32, 32, prior[-1].absolute_expires_at))
            self.assertEqual([row[1] for row in db.execute("PRAGMA table_info(mobile_cookie_reset)")],
                             ['session_digest', 'retain_until', 'used'])
        self.assertFalse(self.store.consume_invalid_browser_cookie_reset(prior[0].session_secret))
        self.clock -= 1
        self.assertFalse(self.store.consume_invalid_browser_cookie_reset(prior[-1].session_secret))
        self.clock += 1
        self.assertTrue(self.store.consume_invalid_browser_cookie_reset(prior[-1].session_secret))
        self.assertFalse(self.store.consume_invalid_browser_cookie_reset(prior[-1].session_secret))
        self.clock = prior[-2].absolute_expires_at
        self.assertFalse(self.store.consume_invalid_browser_cookie_reset(prior[-2].session_secret))
        self.pair()  # Opportunistic expiry purge uses the same checked session clock.
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM mobile_cookie_reset").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()

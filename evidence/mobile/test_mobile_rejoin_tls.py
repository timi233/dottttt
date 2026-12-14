"""Two real phone-page lifetimes in one ephemeral Chromium context.

Run inside a loopback-only Linux network namespace, with the parent namespace
ID in DOT_TEST_PARENT_NETNS, PYTHONPATH=. and CHROME pointing at Chromium.
See .github/workflows/mobile-rejoin.yml. No route mocks, injected cookies,
scripted lifecycle events, external services, or real model. The host-side
owner decisions and model response are synthetic. This is not Safari, a real
phone, a restored tab's transcript, or a test of off-computer networking.
"""
from contextlib import closing
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
import unittest

from playwright.sync_api import expect

from assistant_store import AssistantStore
from mobile_first_party_chat import SEND_ROUTE, REPLY_ROUTE
from mobile_first_party_context import NativeHistoryDecision
from mobile_first_party_send_bootstrap import BOOTSTRAP_ROUTE
from mobile_readonly_protocol import COOKIE_NAME, CLAIM_ROUTE, REDEEM_ROUTE
from server import Workbench
import test_mobile_first_party_host_tls as host_test
import test_mobile_first_party_pair_page_tls as pair_test
from test_mobile_local_provider_composed import _ANSWER, _synthetic_provider


FIRST = "先记下：周六在北楼集合。"
NEXT = "我刚才说在哪里集合？"
PRIVATE = "只在电脑上留下的合成备注。"


def require_loopback():
    parent = os.environ.get("DOT_TEST_PARENT_NETNS", "")
    interfaces = [row.split(":", 1)[0].strip()
                  for row in Path("/proc/net/dev").read_text().splitlines()[2:]]
    if (not re.fullmatch(r"net:\[\d+\]", parent) or parent == os.readlink("/proc/self/ns/net")
            or interfaces != ["lo"] or Path("/proc/net/route").read_text().splitlines()[1:]
            or any(r.split()[-1] != "lo" for r in Path("/proc/net/ipv6_route").read_text().splitlines())):
        raise RuntimeError("a fresh loopback-only Linux namespace is required")


class MobileRejoinTLS(unittest.TestCase):
    open = host_test.FirstPartyListenerTLS.open
    send = host_test.FirstPartyListenerTLS.send
    chromium = pair_test.ActualPairingPageTLS.chromium
    mobile = pair_test.ActualPairingPageTLS.mobile
    press_claim = pair_test.ActualPairingPageTLS.press_claim
    press_redeem = pair_test.ActualPairingPageTLS.press_redeem

    def setUp(self):
        require_loopback()
        directory = Path(self.enterContext(TemporaryDirectory(prefix="rejoin-")))
        self.cert, self.key, self.pin = host_test._make_tls_assets(directory)
        self.db = directory / "assistant.sqlite"
        self.browser = self.chromium()

    def paired_page(self, host, width):
        ctx, page, _, errors, requests, _ = self.mobile(self.browser, host, width, 844)
        invitation = host.pairing.new_invitation(confirmed=True)
        self.assertEqual(self.press_claim(page, host, invitation.secret)[0], 200)
        comparison = host.pairing.snapshot().comparison
        # Never print the ephemeral comparison code or invitation.
        expect(page.locator("#redeem-action")).to_be_enabled()
        self.assertTrue(page.locator("#comparison-code").inner_text() == comparison.code)
        self.assertTrue(host.pairing.approve(comparison, comparison.code))
        self.assertEqual(self.press_redeem(page, host), 200)
        page.wait_for_url(host.origin + pair_test.CHAT)
        phone, = host.pairing.snapshot().phones
        cookie, = ctx.cookies([host.origin])
        self.assertEqual((cookie["name"], cookie["secure"], cookie["httpOnly"], cookie["sameSite"]),
                         (COOKIE_NAME, True, True, "Strict"))
        title = page.locator("#connection-title")
        expect(title).to_have_text("未获得续聊权限")
        self.assertTrue(host.allow_status_for_thread(phone, confirmed=True))
        with page.expect_response(host.origin + BOOTSTRAP_ROUTE) as denied:
            page.locator("#connection-action").tap()
        self.assertEqual(denied.value.status, 403)
        expect(title).to_have_text("未获得续聊权限")
        expect(page.get_by_role("textbox")).to_be_disabled()
        self.assertEqual(host.owner_controls.allow(phone, self.shared, confirmed=True).state, "allowed")
        page.locator("#connection-action").tap()
        expect(page.get_by_role("textbox")).to_be_enabled()
        return ctx, page, phone, errors, requests

    def exercise(self, *, close_during_call, approve_history, regrant=False):
        received, release = Event(), Event()
        reviews = []

        def review(candidate):
            reviews.append(candidate)
            if not approve_history:
                return None
            return NativeHistoryDecision(candidate, tuple(row.source for row in candidate.candidates
                                                          if row.text == FIRST), confirmed=True)

        def respond(payload):
            if payload["messages"][-1]["content"] == FIRST:
                received.set()
                if close_during_call and not release.wait(8):
                    return 503
            return 200

        with closing(AssistantStore(self.db)) as self.app, closing(Workbench(self.db)) as self.work:
            self.shared = self.app.new_thread("手机续聊")["id"]
            other = self.app.new_thread("电脑专用")["id"]
            self.app.append(other, "user", PRIVATE)
            self.app.save_memory(PRIVATE)
            with _synthetic_provider(respond) as (port, captured), self.open(
                    port, native_history_review=review) as host:
                ctx, page, phone, errors, traffic = self.paired_page(host, 320 if close_during_call else 390)

                def packets(route):
                    return [r.post_data_json for r in traffic if r.url == host.origin + route]

                try:
                    with page.expect_request(host.origin + SEND_ROUTE):
                        self.send(page, FIRST)
                    self.assertTrue(received.wait(5))
                    first, = packets(SEND_ROUTE)
                    operation = first["operation_id"]
                    self.assertEqual((first["thread_id"], first["prompt"]), (self.shared, FIRST))
                    if close_during_call:
                        self.assertEqual(self.app.turn_status(self.shared, operation)["state"], "running")
                    else:
                        expect(page.locator("[data-el=reply]")).to_have_text(_ANSWER)
                    page.close()
                finally:
                    release.set()
                limit = monotonic() + 6
                while self.app.turn_status(self.shared, operation)["state"] == "running" and monotonic() < limit:
                    sleep(.02)
                self.assertEqual(self.app.turn_status(self.shared, operation)["state"], "complete")

                # Re-open from the actual URL using only the original session.
                # The old page, its proofs, and its operation have been destroyed.
                self.app.append(self.shared, "user", PRIVATE)
                if regrant:
                    self.assertTrue(host.owner_controls.revoke(phone, self.shared, confirmed=True))
                    self.assertEqual(host.owner_controls.allow(phone, self.shared, confirmed=True).state, "allowed")
                fresh = ctx.new_page()
                fresh.on("pageerror", lambda error: errors.append(str(error)))
                fresh.set_default_timeout(8000)
                with fresh.expect_response(host.origin + BOOTSTRAP_ROUTE) as renewed:
                    fresh.goto(host.origin + pair_test.CHAT, wait_until="domcontentloaded")
                self.assertEqual(renewed.value.status, 200)
                self.assertTrue(renewed.value.json()["thread_id"] == self.shared)
                expect(fresh.get_by_role("textbox")).to_be_enabled()
                expect(fresh.get_by_role("textbox")).to_have_value("")
                expect(fresh.locator("[data-el=question]")).to_have_text("")
                expect(fresh.locator("[data-el=reply]")).to_have_text("")
                self.assertEqual((len(packets(SEND_ROUTE)), len(captured())), (1, 1))
                self.send(fresh, NEXT)
                expect(fresh.locator("[data-el=reply]")).to_have_text(_ANSWER)
                self.assertTrue(fresh.evaluate("""isSecureContext && !document.cookie &&
                    !localStorage.length && !sessionStorage.length &&
                    document.documentElement.scrollWidth <= innerWidth"""))
                self.assertNotIn(PRIVATE, fresh.content())
                self.assertNotIn(FIRST, fresh.content())
                self.assertTrue(host.owner_controls.revoke(phone, self.shared, confirmed=True))
                fresh.reload(wait_until="domcontentloaded")
                expect(fresh.locator("#connection-title")).to_have_text("未获得续聊权限")
                expect(fresh.get_by_role("textbox")).to_be_disabled()
                expect(fresh.locator("[data-el=reply]")).to_have_text("")
                fresh.close()

                self.assertFalse(errors)
                self.assertTrue(all(req.url.startswith(host.origin + "/") for req in traffic))
                self.assertEqual((len(packets(CLAIM_ROUTE)), len(packets(REDEEM_ROUTE))), (1, 1))
                sent, second = packets(SEND_ROUTE)
                self.assertEqual(sent, first)
                self.assertEqual((second["thread_id"], second["prompt"]), (self.shared, NEXT))
                self.assertNotEqual(operation, second["operation_id"])
                self.assertEqual(packets(REPLY_ROUTE), [second] if close_during_call else [first, second])
                if regrant:
                    self.assertEqual(reviews, [], "an old grant's history must not be offered")
                else:
                    checked, = reviews
                    self.assertEqual(checked.selection.operation_id, second["operation_id"])
                    self.assertEqual([row.text for row in checked.candidates], [FIRST])
                expected = json.dumps({"prior_user_messages": [FIRST], "current_request": NEXT},
                                      ensure_ascii=False, separators=(",", ":")) if approve_history else NEXT
                self.assertEqual([(path, body["messages"][1:]) for path, body in captured()],
                                 [("/v1/chat/completions", [{"role": "user", "content": text}])
                                  for text in (FIRST, expected)])
                self.assertNotIn(PRIVATE, json.dumps(captured(), ensure_ascii=False))

        # Reopen SQLite only after the listener, model, app and workbench have closed.
        with closing(AssistantStore(self.db)) as reopened:
            self.assertEqual([(r["role"], r["text"]) for r in reopened.history(self.shared)],
                             [("user", FIRST), ("assistant", _ANSWER), ("user", PRIVATE),
                              ("user", NEXT), ("assistant", _ANSWER)])
            self.assertEqual([r["text"] for r in reopened.history(other)], [PRIVATE])
            for packet in (first, second):
                turn = reopened.turn_status(self.shared, packet["operation_id"])
                self.assertEqual((turn["state"], turn["attempts"], turn["user_message"]["text"],
                                  turn["assistant_message"]["text"]), ("complete", 1, packet["prompt"], _ANSWER))
        print(json.dumps(dict(runtime="Chromium", version=self.browser.version, loopback_only=True,
                               synthetic_provider=True, close_during_call=close_during_call,
                               approved_history=approve_history, regrant=regrant, one_pairing=True, same_thread=True,
                               sends=2, model_calls=2, reopened_completed_turns=2, revoked=True)))

    def test_regrant_does_not_restore_prior_history_on_reopen(self):
        self.exercise(close_during_call=False, approve_history=False, regrant=True)

    def test_page_closed_before_receipt_then_approved_followup(self):
        self.exercise(close_during_call=True, approve_history=True)

    def test_page_closed_after_receipt_then_current_request_only(self):
        self.exercise(close_during_call=False, approve_history=False)


if __name__ == "__main__":
    unittest.main(verbosity=2)

"""Coordinator browser adapter: isolated pairing and exact mailbox semantics."""
from contextlib import closing
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from uuid import uuid4

from mobile_coordinator_mailbox import open_coordinator_mailbox
from mobile_coordinator_phone import ACK_ROUTE, COOKIE, open_coordinator_phone_adapter
from mobile_first_party_chat import REPLY_ROUTE, SEND_ROUTE
from mobile_first_party_send_bootstrap import BOOTSTRAP_HEADER, BOOTSTRAP_ROUTE, BROWSER_CSRF_HEADER
from mobile_pairing_owner import OwnerMobilePairing
from mobile_readonly_protocol import CLAIM_ROUTE, CLEAR_INVALID_ROUTE, REDEEM_ROUTE, TrustedMobileEndpoint
from mobile_sessions import MobileSessionStore


class CoordinatorPhone(TestCase):
    def setUp(self):
        self.endpoint = TrustedMobileEndpoint("https://127.0.0.1:12347")
        self.sessions = MobileSessionStore(Path(self.enterContext(TemporaryDirectory())) / "pair.sqlite", "work")
        self.owner = OwnerMobilePairing(self.sessions, private_transport_ready=lambda: True)
        self.thread, self.generation, self.operation = uuid4().hex, uuid4().hex, str(uuid4())
        self.desktop_ref, self.phone_ref = object(), object()
        self.scope = dict(deployment="deployment", desktop="desktop", device="phone", session="browser",
                          workspace="work", thread_id=self.thread, generation=self.generation)
        self.now = 100
        self.mailbox = self.enterContext(closing(open_coordinator_mailbox(
            enabled=True, scope=self.scope, desktop=self.desktop_ref, phone=self.phone_ref,
            expires=105, clock=lambda: self.now, authorize=lambda *_: True)))
        self.roster = {}
        self.pair, self.chat = self.adapter(self.roster.get)

    def adapter(self, lookup):
        return open_coordinator_phone_adapter(enabled=True, endpoint=self.endpoint, sessions=self.sessions,
                                              resolve=lambda ctx: lookup(ctx.device_id)
                                              if ctx.workspace_scope == "work" else None)

    def wire(self, route, packet, *, cookie=None, proof=None, override=None):
        body = json.dumps(packet, ensure_ascii=False, separators=(",", ":")).encode()
        fields = {"host": self.endpoint.authority, "origin": self.endpoint.origin,
                  "content-type": "application/json", "content-length": str(len(body)),
                  "sec-fetch-site": "same-origin", "sec-fetch-mode": "same-origin", "sec-fetch-dest": "empty"}
        if cookie is not None:
            fields["cookie"] = cookie
        if proof is not None:
            fields[BROWSER_CSRF_HEADER] = proof
        if route == BOOTSTRAP_ROUTE:
            fields[BOOTSTRAP_HEADER] = "v1"
        fields.update(override or {})
        target = self.pair if route in {CLAIM_ROUTE, REDEEM_ROUTE, CLEAR_INVALID_ROUTE} else self.chat
        return target.reply(received_on=self.endpoint, method="POST", raw_target=route,
                            headers=tuple(fields.items()), body=body)

    def pair_browser(self):
        invite = self.owner.new_invitation(confirmed=True)
        first = self.wire(CLAIM_ROUTE, {"invite": invite.secret})
        self.assertEqual(first.status, 200)
        claim = json.loads(first.body)
        self.assertEqual(self.wire(REDEEM_ROUTE, {"claim": claim["claim"]}).status, 403)
        comparison = self.owner.snapshot().comparison
        self.assertEqual(comparison.code, claim["code"])
        self.assertTrue(self.owner.approve(comparison, claim["code"]))
        response = self.wire(REDEEM_ROUTE, {"claim": claim["claim"]})
        self.assertEqual(response.status, 200)
        self.assertEqual(self.wire(REDEEM_ROUTE, {"claim": claim["claim"]}).status, 403)
        cookie = dict(response.headers)["Set-Cookie"]
        self.assertTrue(cookie.startswith(COOKIE + "="))
        self.assertTrue(cookie.endswith("; Path=/; Secure; HttpOnly; SameSite=Strict"))
        return cookie.partition(";")[0]

    def paired_and_allowed(self):
        cookie = self.pair_browser()
        self.assertEqual(self.wire(BOOTSTRAP_ROUTE, {}, cookie=cookie).status, 403)
        device, = self.sessions.devices()
        self.roster[device] = (self.thread, self.generation, self.mailbox, self.phone_ref)
        result = self.wire(BOOTSTRAP_ROUTE, {}, cookie=cookie)
        self.assertEqual(result.status, 200)
        self.assertEqual(dict(result.headers)["Cache-Control"], "no-store")
        boot = json.loads(result.body)
        self.assertEqual(set(boot), {"thread_id", "generation", "expires_at", "send_csrf", "reply_csrf", "ack_csrf"})
        return cookie, boot

    def test_default_off_and_pair_does_not_automatically_grant(self):
        self.assertIsNone(open_coordinator_phone_adapter(endpoint=self.endpoint, sessions=self.sessions,
                                                          resolve=self.roster.get))
        self.assertEqual(self.wire(BOOTSTRAP_ROUTE, {}).status, 403)
        cookie, _ = self.paired_and_allowed()
        self.assertEqual(self.wire(BOOTSTRAP_ROUTE, {}, cookie=cookie, override={"origin": "https://outside.invalid"}).status, 403)
        self.assertEqual(self.wire(BOOTSTRAP_ROUTE, {}, cookie=cookie.replace(COOKIE, "__Host-dot-mobile")).status, 403)
        self.assertEqual(self.wire(CLEAR_INVALID_ROUTE, {}, cookie=cookie,
                                   override={"x-dot-mobile-clear-invalid": "v1"}).status, 403)

    def test_receipt_is_solicited_without_resending_prompt_second_device_and_generation_are_denied(self):
        cookie, boot = self.paired_and_allowed()
        op = {"thread_id": self.thread, "operation_id": self.operation}
        user = {**op, "prompt": "合成问题，不进入回执请求。"}
        request = lambda route, data, proof: self.wire(route, data, cookie=cookie, proof=proof)
        self.assertEqual(self.wire(BOOTSTRAP_ROUTE, {}, cookie=self.pair_browser()).status, 403)
        self.assertEqual(request(SEND_ROUTE, user, boot["reply_csrf"]).status, 403)
        self.assertEqual(json.loads(request(SEND_ROUTE, user, boot["send_csrf"]).body), {"state": "waiting"})
        self.assertEqual(json.loads(request(REPLY_ROUTE, op, boot["reply_csrf"]).body), {"state": "waiting"})
        self.assertEqual(request(REPLY_ROUTE, user, boot["reply_csrf"]).status, 403)
        self.assertEqual(request(ACK_ROUTE, op, boot["ack_csrf"]).status, 403)
        delivery = self.mailbox.desktop_exchange(self.desktop_ref, "poll", {"scope": self.scope})
        self.assertEqual(delivery["prompt"], user["prompt"])
        self.assertEqual(json.loads(request(REPLY_ROUTE, op, boot["reply_csrf"]).body), {"state": "unconfirmed"})
        desk = {"scope": self.scope, "operation_id": self.operation}
        self.assertEqual(self.mailbox.desktop_exchange(self.desktop_ref, "ready", desk)["state"], "ready")
        answer = "仅供测试的回复"
        self.assertEqual(self.mailbox.desktop_exchange(self.desktop_ref, "publish", dict(desk, reply=answer))["state"],
                         "accepted")
        self.assertEqual(json.loads(request(REPLY_ROUTE, op, boot["reply_csrf"]).body), {"text": answer})
        self.assertEqual(request(ACK_ROUTE, op, boot["reply_csrf"]).status, 403)
        self.assertEqual(json.loads(request(ACK_ROUTE, op, boot["ack_csrf"]).body), {"state": "acknowledged"})
        self.assertEqual(json.loads(request(REPLY_ROUTE, op, boot["reply_csrf"]).body), {"state": "acknowledged"})
        device = next(iter(self.roster))
        self.roster[device] = (self.thread, uuid4().hex, self.mailbox, self.phone_ref)
        self.assertEqual(request(REPLY_ROUTE, op, boot["reply_csrf"]).status, 403)
        self.roster.pop(device)
        self.assertEqual(request(ACK_ROUTE, op, boot["ack_csrf"]).status, 403)


    def test_owner_revocation_drains_exact_mailbox_before_pairing_deletion(self):
        cookie, boot = self.paired_and_allowed()
        phone, = self.owner.snapshot().phones
        request = {"thread_id": self.thread, "operation_id": self.operation, "prompt": "合成请求"}
        self.assertEqual(self.wire(SEND_ROUTE, request, cookie=cookie, proof=boot["send_csrf"]).status, 200)
        self.assertTrue(self.pair.device_live(phone.device_id))
        self.assertFalse(self.pair.revoke(phone, confirmed=True, retire=lambda _: False))
        self.assertTrue(self.pair.device_live(phone.device_id))

        def retire(device):
            self.assertEqual(device, phone.device_id)
            self.assertTrue(self.pair.device_live(device))
            self.mailbox.revoke()
            return True

        self.assertTrue(self.pair.revoke(phone, confirmed=True, retire=retire))
        self.assertFalse(self.pair.device_live(phone.device_id))
        self.assertIsNone(self.mailbox.desktop_exchange(self.desktop_ref, "poll", {"scope": self.scope}))
        self.assertEqual(self.wire(BOOTSTRAP_ROUTE, {}, cookie=cookie).status, 403)

    def test_low_level_revocation_during_submit_retires_captured_mailbox(self):
        cookie, boot = self.paired_and_allowed()
        phone, = self.owner.snapshot().phones
        outer = self

        class Race:
            def __getattr__(self, name):
                return getattr(outer.mailbox, name)

            def submit(self, *args):
                state = outer.mailbox.submit(*args)
                outer.assertEqual(state, "waiting")
                outer.assertTrue(outer.sessions.revoke(phone.device_id))
                return state

        self.roster[phone.device_id] = (self.thread, self.generation, Race(), self.phone_ref)
        request = {"thread_id": self.thread, "operation_id": self.operation, "prompt": "未交付的合成请求"}
        self.assertEqual(self.wire(SEND_ROUTE, request, cookie=cookie, proof=boot["send_csrf"]).status, 403)
        self.assertIsNone(self.mailbox.desktop_exchange(self.desktop_ref, "poll", {"scope": self.scope}))

    def _unread(self):
        cookie, boot = self.paired_and_allowed()
        packet = {"thread_id": self.thread, "operation_id": self.operation, "prompt": "真实路径上的合成原文。"}
        self.assertEqual(self.wire(SEND_ROUTE, packet, cookie=cookie, proof=boot["send_csrf"]).status, 200)
        self.assertEqual(self.mailbox.desktop_exchange(self.desktop_ref, "poll", {"scope": self.scope})["operation_id"],
                         self.operation)
        desk = {"scope": self.scope, "operation_id": self.operation}
        self.assertEqual(self.mailbox.desktop_exchange(self.desktop_ref, "ready", desk)["state"], "ready")
        self.assertEqual(self.mailbox.desktop_exchange(self.desktop_ref, "publish", dict(desk, reply="合成回复"))["state"],
                         "accepted")
        return cookie

    def test_boot_does_not_return_a_pointer_if_paired_cookie_revoked_after_snapshot(self):
        cookie = self._unread()
        device, = self.sessions.devices()
        outer = self

        class Raced:
            def __getattr__(self, name):
                return getattr(outer.mailbox, name)

            def recoverable_reply(self, ref):
                hint = outer.mailbox.recoverable_reply(ref)
                outer.sessions.revoke(device)
                return hint

        self.roster[device] = (self.thread, self.generation, Raced(), self.phone_ref)
        response = self.wire(BOOTSTRAP_ROUTE, {}, cookie=cookie)
        self.assertEqual(response.status, 403)
        self.assertNotIn(self.operation.encode(), response.body)

    def test_boot_does_not_return_a_pointer_after_same_device_generation_changes(self):
        cookie = self._unread()
        device, = self.sessions.devices()
        outer = self

        class Raced:
            def __getattr__(self, name):
                return getattr(outer.mailbox, name)

            def recoverable_reply(self, ref):
                hint = outer.mailbox.recoverable_reply(ref)
                outer.roster[device] = (outer.thread, uuid4().hex, outer.mailbox, outer.phone_ref)
                return hint

        self.roster[device] = (self.thread, self.generation, Raced(), self.phone_ref)
        response = self.wire(BOOTSTRAP_ROUTE, {}, cookie=cookie)
        self.assertEqual(response.status, 403)
        self.assertNotIn(self.operation.encode(), response.body)

    def test_recovery_pointer_expires_and_is_never_visible_to_a_second_paired_device(self):
        cookie = self._unread()
        self.assertEqual(json.loads(self.wire(BOOTSTRAP_ROUTE, {}, cookie=cookie).body)["recoverable_reply"],
                         {"operation_id": self.operation, "can_continue": True})
        different_cookie = self.pair_browser()
        response = self.wire(BOOTSTRAP_ROUTE, {}, cookie=different_cookie)
        self.assertEqual(response.status, 403)
        self.assertNotIn(self.operation.encode(), response.body)
        self.now = 105
        response = self.wire(BOOTSTRAP_ROUTE, {}, cookie=cookie)
        self.assertNotIn("recoverable_reply", json.loads(response.body))

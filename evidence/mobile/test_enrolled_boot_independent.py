"""Independent exact BOOT lifecycle through real isolated mTLS HTTP.

All certificates, records and sockets belong to the existing synthetic test
fixture. The product serves the bytes; no replacement pairing/BOOT adapter.
"""
from contextlib import closing
import socket
import sqlite3
import unittest

from evidence.mobile.run_enrolled_pairing_provisional_wire import decode_complete
from mobile_enrolled_pairing import CONFIRM_ROUTE, ENROLLED_BOOTSTRAP_ROUTE, open_enrolled_pairing
from mobile_enrolled_phone_request import PhoneRequestAction as Action
from mobile_sessions import MobileSessionStore
import test_mobile_enrolled_conversation_scope as fixture


class EnrolledBootIndependent(fixture.EnrolledConversationKernel):
    def setUp(self):
        super().setUp()
        # The product accepts SO_REUSEADDR but rejects SO_REUSEPORT. No other
        # process owns this fresh loopback netns; keep the exact reviewed port
        # across separate native listener lifetimes despite TCP TIME_WAIT.
        self.listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.assertEqual(self.listener.getsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT), 0)

    def wire_scope(self, cookie, grant):
        raw = self.boot(cookie)
        result = decode_complete(raw)
        self.assertIsNotNone(result)
        self.assertEqual(result[:2], (200, {
            "state": "scope_ready", "thread_id": grant.thread, "expires_at": grant.expires,
        }))
        self.assertNotIn(b"set-cookie", result[2])
        for text in (
            self.selected["title"], self.other["title"], "Existing original text stays on the desktop.",
            self.owner.phone().device_id, cookie,
        ):
            self.assertNotIn(text.encode("ascii"), raw)
        return result

    def assert_no_content_endpoint(self, cookie):
        self.assertEqual(self.boot(cookie, body=b'{"thread_id":"' + self.other["id"].encode() + b'"}'), b"")
        for route in (Action.BOOTSTRAP.value, Action.SEND.value, Action.REPLY.value,
                      "/api/mobile/enrolled/chat/send", "/api/mobile/enrolled/chat/reply"):
            with self.subTest(route=route):
                self.assertEqual(self.boot(cookie, path=route), b"")
        self.assertEqual(self.assistant.history(self.selected["id"])[0]["text"],
                         "Existing original text stays on the desktop.")
        self.assertEqual(len(self.assistant.history(self.other["id"])), 0)
        self.assertIsNone(self.pairer.open_joined(confirmed=True))

    def test_exact_metadata_only_after_native_choice(self):
        self.assertEqual(ENROLLED_BOOTSTRAP_ROUTE, "/api/mobile/enrolled/chat/bootstrap")
        cookie, attempt = self.provisional()
        self.assertEqual(self.boot(cookie), b"")
        self.assertIsNone(self.owner.phone())
        self.assert_confirmed(self.wire(CONFIRM_ROUTE, attempt, Cookie=cookie), attempt)
        selected_phone = self.owner.phone()
        self.assertIsNotNone(selected_phone)
        self.assertEqual(self.boot(cookie), b"")
        self.assertEqual(self.durable_scope(), [])
        review = self.owner.review(selected_phone, self.selected["id"])
        self.assertEqual(review.title, self.selected["title"])
        self.assertEqual(self.boot(cookie), b"")
        self.assertIsNone(self.owner.grant(review, confirmed=False))
        active = self.owner.grant(review, confirmed=True, duration=37)
        self.assertIsNotNone(active)
        self.wire_scope(cookie, active)
        self.assert_no_content_endpoint(cookie)

    def test_exact_withdrawal_and_same_handset_new_pairing_do_not_inherit_choice(self):
        cookie, attempt = self.provisional()
        self.assert_confirmed(self.wire(CONFIRM_ROUTE, attempt, Cookie=cookie), attempt)
        old_owner = self.owner
        phone = old_owner.phone()
        shown = old_owner.review(phone, self.selected["id"])
        live = old_owner.grant(shown, confirmed=True)
        self.assertIsNotNone(live)
        self.wire_scope(cookie, live)
        pending_pre_withdrawal = old_owner.review(phone, self.selected["id"])
        self.assertIsNotNone(pending_pre_withdrawal)
        self.assertTrue(old_owner.revoke(live, confirmed=True))
        self.assertEqual(self.boot(cookie), b"")
        self.assertIsNone(old_owner.grant(shown, confirmed=True))
        self.assertIsNone(old_owner.grant(pending_pre_withdrawal, confirmed=True))
        self.assertFalse(old_owner.revoke(live, confirmed=True))
        # A fresh exact repeat of CONFIRM is a historical pairing receipt, not
        # another opportunity to obtain the previous choice.
        self.assert_confirmed(self.wire(CONFIRM_ROUTE, attempt, Cookie=cookie), attempt)
        self.assertEqual(self.boot(cookie), b"")
        self.assertEqual(self.durable_scope(), [])
        self.assertEqual(self.owner.phone(), phone)
        replacement = self.select(self.other["id"])
        self.wire_scope(cookie, replacement)
        self.assertFalse(old_owner.revoke(live, confirmed=True))
        self.wire_scope(cookie, replacement)

        # Start a separate native pairing lifetime at the same fixed origin;
        # keep actual same controlled certificates, pin, TLS profile, enrolled
        # verifiers and app DB, changing only the dedicated pairing store.
        old_pairing, old_sessions = self.pairer, self.sessions
        self.assertTrue(self.listener_handle.close())
        with closing(sqlite3.connect(old_sessions._path)) as retired:
            self.assertEqual(retired.execute("SELECT count(*) FROM mobile_enrolled_chat_scope").fetchone(), (0,))
            self.assertEqual(retired.execute("SELECT count(*) FROM mobile_device").fetchone(), (0,))
        self.assertIsNone(old_owner.phone())
        raw = self.enterContext(socket.socket(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP))
        raw.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        raw.bind(("127.0.0.1", self.port))
        raw.listen(3)
        self.listener = raw
        self.sessions = MobileSessionStore(old_sessions._path.with_name("same-phone-repair.sqlite"),
                                           self.pin.workspace, now=lambda: self.wall[0])
        self.pairer = open_enrolled_pairing(
            enabled=True, confirmed=True, endpoint=self.endpoint, phone_verifier=self.phone_verifier,
            phone_listener=self.phone, desktop_verifier=self.desktop_verifier, sessions=self.sessions)
        self.assertIsNotNone(self.pairer)
        self.assertIs(self.pairer._phone, old_pairing._phone)
        self.assertEqual(self.pairer._commitment, old_pairing._commitment)
        self.addCleanup(self.pairer.close)
        self.start()
        self.owner = self.open_scope()
        self.assertIsNotNone(self.owner)
        self.addCleanup(self.owner.close)
        fresh_cookie, fresh_attempt = self.provisional()
        self.assertNotEqual(fresh_cookie, cookie)
        self.assertNotEqual(fresh_attempt, attempt)
        self.assertEqual(self.wire(CONFIRM_ROUTE, attempt, Cookie=cookie), b"")
        self.assert_confirmed(self.wire(CONFIRM_ROUTE, fresh_attempt, Cookie=fresh_cookie), fresh_attempt)
        self.assertNotEqual(self.owner.phone(), phone)
        self.assertIsNone(self.owner.review(phone, self.selected["id"]))
        self.assertIsNone(self.owner.grant(shown, confirmed=True))
        self.assertEqual(self.boot(cookie), b"")
        self.assertEqual(self.boot(fresh_cookie), b"")
        self.assertEqual(self.durable_scope(), [])
        new_choice = self.select(self.selected["id"])
        self.wire_scope(fresh_cookie, new_choice)
        self.assertEqual(self.boot(cookie), b"")
        self.assert_no_content_endpoint(fresh_cookie)


def load_tests(loader, _, __):
    names = ("test_exact_metadata_only_after_native_choice",
             "test_exact_withdrawal_and_same_handset_new_pairing_do_not_inherit_choice")
    return unittest.TestSuite(EnrolledBootIndependent(name) for name in names)


if __name__ == "__main__":
    unittest.main()

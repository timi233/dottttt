"""Synthetic disk, real paired session scopes and owner generation behavior."""
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import secrets
import sqlite3
import unittest

from mobile_grants import MobileGrantStore
from mobile_model_live_consent import MobileModelLiveConsent, MODEL_CONSENT_TTL_S
from mobile_readonly_protocol import TrustedMobileEndpoint
from mobile_sessions import IDLE_SESSION_TTL_S, MobileSessionStore


THREAD, OTHER = "a" * 32, "b" * 32
KEY = bytes(range(32))


class MobileModelLiveConsentTests(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(TemporaryDirectory())
        self.db = Path(tmp) / "synthetic.sqlite"
        self.now = 1700000000
        self.endpoint = TrustedMobileEndpoint("https://127.0.0.1:4443")
        self.sessions = self.store()
        self.grants = MobileGrantStore(self.sessions)

    def store(self, **kwargs):
        return MobileSessionStore(self.db, "model-live-consent-fixture", now=lambda: self.now, **kwargs)

    def guard(self, *, enabled=True, grants=None, binding_key=KEY):
        return MobileModelLiveConsent(grants or self.grants, endpoint=self.endpoint,
                                      binding_key=binding_key, enabled=enabled)

    def pair(self, threads=frozenset({THREAD}), *, sessions=None):
        store = sessions or self.sessions
        claim = store.claim_invite(store.new_invite())
        self.assertIsNotNone(claim)
        self.assertTrue(store.approve_pair(store.pending_pair().pair_id, claim.comparison_code))
        device = store.redeem_claim(claim.claim_secret)
        self.assertIsNotNone(device)
        self.assertTrue(self.grants.replace(device.device_id, thread_ids=threads))
        return device

    def _submit(self, guard, device, receipt, **overrides):
        values = dict(received_on=self.endpoint, origin=self.endpoint.origin,
                      session_secret=device.session_secret, csrf_secret=device.csrf_secret,
                      thread_id=THREAD, consent_reference=receipt.reference)
        return guard.submission(**(values | overrides))

    def admit(self, guard, device, receipt, **overrides):
        with self._submit(guard, device, receipt, **overrides) as authority:
            return authority

    def test_disabled_is_inert_and_never_creates_consent_schema(self):
        guard = self.guard(enabled=False)
        device = self.pair()
        self.assertIsNone(guard.grant_send(device.device_id, THREAD, confirmed=True))
        with guard.submission(received_on=self.endpoint, origin=self.endpoint.origin,
                              session_secret=device.session_secret, csrf_secret=device.csrf_secret,
                              thread_id=THREAD, consent_reference="a" * 64) as result:
            self.assertIsNone(result)
        with closing(sqlite3.connect(self.db)) as db:
            self.assertIsNone(db.execute("SELECT name FROM sqlite_master "
                "WHERE name='mobile_model_send_consent'").fetchone())

    def test_exact_listener_origin_csrf_thread_and_independent_owner_grant(self):
        guard = self.guard()
        device = self.pair()
        self.assertIsNone(guard.grant_send(device.device_id, THREAD))
        self.assertIsNone(guard.grant_send(device.device_id, OTHER, confirmed=True))
        self.assertIsNone(guard.grant_send("0" * 32, THREAD, confirmed=True))
        receipt = guard.grant_send(device.device_id, THREAD, confirmed=True)
        self.assertIsNotNone(receipt)
        self.assertEqual(receipt.expires_at, self.now + MODEL_CONSENT_TTL_S)
        for arguments in (
            {"received_on": TrustedMobileEndpoint(self.endpoint.origin)},
            {"origin": "https://127.0.0.1:4444"}, {"origin": None},
            {"origin": (self.endpoint.origin, self.endpoint.origin)},
            {"csrf_secret": "a" * 43}, {"csrf_secret": None},
            {"session_secret": "b" * 43}, {"thread_id": OTHER}, {"consent_reference": "f" * 64},
        ):
            self.assertIsNone(self.admit(guard, device, receipt, **arguments))
        authority = self.admit(guard, device, receipt)
        self.assertEqual(guard.probe(authority), authority.origin_binding)
        self.assertEqual(len(authority.origin_binding), 32)
        self.assertNotEqual(authority.origin_binding.hex(), receipt.reference)
        self.assertNotIn(receipt.reference, repr(receipt))
        self.assertNotIn(authority.origin_binding.hex(), repr(authority))
        with closing(sqlite3.connect(self.db)) as db:
            row, = db.execute("SELECT * FROM mobile_model_send_consent").fetchall()
            self.assertEqual(row[1:], (device.device_id, THREAD, receipt.expires_at))
            self.assertNotIn(receipt.reference, repr(row))
            self.assertNotIn(device.session_secret, repr(row))
            self.assertNotIn(device.csrf_secret, repr(row))

    def test_copied_receipt_cannot_cross_session_or_thread(self):
        guard = self.guard()
        a, b = self.pair(frozenset({THREAD, OTHER})), self.pair()
        a_receipt = guard.grant_send(a.device_id, THREAD, confirmed=True)
        other_receipt = guard.grant_send(a.device_id, OTHER, confirmed=True)
        b_receipt = guard.grant_send(b.device_id, THREAD, confirmed=True)
        self.assertIsNone(self.admit(guard, b, a_receipt))
        self.assertIsNone(self.admit(guard, a, b_receipt))
        self.assertIsNone(self.admit(guard, a, other_receipt))
        self.assertIsNone(self.admit(guard, a, a_receipt, thread_id=OTHER))
        self.assertIsNotNone(self.admit(guard, a, other_receipt, thread_id=OTHER))
        self.assertIsNotNone(self.admit(guard, b, b_receipt))

    def test_revocation_and_identical_scope_replace_do_not_revive_generation(self):
        guard = self.guard()
        device = self.pair(frozenset({THREAD, OTHER}))
        a = guard.grant_send(device.device_id, THREAD, confirmed=True)
        other = guard.grant_send(device.device_id, OTHER, confirmed=True)
        authority = self.admit(guard, device, a)
        self.assertTrue(guard.revoke_send(device.device_id, THREAD))
        self.assertEqual(self.grants.resolve("model-live-consent-fixture", device.device_id).thread_ids,
                         frozenset({THREAD, OTHER}))
        self.assertIsNotNone(self.admit(guard, device, other, thread_id=OTHER))
        b = guard.grant_send(device.device_id, THREAD, confirmed=True)
        self.assertNotEqual(a.reference, b.reference)
        self.assertEqual(a.expires_at, b.expires_at)
        self.assertIsNone(guard.probe(authority))
        self.assertIsNone(self.admit(guard, device, a))
        second = self.admit(guard, device, b)
        # Even a replace with an identical thread list clears derived consent.
        self.assertTrue(self.grants.replace(device.device_id, thread_ids=frozenset({THREAD, OTHER})))
        self.assertIsNone(guard.probe(second))
        c = guard.grant_send(device.device_id, THREAD, confirmed=True)
        self.assertNotIn(c.reference, (a.reference, b.reference))
        self.assertIsNone(self.admit(guard, device, b))
        self.assertNotEqual(second.origin_binding, self.admit(guard, device, c).origin_binding)

    def test_reopened_connection_and_reused_device_id_require_new_session_and_consent(self):
        store = self.store(entropy=lambda n: b"Z" * 16 if n == 16 else secrets.token_bytes(n))
        guard = self.guard()
        first = self.pair(sessions=store)
        receipt = guard.grant_send(first.device_id, THREAD, confirmed=True)
        authority = self.admit(guard, first, receipt)
        other_guard = self.guard(grants=MobileGrantStore(self.store()))
        # Only a fresh browser admission can create a live in-process lease.
        self.assertIsNone(other_guard.probe(authority))
        self.assertEqual(self.admit(other_guard, first, receipt).origin_binding, authority.origin_binding)
        self.assertIsNone(self.admit(self.guard(binding_key=b"X" * 32), first, receipt))
        self.assertTrue(store.revoke(first.device_id))
        second = self.pair(sessions=store)
        self.assertEqual(first.device_id, second.device_id)
        self.assertNotEqual(first.session_secret, second.session_secret)
        renewed = other_guard.grant_send(second.device_id, THREAD, confirmed=True)
        self.assertIsNone(guard.probe(authority))
        self.assertIsNone(self.admit(other_guard, second, receipt))
        self.assertIsNone(self.admit(other_guard, first, renewed))
        self.assertIsNotNone(self.admit(other_guard, second, renewed))

    def test_exact_expiry_rollback_and_probes_do_not_renew_idle(self):
        guard = self.guard()
        device = self.pair()
        receipt = guard.grant_send(device.device_id, THREAD, confirmed=True)
        authority = self.admit(guard, device, receipt)
        with closing(sqlite3.connect(self.db)) as db:
            start, = db.execute("SELECT idle_expires_at FROM mobile_device").fetchone()
        self.assertEqual(start, self.now + IDLE_SESSION_TTL_S)
        self.now += 1
        self.assertIsNotNone(guard.probe(authority))
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT idle_expires_at FROM mobile_device").fetchone(), (start,))
        self.now -= 1
        self.assertIsNone(guard.probe(authority))
        self.assertIsNone(self.admit(guard, device, receipt))
        self.now = receipt.expires_at
        self.assertIsNone(guard.probe(authority))
        self.assertIsNone(self.admit(guard, device, receipt))

    def test_short_authorization_serializes_other_connection_revoke(self):
        guard = self.guard()
        second_connection = self.guard(grants=MobileGrantStore(self.store()))
        device = self.pair()
        receipt = guard.grant_send(device.device_id, THREAD, confirmed=True)
        authority = self.admit(guard, device, receipt)
        begin_revoke = Event()
        def revoke():
            begin_revoke.set()
            return second_connection.revoke_send(device.device_id, THREAD)
        with ThreadPoolExecutor(max_workers=1) as pool:
            with guard.revalidate(authority) as current:
                self.assertIs(current, authority)
                future = pool.submit(revoke)
                self.assertTrue(begin_revoke.wait(2))
                with self.assertRaises(FutureTimeout):
                    future.result(timeout=.05)
            self.assertTrue(future.result(timeout=3))
        self.assertIsNone(guard.probe(authority))
        self.assertIsNone(self.admit(guard, device, receipt))


if __name__ == "__main__":
    unittest.main()

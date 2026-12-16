"""Deterministic SQLite tests; no network, external account, or product DB."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import itertools
from pathlib import Path
import sqlite3
from contextlib import closing
import tempfile
from threading import Barrier, Lock
import unittest

from mobile_sessions import (ABSOLUTE_SESSION_TTL_S, IDLE_SESSION_TTL_S, INVITE_TTL_S,
                             MAX_DEVICES, MobileSessionStore, SessionContext)


class MobileSessionsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "synthetic.sqlite"
        self.time = 1000
        numbers = itertools.count(1)
        lock = Lock()

        def entropy(size):
            with lock:
                seed = str(next(numbers)).encode()
            return sha256(seed).digest()[:size]

        self.entropy = entropy
        self.store = self.reopen()

    def reopen(self, scope="opaque_local_test"):
        return MobileSessionStore(self.path, scope, now=lambda: self.time, entropy=self.entropy)

    def pending(self):
        invite = self.store.new_invite()
        claim = self.store.claim_invite(invite)
        desktop = self.store.pending_pair()
        self.assertEqual(desktop.comparison_code, claim.comparison_code)
        return invite, claim, desktop

    def pair(self):
        _, claim, desktop = self.pending()
        self.assertTrue(self.store.approve_pair(desktop.pair_id, desktop.comparison_code))
        return self.store.redeem_claim(claim.claim_secret)

    def test_handoff_snapshot_does_not_refresh_and_busy_database_fails_closed(self):
        from time import monotonic

        paired = self.pair()
        self.assertTrue(self.store.device_snapshot_is_live(paired.device_id))
        self.time += 10
        self.assertTrue(self.store.device_snapshot_is_live(paired.device_id))
        with closing(sqlite3.connect(self.path, isolation_level=None)) as db:
            self.assertEqual(db.execute("SELECT last_time FROM mobile_meta").fetchone(), (1000,))
            db.execute("BEGIN EXCLUSIVE")
            before = monotonic()
            self.assertFalse(self.store.device_snapshot_is_live(paired.device_id))
            self.assertLess(monotonic() - before, 1)
        self.assertTrue(self.store.device_snapshot_is_live(paired.device_id))
        self.time = 1000 + IDLE_SESSION_TTL_S
        self.assertFalse(self.store.device_snapshot_is_live(paired.device_id))
        self.assertTrue(self.store.revoke(paired.device_id))
        self.assertFalse(self.store.device_snapshot_is_live(paired.device_id))

    def test_pair_is_an_owner_approved_atomic_exchange(self):
        invite, claim, desktop = self.pending()
        self.assertIsNone(self.store.claim_invite(invite))
        self.assertIsNone(self.store.redeem_claim(claim.claim_secret))
        self.assertFalse(self.store.approve_pair("0" * 32, desktop.comparison_code))
        wrong = "000001" if desktop.comparison_code == "000000" else "000000"
        self.assertFalse(self.store.approve_pair(desktop.pair_id, wrong))
        self.assertTrue(self.store.approve_pair(desktop.pair_id, desktop.comparison_code))
        self.assertFalse(self.store.approve_pair(desktop.pair_id, desktop.comparison_code))
        self.assertIsNone(self.store.redeem_claim(invite))
        session = self.store.redeem_claim(claim.claim_secret)
        self.assertIsNotNone(session)
        self.assertNotIn(session.session_secret, repr(session))
        self.assertIsNone(self.store.redeem_claim(claim.claim_secret))
        self.assertIsNone(self.store.pending_pair())
        self.assertEqual(self.store.devices(), (session.device_id,))
        self.assertEqual(self.store.authorize_read(session.session_secret),
                         SessionContext(session.device_id, "opaque_local_test"))

    def test_reject_and_rotation_cancel_pending_and_approved_claims(self):
        a, claim, desktop = self.pending()
        self.assertFalse(self.store.reject_pair("f" * 32))
        self.assertTrue(self.store.approve_pair(desktop.pair_id, desktop.comparison_code))
        self.assertTrue(self.store.reject_pair(desktop.pair_id))
        self.assertIsNone(self.store.redeem_claim(claim.claim_secret))
        self.assertIsNone(self.store.claim_invite(a))
        old = self.store.new_invite()
        new = self.store.new_invite()
        self.assertIsNone(self.store.claim_invite(old))
        self.assertIsNotNone(self.store.claim_invite(new))

    def test_expiry_at_exact_invite_and_session_idle_boundaries(self):
        invite = self.store.new_invite()
        self.time += INVITE_TTL_S
        self.assertIsNone(self.store.claim_invite(invite))
        _, claim, desktop = self.pending()
        self.time += INVITE_TTL_S - 1
        self.assertTrue(self.store.approve_pair(desktop.pair_id, desktop.comparison_code))
        self.time += 1
        self.assertIsNone(self.store.redeem_claim(claim.claim_secret))
        idle = self.pair()
        self.time += IDLE_SESSION_TTL_S
        self.assertIsNone(self.store.authorize_read(idle.session_secret))
        self.assertEqual(self.store.devices(), ())

    def test_absolute_expiry_even_with_activity_and_clock_rollback_fails_closed(self):
        pair = self.pair()
        beginning = self.time
        while self.time + IDLE_SESSION_TTL_S - 1 < beginning + ABSOLUTE_SESSION_TTL_S:
            self.time += IDLE_SESSION_TTL_S - 1
            self.assertIsNotNone(self.store.authorize_read(pair.session_secret))
        self.time = beginning + ABSOLUTE_SESSION_TTL_S
        self.assertIsNone(self.store.authorize_read(pair.session_secret))
        self.time -= 1
        self.assertIsNone(self.store.authorize_read(pair.session_secret))
        self.assertIsNone(self.store.new_invite())
        self.assertTrue(self.store.revoke(pair.device_id))

    def test_csrf_bound_to_session_and_secrets_are_not_persisted_as_plaintext(self):
        a = self.pair()
        invite, claim, desktop = self.pending()
        b = self.reopen()
        self.assertEqual(b.pending_pair(), desktop)
        self.assertTrue(b.approve_pair(desktop.pair_id, desktop.comparison_code))
        b = b.redeem_claim(claim.claim_secret)
        self.assertIsNone(self.store.authorize_write(a.session_secret, b.csrf_secret))
        self.assertIsNone(self.store.authorize_write(a.session_secret, a.session_secret))
        self.assertIsNotNone(self.store.authorize_write(a.session_secret, a.csrf_secret))
        with closing(sqlite3.connect(self.path)) as db:
            rows = db.execute("SELECT session_digest, csrf_digest FROM mobile_device").fetchall()
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(isinstance(v, bytes) and len(v) == 32 for row in rows for v in row))
        disk = self.path.read_bytes()
        for secret in (a.session_secret, a.csrf_secret, b.session_secret, b.csrf_secret,
                       invite, claim.claim_secret):
            self.assertNotIn(secret.encode(), disk)

    def test_workspace_and_revocation_persist_across_instances(self):
        a = self.pair()
        b = self.pair()
        second = self.reopen()
        self.assertIsNotNone(second.authorize_read(a.session_secret))
        with self.assertRaisesRegex(ValueError, "different workspace"):
            self.reopen("different_fixture")
        self.assertTrue(second.revoke(a.device_id))
        self.assertFalse(second.revoke(a.device_id))
        self.assertIsNone(self.reopen().authorize_read(a.session_secret))
        self.assertIsNotNone(self.reopen().authorize_read(b.session_secret))
        invite, claim, desktop = self.pending()
        self.assertTrue(self.store.approve_pair(desktop.pair_id, desktop.comparison_code))
        self.assertEqual(second.revoke_all(), 1)
        self.assertIsNone(self.reopen().authorize_read(b.session_secret))
        self.assertIsNone(self.reopen().claim_invite(invite))
        self.assertIsNone(self.reopen().redeem_claim(claim.claim_secret))

    def test_competing_claim_and_redemption_each_have_exactly_one_winner(self):
        def simultaneous(action):
            barrier = Barrier(2, timeout=3)

            def attempt():
                store = self.reopen()
                barrier.wait()
                return action(store)

            with ThreadPoolExecutor(max_workers=2) as pool:
                return [future.result(timeout=6)
                        for future in [pool.submit(attempt), pool.submit(attempt)] if future]

        invite = self.store.new_invite()
        claims = simultaneous(lambda store: store.claim_invite(invite))
        claim, = [item for item in claims if item is not None]
        desktop = self.store.pending_pair()
        self.assertTrue(self.store.approve_pair(desktop.pair_id, desktop.comparison_code))
        sessions = simultaneous(lambda store: store.redeem_claim(claim.claim_secret))
        session, = [item for item in sessions if item is not None]
        self.assertEqual(self.store.devices(), (session.device_id,))

    def test_device_capacity_has_no_implicit_eviction(self):
        devices = {self.pair().device_id for _ in range(MAX_DEVICES)}
        self.assertEqual(set(self.store.devices()), devices)
        _, claim, desktop = self.pending()
        self.assertTrue(self.store.approve_pair(desktop.pair_id, desktop.comparison_code))
        self.assertIsNone(self.store.redeem_claim(claim.claim_secret))
        self.assertEqual(set(self.store.devices()), devices)
        removed = next(iter(devices))
        self.assertTrue(self.store.revoke(removed))
        self.assertIsNotNone(self.store.redeem_claim(claim.claim_secret))
        self.assertNotIn(removed, self.store.devices())


if __name__ == "__main__":
    unittest.main()

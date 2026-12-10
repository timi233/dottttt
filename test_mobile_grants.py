from contextlib import closing
import json
from pathlib import Path
import secrets
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from mobile_gateway_core import MobileStatusBackend, dispatch_mobile_status
from mobile_grants import MobileGrantStore
from mobile_sessions import IDLE_SESSION_TTL_S, MobileSessionStore

A, B = "a"*32, "b"*32


class GrantTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "synthetic.sqlite"
        self.now = 1700000000
        self.sessions = self.store()
        self.grants = MobileGrantStore(self.sessions)

    def store(self, **kwargs):
        return MobileSessionStore(self.path, "fixture", now=lambda: self.now, **kwargs)

    def pair(self, sessions=None):
        s = sessions or self.sessions
        claim = s.claim_invite(s.new_invite())
        self.assertTrue(s.approve_pair(s.pending_pair().pair_id, claim.comparison_code))
        return s.redeem_claim(claim.claim_secret)

    def test_new_device_is_exact_and_persisted(self):
        p, other = self.pair(), self.pair()
        self.assertEqual(self.grants.resolve("fixture", p.device_id).task_ids, frozenset())
        self.assertIsNone(self.grants.resolve("different", p.device_id))
        self.assertFalse(self.grants.replace(p.device_id, task_ids=frozenset({"*"})))
        self.assertTrue(self.grants.replace(p.device_id, task_ids=frozenset({A})))
        g = MobileGrantStore(self.store())
        self.assertEqual(g.resolve("fixture", p.device_id).task_ids, frozenset({A}))
        self.assertEqual(g.resolve("fixture", other.device_id).task_ids, frozenset())

    def test_failed_replace_preserves_previous_grants(self):
        p = self.pair()
        self.grants.replace(p.device_id, task_ids=frozenset({A}))
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("CREATE TRIGGER fixture_abort BEFORE INSERT ON mobile_object_grant "
                       "BEGIN SELECT RAISE(ABORT,'fixture'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.grants.replace(p.device_id, task_ids=frozenset({B}))
        self.assertEqual(self.grants.resolve("fixture", p.device_id).task_ids, frozenset({A}))

    def test_revoke_cannot_restore_grants_even_if_device_id_reused(self):
        s = self.store(entropy=lambda n: b"Z"*16 if n == 16 else secrets.token_bytes(n))
        p = self.pair(s)
        self.grants.replace(p.device_id, task_ids=frozenset({A}))
        self.assertTrue(s.revoke(p.device_id))
        replacement = self.pair(s)
        self.assertEqual(replacement.device_id, p.device_id)
        self.assertIsNone(s.authorize_read(p.session_secret))
        self.assertEqual(self.grants.resolve("fixture", replacement.device_id).task_ids, frozenset())

    def test_expiry_and_clock_rollback_fail_closed(self):
        p = self.pair()
        self.grants.replace(p.device_id, task_ids=frozenset({A}))
        self.now -= 1
        self.assertIsNone(self.grants.resolve("fixture", p.device_id))
        self.assertTrue(self.grants.revoke(p.device_id))
        self.now += IDLE_SESSION_TTL_S + 1
        self.assertIsNone(self.grants.resolve("fixture", p.device_id))

    def test_declared_grant_honored_by_actual_status_core(self):
        p, other = self.pair(), self.pair()
        called = []
        def read(scope, uid):
            called.append((scope, uid))
            return {"batch_id": uid, "state": "complete", "instruction": "synthetic private"}
        backend = MobileStatusBackend(lambda *_:{}, lambda *_:{}, read, lambda *_:{})
        def get(pair, uid):
            return dispatch_mobile_status(self.sessions, self.grants.resolve, backend, "GET",
                                          "/api/tasks/"+uid, session_secret=pair.session_secret,
                                          origin_acceptable=True)
        self.grants.replace(p.device_id, task_ids=frozenset({A}))
        self.assertIsNone(get(other, A))
        self.assertIsNone(get(p, B))
        self.assertEqual(called, [])
        self.assertEqual(json.loads(get(p,A).body), {"batch_id": A, "state": "complete"})
        self.assertTrue(self.grants.revoke(p.device_id))
        self.assertIsNone(get(p,A))
        self.assertEqual(called, [("fixture", A)])

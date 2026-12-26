from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from mobile_grants import MobileGrantStore
from mobile_pairing_owner import OwnerMobilePairing
from mobile_sessions import INVITE_TTL_S, MobileSessionStore


class OwnerMobilePairingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "mobile.sqlite"
        self.now = 1000
        self.ready = False
        self.sessions = MobileSessionStore(self.db, "synthetic", now=lambda: self.now)
        self.grants = MobileGrantStore(self.sessions)
        self.panel = OwnerMobilePairing(self.sessions, private_transport_ready=lambda: self.ready)

    def _begin(self):
        self.ready = True
        invitation = self.panel.new_invitation(confirmed=True)
        self.assertIsNotNone(invitation)
        self.assertNotIn(invitation.secret, repr(invitation))
        self.assertEqual(invitation.valid_for_seconds, INVITE_TTL_S)
        claim = self.sessions.claim_invite(invitation.secret)
        comparison = self.panel.snapshot().comparison
        self.assertEqual(comparison.code, claim.comparison_code)
        self.assertNotIn(invitation.secret, repr(self.panel.snapshot()))
        self.assertNotIn(claim.claim_secret, repr(comparison))
        return claim, comparison

    def _pair(self):
        claim, comparison = self._begin()
        self.assertTrue(self.panel.approve(comparison, claim.comparison_code))
        secrets = self.sessions.redeem_claim(claim.claim_secret)
        self.assertIsNotNone(secrets)
        record = next(p for p in self.panel.snapshot().phones if p.device_id == secrets.device_id)
        return secrets, record

    def test_disabled_by_default_even_with_a_session_store(self):
        for panel in (OwnerMobilePairing(), OwnerMobilePairing(self.sessions), self.panel):
            with self.subTest(panel=panel):
                self.assertIn("未连接", panel.snapshot().status_text)
                self.assertIsNone(panel.new_invitation(confirmed=True))
                self.assertIsNone(panel.snapshot().comparison)
        self.ready = "true"
        self.assertIsNone(self.panel.new_invitation(confirmed=True))

    def test_enter_phone_code_and_only_show_paired_after_exchange(self):
        self.ready = True
        self.assertIsNone(self.panel.new_invitation())
        claim, comparison = self._begin()
        self.assertEqual(self.panel.snapshot().state, "comparison")
        self.assertNotIn("code=", repr(comparison))
        wrong_code = "000000" if claim.comparison_code != "000000" else "000001"
        self.assertFalse(self.panel.approve(comparison, wrong_code))
        self.assertIsNone(self.sessions.redeem_claim(claim.claim_secret))
        self.assertTrue(self.panel.approve(comparison, claim.comparison_code))
        self.assertFalse(self.panel.snapshot().phones)
        self.assertIsNotNone(self.sessions.redeem_claim(claim.claim_secret))
        view = self.panel.snapshot()
        self.assertEqual(view.state, "paired")
        self.assertIn("不代表当前在线", view.status_text)
        self.assertEqual(len(view.phones), 1)

    def test_replaced_expired_and_disconnected_claims_never_approve(self):
        first, first_view = self._begin()
        next_claim, next_view = self._begin()
        self.assertFalse(self.panel.approve(first_view, next_claim.comparison_code))
        self.assertFalse(self.panel.reject(first_view))
        self.assertEqual(self.panel.snapshot().comparison, next_view)
        self.assertIsNone(self.sessions.redeem_claim(first.claim_secret))
        self.ready = False
        self.assertFalse(self.panel.approve(next_view, next_claim.comparison_code))
        self.assertIsNone(self.panel.snapshot().comparison)
        self.ready = True
        self.now += INVITE_TTL_S
        self.assertFalse(self.panel.approve(next_view, next_claim.comparison_code))
        self.assertIsNone(self.sessions.redeem_claim(next_claim.claim_secret))

    def test_awaiting_exchange_excludes_secrets_and_requires_current_live_approval(self):
        first, comparison = self._begin()
        self.assertTrue(self.panel.approve(comparison, first.comparison_code))
        view = self.panel.snapshot()
        self.assertEqual(view.state, "awaiting_exchange")
        self.assertIsNone(view.comparison)
        self.assertIsNone(self.sessions.pending_pair())
        self.assertEqual(set(vars(view.awaiting_exchange)), {"pair_id"})
        self.assertFalse(self.panel.withdraw_approval(view.awaiting_exchange))
        self.assertFalse(self.panel.withdraw_approval(comparison, confirmed=True))
        self.ready = False
        self.assertIsNone(self.panel.snapshot().awaiting_exchange)
        self.assertFalse(self.panel.withdraw_approval(view.awaiting_exchange, confirmed=True))
        self.ready = True
        self.assertIsNotNone(self.sessions.redeem_claim(first.claim_secret))
        self.assertFalse(self.panel.withdraw_approval(view.awaiting_exchange, confirmed=True))
        second, comparison = self._begin()
        self.assertTrue(self.panel.approve(comparison, second.comparison_code))
        fresh = self.panel.snapshot().awaiting_exchange
        self.assertFalse(self.panel.withdraw_approval(view.awaiting_exchange, confirmed=True))
        self.assertEqual(self.panel.snapshot().awaiting_exchange, fresh)
        self.now += INVITE_TTL_S
        self.assertFalse(self.panel.withdraw_approval(fresh, confirmed=True))
        self.assertIsNone(self.panel.snapshot().awaiting_exchange)
        self.assertIsNone(self.sessions.redeem_claim(second.claim_secret))
        self.assertEqual(len(self.panel.snapshot().phones), 1)

    def test_reject_is_explicit_and_makes_claim_unusable(self):
        claim, comparison = self._begin()
        self.assertTrue(self.panel.reject(comparison))
        self.assertFalse(self.panel.reject(comparison))
        self.assertIsNone(self.panel.snapshot().comparison)
        self.assertIsNone(self.sessions.redeem_claim(claim.claim_secret))

    def test_revoke_one_works_offline_persists_and_leaves_other_device(self):
        first, first_row = self._pair()
        second, second_row = self._pair()
        task = frozenset({"1" * 32})
        self.assertTrue(self.grants.replace(first.device_id, task_ids=task))
        self.assertTrue(self.grants.replace(second.device_id, task_ids=task))
        self.ready = False
        self.assertEqual(self.panel.snapshot().state, "unavailable")
        self.assertFalse(self.panel.revoke(first_row))
        self.assertIsNotNone(self.sessions.authorize_read(first.session_secret))
        self.assertTrue(self.panel.revoke(first_row, confirmed=True))
        reopened = MobileSessionStore(self.db, "synthetic", now=lambda: self.now)
        self.assertIsNone(reopened.authorize_read(first.session_secret))
        self.assertIsNone(MobileGrantStore(reopened).resolve("synthetic", first.device_id))
        self.assertIsNotNone(reopened.authorize_read(second.session_secret))
        self.assertEqual(self.grants.resolve("synthetic", second.device_id).task_ids, task)
        self.assertEqual(self.panel.snapshot().phones, (second_row,))

    def test_disconnect_all_requires_explicit_confirmation_and_cancels_invites(self):
        token, _ = self._pair()
        outstanding, comparison = self._begin()
        self.assertIsNone(self.panel.revoke_all())
        self.assertIsNotNone(self.sessions.authorize_read(token.session_secret))
        self.assertEqual(self.panel.revoke_all(confirmed=True), 1)
        self.assertIsNone(self.sessions.authorize_read(token.session_secret))
        self.assertFalse(self.panel.approve(comparison, outstanding.comparison_code))
        self.assertIsNone(self.sessions.redeem_claim(outstanding.claim_secret))

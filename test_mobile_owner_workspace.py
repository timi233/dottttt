"""On-disk owner composition proof without browser, app bootstrap, or listener."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import fields
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import patch

from assistant_store import AssistantStore
from mobile_owner_workspace import open_mobile_owner_workspace
from mobile_sessions import MobileSessionStore
from server import Workbench


class MobileOwnerWorkspaceTests(TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.db = self.directory / "owner.sqlite"
        self.assistant = AssistantStore(self.db)
        self.addCleanup(self.assistant.close)
        self.workbench = Workbench(self.db)
        self.addCleanup(self.workbench.close)
        self.ready = True
        self.verify_calls = []

    def open(self, **options):
        arguments = dict(enabled=True, assistant=self.assistant, workbench=self.workbench,
                         private_transport_ready=lambda: self.ready,
                         # Windows fixture uses only this random temp workspace;
                         # this injected callback is not a real Windows ACL audit.
                         verify_private_directory=lambda d: self.verify_calls.append(d) or True)
        arguments.update(options)
        handle = open_mobile_owner_workspace(**arguments)
        if handle is not None:
            self.addCleanup(handle.stop)
        return handle

    def pair(self, workspace):
        invite = workspace.pairing.new_invitation(confirmed=True)
        self.assertIsNotNone(invite)
        self.assertIsNone(workspace.transport.claim(invite.secret))
        claim = workspace.transport.claim(invite.secret, origin_acceptable=True)
        self.assertIsNotNone(claim)
        self.assertIsNone(workspace.transport.redeem(claim.claim_secret, origin_acceptable=True))
        request = workspace.pairing.snapshot().comparison
        self.assertTrue(workspace.pairing.approve(request, claim.comparison_code))
        result = workspace.transport.redeem(claim.claim_secret, origin_acceptable=True)
        self.assertIsNotNone(result)
        self.assertEqual(tuple(f.name for f in fields(result)), ("session_secret", "absolute_expires_at"))
        self.assertIsNone(workspace.transport.redeem(claim.claim_secret, origin_acceptable=True))
        return result, workspace.pairing.snapshot().phones

    def test_default_neither_creates_schema_files_nor_checks_unsafe_inputs(self):
        original = sorted(self.directory.iterdir())
        def never_call():
            self.fail("disabled helper called trusted readiness")
        self.assertIsNone(open_mobile_owner_workspace(assistant=object(), workbench=object(),
                                                        private_transport_ready=never_call))
        self.assertEqual(original, sorted(self.directory.iterdir()))
        with self.assistant._tx():
            names = tuple(r[0] for r in self.assistant._db.execute(
                "SELECT name FROM sqlite_master WHERE name LIKE 'mobile_%'"))
        self.assertEqual(names, ())

    def test_wrong_workspace_and_stopped_transport_create_no_mobile_store(self):
        different = AssistantStore(self.directory / "other.sqlite")
        self.addCleanup(different.close)
        with self.assertRaisesRegex(ValueError, "same workspace"):
            self.open(assistant=different)
        self.ready = False
        with self.assertRaisesRegex(ValueError, "not ready"):
            self.open()
        self.assertFalse(list(self.directory.glob(".dot-mobile-*")))

    def test_trusted_owner_paired_devices_only_get_their_exact_projected_status(self):
        first = self.assistant.new_thread("synthetic first secret")["id"]
        second = self.assistant.new_thread("synthetic second secret")["id"]
        handle = self.open()
        self.assertEqual(tuple(f.name for f in fields(handle.transport)), ("claim", "redeem", "status"))
        with self.assertRaisesRegex(ValueError, "already active"):
            self.open()
        a, phones = self.pair(handle)
        a_id = phones[0].device_id
        b, phones = self.pair(handle)
        b_id = next(phone.device_id for phone in phones if phone.device_id != a_id)
        self.assertEqual(set(self.directory.glob(".dot-mobile-*/sessions.sqlite")),
                         {next(self.directory.glob(".dot-mobile-*")) / "sessions.sqlite"})
        self.assertFalse(handle.replace_status_scope(a_id, thread_ids=frozenset({first})))
        for cookie, ident, own_thread in ((a, a_id, first), (b, b_id, second)):
            def response(target, origin=True):
                return handle.transport.status(target, session_secret=cookie.session_secret,
                                               origin_acceptable=origin)
            self.assertIsNone(response("/api/assistant", origin=False))
            self.assertEqual(json.loads(response("/api/assistant").body), {"threads": [], "alerts": []})
            self.assertTrue(handle.replace_status_scope(ident, thread_ids=frozenset({own_thread}),
                                                        confirmed=True))
            current = response("/api/assistant")
            self.assertEqual(json.loads(current.body), {"threads": [{"id": own_thread}], "alerts": []})
            self.assertNotIn(b"synthetic", current.body)
            self.assertIsNone(response(f"/api/assistant/threads/{own_thread}"))

    def test_loss_latches_and_stop_reopen_revokes_session_and_pending_invite(self):
        handle = self.open()
        token, _ = self.pair(handle)
        unused = handle.pairing.new_invitation(confirmed=True)
        self.ready = False
        self.assertIsNone(handle.transport.status("/api/assistant", session_secret=token.session_secret,
                                                 origin_acceptable=True))
        self.ready = True
        self.assertIsNone(handle.pairing.new_invitation(confirmed=True))
        self.assertTrue(handle.stop())
        self.assertTrue(handle.stop())
        reopened = self.open()
        self.assertIsNone(reopened.transport.status("/api/assistant", session_secret=token.session_secret,
                                                   origin_acceptable=True))
        self.assertIsNone(reopened.transport.claim(unused.secret, origin_acceptable=True))
        self.assertEqual(reopened.pairing.snapshot().phones, ())

    def test_readiness_failure_after_operation_drops_result_and_revokes(self):
        current = True
        callbacks = 0
        def readiness():
            nonlocal callbacks
            callbacks += 1
            if not current and callbacks >= 2:
                raise RuntimeError("synthetic readiness failure")
            return True
        handle = self.open(private_transport_ready=readiness)
        invite = handle.pairing.new_invitation(confirmed=True)
        current, callbacks = False, 0
        self.assertIsNone(handle.transport.claim(invite.secret, origin_acceptable=True))
        self.assertEqual(callbacks, 2)
        self.assertEqual(handle.pairing.snapshot().state, "unavailable")
        db_path, = self.directory.glob(".dot-mobile-*/sessions.sqlite")
        with closing(sqlite3.connect(db_path)) as connection:
            count, = connection.execute("SELECT COUNT(*) FROM mobile_pair").fetchone()
        self.assertEqual(count, 0)

    def test_reject_unprivate_workspace_state(self):
        if os.name == "nt":
            with self.assertRaisesRegex(ValueError, "ACL verifier"):
                self.open(verify_private_directory=None)
            self.assertFalse(list(self.directory.glob(".dot-mobile-*")))
            with self.assertRaisesRegex(ValueError, "ACL not verified"):
                self.open(verify_private_directory=lambda _: False)
            self.assertFalse(list(self.directory.glob(".dot-mobile-*/sessions.sqlite")))
            return
        handle = self.open()
        self.assertTrue(handle.stop())
        state, = self.directory.glob(".dot-mobile-*")
        state.chmod(0o755)
        with self.assertRaisesRegex(ValueError, "private"):
            self.open()

    def test_startup_revokes_leftover_disk_credentials_after_unclean_exit(self):
        handle = self.open()
        self.assertTrue(handle.stop())
        path, = self.directory.glob(".dot-mobile-*/sessions.sqlite")
        with closing(sqlite3.connect(path)) as connection:
            scope, = connection.execute("SELECT workspace FROM mobile_meta").fetchone()
        abandoned = MobileSessionStore(path, scope)
        claim = abandoned.claim_invite(abandoned.new_invite())
        request = abandoned.pending_pair()
        self.assertTrue(abandoned.approve_pair(request.pair_id, claim.comparison_code))
        prior = abandoned.redeem_claim(claim.claim_secret)
        leftover = abandoned.new_invite()
        self.assertIsNotNone(abandoned.authorize_read(prior.session_secret))
        reopened = self.open()
        self.assertIsNone(reopened.transport.status("/api/assistant", session_secret=prior.session_secret,
                                                   origin_acceptable=True))
        self.assertIsNone(reopened.transport.claim(leftover, origin_acceptable=True))
        self.assertEqual(reopened.pairing.snapshot().phones, ())

    def test_failed_cleanup_cannot_reopen_before_revocation_is_retried(self):
        handle = self.open()
        token, _ = self.pair(handle)
        with patch.object(MobileSessionStore, "revoke_all", side_effect=sqlite3.OperationalError("busy")):
            self.assertFalse(handle.stop())
            self.assertIsNone(handle.transport.status("/api/assistant", session_secret=token.session_secret,
                                                     origin_acceptable=True))
            self.assertIsNone(handle.pairing.new_invitation(confirmed=True))
            with self.assertRaisesRegex(ValueError, "already active"):
                self.open()
        self.assertTrue(handle.stop())
        reopened = self.open()
        self.assertIsNone(reopened.transport.status("/api/assistant", session_secret=token.session_secret,
                                                   origin_acceptable=True))

    def test_retired_native_controls_cannot_see_or_change_a_new_workspace_pairing(self):
        original = self.open()
        stale = original.pairing
        self.pair(original)
        self.assertTrue(original.stop())
        reopened = self.open()
        token, (phone,) = self.pair(reopened)
        invitation = reopened.pairing.new_invitation(confirmed=True)
        claim = reopened.transport.claim(invitation.secret, origin_acceptable=True)
        comparison = reopened.pairing.snapshot().comparison

        # Try the destructive old action first: before the fix it actually
        # deletes this replacement's valid device and pending claim.
        self.assertIsNone(stale.revoke_all(confirmed=True))
        self.assertIsNotNone(reopened.transport.status("/api/assistant", session_secret=token.session_secret,
                                                       origin_acceptable=True))
        self.assertEqual(stale.snapshot().state, "unavailable")
        self.assertEqual(stale.snapshot().phones, ())
        self.assertIsNone(stale.snapshot().comparison)
        self.assertIsNone(stale.new_invitation(confirmed=True))
        self.assertFalse(stale.approve(comparison, claim.comparison_code))
        self.assertFalse(stale.reject(comparison))
        self.assertFalse(stale.revoke(phone, confirmed=True))

        self.assertEqual(reopened.pairing.snapshot().phones, (phone,))
        self.assertIsNotNone(reopened.transport.status("/api/assistant", session_secret=token.session_secret,
                                                       origin_acceptable=True))
        self.assertEqual(reopened.pairing.snapshot().comparison, comparison)
        self.assertTrue(reopened.pairing.approve(comparison, claim.comparison_code))
        self.assertIsNotNone(reopened.transport.redeem(claim.claim_secret, origin_acceptable=True))

    def test_transport_loss_during_native_invitation_or_approval_withholds_receipt(self):
        handle = self.open()
        original = handle._sessions.new_invite

        def disconnected_invite():
            secret = original()
            self.ready = False
            return secret

        with patch.object(handle._sessions, "new_invite", side_effect=disconnected_invite):
            self.assertIsNone(handle.pairing.new_invitation(confirmed=True))
        self.assertTrue(handle.stop())
        self.ready = True
        handle = self.open()
        invite = handle.pairing.new_invitation(confirmed=True)
        claim = handle.transport.claim(invite.secret, origin_acceptable=True)
        comparison = handle.pairing.snapshot().comparison
        original = handle._sessions.approve_pair

        def disconnected_approval(pair_id, code):
            approved = original(pair_id, code)
            self.assertTrue(approved)
            self.ready = False
            return approved

        with patch.object(handle._sessions, "approve_pair", side_effect=disconnected_approval):
            self.assertFalse(handle.pairing.approve(comparison, claim.comparison_code))
        self.assertIsNone(handle.transport.redeem(claim.claim_secret, origin_acceptable=True))
        db_path, = self.directory.glob(".dot-mobile-*/sessions.sqlite")
        with closing(sqlite3.connect(db_path)) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM mobile_pair").fetchone()[0], 0)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM mobile_device").fetchone()[0], 0)

    def test_explicit_stop_serializes_with_native_invite_write(self):
        handle = self.open()
        entered, continue_write, stop_attempted = Event(), Event(), Event()
        original = handle._sessions.new_invite

        def stalled_write():
            entered.set()
            self.assertTrue(continue_write.wait(5))
            return original()

        def stop():
            stop_attempted.set()
            return handle.stop()

        with patch.object(handle._sessions, "new_invite", side_effect=stalled_write), \
                ThreadPoolExecutor(max_workers=2) as pool:
            invitation = pool.submit(handle.pairing.new_invitation, confirmed=True)
            try:
                self.assertTrue(entered.wait(5))
                stop_future = pool.submit(stop)
                self.assertTrue(stop_attempted.wait(5))
                # Verify the native action actually owns the same lock stop
                # uses, from a different thread, while the write is pending.
                acquired = handle._lock.acquire(blocking=False)
                if acquired:
                    handle._lock.release()
                self.assertFalse(acquired, "stop can bypass an admitted native invite")
            finally:
                continue_write.set()
            invitation.result(timeout=5)
            self.assertTrue(stop_future.result(timeout=5))

        db_path, = self.directory.glob(".dot-mobile-*/sessions.sqlite")
        with closing(sqlite3.connect(db_path)) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM mobile_pair").fetchone()[0], 0)

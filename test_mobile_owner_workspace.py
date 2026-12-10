"""On-disk owner composition proof without browser, app bootstrap, or listener."""
from contextlib import closing
from dataclasses import fields
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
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

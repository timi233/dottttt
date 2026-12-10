"""Exact native owner control checks using two actual on-disk SQLite stores."""
from dataclasses import asdict, fields
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from assistant_store import AssistantStore
from mobile_grants import MobileGrantStore
from mobile_model_live_consent import MobileModelLiveConsent
from mobile_model_owner_control import open_mobile_model_owner_control
from mobile_owner_workspace import open_mobile_owner_workspace
from mobile_pairing_owner import PairedPhone
from mobile_readonly_protocol import TrustedMobileEndpoint
from server import Workbench


class MobileModelOwnerControlTests(TestCase):
    def setUp(self):
        self.temp = Path(self.enterContext(TemporaryDirectory()))
        self.db = self.temp / "owner.sqlite"
        self.assistant = AssistantStore(self.db)
        self.addCleanup(self.assistant.close)
        self.workbench = Workbench(self.db)
        self.addCleanup(self.workbench.close)
        self.ready = True
        self.workspace = self.open_workspace()
        self.endpoint = TrustedMobileEndpoint("https://127.0.0.1:49155")
        self.thread = self.assistant.new_thread("标题不应进入状态")["id"]
        self.other = self.assistant.new_thread("另一段合成对话")["id"]
        self.assistant.append(self.thread, "user", "正文不应进入状态")

    def open_workspace(self):
        owner = open_mobile_owner_workspace(enabled=True, assistant=self.assistant,
            workbench=self.workbench, private_transport_ready=lambda: self.ready,
            # Synthetic private temp path only; not evidence of a native ACL.
            verify_private_directory=lambda p: p.parent.samefile(self.temp))
        self.addCleanup(owner.stop)
        return owner

    def activate(self):
        self.consent = MobileModelLiveConsent(self.workspace._grants,
            endpoint=self.endpoint, binding_key=bytes(range(32)), enabled=True)
        return open_mobile_model_owner_control(enabled=True, workspace=self.workspace,
                                               consent=self.consent)

    def pair(self):
        native = self.workspace.pairing
        transport = self.workspace.transport
        previous = set(native.snapshot().phones)
        owner_invite = native.new_invitation(confirmed=True)
        claim = transport.claim(owner_invite.secret, origin_acceptable=True)
        self.assertTrue(native.approve(native.snapshot().comparison, claim.comparison_code))
        cookie = transport.redeem(claim.claim_secret, origin_acceptable=True)
        self.assertIsNotNone(cookie)
        device, = set(native.snapshot().phones) - previous
        return device, cookie

    def share(self, device, *threads):
        self.assertTrue(self.workspace.replace_status_scope(device.device_id,
            thread_ids=frozenset(threads), confirmed=True))

    def model_rows(self):
        with self.workspace._sessions._tx() as db:
            return [tuple(r) for r in db.execute("""SELECT device_id,thread_id,generation,expires_at
                FROM mobile_model_send_consent ORDER BY thread_id,device_id""").fetchall()]

    def times(self):
        with self.workspace._sessions._tx() as db:
            return {r[0]: tuple(r[1:]) for r in db.execute("""SELECT device_id,
                idle_expires_at,absolute_expires_at FROM mobile_device""").fetchall()}

    def test_default_is_inert_and_wrong_binding_is_rejected(self):
        with patch.object(type(self.workspace), "_ready", side_effect=AssertionError("not inert")):
            for enabled in (False, None, 1, "true"):
                self.assertIsNone(open_mobile_model_owner_control(enabled=enabled,
                    workspace=self.workspace, consent=object()))
        with self.workspace._sessions._tx() as db:
            self.assertIsNone(db.execute("""SELECT name FROM sqlite_master WHERE
                name='mobile_model_send_consent'""").fetchone())
        wrong = MobileModelLiveConsent(MobileGrantStore(self.workspace._sessions),
            endpoint=self.endpoint, binding_key=b"x"*32, enabled=True)
        with self.assertRaisesRegex(ValueError, "exact existing owner workspace"):
            open_mobile_model_owner_control(enabled=True, workspace=self.workspace, consent=wrong)

    def test_pair_scope_and_model_consent_are_distinct_no_new_wire_route(self):
        controls = self.activate()
        device, cookie = self.pair()
        self.assertEqual(controls.snapshot(device, self.thread).state, "not_shared")
        self.assertEqual(controls.allow(device, self.thread, confirmed=True).state, "not_shared")
        self.share(device, self.thread)
        self.assertEqual(controls.snapshot(device, self.thread).state, "available")
        for denied in (None, False, 1, "yes"):
            self.assertEqual(controls.allow(device, self.thread, confirmed=denied).state, "unavailable")
        self.assertEqual(self.model_rows(), [])
        allowed = controls.allow(device, self.thread, confirmed=True)
        self.assertEqual(allowed.state, "allowed")
        self.assertIsInstance(allowed.expires_at, int)
        self.assertEqual(tuple(f.name for f in fields(allowed)), ("state", "expires_at"))
        out = repr(allowed) + json.dumps(asdict(allowed)) + allowed.status_text
        for private in (device.device_id, self.thread, cookie.session_secret, "标题", "正文"):
            self.assertNotIn(private, out)
        self.assertEqual(tuple(f.name for f in fields(self.workspace.transport)), ("claim", "redeem", "status"))
        projected = self.workspace.transport.status("/api/assistant",
            session_secret=cookie.session_secret, origin_acceptable=True)
        self.assertEqual(json.loads(projected.body), {"threads": [{"id": self.thread}], "alerts": []})
        self.assertIsNone(self.workspace.transport.status(f"/api/assistant/threads/{self.thread}",
            session_secret=cookie.session_secret, origin_acceptable=True))

    def test_exact_devices_threads_and_nonexistent_conversation(self):
        controls = self.activate()
        a, _ = self.pair()
        b, _ = self.pair()
        missing = "f" * 32
        self.share(a, self.thread, self.other, missing)
        self.share(b, self.thread)
        self.assertEqual(controls.allow(a, missing, confirmed=True).state, "unavailable")
        self.assertEqual(controls.allow(PairedPhone("x"*32), self.thread,
                                        confirmed=True).state, "unavailable")
        for phone, thread in ((a, self.thread), (a, self.other), (b, self.thread)):
            self.assertEqual(controls.allow(phone, thread, confirmed=True).state, "allowed")
        self.assertFalse(controls.revoke(a, self.thread, confirmed=1))
        self.assertTrue(controls.revoke(a, self.thread, confirmed=True))
        self.assertEqual(controls.snapshot(a, self.thread).state, "available")
        self.assertEqual(controls.snapshot(a, self.other).state, "allowed")
        self.assertEqual(controls.snapshot(b, self.thread).state, "allowed")
        self.assertFalse(controls.revoke(a, self.thread, confirmed=True))
        self.assertEqual(len(self.model_rows()), 2)
        self.share(b, self.thread)  # replacing status still invalidates model consent
        self.assertEqual(controls.snapshot(b, self.thread).state, "available")
        self.assertTrue(self.workspace.pairing.revoke(a, confirmed=True))
        self.assertEqual(controls.snapshot(a, self.other).state, "unavailable")
        self.assertEqual(self.model_rows(), [])

    def test_duplicate_allow_and_native_status_never_renew_lease(self):
        controls = self.activate()
        selected, _ = self.pair()
        self.share(selected, self.thread)
        before_time = self.times()
        allowed = controls.allow(selected, self.thread, confirmed=True)
        row, = self.model_rows()
        self.assertEqual(allowed.expires_at, row[3])
        with patch.object(self.workspace._sessions, "_now", return_value=allowed.expires_at - 1):
            self.assertEqual(controls.snapshot(selected, self.thread), allowed)
            self.assertEqual(controls.allow(selected, self.thread, confirmed=True), allowed)
            self.assertEqual(self.model_rows(), [row])
            self.assertEqual(self.times(), before_time)
        with patch.object(self.workspace._sessions, "_now", return_value=allowed.expires_at):
            self.assertEqual(controls.snapshot(selected, self.thread).state, "available")
            updated = controls.allow(selected, self.thread, confirmed=True)
            self.assertEqual(updated.state, "allowed")
            row2, = self.model_rows()
            self.assertGreater(row2[2], row[2])
            self.assertLessEqual(updated.expires_at, before_time[selected.device_id][0])
        self.assertEqual(self.times(), before_time)
        # Clock rollback from the last accepted value fails closed.
        with patch.object(self.workspace._sessions, "_now", return_value=allowed.expires_at - 1):
            self.assertEqual(controls.snapshot(selected, self.thread).state, "unavailable")

    def test_owner_state_reads_exact_thread_ids_not_private_body(self):
        controls = self.activate()
        selected, _ = self.pair()
        self.share(selected, self.thread)
        reads = []

        def authorizer(action, table, column, _database, _source):
            if action == sqlite3.SQLITE_READ:
                reads.append((table, column))
                if (table, column) != ("assistant_threads", "id"):
                    return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        self.assistant._db.set_authorizer(authorizer)
        try:
            self.assertEqual(controls.snapshot(selected, self.thread).state, "available")
            self.assertEqual(controls.allow(selected, self.thread, confirmed=True).state, "allowed")
            self.assertTrue(controls.revoke(selected, self.thread, confirmed=True))
        finally:
            self.assistant._db.set_authorizer(None)
        self.assertEqual(set(reads), {("assistant_threads", "id")})

    def test_workspace_stop_clears_grants_and_restart_never_reattaches(self):
        controls = self.activate()
        selected, cookie = self.pair()
        self.share(selected, self.thread)
        self.assertEqual(controls.allow(selected, self.thread, confirmed=True).state, "allowed")
        self.assertTrue(controls.stop())
        self.assertTrue(controls.stop())
        self.assertEqual(self.model_rows(), [])
        self.assertEqual(controls.snapshot(selected, self.thread).state, "unavailable")
        self.workspace = self.open_workspace()
        fresh = self.activate()
        self.assertIsNone(self.workspace.transport.status("/api/assistant",
            session_secret=cookie.session_secret, origin_acceptable=True))
        self.assertEqual(fresh.snapshot(selected, self.thread).state, "unavailable")
        other, _ = self.pair()
        self.share(other, self.thread)
        self.assertEqual(fresh.snapshot(other, self.thread).state, "available")

    def test_transport_loss_after_allow_never_publishes_status_and_clears_grants(self):
        controls = self.activate()
        selected, _ = self.pair()
        self.share(selected, self.thread)
        original = self.consent.grant_send

        def grant_then_loss(*args, **kwargs):
            result = original(*args, **kwargs)
            self.assertIsNotNone(result)
            self.ready = False
            return result

        with patch.object(self.consent, "grant_send", side_effect=grant_then_loss):
            self.assertEqual(controls.allow(selected, self.thread, confirmed=True).state, "unavailable")
        self.assertEqual(self.model_rows(), [])
        self.ready = True
        self.assertEqual(controls.snapshot(selected, self.thread).state, "unavailable")

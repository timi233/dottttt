"""Use the actual local proposal/reminder and mobile session stores."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from assistant_store import AssistantStore
from mobile_grants import MobileGrantStore
from mobile_reminder_preview import CONSENT_TTL_SECONDS, MAX_REQUESTS_PER_CONSENT, MobileReminderPreview
from mobile_sessions import MobileSessionStore


SCOPE = "isolated_reminder_preview"
BASE = datetime(2027, 1, 9, 8, 0, tzinfo=timezone.utc)
REQUEST = "1bb6c655-974a-413c-8ade-409234e2184b"
SECOND_REQUEST = "a9362283-4d35-410a-9c5e-330ec4d57984"
TEXT = "明天下午三点提醒我核对本机验收结果"
CHANGED = "明天下午四点提醒我核对本机验收结果"
PENDING = {"state": "pending", "requires_desktop_confirmation": True}


class MobileReminderPreviewTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.wall, self.session_time = BASE, 50
        self.store = self.assistant()
        self.sessions = self.session_store()
        self.grants = MobileGrantStore(self.sessions)
        self.first, self.second = [self.store.new_thread(title)["id"] for title in ("合成甲", "合成乙")]
        self.a, self.b = self.pair(self.first), self.pair(self.second)
        self.bridge = self.adapter()

    def assistant(self):
        result = AssistantStore(self.root / "assistant.fixture.sqlite")
        self.addCleanup(result.close)
        return result

    def session_store(self):
        return MobileSessionStore(self.root / "mobile.fixture.sqlite", SCOPE, now=lambda: self.session_time)

    def adapter(self, *, enabled=True, zone="+08:00"):
        return MobileReminderPreview(self.store, self.grants, workspace_scope=SCOPE,
                                     owner_timezone=zone, enabled=enabled, now=lambda: self.wall)

    def pair(self, thread):
        claim = self.sessions.claim_invite(self.sessions.new_invite())
        request = self.sessions.pending_pair()
        self.assertTrue(self.sessions.approve_pair(request.pair_id, claim.comparison_code))
        device = self.sessions.redeem_claim(claim.claim_secret)
        self.assertTrue(self.grants.replace(device.device_id, thread_ids=frozenset({thread})))
        return device

    def allow(self):
        result = self.bridge.grant(self.a.device_id, self.first, confirmed=True)
        self.assertRegex(result, r"^[0-9a-f]{32}$")
        return result

    def ask(self, ref, **kwargs):
        args = dict(session_secret=self.a.session_secret, csrf_secret=self.a.csrf_secret,
                    thread=self.first, consent_ref=ref, client_id=REQUEST,
                    text=TEXT, trusted_origin=True)
        args.update(kwargs)
        return self.bridge.preview(**args)

    def proposals(self):
        return self.store.proposals(self.first, now=self.wall)

    def test_default_disabled_and_validation_precede_any_write(self):
        disabled = self.adapter(enabled=False)
        self.assertIsNone(disabled.grant(self.a.device_id, self.first, confirmed=True))
        self.assertIsNone(disabled.preview(self.a.session_secret, self.a.csrf_secret,
                         self.first, "a" * 32, REQUEST, TEXT, trusted_origin=True))
        self.assertIsNone(self.bridge.grant(self.a.device_id, self.first))
        self.assertIsNone(self.bridge.grant(self.a.device_id, self.second, confirmed=True))
        self.assertIsNone(self.ask("a" * 32))  # granted status is not consent
        ref = self.allow()
        invalid = [
            {"thread": self.second}, {"trusted_origin": False},
            {"csrf_secret": self.b.csrf_secret},
            {"session_secret": self.b.session_secret, "csrf_secret": self.b.csrf_secret},
            {"client_id": "invalid"}, {"text": "记个跟进：检查安装；下一步核对验收"},
            {"text": "明天下午三点提醒我给同事发邮件"}, {"text": "明天提醒我核对"},
            {"text": "确认"},
        ]
        for bad in invalid:
            with self.subTest(bad=list(bad)):
                self.assertIsNone(self.ask(ref, **bad))
        self.assertEqual(self.store.history(self.first), [])
        self.assertEqual(self.store.history(self.second), [])
        self.assertEqual(self.proposals(), [])
        self.assertEqual(self.store.reminders(), [])
        self.assertEqual(self.store.followups(), [])

    def test_exact_actual_desktop_confirm_is_only_effect(self):
        ref = self.allow()
        self.assertEqual(self.ask(ref), PENDING)
        actual, = self.proposals()
        self.assertEqual(actual["kind"], "reminder")
        self.assertEqual(actual["payload"], {"text": "核对本机验收结果",
                         "due_at": "2027-01-10T07:00:00.000000+00:00"})
        self.assertEqual(actual["preview_local_time"], "2027-01-10T15:00:00+08:00")
        self.assertEqual(self.store.reminders(), [])
        self.assertEqual(self.store.followups(), [])
        self.assertTrue(self.bridge.revoke(self.a.device_id, self.first))
        self.assertEqual(self.proposals(), [actual])  # visible for independent decision
        self.assertIsNone(self.ask(ref))
        accepted = self.store.decide_proposal(self.first, actual["id"], True, now=self.wall)
        self.assertEqual(accepted, self.store.decide_proposal(self.first, actual["id"], True, now=self.wall))
        actual_reminder, = self.store.reminders()
        self.assertEqual(actual_reminder["id"], accepted["receipt"]["target_id"])
        self.assertEqual(actual_reminder["text"], actual["payload"]["text"])

    def test_concurrent_disk_reopen_and_changed_body_never_duplicate(self):
        ref = self.allow()
        with ThreadPoolExecutor(max_workers=3) as pool:
            results = list(pool.map(lambda _: self.ask(ref), range(3)))
        self.assertEqual(results, [PENDING] * 3)
        self.assertIsNone(self.ask(ref, text=CHANGED))
        initial, = self.proposals()
        self.store = self.assistant()
        self.sessions = self.session_store()
        self.grants = MobileGrantStore(self.sessions)
        self.bridge = self.adapter()
        self.assertEqual(self.ask(ref), PENDING)
        self.assertIsNone(self.ask(ref, text=CHANGED))
        self.assertEqual(self.proposals(), [initial])
        self.assertEqual(len(self.store.history(self.first)), 1)
        self.assertEqual(self.store.reminders(), [])

    def test_interruption_recovers_same_authorized_source_but_not_after_revocation(self):
        ref = self.allow()
        with patch.object(self.store, "create_proposal", side_effect=sqlite3.OperationalError):
            self.assertIsNone(self.ask(ref))
            self.assertIsNone(self.ask(ref, client_id=SECOND_REQUEST))
        self.assertEqual(len(self.store.history(self.first)), 2)
        self.assertEqual(self.proposals(), [])
        # No success on the interrupted write. Changed body does not recover it.
        self.assertIsNone(self.ask(ref, text=CHANGED))
        self.wall += timedelta(minutes=1)
        self.assertEqual(self.ask(ref), PENDING)
        proposed, = self.proposals()
        self.assertEqual(proposed["payload"]["due_at"], "2027-01-10T07:00:00.000000+00:00")
        self.assertTrue(self.grants.replace(self.a.device_id, thread_ids=frozenset({self.first})))
        self.assertIsNone(self.ask(ref, client_id=SECOND_REQUEST))
        new = self.allow()  # new grant at same frozen time cannot revive old request
        self.assertIsNone(self.ask(new, client_id=SECOND_REQUEST))
        self.assertEqual(self.proposals(), [proposed])
        self.assertEqual(self.store.reminders(), [])

    def test_expired_consent_and_original_timezone_never_reinterpret_request(self):
        ref = self.allow()
        with patch.object(self.store, "create_proposal", side_effect=sqlite3.OperationalError):
            self.assertIsNone(self.ask(ref))
        self.bridge = self.adapter(zone="UTC")
        self.assertIsNone(self.ask(ref))
        self.bridge = self.adapter()
        self.session_time += CONSENT_TTL_SECONDS
        self.assertIsNone(self.ask(ref))
        ref2 = self.allow()
        self.assertIsNone(self.ask(ref2))
        self.assertEqual(self.proposals(), [])
        self.assertEqual(self.store.reminders(), [])

    def test_bound_limits_and_rejected_staged_proposal_never_renew(self):
        ref = self.allow()
        self.assertEqual(self.ask(ref), PENDING)
        for _ in range(MAX_REQUESTS_PER_CONSENT - 1):
            self.assertEqual(self.ask(ref, client_id=str(uuid4())), PENDING)
        self.assertIsNone(self.ask(ref, client_id=SECOND_REQUEST))
        first = self.proposals()[-1]
        self.store.decide_proposal(self.first, first["id"], False, now=self.wall)
        self.assertEqual(self.ask(ref), {"state": "rejected", "requires_desktop_confirmation": False})
        self.assertEqual(len(self.proposals()), MAX_REQUESTS_PER_CONSENT)
        self.assertEqual(self.store.reminders(), [])

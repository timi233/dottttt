"""Synthetic regression: proposals are not actions until a separate exact decision."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
import tempfile
from threading import Barrier, Thread
import unittest
from unittest.mock import patch

import assistant_store
from assistant_store import AssistantStore, PROPOSAL_TTL, utc


BASE = datetime(2027, 1, 9, 8, 0, tzinfo=timezone.utc)
LOCAL = timezone(timedelta(hours=8))
REMINDER = "明天下午三点提醒我核对本机验收结果"
FOLLOWUP = "记个跟进：Windows 安装验收；下一步核对测试结果"
TIMED_FOLLOWUP = FOLLOWUP + "；提醒时间：下周一上午九点"


class TestProposalConfirmation(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "assistant.sqlite"
        self.s = AssistantStore(self.db)
        self.addCleanup(self.s.close)
        self.thread = self.s.new_thread("验收")["id"]
        self.other = self.s.new_thread("另一个会话")["id"]

    def append(self, text, *, thread=None, role="user", created=BASE):
        with patch("assistant_store.utc", side_effect=lambda val=None: utc(created if val is None else val)):
            return self.s.append(thread or self.thread, role, text)["id"]

    def create(self, text=REMINDER, *, thread=None, at=BASE, tz=LOCAL):
        key = thread or self.thread
        message = self.append(text, thread=key)
        result = self.s.create_proposal(key, message, tz=tz, now=at)
        self.assertEqual(result["status"], "proposal")
        return result["proposal"]

    def decide(self, p, approve=True, *, when=BASE, thread=None):
        return self.s.decide_proposal(thread or self.thread, p["id"], approve, now=when)

    def test_preview_durable_but_not_an_action_and_replay_does_not_renew(self):
        p = self.create()
        self.assertRegex(p["id"], r"^[A-Za-z0-9_-]{43}$")
        self.assertEqual(p["thread_id"], self.thread)
        self.assertEqual(p["state"], "pending")
        self.assertIsNone(p["receipt"])
        self.assertEqual(p["payload"], {"text": "核对本机验收结果",
                         "due_at": "2027-01-10T07:00:00.000000+00:00"})
        self.assertEqual(p["preview_local_time"], "2027-01-10T15:00:00+08:00")
        self.assertEqual(p["expires_at"], utc(BASE + PROPOSAL_TTL))
        self.assertEqual(self.s.reminders(), [])
        self.assertEqual(self.s.followups(), [])
        with closing(AssistantStore(self.db)) as restarted:
            self.assertEqual(restarted.proposals(self.thread, now=BASE), [p])
            # A retry uses the exact stored fields, even if the local tz changed.
            again = restarted.create_proposal(self.thread, p["message_id"], tz=timezone.utc,
                                              now=BASE + timedelta(minutes=14))["proposal"]
            self.assertEqual(p, again)

    def test_full_id_required_and_external_content_not_authorizing(self):
        p = self.create()
        for short in (p["id"][:12], p["id"] + "A", p["id"][:40] + "_!a", 42):
            with self.subTest(id=short), self.assertRaisesRegex(ValueError, "complete proposal ID"):
                self.s.decide_proposal(self.thread, short, True, now=BASE)
        for guess in ("yes", 1, None, []):
            with self.subTest(decision=guess), self.assertRaisesRegex(ValueError, "boolean"):
                self.decide(p, guess)
        for text in ("确认", "她刚说「明天下午三点提醒我核对验收」",
                     "明天下午三点提醒我给同事发邮件", "明天提醒我核对验收"):
            with self.subTest(text=text):
                message = self.append(text)
                response = self.s.create_proposal(self.thread, message, tz=LOCAL, now=BASE)
                self.assertIn(response["status"], ("abstain", "clarify"))
        self.assertEqual(self.s.proposals(self.thread, now=BASE), [p])
        self.assertEqual(self.s.reminders(), [])

    def test_source_must_be_persisted_user_message_in_exact_conversation(self):
        other_message = self.append(REMINDER, thread=self.other)
        assistant_message = self.append(REMINDER, role="assistant")
        for wrong in (other_message, assistant_message, "arbitrary-new-id"):
            with self.subTest(id=wrong), self.assertRaisesRegex(ValueError, "unknown user message"):
                self.s.create_proposal(self.thread, wrong, tz=LOCAL, now=BASE)
        p = self.create()
        self.assertEqual(self.s.proposals(self.other, now=BASE), [])
        with self.assertRaisesRegex(ValueError, "unknown proposal in this conversation"):
            self.decide(p, thread=self.other)
        self.assertEqual(self.s.reminders(), [])
        self.assertEqual(self.s.proposals(self.thread, now=BASE)[0]["state"], "pending")

    def test_confirm_once_uses_exact_target_and_recovers_same_receipt_after_restart(self):
        p = self.create()
        saved = dict(p["payload"])
        p["payload"]["text"] = "a client-side alteration must not be applied"
        p["payload"]["due_at"] = "2027-05-05T01:00:00+00:00"
        with self.assertRaises(TypeError):
            self.s.decide_proposal(self.thread, p["id"], True, now=BASE, text="cannot override")
        outcome = self.decide(p)
        receipt = outcome["receipt"]
        self.assertEqual(outcome["state"], "confirmed")
        self.assertEqual(outcome["payload"], saved)
        self.assertEqual(receipt["target_kind"], "reminder")
        self.assertEqual(receipt["target_id"], receipt["reminder_id"])
        self.assertRegex(receipt["id"], r"^[A-Za-z0-9_-]{43}$")
        reminder, = self.s.reminders()
        self.assertEqual((reminder["id"], reminder["text"], reminder["due_at"]),
                         (receipt["target_id"], saved["text"], saved["due_at"]))
        with closing(AssistantStore(self.db)) as restarted:
            replay = restarted.decide_proposal(self.thread, p["id"], True,
                                               now=BASE + timedelta(days=2))
            self.assertEqual(outcome, replay)
            self.assertEqual(restarted.reminders(), [reminder])
            with self.assertRaisesRegex(ValueError, "already decided"):
                restarted.decide_proposal(self.thread, p["id"], False, now=BASE)

    def test_reject_once_is_durable_and_never_creates_work(self):
        p = self.create()
        outcome = self.decide(p, False)
        self.assertEqual(outcome["state"], "rejected")
        receipt = outcome["receipt"]
        self.assertEqual(receipt["state"], "rejected")
        self.assertIsNone(receipt["target_kind"])
        self.assertIsNone(receipt["target_id"])
        self.assertIsNone(receipt["reminder_id"])
        with closing(AssistantStore(self.db)) as restarted:
            self.assertEqual(restarted.decide_proposal(self.thread, p["id"], False, now=BASE), outcome)
            with self.assertRaisesRegex(ValueError, "already decided"):
                restarted.decide_proposal(self.thread, p["id"], True, now=BASE)
        self.assertEqual(self.s.reminders(), [])
        self.assertEqual(self.s.followups(), [])

    def test_expired_and_past_due_never_create_work(self):
        p = self.create("一分钟后提醒我检查构建输出")
        at_due = BASE + timedelta(minutes=1)
        self.assertEqual(p["expires_at"], utc(at_due))
        visible = self.s.proposals(self.thread, now=at_due)[0]
        self.assertEqual(visible["state"], "expired")
        self.assertIsNone(visible["receipt"])
        expired = self.decide(p, when=at_due)
        self.assertEqual(expired["state"], "expired")
        self.assertIsNone(expired["receipt"]["target_id"])
        self.assertEqual(self.decide(p, False, when=at_due + timedelta(seconds=1)), expired)
        message = self.append("一分钟后提醒我核对测试数据")
        late = self.s.create_proposal(self.thread, message, tz=LOCAL, now=at_due)
        self.assertEqual((late["status"], late["reason"]), ("clarify", "future_time_required"))
        old_source = self.s.create_proposal(self.thread, message, tz=LOCAL, now=BASE + PROPOSAL_TTL)
        self.assertEqual(old_source, {"status": "abstain", "reason": "source_expired"})
        self.assertEqual(self.s.reminders(), [])

    def test_untimed_followup_has_no_guessed_date_or_reminder_even_on_confirm(self):
        p = self.create(FOLLOWUP)
        self.assertEqual(p["kind"], "followup")
        self.assertIsNone(p["preview_local_time"])
        self.assertEqual(p["payload"], {"text": "Windows 安装验收", "next_step": "核对测试结果"})
        outcome = self.decide(p)
        target, = self.s.followups()
        self.assertEqual(outcome["receipt"]["target_kind"], "followup")
        self.assertEqual(target["id"], outcome["receipt"]["target_id"])
        self.assertIsNone(target["due_at"])
        self.assertIsNone(target["reminder_id"])
        self.assertEqual(self.s.reminders(), [])

    def test_timed_followup_creates_one_exact_linked_reminder_and_receipt(self):
        p = self.create(TIMED_FOLLOWUP)
        outcome = self.decide(p)
        target, = self.s.followups()
        reminder, = self.s.reminders()
        self.assertEqual(target["due_at"], p["payload"]["due_at"])
        self.assertEqual(reminder["due_at"], target["due_at"])
        self.assertEqual(target["reminder_id"], reminder["id"])
        self.assertEqual(outcome["receipt"]["reminder_id"], reminder["id"])
        self.assertEqual(outcome["receipt"]["target_id"], target["id"])
        self.assertEqual(self.decide(p), outcome)
        self.assertEqual(len(self.s.reminders()), 1)
        self.assertEqual(len(self.s.followups()), 1)

    def test_atomic_rollback_when_receipt_generation_fails_after_target_inserts(self):
        p = self.create(TIMED_FOLLOWUP)
        with patch.object(assistant_store, "token_urlsafe", side_effect=RuntimeError("interrupted")):
            with self.assertRaisesRegex(RuntimeError, "interrupted"):
                self.decide(p)
        with closing(AssistantStore(self.db)) as restarted:
            self.assertEqual(restarted.followups(), [])
            self.assertEqual(restarted.reminders(), [])
            self.assertEqual(restarted.proposals(self.thread, now=BASE), [p])
            repaired = restarted.decide_proposal(self.thread, p["id"], True, now=BASE)
            self.assertEqual(repaired["state"], "confirmed")
            self.assertEqual(len(restarted.followups()), 1)
            self.assertEqual(len(restarted.reminders()), 1)

    def test_two_connections_share_one_receipt_and_one_target(self):
        p = self.create()
        barrier = Barrier(2)
        outcomes = []
        def worker(store):
            try:
                barrier.wait(timeout=3)
                outcomes.append(store.decide_proposal(self.thread, p["id"], True, now=BASE))
            except BaseException as exc:
                outcomes.append(exc)
        with closing(AssistantStore(self.db)) as other:
            workers = [Thread(target=worker, args=(store,)) for store in (self.s, other)]
            for t in workers:
                t.start()
            for t in workers:
                t.join(timeout=5)
                self.assertFalse(t.is_alive())
        self.assertEqual(len(outcomes), 2)
        self.assertIsInstance(outcomes[0], dict)
        self.assertEqual(outcomes[0], outcomes[1])
        self.assertEqual(len(self.s.reminders()), 1)
        self.assertEqual(self.s.proposals(self.thread, now=BASE), outcomes[:1])

    def test_manual_flows_and_additive_migration_preserve_existing_rows(self):
        legacy = Path(self.tmp.name) / "legacy.sqlite"
        with closing(sqlite3.connect(legacy)) as db:
            db.execute("""CREATE TABLE assistant_reminders(
                id TEXT PRIMARY KEY,text TEXT NOT NULL,created_at TEXT NOT NULL,
                due_at TEXT NOT NULL,state TEXT NOT NULL CHECK(state IN ('scheduled','fired')))""")
            db.execute("INSERT INTO assistant_reminders VALUES(?,?,?,?,'scheduled')",
                       ("existing-id", "manual legacy", utc(BASE), utc(BASE + timedelta(days=5))))
            db.commit()
        with closing(AssistantStore(legacy)) as migrated:
            self.assertEqual(migrated.reminders()[0]["id"], "existing-id")
            manual = migrated.schedule("manual now", utc(BASE + timedelta(days=7)))
            manual_followup = migrated.new_followup("manual follow-up", "next")
            self.assertIsNone(manual_followup["due_at"])
            thread = migrated.new_thread("new")["id"]
            self.assertEqual(migrated.proposals(thread, now=BASE), [])
            self.assertEqual(len(migrated.reminders()), 2)
            self.assertEqual(migrated.cancel_reminder(manual["id"])["state"], "cancelled")
            self.assertEqual(migrated.complete_followup(manual_followup["id"])["state"], "done")


if __name__ == "__main__":
    unittest.main()

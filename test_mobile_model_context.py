from contextlib import closing
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from assistant_store import AssistantStore
from mobile_model_context import (
    MAX_PRIOR, SelectedPriorUserText, TrustedTurnSelection, read_mobile_model_context,
)


T0 = "2026-12-10T12:00:00+00:00"
T1 = "2026-12-10T12:01:00+00:00"
DEADLINE = "2026-12-10T12:03:00+00:00"


def digest(text):
    return sha256(text.encode("utf-8")).hexdigest()


def selected(message):
    return SelectedPriorUserText(message["id"], digest(message["text"]))


def tracked(store, thread, text, now=T0):
    op = str(uuid4())
    row = store.begin_turn(thread, op, text, now=now)["turn"]["user_message"]
    return op, row


def claim(store, thread, op, text, *, prior=(), now=T1):
    row = store.claim_turn(thread, op, now=now)
    if not row["attempt_id"]:
        raise AssertionError("fixture did not acquire the exact turn")
    return TrustedTurnSelection(thread, op, row["attempt_id"], digest(text), prior)


def view(store, selection, *, at=T1, enabled=True):
    from assistant_store import utc

    with patch("mobile_model_context.utc", return_value=utc(at)):
        return read_mobile_model_context(store, selection, enabled=enabled)


def contents(context):
    if context is None:
        raise AssertionError("exact context was denied")
    return [dict(row) for row in context.history]


class MobileModelContextTests(unittest.TestCase):
    def setUp(self):
        self.store = AssistantStore(":memory:")
        self.addCleanup(self.store.close)
        self.thread = self.store.new_thread("合成对话一")["id"]
        self.other = self.store.new_thread("合成对话二")["id"]

    def test_defaults_off_and_current_text_only_reads_no_memory_or_artifacts(self):
        tracked(self.store, self.thread, "older unselected message")
        self.store.append(self.thread, "assistant", "previous assistant with tainted context")
        self.store.save_memory("private synthetic global memory")
        tracked(self.store, self.other, "other thread sentinel")
        self.store._db.executescript("""
            CREATE TABLE artifact_sentinel (text TEXT);
            INSERT INTO artifact_sentinel VALUES ('private synthetic file');
        """)
        prompt = " 合成问题：继续这个任务 🐸 "
        op, _ = tracked(self.store, self.thread, prompt, T1)
        grant = claim(self.store, self.thread, op, prompt)
        self.assertIsNone(read_mobile_model_context(self.store, grant))
        self.assertIsNone(view(self.store, grant, enabled=1))
        self.assertIsNone(view(self.store, {"operation_id": op}))
        before = self.store._db.total_changes
        reads = set()
        def read_guard(action, table, field, database, source):
            if action == sqlite3.SQLITE_READ:
                reads.add(table)
                if table == "assistant_native_turn_origins":
                    return sqlite3.SQLITE_OK if field == "operation_id" else sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK if table in {
                    "assistant_messages", "assistant_turn_operations",
                } else sqlite3.SQLITE_DENY
            if action in (sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE):
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        self.store._db.set_authorizer(read_guard)
        try:
            result = view(self.store, grant)
        finally:
            self.store._db.set_authorizer(None)
        self.assertEqual(contents(result), [{"role": "user", "text": prompt}])
        self.assertEqual(result.memory, ())
        self.assertEqual(reads, {"assistant_messages", "assistant_turn_operations", "assistant_native_turn_origins"})
        self.assertEqual(self.store._db.total_changes, before)
        with self.assertRaises(TypeError):
            result.history[0]["text"] = "cannot mutate"
        self.assertNotIn(prompt, repr(result))

    def test_only_individually_selected_prior_user_rows_in_database_order(self):
        _, first = tracked(self.store, self.thread, "第一项明示内容")
        tracked(self.store, self.thread, "do not include me")
        _, last = tracked(self.store, self.thread, "第三项明示内容")
        current = "最后一条"
        op, _ = tracked(self.store, self.thread, current, T1)
        grant = claim(self.store, self.thread, op, current, prior=(selected(last), selected(first)))
        result = view(self.store, grant)
        self.assertEqual(contents(result), [
            {"role": "user", "text": row} for row in (first["text"], last["text"], current)
        ])
        self.assertEqual(result.memory, ())

    def test_cross_thread_assistant_untracked_anchor_or_wrong_digest_denies_entire_bundle(self):
        _, other = tracked(self.store, self.other, "outside thread")
        _, valid = tracked(self.store, self.thread, "correct approved row")
        untracked = self.store.append(self.thread, "user", "legacy or workflow source")
        reply = self.store.append(self.thread, "assistant", "older reply could embed private material")
        op, anchor = tracked(self.store, self.thread, "new", T1)
        grant = claim(self.store, self.thread, op, "new")
        for rejected in (selected(other), selected(untracked), selected(reply), selected(anchor),
                         replace(selected(valid), text_sha256=digest("old approval")), selected(valid)):
            with self.subTest(record=repr(rejected)):
                self.assertIsNone(view(self.store, replace(
                    grant, prior_user_texts=(selected(valid), rejected))))
        self.assertIsNone(view(self.store, replace(grant, current_text_sha256=digest("other text"))))
        self.assertIsNone(view(self.store, replace(grant, thread_id=self.other)))
        self.assertIsNone(view(self.store, replace(grant, attempt_id="Z" * 43)))
        self.assertIsNone(view(self.store, replace(grant, operation_id=str(uuid4()))))

    def test_historical_selection_count_and_total_utf8_budget_fail_closed(self):
        rows = [tracked(self.store, self.thread, "⬡" * 2000 + "🚪" * 1200)[1]
                for _ in range(MAX_PRIOR + 1)]
        current = "新消息"
        op, _ = tracked(self.store, self.thread, current, T1)
        grant = claim(self.store, self.thread, op, current)
        self.assertIsNotNone(view(self.store, replace(grant, prior_user_texts=tuple(map(selected, rows[:2])))))
        # 4 * (3*2000 + 4*1200) bytes are too large despite the character budget.
        for number in (4, MAX_PRIOR + 1):
            self.assertIsNone(view(self.store, replace(
                grant, prior_user_texts=tuple(map(selected, rows[:number])))))

    def test_expiry_retry_supersession_and_completion_never_return_older_attempt(self):
        op, _ = tracked(self.store, self.thread, "current", T1)
        grant = claim(self.store, self.thread, op, "current")
        self.assertIsNotNone(view(self.store, grant))
        self.assertIsNone(view(self.store, grant, at=DEADLINE))
        attempt = self.store.claim_turn(self.thread, op, retry=True, expected_attempts=1, now=DEADLINE)
        retry = replace(grant, attempt_id=attempt["attempt_id"])
        self.assertIsNone(view(self.store, grant, at=DEADLINE))
        self.assertIsNotNone(view(self.store, retry, at=DEADLINE))
        self.store.complete_turn_fenced(self.thread, op, retry.attempt_id, "synthesized", now=DEADLINE)
        self.assertIsNone(view(self.store, retry, at=DEADLINE))
        new_op, _ = tracked(self.store, self.thread, "next", T1)
        next_grant = claim(self.store, self.thread, new_op, "next")
        self.store.append(self.thread, "user", "more recent untracked local message")
        self.assertIsNone(view(self.store, next_grant))


class MobileModelContextDiskTests(unittest.TestCase):
    def test_cannot_reuse_a_context_for_another_attempt_after_database_reopen(self):
        with TemporaryDirectory() as temp:
            db = str(Path(temp) / "synthetic.sqlite")
            with closing(AssistantStore(db)) as owner:
                thread = owner.new_thread("已固定的合成会话")["id"]
                _, previous = tracked(owner, thread, "明示的一条历史")
                op, _ = tracked(owner, thread, "这条保持固定", T1)
                grant = claim(owner, thread, op, "这条保持固定", prior=(selected(previous),))
            with closing(AssistantStore(db)) as reopened:
                self.assertEqual(contents(view(reopened, grant)), [
                    {"role": "user", "text": "明示的一条历史"},
                    {"role": "user", "text": "这条保持固定"},
                ])
                attempt = reopened.claim_turn(thread, op, retry=True, expected_attempts=1, now=DEADLINE)
                reread = replace(grant, attempt_id=attempt["attempt_id"])
                self.assertIsNone(view(reopened, grant, at=DEADLINE))
                self.assertIsNotNone(view(reopened, reread, at=DEADLINE))


if __name__ == "__main__":
    unittest.main()

"""Opt-in legacy desktop fencing, tested without a real model or network."""

from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
import unittest
from uuid import uuid4

from assistant_api import AssistantAPI, MODEL_ERROR
from assistant_store import AssistantStore


BINDING = b"S" * 32
DESKTOP_QUESTION = "合成桌面问题"
DESKTOP_REPLY = "合成桌面答复"
PHONE_QUESTION = "仅手机会话的合成问题"
PHONE_REPLY = "仅手机会话的合成答复"


def new_operation():
    return str(uuid4())


class LegacyDesktopTurnFencingTests(unittest.TestCase):
    def setUp(self):
        temporary = self.enterContext(TemporaryDirectory(prefix="desktop-turn-fence-fixture-"))
        self.path = Path(temporary) / "workspace.sqlite"
        self.store = self.enterContext(closing(AssistantStore(self.path)))
        self.thread = self.store.new_thread("合成工作区对话")["id"]
        self.legacy_path = f"/api/assistant/threads/{self.thread}"

    def api(self, answer, *, enabled=True):
        api = AssistantAPI(self.store, "synthetic-unrouted-model",
                           legacy_turn_fencing=enabled)
        api._answer = answer
        return api

    def mobile_start(self, store, thread=None):
        thread = thread or self.thread
        op = new_operation()
        accepted = store.begin_mobile_model_turn(
            thread, op, PHONE_QUESTION, origin_binding=BINDING)
        self.assertTrue(accepted["created"])
        claim = store.claim_mobile_model_turn(
            thread, op, origin_binding=BINDING, expected_attempts=0)
        self.assertEqual(claim["ack"]["state"], "running")
        self.assertIsNotNone(claim["attempt_id"])
        return op, claim["attempt_id"]

    def complete_mobile(self, store, op, attempt, thread=None):
        return store.complete_mobile_model_turn(
            thread or self.thread, op, attempt, PHONE_REPLY, origin_binding=BINDING)

    @staticmethod
    def story(messages):
        return [(m["role"], m["text"]) for m in messages]

    def test_default_legacy_behavior_and_no_wire_opt_in(self):
        api = AssistantAPI(self.store, "synthetic-unrouted-model")
        api._answer = lambda _history, _notes: MODEL_ERROR
        result = api.handle("POST", self.legacy_path, {"text": DESKTOP_QUESTION})
        self.assertEqual(result, {"messages": self.store.history(self.thread)})
        self.assertEqual(self.story(result["messages"]),
                         [("user", DESKTOP_QUESTION), ("assistant", MODEL_ERROR)])
        with self.store._tx():
            self.assertEqual(self.store._db.execute(
                "SELECT count(*) FROM assistant_turn_operations").fetchone()[0], 0)
        with self.assertRaises(ValueError):
            api.handle("POST", self.legacy_path, {"text": "not accepted",
                                                  "legacy_turn_fencing": True})

    def test_opt_in_success_filters_both_mobile_origin_rows_and_preserves_shape(self):
        prior = self.store.append(self.thread, "user", "合成较早桌面内容")
        note = self.store.save_memory("桌面主人允许的合成全局记忆")
        phone = self.mobile_start(self.store)
        self.assertEqual(self.complete_mobile(self.store, *phone)["state"], "complete")
        other = self.store.new_thread("不同合成会话")["id"]
        self.store.append(other, "user", "不属于这个会话")
        sent = []

        def answer(history, notes):
            sent.append((history, notes))
            return DESKTOP_REPLY

        api = self.api(answer)
        result = api.handle("POST", self.legacy_path, {"text": DESKTOP_QUESTION})
        self.assertEqual(set(result), {"messages"})
        self.assertEqual(self.story(result["messages"]), [
            ("user", prior["text"]), ("user", DESKTOP_QUESTION), ("assistant", DESKTOP_REPLY)])
        self.assertEqual(len(sent), 1)
        self.assertEqual(self.story(sent[0][0]), self.story(result["messages"][:-1]))
        self.assertEqual(sent[0][1], [note])
        self.assertIn(("user", PHONE_QUESTION), self.story(self.store.history(self.thread)))
        self.assertIn(("assistant", PHONE_REPLY), self.story(self.store.history(self.thread)))

    def test_opt_in_model_failure_no_fake_reply_or_operation_metadata(self):
        api = self.api(lambda _history, _notes: MODEL_ERROR)
        result = api.handle("POST", self.legacy_path, {"text": DESKTOP_QUESTION})
        self.assertEqual(set(result), {"messages", "state"})
        self.assertEqual(result["state"], "unknown")
        self.assertEqual(self.story(result["messages"]), [("user", DESKTOP_QUESTION)])
        self.assertEqual(result["messages"], self.store.history(self.thread))
        with closing(AssistantStore(self.path)) as reopened:
            self.assertEqual(reopened.tracked_turns(self.thread), [])
            with reopened._tx():
                internal_id = reopened._db.execute(
                    "SELECT id FROM assistant_turn_operations WHERE thread_id=?",
                    (self.thread,)).fetchone()[0]
            self.assertTrue(internal_id.startswith("ld-"))
            for attempt_visible in (reopened.turn_status, reopened.claim_turn):
                with self.assertRaises(ValueError):
                    attempt_visible(self.thread, internal_id)

    def _desktop_race(self, *, same_thread):
        started, release = Event(), Event()
        outputs, errors = [], []

        def answer(_history, _notes):
            started.set()
            if not release.wait(4):
                raise RuntimeError("fixture did not release")
            return DESKTOP_REPLY

        api = self.api(answer)

        def desktop():
            try:
                outputs.append(api.handle("POST", self.legacy_path, {"text": DESKTOP_QUESTION}))
            except Exception as exc:
                errors.append(exc)

        worker = Thread(target=desktop, daemon=True)
        worker.start()
        with closing(AssistantStore(self.path)) as separate:
            try:
                self.assertTrue(started.wait(4))
                phone_thread = self.thread if same_thread else separate.new_thread(
                    "并发的另一会话")["id"]
                phone = self.mobile_start(separate, phone_thread)
            finally:
                release.set()
                worker.join(timeout=6)
            self.assertFalse(worker.is_alive())
            self.assertEqual(errors, [])
            self.assertEqual(len(outputs), 1)
            self.assertEqual(self.complete_mobile(separate, *phone, thread=phone_thread)["state"],
                             "complete")
            return outputs[0]

    def test_opt_in_drops_late_legacy_reply_and_never_returns_newer_mobile_prompt(self):
        result = self._desktop_race(same_thread=True)
        self.assertEqual(set(result), {"messages", "state"})
        self.assertEqual(result["state"], "superseded")
        self.assertEqual(self.story(result["messages"]), [("user", DESKTOP_QUESTION)])
        self.assertEqual(self.story(self.store.history(self.thread)), [
            ("user", DESKTOP_QUESTION), ("user", PHONE_QUESTION), ("assistant", PHONE_REPLY)])

    def test_separate_mobile_thread_does_not_supersede_desktop(self):
        result = self._desktop_race(same_thread=False)
        self.assertEqual(set(result), {"messages"})
        self.assertEqual(self.story(result["messages"]),
                         [("user", DESKTOP_QUESTION), ("assistant", DESKTOP_REPLY)])

    def test_newer_opt_in_desktop_turn_supersedes_older_mobile_attempt(self):
        phone = self.mobile_start(self.store)
        seen = []
        api = self.api(lambda history, _notes: seen.extend(self.story(history)) or DESKTOP_REPLY)
        result = api.handle("POST", self.legacy_path, {"text": DESKTOP_QUESTION})
        self.assertEqual(set(result), {"messages"})
        self.assertEqual(self.story(result["messages"]),
                         [("user", DESKTOP_QUESTION), ("assistant", DESKTOP_REPLY)])
        self.assertEqual(seen, [("user", DESKTOP_QUESTION)])
        self.assertEqual(self.complete_mobile(self.store, *phone)["state"], "superseded")
        self.assertEqual(self.story(self.store.history(self.thread)), [
            ("user", PHONE_QUESTION), ("user", DESKTOP_QUESTION), ("assistant", DESKTOP_REPLY)])


if __name__ == "__main__":
    unittest.main()

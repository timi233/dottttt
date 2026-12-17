"""Serial two-turn proof with real browser + pinned TLS, not a product route."""
from base64 import b64encode
from contextlib import closing
from hashlib import sha256
import json
import unittest
from unittest.mock import patch
from uuid import uuid4

from playwright.sync_api import Error as BrowserError

from assistant_store import AssistantStore
from evidence.mobile import test_outbound_enrolled_durable_browser as joint
from evidence.mobile.outbound_desktop_handoff_fixture import _database
from evidence.mobile.outbound_enrollment_fixture import SEND_ROUTE, _IdentityHandler, isolated_enrollment
from mobile_first_party_chat import REPLY_ROUTE
from mobile_first_party_send_bootstrap import BROWSER_CSRF_HEADER
from mobile_model_context import MobileModelContext, SelectedPriorUserText
from mobile_readonly_protocol import REDEEM_ROUTE


FIRST = "第一轮：周末碰头的合成标记是青松 731。"
FIRST_REPLY = "第一轮已确认。此回复不是下一轮模型输入。"
SECOND = "第二轮：请引用我刚才给的合成标记。"
SECOND_REPLY = "同一会话上一条用户消息的合成标记是青松 731。"
UNSELECTED = "同一会话内未获选的旧用户文字"
OTHER_THREAD = "其他会话的私有文字"
FILE = "不可读取的合成附件"
TOOL = "不可转交的合成工具输出及桌面记忆"


class TwoTurns(joint.DurableHarness, unittest.TestCase):
    def mount(self):
        self.sequence += 1
        home = self.root / f"fixture-{self.sequence}"
        home.mkdir()
        return self.enterContext(isolated_enrollment(enabled=True, room=home, certificate=self.cert,
            key=self.server_key, client_ca=self.desktop_ca, desktop_certificate=self.clients[0][0], consecutive=True))

    def read_exact(self, page, proof, turn, text):
        return self.post(page, REPLY_ROUTE, {
            "thread_id": self.identity.thread, "operation_id": turn, "prompt": text,
        }, {BROWSER_CSRF_HEADER: proof["reply_csrf"]})

    def seed_private(self):
        thread = self.identity.thread
        self.store.begin_turn(thread, str(uuid4()), UNSELECTED)
        self.store.begin_turn(self.other, str(uuid4()), OTHER_THREAD)
        self.store.append(thread, "assistant", TOOL)
        self.store.save_memory(TOOL)
        task = self.wb.new({"instruction": TOOL, "expected": 2})["batch_id"]
        self.wb.upload(task, {"event_id": "two-turn-decoy", "filename": "fixture-private.txt",
                             "data": b64encode(FILE.encode()).decode("ascii")})
        self.wb.link_chat_task(thread, {"task_id": task})
        return task

    def enrolled_first(self):
        context, handset = self.page()
        _, spectator = self.page()
        thread, turn = self.identity.thread, self.identity.turn
        phone = self.pair(handset)
        self.assertTrue(self.identity.share(self.owner, phone, thread, confirmed=True))
        self.assertFalse(self.identity.grant(self.owner, phone, thread, confirmed=True))
        self.assertFalse(self.identity.grant(self.owner, phone, thread, operation=str(uuid4()), confirmed=True))
        self.assertTrue(self.identity.grant(self.owner, phone, thread, operation=turn, confirmed=True))
        status, proof = self.boot(handset)
        self.assertEqual(status, 200)
        _, pending = self.claim(spectator)
        self.confirm(pending)
        self.assertTrue(self.post(spectator, REDEEM_ROUTE, {"claim": pending["claim"]})
                        == (200, {"state": "paired"}), "independent Chromium context did not pair")
        second, = (candidate for candidate in self.identity.phones(self.owner) if candidate != phone)
        self.assertTrue(self.identity.share(self.owner, second, thread, confirmed=True))
        self.denied(self.boot(spectator))
        self.denied(self.send(spectator, proof, operation=turn, body=FIRST))
        self.denied(self.desk("connect"))
        self.denied(self.desk("connect", {"operation_id": turn}, cert=1))
        return handset, spectator, phone, second, proof, turn, context

    def start(self, prompt, reply, provider=None, *, selected=None):
        worker = joint.PinnedWorker(self, prompt, reply, provider, prior_user_texts=selected)
        worker.worker.start()
        self.addCleanup(worker.close)
        self.assertEqual(worker.events.get(timeout=8), "desktop-connected")
        return worker

    def db_answers(self, selected_ids):
        path = _database(self.store)[0]
        with closing(AssistantStore(path)) as reopened, reopened._tx():
            self.assertTrue(_database(reopened) == _database(self.store), "not the same physical SQLite file")
            all_turns = reopened._db.execute("""
                SELECT op.id, op.thread_id, op.state, op.attempts, user.text AS prompt,
                    reply.text AS result, origin.origin_binding FROM assistant_turn_operations op
                JOIN assistant_mobile_turn_origins origin ON origin.operation_id=op.id
                JOIN assistant_messages user ON user.id=op.user_message_id AND user.thread_id=op.thread_id
                LEFT JOIN assistant_messages reply ON reply.id=op.assistant_message_id AND reply.thread_id=op.thread_id
                ORDER BY user.rowid
            """).fetchall()
        self.assertEqual([row["id"] for row in all_turns], list(selected_ids))
        self.assertTrue(all(row["thread_id"] == self.identity.thread for row in all_turns))
        self.assertTrue(all(len(row["origin_binding"]) == 32 for row in all_turns))
        self.assertEqual(len({bytes(row["origin_binding"]) for row in all_turns}), len(all_turns))
        return [(row["state"], row["attempts"], row["prompt"], row["result"]) for row in all_turns]

    def first_turn(self, enrolled, later):
        handset, spectator, phone, _second, proof, turn, _context = enrolled
        thread = self.identity.thread
        worker = self.start(FIRST, FIRST_REPLY)
        self.denied(self.send(handset, proof, operation=later, body=SECOND))
        self.assertEqual(self.send(handset, proof, operation=turn, body=FIRST), (200, {
            "state": "waiting", "desktop_online": True}))
        self.assertEqual(self.db_answers(()), [])
        worker.poll.set()
        self.assertEqual(worker.events.get(timeout=8), "provider-held")
        self.assertFalse(self.identity.allow_next(self.owner, phone, thread, turn, later, confirmed=True))
        worker.continue_provider.set()
        self.assertEqual(worker.events.get(timeout=8), ("finished", "complete", 200, True))
        self.assertFalse(self.identity.allow_next(self.owner, phone, thread, turn, later, confirmed=True))
        self.denied(self.read_exact(spectator, proof, turn, FIRST))
        self.assertEqual(self.read_exact(handset, proof, turn, FIRST), (200, {"state": "reply", "text": FIRST_REPLY}))
        self.assertEqual(self.db_answers((turn,)), [("complete", 1, FIRST, FIRST_REPLY)])
        self.assertEqual(worker.calls, 1)
        return worker

    def next_turn(self, enrolled, old_worker, followup):
        handset, spectator, phone, other_phone, old_proof, first, _context = enrolled
        thread = self.identity.thread
        self.assertFalse(self.identity.allow_next(self.owner, other_phone, thread, first, followup, confirmed=True))
        self.assertFalse(self.identity.allow_next(self.owner, phone, thread, first, followup, confirmed=False))
        self.assertTrue(self.identity.allow_next(self.owner, phone, thread, first, followup, confirmed=True))
        self.denied(old_worker.ask("finish", {"text": FIRST_REPLY}))
        self.denied(old_worker.ask("disconnect"))
        self.denied(self.desk("connect"))  # Retired unscoped wire format cannot hit new slot.
        status, proof = self.boot(handset)
        self.assertEqual(status, 200)
        self.assertTrue(proof["thread_id"] == old_proof["thread_id"] == thread
                        and proof["send_csrf"] != old_proof["send_csrf"] and proof["reply_csrf"] != old_proof["reply_csrf"])
        self.denied(self.send(handset, old_proof, operation=followup, body=SECOND))
        self.denied(self.read_exact(handset, old_proof, followup, SECOND))
        self.denied(self.send(handset, proof, operation=first, body=FIRST))
        self.denied(self.read_exact(handset, proof, first, FIRST))
        self.denied(self.send(spectator, proof, operation=followup, body=SECOND))
        self.denied(self.desk("connect", {"operation_id": followup}, cert=1))
        with self.store._tx():
            row = self.store._db.execute("SELECT user_message_id FROM assistant_turn_operations WHERE id=?",
                                         (first,)).fetchone()
        selected = (SelectedPriorUserText(row["user_message_id"], sha256(FIRST.encode()).hexdigest()),)
        return proof, selected

    def second_worker(self, side, first_worker, followup, proof, selected):
        handset, spectator, _phone, _other, _old, first, _context = side
        inputs = []

        def provider(context):
            if type(context) is not MobileModelContext:
                raise RuntimeError("wrong input type")
            inputs.append((tuple(dict(item) for item in context.history), context.memory))
            return SECOND_REPLY

        worker = self.start(SECOND, SECOND_REPLY, provider, selected=selected)
        self.assertTrue(worker.epoch == first_worker.epoch and worker.verified == first_worker.verified
                        and worker.scope.thread == first_worker.scope.thread
                        and worker.scope.device == first_worker.scope.device and worker.physical == first_worker.physical)
        self.denied(first_worker.ask("saved"))
        self.denied(first_worker.ask("finish", {"text": FIRST_REPLY}))
        self.denied(self.send(spectator, proof, operation=followup, body=SECOND))
        for _ in range(2):
            self.assertEqual(self.send(handset, proof, operation=followup, body=SECOND), (200, {
                "state": "waiting", "desktop_online": True}))
        self.assertEqual(self.db_answers((first,)), [("complete", 1, FIRST, FIRST_REPLY)])
        worker.poll.set()
        self.assertEqual(worker.events.get(timeout=8), "provider-held")
        self.denied(first_worker.ask("finish", {"text": FIRST_REPLY}))
        self.denied(self.desk("finish", {"operation_id": followup, "text": FIRST_REPLY}, cert=1))
        self.assertEqual(self.db_answers((first, followup)), [
            ("complete", 1, FIRST, FIRST_REPLY), ("running", 1, SECOND, None)])
        return worker, inputs

    def test_two_explicit_turns_share_only_one_selected_prior_user_row(self):
        task = self.seed_private()
        side = self.enrolled_first()
        handset, spectator, phone, _other, _old, first, context = side
        prior_cookies = context.cookies()
        followup = str(uuid4())
        first_worker = self.first_turn(side, followup)
        proof, selected = self.next_turn(side, first_worker, followup)
        worker, inputs = self.second_worker(side, first_worker, followup, proof, selected)
        worker.continue_provider.set()
        self.assertEqual(worker.events.get(timeout=8), ("finished", "complete", 200, True))
        self.assertEqual(inputs, [(({"role": "user", "text": FIRST}, {"role": "user", "text": SECOND}), ())])
        self.assertEqual(self.read_exact(handset, proof, followup, SECOND), (200, {"state": "reply", "text": SECOND_REPLY}))
        self.denied(self.read_exact(spectator, proof, followup, SECOND))
        self.assertEqual(self.send(handset, proof, operation=followup, body=SECOND), (200, {
            "state": "reply", "desktop_online": True}))
        self.assertFalse(self.identity.allow_next(self.owner, phone, self.identity.thread, followup, str(uuid4()),
                                                 confirmed=True))
        self.assertEqual(self.db_answers((first, followup)), [
            ("complete", 1, FIRST, FIRST_REPLY), ("complete", 1, SECOND, SECOND_REPLY)])
        self.assertEqual(worker.calls, 1)
        self.assertEqual(first_worker.calls, 1)
        self.assertTrue(context.cookies() == prior_cookies, "the browser switched session credentials between turns")
        self.assertEqual([row["text"] for row in self.store.history(self.other)], [OTHER_THREAD])
        self.assertIn(task, {item["task_id"] for item in self.wb.chat_task_links(self.identity.thread)["tasks"]})
        self.no_secrets_in_browser_storage(handset)
        self.no_secrets_in_browser_storage(spectator)

    def test_revoke_between_turns_keeps_first_history_and_regrant_has_no_implicit_second_slot(self):
        side = self.enrolled_first()
        handset, spectator, phone, _other, proof, first, _context = side
        followup = str(uuid4())
        old_worker = self.first_turn(side, followup)
        thread = self.identity.thread
        self.assertTrue(self.identity.revoke(self.owner, phone, thread, confirmed=True))
        self.assertFalse(self.identity.allow_next(self.owner, phone, thread, first, followup, confirmed=True))
        self.denied(self.send(handset, proof, operation=followup, body=SECOND))
        self.denied(self.read_exact(handset, proof, first, FIRST))
        self.assertTrue(self.identity.grant(self.owner, phone, thread, operation=first, confirmed=True))
        self.denied(self.boot(handset))
        self.denied(self.boot(spectator))
        self.denied(old_worker.ask("poll"))
        self.denied(self.desk("connect", {"operation_id": followup}))
        self.assertFalse(self.identity.allow_next(self.owner, phone, thread, first, followup, confirmed=True))
        self.assertEqual(self.db_answers((first,)), [("complete", 1, FIRST, FIRST_REPLY)])

    def test_revoke_during_second_provider_discards_late_reply_but_keeps_first(self):
        side = self.enrolled_first()
        handset, spectator, phone, _other, _proof, first, _context = side
        followup = str(uuid4())
        first_worker = self.first_turn(side, followup)
        proof, selected = self.next_turn(side, first_worker, followup)
        worker, inputs = self.second_worker(side, first_worker, followup, proof, selected)
        self.assertTrue(self.identity.revoke(self.owner, phone, self.identity.thread, confirmed=True))
        worker.continue_provider.set()
        self.assertEqual(worker.events.get(timeout=8), ("finished", None, 403, False))
        self.assertEqual(inputs, [(({"role": "user", "text": FIRST}, {"role": "user", "text": SECOND}), ())])
        self.denied(self.read_exact(handset, proof, followup, SECOND))
        self.denied(self.read_exact(spectator, proof, followup, SECOND))
        self.assertEqual(self.db_answers((first, followup)), [
            ("complete", 1, FIRST, FIRST_REPLY), ("running", 1, SECOND, None)])

    def test_second_send_lost_after_acceptance_gets_exact_reply_without_resend(self):
        # Drop the HTTP response after the real, isolated adapter accepts SEND.
        # Recover over a new TLS connection using REPLY, not a new SEND.
        side = self.enrolled_first()
        handset, spectator, _phone, _other, _old, first, _context = side
        followup = str(uuid4())
        first_worker = self.first_turn(side, followup)
        proof, selected = self.next_turn(side, first_worker, followup)
        worker = self.start(SECOND, SECOND_REPLY, selected=selected)
        index = len(self.observed)
        accepted = []
        original = _IdentityHandler._write

        def lose_send_receipt(handler, replay):
            if handler.server is self.phone and handler.path == SEND_ROUTE and replay.status == 200:
                accepted.append(replay.body)
                handler.close_connection = True
                return
            return original(handler, replay)

        with patch.object(_IdentityHandler, "_write", lose_send_receipt):
            with self.assertRaises(BrowserError):
                self.send(handset, proof, operation=followup, body=SECOND)
        self.assertEqual(len(accepted), 1)
        self.assertEqual(json.loads(accepted[0]), {"state": "waiting", "desktop_online": True})
        self.assertEqual(self.db_answers((first,)), [("complete", 1, FIRST, FIRST_REPLY)])
        worker.poll.set()
        self.assertEqual(worker.events.get(timeout=8), "provider-held")
        worker.continue_provider.set()
        self.assertEqual(worker.events.get(timeout=8), ("finished", "complete", 200, True))
        self.assertEqual(self.read_exact(handset, proof, followup, SECOND),
                         (200, {"state": "reply", "text": SECOND_REPLY}))
        self.assertEqual(self.observed[index:], [
            ("POST", self.phone.origin + SEND_ROUTE), ("POST", self.phone.origin + REPLY_ROUTE)])
        self.denied(self.read_exact(spectator, proof, followup, SECOND))
        self.assertEqual(self.db_answers((first, followup)), [
            ("complete", 1, FIRST, FIRST_REPLY), ("complete", 1, SECOND, SECOND_REPLY)])
        self.assertEqual((first_worker.calls, worker.calls), (1, 1))

    def test_bad_prior_from_another_thread_never_reaches_provider_or_browser(self):
        self.seed_private()
        side = self.enrolled_first()
        handset, _spectator, _phone, _other, _prior_proof, first, _context = side
        followup = str(uuid4())
        first_worker = self.first_turn(side, followup)
        proof, selected = self.next_turn(side, first_worker, followup)
        foreign, = self.store.history(self.other)
        bad_selection = selected + (SelectedPriorUserText(foreign["id"], sha256(OTHER_THREAD.encode()).hexdigest()),)

        def never(_wrong):
            self.fail("an invalid cross-thread selection reached the provider")

        worker = self.start(SECOND, SECOND_REPLY, never, selected=bad_selection)
        self.assertEqual(self.send(handset, proof, operation=followup, body=SECOND), (200, {
            "state": "waiting", "desktop_online": True}))
        worker.poll.set()
        self.assertEqual(worker.events.get(timeout=8), ("finished", None, 200, False))
        self.assertEqual(worker.calls, 0)
        self.denied(self.read_exact(handset, proof, followup, SECOND))
        self.assertEqual(self.db_answers((first, followup)), [
            ("complete", 1, FIRST, FIRST_REPLY), ("running", 1, SECOND, None)])

    def test_second_approved_turn_without_history_sees_only_current_prompt(self):
        self.seed_private()
        side = self.enrolled_first()
        handset, spectator, _phone, _other, _old, first, _context = side
        followup = str(uuid4())
        first_worker = self.first_turn(side, followup)
        proof, _not_approved_for_model = self.next_turn(side, first_worker, followup)
        no_history_reply = "未提供上一条消息，无法核对合成标记。"
        observed = []

        def provider(context):
            self.assertIs(type(context), MobileModelContext)
            observed.append((tuple(dict(item) for item in context.history), context.memory))
            return no_history_reply

        worker = self.start(SECOND, no_history_reply, provider, selected=())
        self.assertEqual(self.send(handset, proof, operation=followup, body=SECOND),
                         (200, {"state": "waiting", "desktop_online": True}))
        worker.poll.set()
        self.assertEqual(worker.events.get(timeout=8), "provider-held")
        worker.continue_provider.set()
        self.assertEqual(worker.events.get(timeout=8), ("finished", "complete", 200, True))
        self.assertEqual(observed, [(({"role": "user", "text": SECOND},), ())])
        self.assertEqual(self.read_exact(handset, proof, followup, SECOND),
                         (200, {"state": "reply", "text": no_history_reply}))
        self.denied(self.read_exact(spectator, proof, followup, SECOND))
        self.assertEqual(self.db_answers((first, followup)), [
            ("complete", 1, FIRST, FIRST_REPLY), ("complete", 1, SECOND, no_history_reply)])
        self.assertEqual(worker.calls, 1)

    def test_stale_text_confirmation_refuses_even_with_right_prior_message_id(self):
        side = self.enrolled_first()
        handset, spectator, _phone, _other, _old, first, _context = side
        followup = str(uuid4())
        first_worker = self.first_turn(side, followup)
        proof, (selected,) = self.next_turn(side, first_worker, followup)
        stale = (SelectedPriorUserText(selected.message_id, sha256((FIRST + "！").encode()).hexdigest()),)

        def never(_context):
            self.fail("stale approval reached the provider")

        worker = self.start(SECOND, SECOND_REPLY, never, selected=stale)
        self.assertEqual(self.send(handset, proof, operation=followup, body=SECOND),
                         (200, {"state": "waiting", "desktop_online": True}))
        worker.poll.set()
        self.assertEqual(worker.events.get(timeout=8), ("finished", None, 200, False))
        self.assertEqual(worker.calls, 0)
        self.denied(self.read_exact(handset, proof, followup, SECOND))
        self.denied(self.read_exact(spectator, proof, followup, SECOND))
        self.assertEqual(self.db_answers((first, followup)), [
            ("complete", 1, FIRST, FIRST_REPLY), ("running", 1, SECOND, None)])

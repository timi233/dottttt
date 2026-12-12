"""Actual private SQLite owner/consent/turn stores, exclusively synthetic fixtures."""
from concurrent.futures import ThreadPoolExecutor
from copy import copy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from assistant_store import AssistantStore, utc
from mobile_first_party_context import CONTEXT_APPROVAL_SECONDS, open_first_party_context
from mobile_model_context import MAX_PRIOR, SelectedPriorUserText, TrustedTurnSelection
from mobile_model_live_consent import MobileModelLiveConsent
from mobile_model_owner_control import open_mobile_model_owner_control
from mobile_owner_workspace import open_mobile_owner_workspace
from mobile_readonly_protocol import TrustedMobileEndpoint
from server import Workbench


def digest(text):
    return sha256(text.encode("utf-8")).hexdigest()


class FirstPartyHistoryTests(TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.path = root / "chat.sqlite"
        self.store = AssistantStore(self.path)
        self.addCleanup(self.store.close)
        self.wb = Workbench(self.path)
        self.addCleanup(self.wb.close)
        self.ready = True
        self.workspace = open_mobile_owner_workspace(enabled=True, assistant=self.store, workbench=self.wb,
            private_transport_ready=lambda: self.ready,
            # Synthetic temp-only verifier, not evidence for native Windows ACL.
            verify_private_directory=lambda p: p.parent.samefile(root))
        self.addCleanup(self.workspace.stop)
        self.endpoint = TrustedMobileEndpoint("https://127.0.0.1:49159")
        self.consent = MobileModelLiveConsent(self.workspace._grants, endpoint=self.endpoint,
            binding_key=b"s" * 32, enabled=True)
        self.control = open_mobile_model_owner_control(enabled=True, workspace=self.workspace, consent=self.consent)
        self.thread = self.store.new_thread("合成会话一")["id"]
        self.other = self.store.new_thread("另一个合成会话")["id"]
        self.session = self.pair(self.thread, self.other)
        self.auth = self.authority(self.session, self.thread)
        self.reader = self.reader_for()
        self.assertIsNotNone(self.reader)

    def reader_for(self, store=None):
        return open_first_party_context(enabled=True, owner_control=self.control, assistant=store or self.store)

    def pair(self, *threads):
        sessions = self.workspace._sessions
        claim = sessions.claim_invite(sessions.new_invite())
        self.assertTrue(sessions.approve_pair(sessions.pending_pair().pair_id, claim.comparison_code))
        device = sessions.redeem_claim(claim.claim_secret)
        self.assertTrue(self.workspace.replace_status_scope(device.device_id,
                                                             thread_ids=frozenset(threads), confirmed=True))
        return device

    def authority(self, device, thread):
        receipt = self.consent.grant_send(device.device_id, thread, confirmed=True)
        self.assertIsNotNone(receipt)
        with self.consent.submission(received_on=self.endpoint, origin=self.endpoint.origin,
                session_secret=device.session_secret, csrf_secret=device.csrf_secret,
                thread_id=thread, consent_reference=receipt.reference) as authority:
            self.assertIsNotNone(authority)
            return authority

    def start(self, text, *, authority=None, selected=(), now=None):
        auth = authority or self.auth
        thread = auth._thread_id
        operation = str(uuid4())
        self.assertTrue(self.store.begin_mobile_model_turn(
            thread, operation, text, origin_binding=auth.origin_binding, now=now)["created"])
        attempt = self.store.claim_mobile_model_turn(
            thread, operation, origin_binding=auth.origin_binding, expected_attempts=0, now=now)["attempt_id"]
        self.assertIsNotNone(attempt)
        return TrustedTurnSelection(thread, operation, attempt, digest(text), tuple(selected))

    def earlier(self, text, *, authority=None, reply="助手旧回复：不可加入模型上下文"):
        auth = authority or self.auth
        selected = self.start(text, authority=auth)
        result = self.store.complete_mobile_model_turn(selected.thread_id, selected.operation_id,
            selected.attempt_id, reply, origin_binding=auth.origin_binding)
        self.assertEqual(result["state"], "complete")
        return self.source(selected)

    def source(self, selection):
        row = self.store.turn_status(selection.thread_id, selection.operation_id)["user_message"]
        return SelectedPriorUserText(row["id"], digest(row["text"]))

    def approve(self, selection, authority=None):
        return self.reader.approve(authority or self.auth, selection, confirmed=True)

    def test_disabled_never_reads_and_explicit_separate_confirmation_is_required(self):
        with patch.object(type(self.workspace), "_ready", side_effect=AssertionError("opened disabled scope")):
            for enabled in (False, None, 1, "yes"):
                self.assertIsNone(open_first_party_context(enabled=enabled,
                    owner_control=self.control, assistant=self.store))
        previous = self.earlier("早上见面地点是北楼")
        request = self.start("上次在哪见面？", selected=(previous,))
        with patch.object(type(self.reader), "_snapshot", side_effect=AssertionError("read before local consent")):
            for confirmed in (False, None, 1, "yes"):
                self.assertIsNone(self.reader.approve(self.auth, request, confirmed=confirmed))
            self.assertIsNone(self.reader.consume(self.auth, object()))

    def test_exact_earlier_user_rows_in_order_and_prompt_once_with_no_implicit_data(self):
        self.store.save_memory("合成全局记忆，不要进入上下文")
        with self.store._tx(True):
            self.store._db.execute("CREATE TABLE synthetic_file_probe (payload TEXT)")
            self.store._db.execute("INSERT INTO synthetic_file_probe VALUES ('合成附件内容')")
        first = self.earlier("第一次集合地点：北楼")
        self.earlier("未经选择的同一会话文字")
        second = self.earlier("第二次集合时间：九点")
        request = self.start("地点和时间分别是什么？", selected=(second, first))
        reads = []
        self.store._db.set_trace_callback(reads.append)
        self.addCleanup(self.store._db.set_trace_callback, None)
        approval = self.approve(request)
        self.assertIsNotNone(approval)
        self.assertIsNone(self.approve(request), "double confirmation must not create a second permit")
        self.assertNotIn(request.operation_id, repr(approval))
        context = self.reader.consume(self.auth, approval)
        self.assertEqual(tuple(map(dict, context.history)), (
            {"role": "user", "text": "第一次集合地点：北楼"},
            {"role": "user", "text": "第二次集合时间：九点"},
            {"role": "user", "text": "地点和时间分别是什么？"},
        ))
        self.assertEqual(context.memory, ())
        self.assertNotIn("地点", repr(context))
        with self.assertRaises(TypeError):
            context.history[0]["text"] = "x"
        self.assertTrue(all("assistant_memory" not in sql and "synthetic_file_probe" not in sql for sql in reads))
        self.assertIsNone(self.reader.consume(self.auth, approval))
        self.assertIsNone(self.approve(request), "used attempts cannot be double approved")

    def test_database_session_thread_and_consent_generation_are_not_interchangeable(self):
        other_db = AssistantStore(self.path.parent / "another.sqlite")
        self.addCleanup(other_db.close)
        self.assertIsNone(self.reader_for(other_db))
        cross_thread = self.authority(self.session, self.other)
        other_source = self.earlier("别的会话的合成内容", authority=cross_thread)
        second_device = self.authority(self.pair(self.thread), self.thread)
        second_source = self.earlier("同一会话但另一台设备", authority=second_device)
        local_prior = self.earlier("已授权的当前来件")
        request = self.start("请求", selected=(local_prior,))
        for wrong in (other_source, second_source):
            self.assertIsNone(self.approve(replace(request, prior_user_texts=(local_prior, wrong))))
        approval = self.approve(request)
        self.assertIsNotNone(approval)
        self.assertIsNone(self.reader.consume(second_device, approval))
        self.assertIsNone(self.reader.consume(self.auth, copy(approval)))
        self.assertIsNone(self.reader_for().consume(self.auth, approval))
        self.assertTrue(self.consent.revoke_send(self.session.device_id, self.thread))
        newer = self.authority(self.session, self.thread)
        self.assertIsNone(self.reader.consume(self.auth, approval))
        self.assertIsNone(self.reader.consume(newer, approval))
        self.assertIsNone(self.approve(request, newer))
        new_request = self.start("新一代的输入", authority=newer, selected=(local_prior,))
        self.assertIsNone(self.approve(new_request, newer), "only same active generation's history qualifies")

    def test_rejects_prior_assistant_desktop_unfinished_and_forged_rows(self):
        known = self.earlier("合法来源")
        assistant_row = self.store.append(self.thread, "assistant", "助手输出含合成私密线索")
        desktop_op = str(uuid4())
        desktop_row = self.store.begin_turn(self.thread, desktop_op, "桌面未批准来源")["turn"]["user_message"]
        active = self.start("未完的旧手机问题")
        active_source = self.source(active)
        selection = self.start("本次合成问题", selected=(known,))
        rejects = (
            (known, replace(known, text_sha256=digest("same ID, altered line"))),
            (known, SelectedPriorUserText("f" * 32, known.text_sha256)),
            (known, SelectedPriorUserText(assistant_row["id"], digest(assistant_row["text"]))),
            (known, SelectedPriorUserText(desktop_row["id"], digest(desktop_row["text"]))),
            (known, active_source),
            (known,) * (MAX_PRIOR + 1),
            (known, self.source(selection)),
        )
        for rows in rejects:
            with self.subTest(length=len(rows), last=rows[-1].message_id):
                self.assertIsNone(self.approve(replace(selection, prior_user_texts=rows)))
        history = self.reader.consume(self.auth, self.approve(selection))
        self.assertEqual(tuple(x["text"] for x in history.history), ("合法来源", "本次合成问题"))

    def test_current_message_repeated_in_past_is_denied_not_duplicated(self):
        past = self.earlier("这句话之前已发送")
        current = self.start("这句话之前已发送", selected=(past,))
        self.assertIsNone(self.approve(current))

    def test_approved_prompt_history_and_attempt_must_be_unchanged_at_consumption(self):
        past = self.earlier("有效的旧文字")
        current = self.start("本次已批准的题", selected=(past,))
        bad_attempt = "A" * 43
        self.assertIsNone(self.approve(replace(current, attempt_id=bad_attempt)))
        self.assertIsNone(self.approve(replace(current, current_text_sha256=digest("不同的题"))))
        permit = self.approve(current)
        self.assertIsNotNone(permit)
        with self.store._tx(True):
            self.store._db.execute("UPDATE assistant_messages SET text=? WHERE id=?",
                                   ("权限确认之后被改了的旧文字", past.message_id))
        self.assertIsNone(self.reader.consume(self.auth, permit))
        self.assertIsNone(self.reader.consume(self.auth, permit))

    def test_freshness_lease_supersession_and_shutdown_each_fail_closed(self):
        first = self.earlier("合成记录")
        current = self.start("仍进行中的合成操作", selected=(first,))
        with patch("mobile_first_party_context.monotonic", return_value=100.0):
            permit = self.approve(current)
        self.assertIsNotNone(permit)
        with patch("mobile_first_party_context.monotonic", return_value=100.0 + CONTEXT_APPROVAL_SECONDS):
            self.assertIsNone(self.reader.consume(self.auth, permit))
        with patch("mobile_first_party_context.utc",
                   return_value=utc(datetime.now(timezone.utc) - timedelta(minutes=1))):
            self.assertIsNone(self.approve(current))
        with patch("mobile_first_party_context.utc",
                   return_value=utc(datetime.now(timezone.utc) + timedelta(minutes=3))):
            self.assertIsNone(self.approve(current))
        permit2 = self.approve(current)
        self.assertIsNotNone(permit2)
        new = self.start("更新的合成操作", selected=(first,))
        self.assertIsNone(self.reader.consume(self.auth, permit2))
        permit3 = self.approve(new)
        self.assertIsNotNone(permit3)
        self.ready = False
        self.assertIsNone(self.reader.consume(self.auth, permit3))

    def test_current_and_history_share_byte_and_character_budgets(self):
        ascii_1 = self.earlier("a" * 8000)
        ascii_2 = self.earlier("b" * 8000)
        exactly = self.start("c" * 4000, selected=(ascii_1, ascii_2))
        self.assertIsNotNone(self.reader.consume(self.auth, self.approve(exactly)))
        self.assertIsNone(self.approve(self.start("c" * 4001, selected=(ascii_1, ascii_2))))
        utf_1 = self.earlier("甲" * 8000)
        utf_2 = self.earlier("乙" * 8000)
        self.assertIsNone(self.approve(self.start("丙", selected=(utf_1, utf_2))))
        emoji = self.earlier("🐸" * 8000)
        byte_maximum = self.start("丙" * 256, selected=(emoji,))
        self.assertIsNotNone(self.reader.consume(self.auth, self.approve(byte_maximum)))
        self.assertIsNone(self.approve(self.start("丙" * 256 + "!", selected=(emoji,))))

    def test_permit_expiring_while_reading_cannot_emit_context(self):
        past = self.earlier("较早的合成资料")
        with patch("mobile_first_party_context.monotonic", side_effect=[100.0, 100.1]):
            permit = self.approve(self.start("解释上一条", selected=(past,)))
        self.assertIsNotNone(permit)
        with patch("mobile_first_party_context.monotonic", side_effect=[
                100.2, 100.0 + CONTEXT_APPROVAL_SECONDS]):
            self.assertIsNone(self.reader.consume(self.auth, permit))

    def test_same_permit_concurrent_workers_disclose_once(self):
        past = self.earlier("刚才聊过的内容")
        permit = self.approve(self.start("继续聊", selected=(past,)))
        with ThreadPoolExecutor(max_workers=2) as pool:
            runs = [pool.submit(self.reader.consume, self.auth, permit) for _ in range(2)]
            hits = [f.result(timeout=4) for f in runs]
        self.assertEqual(sum(x is not None for x in hits), 1)


if __name__ == "__main__":
    import unittest
    unittest.main()

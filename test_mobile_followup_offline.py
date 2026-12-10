"""Exercise the offline phone follow-up against actual local SQLite components."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_api import AssistantAPI, OFFLINE
from assistant_store import AssistantStore
from mobile_followup_offline import OfflineMobileFollowup
from mobile_grants import MobileGrantStore
from mobile_sessions import IDLE_SESSION_TTL_S, MobileSessionStore

SCOPE = "isolated_offline_followup"
OP = "f329d348-7a3c-4ba2-be87-936c3c96152b"
OTHER_OP = "16ecff88-f895-4177-aec5-af0c7f579d33"
USER_TEXT = "请把刚才的合成订单备注接着说明"
KEEP_PRIVATE = "另一个对话的合成内容，手机不该收到。"


class MobileOfflineFollowupTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.now = 100
        self.store = AssistantStore(str(self.directory / "assistant.fixture.sqlite"))
        self.addCleanup(self.store.close)
        self.api = AssistantAPI(self.store)
        self.sessions = self.open_sessions()
        self.grants = MobileGrantStore(self.sessions)
        self.first = self.store.new_thread("合成对话甲")["id"]
        self.second = self.store.new_thread("合成对话乙")["id"]
        self.store.append(self.first, "user", "合成桌面会话原文也不能整体导出")
        self.store.append(self.second, "user", KEEP_PRIVATE)
        self.a, self.b = self.pair(self.first), self.pair(self.second)
        self.bridge = self.open_bridge()

    def open_sessions(self):
        return MobileSessionStore(self.directory / "mobile.fixture.sqlite", SCOPE, now=lambda: self.now)

    def open_bridge(self, *, enabled=True):
        return OfflineMobileFollowup(self.grants, self.api, workspace_scope=SCOPE, enabled=enabled)

    def pair(self, thread_id):
        claim = self.sessions.claim_invite(self.sessions.new_invite())
        pair = self.sessions.pending_pair()
        self.assertTrue(self.sessions.approve_pair(pair.pair_id, claim.comparison_code))
        device = self.sessions.redeem_claim(claim.claim_secret)
        self.assertTrue(self.grants.replace(device.device_id, thread_ids=frozenset({thread_id})))
        return device

    def prepare(self, device, thread_id):
        ref = self.bridge.grant_send(device.device_id, thread_id, confirmed=True)
        self.assertRegex(ref, r"^[0-9a-f]{32}$")
        return ref

    def send(self, device, thread_id, ref, *, client_id=OP, text=USER_TEXT, **overrides):
        args = {"session_secret": device.session_secret, "csrf_secret": device.csrf_secret,
                "thread_id": thread_id, "consent_ref": ref, "client_id": client_id,
                "text": text, "trusted_origin": True}
        args.update(overrides)
        return self.bridge.send(**args)

    def test_default_consent_and_scope_make_no_chat_side_effects(self):
        disabled = self.open_bridge(enabled=False)
        self.assertIsNone(disabled.grant_send(self.a.device_id, self.first, confirmed=True))
        invalid = "a" * 32
        self.assertIsNone(disabled.send(self.a.session_secret, self.a.csrf_secret, self.first,
                                        invalid, OP, USER_TEXT, trusted_origin=True))
        self.assertIsNone(self.bridge.grant_send(self.a.device_id, self.first))
        self.assertIsNone(self.bridge.grant_send(self.a.device_id, self.second, confirmed=True))
        self.assertIsNone(self.send(self.a, self.first, invalid))  # status permission only
        info = self.prepare(self.a, self.first)
        self.assertIsNone(self.send(self.a, self.second, info))
        self.assertIsNone(self.send(self.b, self.first, info))
        self.assertIsNone(self.send(self.a, self.first, info, csrf_secret=self.b.csrf_secret))
        self.assertIsNone(self.send(self.a, self.first, info, trusted_origin=False))
        self.assertEqual(len(self.store.history(self.first)), 1)
        self.assertEqual(len(self.store.history(self.second)), 1)

    def test_continue_in_same_desktop_thread_with_bounded_offline_receipt(self):
        info = self.prepare(self.a, self.first)
        with patch("assistant_api.http.client.HTTPConnection", side_effect=AssertionError) as outbound:
            reply = self.send(self.a, self.first, info)
        outbound.assert_not_called()
        self.assertEqual(reply, {"state": "saved_without_model", "reply": OFFLINE})
        self.assertNotIn(USER_TEXT, str(reply))
        self.assertNotIn(KEEP_PRIVATE, str(reply))
        self.assertEqual([r["text"] for r in self.store.history(self.first)], [
            "合成桌面会话原文也不能整体导出", USER_TEXT, OFFLINE])
        self.assertEqual([r["text"] for r in self.store.history(self.second)], [KEEP_PRIVATE])
        self.assertEqual(self.store.proposals(self.first), [])
        self.assertEqual(self.store.reminders(), [])
        self.assertEqual(self.store.followups(), [])

    def test_retransmission_and_database_reopen_do_not_duplicate(self):
        info = self.prepare(self.a, self.first)
        with ThreadPoolExecutor(max_workers=3) as pool:
            views = list(pool.map(lambda _i: self.send(self.a, self.first, info), range(3)))
        self.assertEqual(views, [{"state": "saved_without_model", "reply": OFFLINE}] * 3)
        self.assertIsNone(self.send(self.a, self.first, info, text="同一个键不能改文字"))
        self.sessions = self.open_sessions()  # same on-disk consent and operations
        self.grants = MobileGrantStore(self.sessions)
        reopened = AssistantStore(str(self.directory / "assistant.fixture.sqlite"))
        self.addCleanup(reopened.close)
        self.api = AssistantAPI(reopened)
        self.bridge = self.open_bridge()
        self.assertEqual(self.send(self.a, self.first, info), views[0])
        self.assertEqual(len(reopened.history(self.first)), 3)

    def test_device_specific_and_thread_specific_idempotency(self):
        self.assertTrue(self.grants.replace(self.b.device_id,
            thread_ids=frozenset({self.first, self.second})))
        first_a = self.prepare(self.a, self.first)
        first_b = self.prepare(self.b, self.first)
        second_b = self.prepare(self.b, self.second)
        self.assertIsNotNone(self.send(self.a, self.first, first_a))
        self.assertIsNotNone(self.send(self.b, self.first, first_b, text="另一台设备的同一客户端键"))
        self.assertIsNotNone(self.send(self.b, self.second, second_b))
        self.assertEqual(len(self.store.history(self.first)), 5)
        self.assertEqual(len(self.store.history(self.second)), 3)

    def test_revocation_no_revival_under_same_frozen_time(self):
        info = self.prepare(self.a, self.first)
        self.assertIsNotNone(self.send(self.a, self.first, info))
        self.assertTrue(self.bridge.revoke_send(self.a.device_id, self.first))
        self.assertEqual(self.grants.resolve(SCOPE, self.a.device_id).thread_ids, frozenset({self.first}))
        self.assertIsNone(self.send(self.a, self.first, info))
        ref2 = self.prepare(self.a, self.first)
        # Even replacing the exact same status grants invalidates write consent.
        self.assertTrue(self.grants.replace(self.a.device_id, thread_ids=frozenset({self.first})))
        self.assertIsNone(self.send(self.a, self.first, ref2))
        ref3 = self.prepare(self.a, self.first)
        self.assertNotEqual(ref3, ref2)
        self.assertIsNone(self.send(self.a, self.first, ref2, client_id=OTHER_OP))
        self.assertIsNotNone(self.send(self.a, self.first, ref3))  # same accepted op, no duplicate
        self.assertTrue(self.sessions.revoke(self.a.device_id))
        self.assertIsNone(self.send(self.a, self.first, ref3, client_id=OTHER_OP))
        self.assertEqual(len(self.store.history(self.first)), 3)

    def test_invalid_text_expiry_and_configured_models_remain_denied(self):
        info = self.prepare(self.a, self.first)
        self.assertIsNone(self.send(self.a, self.first, info, text="\x00input"))
        self.assertIsNone(self.send(self.a, self.first, info, text="文" * 8001))
        self.assertIsNone(self.send(self.a, self.first, info, client_id="invalid"))
        self.api.model = "unapproved-model-fixture"
        with patch("assistant_api.http.client.HTTPConnection", side_effect=AssertionError) as outbound:
            self.assertIsNone(self.send(self.a, self.first, info))
            self.assertIsNone(self.open_bridge().grant_send(self.a.device_id, self.first, confirmed=True))
        outbound.assert_not_called()
        self.api.model = None
        self.now += IDLE_SESSION_TTL_S
        self.assertIsNone(self.send(self.a, self.first, info))
        self.assertEqual(len(self.store.history(self.first)), 1)


if __name__ == "__main__":
    unittest.main()

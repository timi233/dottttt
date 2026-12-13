"""Current single-field owner recall. No live providers or user data."""
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from assistant_api import AssistantAPI, OFFLINE, ROOT, _preference_values
from assistant_desktop import AssistantAPI as DesktopClient
from assistant_store import AssistantStore
from test_memory_tracked_restart import _recording_model
from test_task_alerts import running_service


M = ROOT + "/memory"
NOTE = "早餐偏好 / Breakfast preference: Rice"
ZH = "你还记得我的早餐偏好吗？"
EN = "What's my breakfast preference?"


class PreferenceRecallTests(unittest.TestCase):
    def setUp(self):
        self.store = self.enterContext(closing(AssistantStore(":memory:")))
        self.api = AssistantAPI(self.store, model="fixture")
        self.route = ROOT + "/threads/" + self.store.new_thread("fixture")["id"]
        self.model = self.enterContext(patch.object(self.api, "_model_response",
                                                  side_effect=AssertionError("unexpected inference")))

    def ask(self, text):
        return self.api.handle("POST", self.route, {"text": text})["messages"][-1]["text"]

    def test_current_owner_recall_in_both_languages(self):
        self.store.save_memory(NOTE)
        for q in (ZH, "我的早餐偏好是什么？", "请问，我的早餐偏好是啥来着？",
                  "还记得我保存的早餐偏好是什么吗", "你记得我的早餐偏好么？", "我的已保存的早餐偏好是什么"):
            with self.subTest(q=q):
                self.assertEqual(self.ask(q), "已保存的早餐偏好：Rice")
        for q in (EN, "What is my breakfast preference?", "What’s my saved breakfast preference again?",
                  "Do you remember my breakfast preference?", "Do you still remember my saved breakfast preference?",
                  "Please remind me of my breakfast preference.", "Can you remind me what my breakfast preference is?"):
            with self.subTest(q=q):
                self.assertEqual(self.ask(q), "Saved breakfast preference: Rice")
        self.model.assert_not_called()

    def test_exact_tag_current_only_and_unambiguous(self):
        self.store.save_memory("和风饮品偏好：Tea")
        self.assertEqual(self.ask("我保存的和风饮品偏好是什么？"), "已保存的和风饮品偏好：Tea")
        self.store.save_memory("小组早餐偏好：Sushi")
        self.store.save_memory("早餐偏好说明：Yogurt")
        self.assertIn("没找到", self.ask(ZH))
        nested = self.store.save_memory("偏好：早餐偏好：Nested: this is not an atomic value")
        self.assertIn("没找到", self.ask(ZH))
        self.store.delete_memory(nested["id"])
        self.store.save_memory("记忆[饮品偏好]：Tea")
        self.assertEqual(self.ask("我的饮品偏好是啥？"), "已保存的饮品偏好：Tea")
        self.store.save_memory("饮品偏好：Tea")
        self.assertIn("多条", self.ask("我的饮品偏好是什么？"))
        self.store.save_memory("记忆[早餐偏好]：Food\nOther")
        self.assertIn("没找到", self.ask(ZH))
        self.model.assert_not_called()

    def test_alias_cannot_launder_a_foreign_or_noncurrent_label(self):
        for alias in ("同事的早餐偏好", "以前的早餐偏好", "访客早餐偏好", "示例早餐偏好", "Alice's preference",
                      "Guest preference", "Previous preference", "My old preference", "Their preference",
                      "Third field / Fourth field", ""):
            for label, q, missing in (("早餐偏好", ZH, "没找到"), ("Breakfast preference", EN, "couldn't verify")):
                for fields in (alias + " / " + label, label + " / " + alias):
                    with self.subTest(fields=fields):
                        item = self.store.save_memory(fields + ": FOREIGN")
                        self.assertIn(missing, self.ask(q))
                        self.store.delete_memory(item["id"])
        self.store.save_memory(NOTE)
        self.store.save_memory("早餐偏好 / Sam’s preference: Noodles")
        self.assertIn("多条", self.ask(ZH))

    def test_group_scope_in_either_alias_is_not_a_personal_fact(self):
        form = ("Use only my saved preferences. For missing fields, return UNKNOWN. One line per label.\n"
                "T: What is my saved breakfast preference?")
        for subject in ("家庭", "团队", "全家", "室友", "邻居", "亲友", "家属", "同学", "群组", "部门"):
            with self.subTest(subject=subject):
                item = self.store.save_memory(f"偏好：{subject}早餐偏好 / Breakfast preference: FOREIGN")
                self.assertIn("couldn't verify", self.ask(EN))
                with patch.object(self.api, "_model_response", return_value="T: FOREIGN"):
                    self.assertEqual(self.ask(form), "T: UNKNOWN")
                self.store.delete_memory(item["id"])
        for subject in ("Team", "My family", "Household", "Parents", "Staff", "OUR", "Office",
                        "Team-wide", "Shared_Group", "Co-worker", "my neighbour"):
            with self.subTest(subject=subject):
                item = self.store.save_memory(f"{subject} breakfast preference / 早餐偏好: FOREIGN")
                self.assertIn("没找到", self.ask(ZH))
                self.store.delete_memory(item["id"])

    def test_scope_guard_does_not_censor_explicit_labels_or_values(self):
        self.store.save_memory("家庭早餐偏好：Rice")
        self.assertEqual(self.ask("我保存的家庭早餐偏好是什么？"), "已保存的家庭早餐偏好：Rice")
        self.store.save_memory("Team breakfast preference: Oats")
        self.assertEqual(self.ask("What is my saved team breakfast preference?"),
                         "Saved team breakfast preference: Oats")
        self.store.save_memory("我的偏好：早餐偏好 / Breakfast preference: Team lunch 和家人一起吃")
        self.assertEqual(self.ask(ZH), "已保存的早餐偏好：Team lunch 和家人一起吃")
        self.store.save_memory("午餐偏好 / Steam rice preference: Dumplings")
        self.assertEqual(self.ask("还记得我的午餐偏好吗？"), "已保存的午餐偏好：Dumplings")

    def test_stale_snapshot_is_not_reported_as_current(self):
        old = self.store.save_memory(NOTE)

        def remove_after_lookup(notes, name):
            self.store.delete_memory(old["id"])
            return _preference_values(notes, name)

        with patch("assistant_api._preference_values", side_effect=remove_after_lookup):
            self.assertIn("已变更", self.ask(ZH))
        self.assertNotIn("Rice", self.store.history(self.route.rsplit("/", 1)[1])[-1]["text"])
        self.assertIn("couldn't verify", self.ask(EN))

    def test_ordinary_questions_and_offline_boundary(self):
        self.store.save_memory(NOTE)
        self.model.side_effect = None
        self.model.return_value = "ordinary"
        questions = ("你觉得我的早餐偏好是什么？", "你还记得同事的早餐偏好吗？", "翻译：我的早餐偏好是什么？",
                     "我的早餐和饮品偏好是什么？", "还记得我的早餐偏好吗？发给同事。", "我的早餐偏好是什么？\n解释一下。",
                     "Translate: " + EN, "What was my breakfast preference?", "What's my old drink preference?", "What is her breakfast preference?",
                     "What's my breakfast and drink preference?", "Do you remember my breakfast preference? Why?",
                     "My breakfast preference is Rice.", "What do I usually eat?")
        for question in questions:
            with self.subTest(question=question):
                self.assertEqual(self.ask(question), "ordinary")
        self.assertEqual(self.model.call_count, len(questions))
        self.api.model = None
        self.assertEqual(self.ask(ZH), OFFLINE)
        self.assertEqual(self.model.call_count, len(questions))


class PreferenceRecallHTTPTests(unittest.TestCase):
    def test_edit_delete_and_replay_after_service_restart(self):
        db = Path(self.enterContext(TemporaryDirectory())) / "data.sqlite"
        with _recording_model() as (model_url, capture):
            def service():
                return running_service(db, model="fixture", model_url=model_url)

            def ask(client, q):
                request = {"id": str(uuid4()), "text": q}
                result = client.chat_post(path, request)
                self.assertEqual(result["turn"]["state"], "complete")
                self.assertEqual(client.chat_post(path, request), result)
                return result["messages"][-1]["text"]

            with service() as port:
                client = DesktopClient(port)
                thread = client.request(ROOT + "/threads", {"title": "current owner"})
                path = ROOT + "/threads/" + thread["id"] + "/turns"
                client.request(M, {"text": "晚餐偏好 / Dinner preference: Lemon"})
                self.assertIn("没找到", ask(client, ZH))
                item = client.request(M, {"text": NOTE})
                self.assertEqual(ask(client, EN), "Saved breakfast preference: Rice")
                client.request(M, {"id": item["id"], "text": NOTE.replace("Rice", "Oats")})

            with service() as port:
                client = DesktopClient(port)
                self.assertEqual(ask(client, ZH), "已保存的早餐偏好：Oats")
                client.request(M, {"id": item["id"], "delete": True})

            with service() as port:
                client = DesktopClient(port)
                self.assertIn("couldn't verify", ask(client, EN))
                self.assertIn("没找到", ask(client, ZH))
                self.assertEqual(ask(client, "我的晚餐偏好是什么？"), "已保存的晚餐偏好：Lemon")
                rows = client.request(path.removesuffix("/turns"))["messages"]
                self.assertEqual(len(rows), 12)
                self.assertIn("Oats", rows[5]["text"])  # old messages kept, not used as current facts
                self.assertEqual(capture(), ())


if __name__ == "__main__":
    unittest.main()

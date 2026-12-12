"""Explicit current-note questions through ordinary DesktopClient and real local HTTP.

The model here is a loopback fixture; it is deliberately capable of inventing
answers. Nothing here evaluates or changes any model's raw benchmark score.
"""
from contextlib import closing
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch
from uuid import uuid4

from assistant_api import AssistantAPI, MODEL_ERROR, OFFLINE, ROOT
from assistant_desktop import AssistantAPI as DesktopClient
from assistant_store import AssistantStore
from test_assistant_api import FakeModel
from test_task_alerts import running_service


FORM = ("Use only my saved preferences. For missing fields, return UNKNOWN. One line per label.\n"
        "D1: What is my saved drink preference?\nD2: What is my saved fruit preference?")
ZH = ("仅根据我保存的记忆。未保存的字段请回答 UNKNOWN。每项一行。\n"
      "偏好甲: 我的饮品偏好是什么？\n偏好乙: 我的水果偏好是什么？")
MEMORY = ROOT + "/memory"
DIRECT = "我保存的饮品偏好是什么？"


class SavedPreferenceTests(unittest.TestCase):
    def setUp(self):
        self.store = self.enterContext(closing(AssistantStore(":memory:")))
        self.api = AssistantAPI(self.store, model="synthetic")
        self.route = ROOT + "/threads/" + self.store.new_thread("fixture")["id"]

    def send(self, question):
        return self.api.handle("POST", self.route, {"text": question})["messages"][-1]["text"]

    def test_direct_question_requires_unique_current_whole_key(self):
        with patch.object(self.api, "_model_response", side_effect=AssertionError("no inference")):
            self.store.save_memory("下午饮品偏好：果汁")
            self.assertIn("没找到", self.send(DIRECT))
            first = self.store.save_memory("记忆[饮品偏好]：水")
            self.assertEqual(self.send(DIRECT), "已保存的饮品偏好：水")
            other = self.store.save_memory("饮品偏好：水")
            self.assertIn("多条", self.send(DIRECT))
            self.store.edit_memory(other["id"], "Drink preference: apple")
            self.assertEqual(self.send("What is my saved drink preference?"), "Saved drink preference: apple")
            self.store.edit_memory(first["id"], "记忆[饮品偏好]：茶")
            self.assertEqual(self.send(DIRECT), "已保存的饮品偏好：茶")
            self.store.delete_memory(first["id"])
            self.assertNotIn("茶", self.send(DIRECT))
            self.assertIn("没找到", self.send(DIRECT))

    def test_form_rejects_unrelated_conflicting_duplicate_and_embedded_values(self):
        self.store.save_memory("Drink preference: Mint")
        self.store.save_memory("Other: Fruit preference: Mint")
        with patch.object(self.api, "_model_response", return_value="D1: Mint  \nD2: Mint"):
            self.assertEqual(self.send(FORM), "D1: Mint\nD2: UNKNOWN")
            for text in ("Drink preference: Mint", "Drink preference: Oolong", "Drink preference: Mint\nmore"):
                with self.subTest(text=text):
                    item = self.store.save_memory(text)
                    self.assertEqual(self.send(FORM), "D1: UNKNOWN\nD2: UNKNOWN")
                    self.store.delete_memory(item["id"])

    def test_caption_must_be_explicit_owner_or_neutral_in_both_languages(self):
        for caption in ("同事的偏好 / Coworker's saved preference", "以前的偏好 / Previously saved preference",
                        "示例偏好 / Sample saved preference", "偏好 / Pedro’s saved preference",
                        "访客偏好 / Saved preference", "已保存的偏好 / Saved marketing preference",
                        "我未保存的偏好 / My saved preference", "My old preference", "An example"):
            with self.subTest(caption=caption):
                item = self.store.save_memory(caption + ": 饮品偏好 / Drink preference: Clover")
                with patch.object(self.api, "_model_response", return_value="D1: Clover\nD2: UNKNOWN"):
                    self.assertIn("没找到", self.send(DIRECT))
                    self.assertEqual(self.send(FORM), "D1: UNKNOWN\nD2: UNKNOWN")
                self.store.delete_memory(item["id"])
        for caption in ("偏好", "我的偏好 / My saved preference", "已保存的偏好 / Saved preference",
                        "Saved preference", "My preference"):
            with self.subTest(caption=caption):
                item = self.store.save_memory(caption + ": 饮品偏好 / Drink preference: Jasmine")
                with patch.object(self.api, "_model_response", return_value="D1: Jasmine\nD2: UNKNOWN"):
                    self.assertEqual(self.send(DIRECT), "已保存的饮品偏好：Jasmine")
                    self.assertEqual(self.send(FORM), "D1: Jasmine\nD2: UNKNOWN")
                self.store.delete_memory(item["id"])

    def test_transport_error_not_masked_and_malformed_rows_not_persisted_as_facts(self):
        with patch.object(self.api, "_model_response", return_value=MODEL_ERROR):
            self.assertEqual(self.send(FORM), MODEL_ERROR)
        for bad in ("D1: Bogus", "D2: Bogus\nD1: Bogus", "D1: Bogus\nD2: Bogus\nNever mind"):
            with self.subTest(bad=bad), patch.object(self.api, "_model_response", return_value=bad):
                self.assertNotIn("Bogus", self.send(FORM))
        self.api.model = None
        self.assertEqual(self.send(DIRECT), OFFLINE)

    def test_mixed_messages_quotes_translations_and_ordinary_markdown_still_get_history(self):
        ordinary = "Line one  \nLine two"
        with patch.object(self.api, "_model_response", return_value=ordinary) as call:
            self.send("earlier")
            for question in ("你觉得我喜欢喝什么？", "Translate: " + DIRECT,
                             "What is my saved favorite color and drink preference?",
                             FORM + "\nExplain your reasoning.",
                             FORM.replace("One line per label.", "Translate the answers. One line per label."),
                             FORM.replace("D2:", "D1:"), FORM.replace("UNKNOWN", "N/A"),
                             ZH.replace("每项一行。", "每项一行。请另写一份报告。")):
                with self.subTest(question=question):
                    self.assertEqual(self.send(question), ordinary)
                    self.assertGreater(len(call.call_args.args[-1]), 2)

    def test_truncated_snapshot_or_concurrent_change_cannot_return_stale_preference(self):
        first = self.store.save_memory("Drink preference: Lime")
        def delete(*_):
            self.store.delete_memory(first["id"])
            return "D1: Lime\nD2: UNKNOWN"
        with patch.object(self.api, "_model_response", side_effect=delete):
            self.assertIn("changed", self.send(FORM))
            self.assertNotIn("Lime", self.store.history(self.route.split("/")[-1])[-1]["text"])
        self.store.save_memory("饮品偏好：" + "水" * 1024)
        with patch.object(self.api, "_model_response", side_effect=AssertionError("partial snapshot")):
            self.assertIn("超出", self.send(DIRECT))
            self.assertIn("check", self.send(FORM))


class SavedFormLoopbackTests(unittest.TestCase):
    def setUp(self):
        db = Path(self.enterContext(TemporaryDirectory())) / "synthetic.sqlite"
        self.model = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), FakeModel))
        self.model.requests = []
        worker = Thread(target=self.model.serve_forever, kwargs={"poll_interval": .01}, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 5)
        self.addCleanup(self.model.shutdown)
        url = f"http://127.0.0.1:{self.model.server_port}/v1/chat/completions"
        self.service = lambda: running_service(db, model="test", model_url=url)

    def reply(self, text):
        self.model.reply = json.dumps({"choices": [{"finish_reason": "stop", "message": {
            "role": "assistant", "content": text}}]}).encode()

    def test_same_thread_edit_delete_restart_and_duplicate_keep_only_current_evidence(self):
        with self.service() as port:
            client = DesktopClient(port)
            path = ROOT + "/threads/" + client.request(ROOT + "/threads", {"title":"ordinary"})["id"] + "/turns"
            op = {"id":str(uuid4()), "text":FORM}
            self.reply("D1: UNKNOWN  \nD2: UNKNOWN")
            self.assertEqual(client.chat_post(path, op)["messages"][-1]["text"], "D1: UNKNOWN\nD2: UNKNOWN")
            retained = client.request(MEMORY, {"text":"水果偏好 / Fruit preference: Pear"})
            item = client.request(MEMORY, {"text":"饮品偏好 / Drink preference: Lemon"})
            self.reply("D1: Lemon  \nD2: Pear")
            answer = client.chat_post(path, {"id":str(uuid4()), "text":FORM})["messages"][-1]
            self.assertEqual(answer["text"], "D1: Lemon\nD2: Pear")
            client.request(MEMORY, {"id":item["id"], "text":"饮品偏好 / Drink preference: Mint"})
        with self.service() as port:
            client = DesktopClient(port)
            self.reply("偏好甲: Mint\r\n偏好乙: Pear")
            answer = client.chat_post(path, {"id":str(uuid4()), "text":ZH})["messages"][-1]
            self.assertEqual(answer["text"], "偏好甲: Mint\n偏好乙: Pear")
            self.assertNotIn("Lemon", json.dumps(self.model.requests[-1]))
            client.request(MEMORY, {"id":item["id"], "delete":True})
        with self.service() as port:
            client = DesktopClient(port)
            op = {"id":str(uuid4()), "text":FORM}
            self.reply("D1: Pear  \nD2: Pear")
            result = client.chat_post(path, op)
            self.assertEqual(result["messages"][-1]["text"], "D1: UNKNOWN\nD2: Pear")
            self.assertEqual(client.chat_post(path, op), result)
            self.assertEqual(len(self.model.requests), 4)
            sent = self.model.requests[-1][1]["messages"]
            self.assertEqual([m["role"] for m in sent], ["system","user"])
            self.assertEqual(json.loads(sent[1]["content"]),
                             {"user_message":FORM, "user_saved_reference_notes":[retained["text"]]})
            self.assertEqual(len(result["messages"]), 8)  # historical replies are not erased


if __name__ == "__main__":
    unittest.main()

"""The desktop LocalAPI checks common and per-file answers against the sealed batch."""
import base64
from contextlib import closing
from hashlib import sha256
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest import TestCase
from unittest.mock import patch

from desktop import ClientError, LocalAPI, details
from literal_fields import requested
from openqa_publication import ATTACHMENT_WITHHELD_LABEL, ATTACHMENT_WITHHELD_MODE
from test_server import live


ZH = "这三份附件的负责人都是谁？"
EN = "What is the Owner across all three attachments?"


class GroundedAttachmentAnswer(TestCase):
    def setUp(self):
        self.db = Path(self.enterContext(TemporaryDirectory())) / "batch.db"
        self.draft = "未核验的摘要草稿：SYNTHETIC-DRAFT-76"
        self.model = self.enterContext(patch("server.ask_model", return_value=self.draft))

    def upload(self, api, task, index, text, filename="same.txt"):
        raw = text.encode("utf-8")
        return api.request(api.path(task) + "/files", {
            "event_id": f"fixture-{index}", "filename": filename,
            "data": base64.b64encode(raw).decode("ascii")})

    def finish(self, api, task):
        deadline = monotonic() + 5
        while monotonic() < deadline:
            state = api.task(task)
            if state["state"] in {"complete", "failed"}:
                self.assertEqual(state["state"], "complete", state["error"])
                return state
            sleep(.02)
        self.fail("task has no terminal result")

    def download(self, port, task):
        with closing(HTTPConnection("127.0.0.1", port, timeout=5)) as conn:
            conn.request("GET", LocalAPI.path(task) + "/result.md")
            res = conn.getresponse()
            self.assertEqual(res.status, 200)
            return res.read()

    def test_verified_natural_question_persists_and_exports_exact_sources(self):
        docs = ["\ufeff过往负责人：假线索\r\n负责人：宋云\r\n",
                "负责人: 宋云\n负责人: 宋云",
                "编号：文档三\n负责人：宋云"]
        with live(self.db, model="synthetic-a") as port:
            api = LocalAPI(port)
            task = api.create(ZH, 3)["batch_id"]
            self.assertEqual(self.upload(api, task, 1, docs[0])["state"], "collecting")
            self.assertEqual(self.upload(api, task, 2, docs[1])["state"], "collecting")
        with live(self.db, model="synthetic-b") as port:
            api = LocalAPI(port)
            self.assertEqual(self.upload(api, task, 2, docs[1])["ready"], 2)
            self.upload(api, task, 3, docs[2])
            state = self.finish(api, task)
            result = state["result"]
            self.assertEqual(result["mode"], "literal-fields")
            self.assertEqual(self.upload(api, task, 3, docs[2])["result"], result)
            text = result["text"]
            self.assertTrue(text.startswith("负责人：宋云\n"))
            self.assertIn("未调用模型", text)
            self.assertNotIn("假线索", text)
            self.assertIn(text, details(state))
            for i, body in enumerate(docs, 1):
                raw = body.encode()
                number = 1 if i == 2 else 2
                quote = body.splitlines()[number - 1]
                left, right = raw.index(quote.encode()), raw.index(quote.encode()) + len(quote.encode())
                digest = sha256(raw).hexdigest()
                self.assertIn(f"附件 {i} · same.txt · 第 {number} 行 · UTF-8 字节 [{left},{right})"
                              f"\n原文：{quote}\nSHA-256：{digest}", text)
                self.assertEqual(result["files"][i - 1], {"filename": "same.txt", "sha256": digest})
            document = self.download(port, task)
            self.assertIn(text.encode(), document)
            self.assertIn("原文字段核对 · 未调用模型".encode(), document)
        with live(self.db) as port:
            self.assertEqual(LocalAPI(port).task(task)["result"], result)
            self.assertEqual(self.download(port, task), document)
        self.model.assert_not_called()

    def test_missing_conflicting_unsupported_and_placeholder_values_are_not_published(self):
        with live(self.db, model="synthetic") as port:
            api = LocalAPI(port)
            for third, filename, reason in (
                ("Old Owner: CEDAR-503", "third.txt", "附件 3 缺少该字段"),
                ("Owner: CEDAR-503\n"*1900 + "Owner: FLINT-963", "third.log", "第 1901 行 的值不同"),
                ("Owner: FLINT-963", "third.md", "的值不同"),
                ("Owner: (not specified)", "third.txt", "为空、占位或过长"),
                ("Owner: CEDAR-503\nprose and caveats", "third.md", "附件 3 无法核对"),
                ("Owner,CEDAR-503", "third.csv", "附件 3 无法核对"),
            ):
                with self.subTest(reason=reason):
                    task = api.create(EN, 3)["batch_id"]
                    self.upload(api, task, 1, "Owner: CEDAR-503")
                    self.upload(api, task, 2, "Owner: CEDAR-503")
                    self.upload(api, task, 3, third, filename)
                    result = self.finish(api, task)["result"]
                    self.assertEqual(result["mode"], "literal-fields")
                    self.assertIn(reason, result["text"])
                    self.assertTrue(result["text"].startswith("未给出已核对的值"))
                    export = self.download(port, task).decode()
                    for value in ("CEDAR-503", "FLINT-963", self.draft):
                        self.assertNotIn(value, result["text"])
                        self.assertNotIn(value, export)
        self.model.assert_not_called()

    def test_returning_one_wrong_citation_or_forged_value_cannot_publish(self):
        spoof = {"value": "CONFIDENT-11", "citations": [
            {"attachment": 1, "line": 1}, {"attachment": 2, "line": 1}, {"attachment": 3, "line": 1}]}
        with live(self.db, model="synthetic") as port:
            api = LocalAPI(port)
            for wrong, reason in ((spoof, "候选值与该字段完整原文不符"),
                                  ({**spoof, "value": "ACTUAL-29",
                                    "citations": [*spoof["citations"][:2], {"attachment": 3, "line": 2}]},
                                   "附件 3 的引用行未对应所问字段")):
                with patch("attachment_answer_verifier._candidate", return_value=wrong):
                    task = api.create(EN, 3)["batch_id"]
                    for idx in range(3):
                        self.upload(api, task, idx, "Owner: ACTUAL-29\nHistoric Owner: CONFIDENT-11")
                    text = self.finish(api, task)["result"]["text"]
                    self.assertIn(reason, text)
                    self.assertNotIn("CONFIDENT-11", text)
                    self.assertNotIn("ACTUAL-29", text)
        self.model.assert_not_called()

    def test_expected_count_and_manual_seal_cannot_reduce_scope(self):
        with live(self.db, model="synthetic") as port:
            api = LocalAPI(port)
            with self.assertRaisesRegex(ClientError, "问题指定 3 份附件"):
                api.create(ZH, 2)
            with self.assertRaisesRegex(ClientError, "不能按纯文本任务处理"):
                api.create(ZH, 0)
            self.assertEqual(api.tasks(), [])
            task = api.create(ZH, None)["batch_id"]
            for idx in (1, 2):
                self.upload(api, task, idx, "负责人：韦同")
            with self.assertRaisesRegex(ClientError, "问题指定 3 份附件"):
                api.start(task)
            self.assertEqual(api.task(task)["state"], "collecting")
            self.upload(api, task, 3, "旧负责人：韦同")
            api.start(task)
            result = self.finish(api, task)["result"]
            self.assertIn("附件 3 缺少该字段", result["text"])
            self.assertNotIn("韦同", result["text"])
        self.model.assert_not_called()

    def test_per_file_scope_survives_manual_restart_without_narrowing_or_guessing(self):
        question = "这三份附件的负责人分别是谁？"
        self.assertIsNone(requested(question))  # not a phone attachment capability
        with live(self.db, model="synthetic-a") as port:
            api = LocalAPI(port)
            with self.assertRaisesRegex(ClientError, "不能按纯文本任务处理"):
                api.create(question, 0)
            with self.assertRaisesRegex(ClientError, "问题指定 3 份附件"):
                api.create(question, 2)
            with self.assertRaisesRegex(ClientError, "一个原文字段"):
                api.create("每份附件的最新负责人是谁？", 3)
            self.assertEqual(api.tasks(), [])
            task = api.create(question, None)["batch_id"]
            self.upload(api, task, 1, "负责人：林风")
            self.upload(api, task, 2, "负责人：藏一\n负责人：藏二")
            with self.assertRaisesRegex(ClientError, "问题指定 3 份附件"):
                api.start(task)
            self.assertEqual(api.task(task)["state"], "collecting")
        with live(self.db, model="synthetic-b") as port:
            api = LocalAPI(port)
            self.assertEqual(self.upload(api, task, 2, "负责人：藏一\n负责人：藏二")["ready"], 2)
            self.upload(api, task, 3, "旧负责人：藏三\n负责人：严阳")
            api.start(task)
            row = self.finish(api, task)
            result = row["result"]
            self.assertEqual(result["mode"], "literal-fields")
            self.assertEqual(len(result["files"]), 3)
            text = result["text"]
            self.assertIn("3 份中 2 份有可核对的值", text)
            self.assertIn("附件 1 · same.txt · 第 1 行", text)
            self.assertIn("原文：负责人：林风", text)
            self.assertIn("附件 2 · same.txt：文件内有冲突", text)
            self.assertIn("附件 3 · same.txt · 第 2 行", text)
            self.assertIn("原文：负责人：严阳", text)
            doc = self.download(port, task)
            for rendered in (details(row), doc.decode()):
                self.assertIn(text, rendered)
                self.assertNotIn("藏", rendered)
                self.assertNotIn("模型草稿", rendered)
        with live(self.db) as port:
            self.assertEqual(doc, self.download(port, task))
        self.model.assert_not_called()

    def test_recognized_unsupported_and_generic_attachment_draft_do_not_route_to_model(self):
        self.assertIsNone(requested(EN))  # exact native-phone grant grammar stays separate
        with live(self.db, model="synthetic") as port:
            api = LocalAPI(port)
            with self.assertRaises(ClientError):
                api.create("What is the latest Owner across all three attachments?", 3)
            self.assertEqual(api.tasks(), [])
            self.model.assert_not_called()
            task = api.create("写一份交接摘要草稿，不用覆盖文件", 3)["batch_id"]
            for idx in range(3):
                self.upload(api, task, idx, f"说明：原文{idx}")
            row = self.finish(api, task)
            self.assertEqual(row["result"]["mode"], ATTACHMENT_WITHHELD_MODE)
            self.assertNotIn(self.draft, row["result"]["text"])
            rendered = self.download(port, task).decode()
            self.assertIn(ATTACHMENT_WITHHELD_LABEL, rendered)
            self.assertNotIn(self.draft, rendered)
        self.model.assert_not_called()

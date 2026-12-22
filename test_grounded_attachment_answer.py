"""The desktop LocalAPI checks common and per-file answers against the sealed batch."""
import base64
from contextlib import closing
from hashlib import sha256
from http.client import HTTPConnection
from itertools import permutations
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

    def finish(self, api, task, expected="complete"):
        deadline = monotonic() + 5
        while monotonic() < deadline:
            state = api.task(task)
            if state["state"] in {"complete", "failed"}:
                self.assertEqual(state["state"], expected, state["error"])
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

    def test_three_same_named_originals_blank_vs_missing_after_restart(self):
        # A blank upload cannot establish that its author omitted a field.
        # Keep the manifest identity usable even when withholding the value.
        questions = (ZH, "这三份附件里的「负责人」和「编号」一致吗？")
        snapshots = []
        with live(self.db) as port:
            api = LocalAPI(port)
            for question in questions:
                for third in ("", "\ufeff \r\n\t", "项目：合成项目", "> 引用资料"):
                    docs = ("负责人：松岭\n编号：A", "编号：B\n负责人：松岭", third)
                    task = api.create(question, 3)["batch_id"]
                    for slot, body in enumerate(docs, 1):
                        self.upload(api, task, slot, body)
                    result = self.finish(api, task)["result"]
                    snapshots.append((task, docs, result))
        with live(self.db) as port:
            api = LocalAPI(port)
            for task, docs, saved in snapshots:
                with self.subTest(task=task, third=docs[2]):
                    row = api.task(task)
                    self.assertEqual(row["result"], saved)
                    self.assertEqual(saved["mode"], "literal-fields")
                    for slot, body in enumerate(docs):
                        self.assertEqual(saved["files"][slot], {
                            "filename": "same.txt", "sha256": sha256(body.encode()).hexdigest()})
                        self.assertEqual(api.preview_source(task, slot), body.removeprefix("\ufeff"))
                    text = saved["text"]
                    self.assertIn(text, details(row))
                    self.assertIn(text, self.download(port, task).decode())
                    self.assertNotIn("松岭", text)
                    if docs[2].startswith("项目"):
                        self.assertRegex(text, r"附件 3(?: · same\.txt：| )缺少")
                        self.assertNotIn("没有正文", text)
                    elif docs[2].startswith(">"):
                        self.assertRegex(text, r"附件 3(?: · same\.txt：格式不支持，| )无法核对")
                        self.assertNotIn("没有正文", text)
                    else:
                        self.assertRegex(text, r"附件 3(?: · same\.txt：| )没有正文，请补传有正文的原件")
                        self.assertNotRegex(text, r"附件 3(?: · same\.txt：| )缺少")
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

    def test_unreadable_source_cannot_hide_or_create_independent_conflict(self):
        # All uploads use the same basename; positions are the sealed original
        # slots, not names, and the unsupported source cannot contribute a hit.
        a = "Note: synthetic-A\nOwner: CEDAR-503"
        b = "Owner: FLINT-963"
        unsupported = "Owner: NOT-A-WITNESS\n> older quoted record"
        stored = []
        with live(self.db, model="synthetic") as port:
            api = LocalAPI(port)
            for docs in (*permutations((a, b, unsupported)), (a, a, unsupported),
                         ("Old Owner: NEVER-A-VALUE", "Owner: (unknown)", unsupported)):
                with self.subTest(docs=docs):
                    task = api.create(EN, 3)["batch_id"]
                    for i, doc in enumerate(docs, 1):
                        self.upload(api, task, i, doc)
                    row = self.finish(api, task)
                    result, text = row["result"], row["result"]["text"]
                    self.assertEqual(result["mode"], "literal-fields")
                    self.assertIn(f"附件 {1 + docs.index(unsupported)} 无法核对", text)
                    if b in docs:
                        self.assertIn("的值不同", text)
                        self.assertIn(f"附件 {1 + docs.index(a)} 第 2 行", text)
                        self.assertIn(f"附件 {1 + docs.index(b)} 第 1 行", text)
                    else:
                        self.assertNotIn("的值不同", text)
                    if "Owner: (unknown)" in docs:
                        self.assertIn("附件 1 缺少该字段", text)
                        self.assertIn("附件 2 第 1 行 为空、占位或过长", text)
                    self.assertIn(text, details(row))
                    self.assertTrue(text.startswith("未给出已核对的值"))
                    self.assertIn("未调用模型", text)
                    self.assertEqual(result["files"], [
                        {"filename": "same.txt", "sha256": sha256(doc.encode()).hexdigest()}
                        for doc in docs])
                    document = self.download(port, task).decode()
                    self.assertIn(text, document)
                    for value in ("CEDAR-503", "FLINT-963", "NOT-A-WITNESS", "NEVER-A-VALUE", self.draft):
                        self.assertNotIn(value, document)
                    for slot, doc in enumerate(docs):
                        self.assertEqual(api.preview_source(task, slot), doc)
                    stored.append((task, result, document))
        with live(self.db) as port:
            api = LocalAPI(port)
            for task, result, document in stored:
                self.assertEqual(api.task(task)["result"], result)
                self.assertEqual(self.download(port, task).decode(), document)
        self.model.assert_not_called()

    def test_bracketed_template_values_are_not_people_but_real_labels_survive(self):
        cases = (
            (("[TBD]",) * 3, False),
            (("［ 未提供 ］",) * 3, False),
            (("CEDAR-503", "CEDAR-503", "[not specified]"), False),
            (("[TEAM-7]",) * 3, True),
            (("[TBD]-Labs",) * 3, True),
        )
        with live(self.db) as port:
            api = LocalAPI(port)
            for values, valid in cases:
                with self.subTest(values=values):
                    task = api.create(EN, 3)["batch_id"]
                    for i, value in enumerate(values, 1):
                        self.upload(api, task, i, f"Owner: {value}")
                    result = self.finish(api, task)["result"]
                    self.assertEqual(result["mode"], "literal-fields")
                    for content in (result["text"], self.download(port, task).decode()):
                        if valid:
                            self.assertIn(f"Owner：{values[0]}", content)
                        else:
                            self.assertIn("为空、占位或过长", content)
                            self.assertNotIn("的值不同", content)
                            for value in values:
                                self.assertNotIn(value, content)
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

    def test_chronology_rank_order_does_not_replace_source_order_across_restarts(self):
        docs = ["\ufeff编号：三\r\n日期：2026-04-05\r\n", "Date: 2024-02-29\n", "日期: 2025-12-31"]
        question = "按日期排列这些附件"
        self.assertIsNone(requested(question))
        with live(self.db, model="synthetic-a") as port:
            api = LocalAPI(port)
            task = api.create(question, 3)["batch_id"]
            for idx in (1, 2):
                self.assertEqual(self.upload(api, task, idx, docs[idx - 1])["state"], "collecting")
        with live(self.db, model="synthetic-b") as port:
            api = LocalAPI(port)
            self.assertEqual(self.upload(api, task, 2, docs[1])["ready"], 2)
            self.upload(api, task, 3, docs[2])
            row = self.finish(api, task)
            result = row["result"]
            self.assertEqual(self.upload(api, task, 3, docs[2])["result"], result)
            self.assertEqual(result["mode"], "literal-fields")
            text = result["text"]
            self.assertTrue(text.startswith("日期顺序（从早到晚）"), text)
            self.assertIn("最晚日期 · 2026-04-05：附件 1", text)
            self.assertIn(text, details(row))
            positions = []
            for i, body in enumerate(docs, 1):
                raw = body.encode()
                quote = body.splitlines()[-1]
                left, right = raw.index(quote.encode()), raw.index(quote.encode()) + len(quote.encode())
                digest = sha256(raw).hexdigest()
                positions.append(text.index(
                    f"附件 {i} · same.txt · 第 {len(body.splitlines())} 行 · UTF-8 字节 [{left},{right})"))
                self.assertIn(f"原文：{quote}\nSHA-256：{digest}", text)
                self.assertEqual(result["files"][i - 1], {"filename": "same.txt", "sha256": digest})
                self.assertEqual(api.preview_source(task, i - 1), raw.decode("utf-8-sig"))
            self.assertLess(positions[1], positions[2])
            self.assertLess(positions[2], positions[0])
            export = self.download(port, task)
            self.assertIn(text.encode(), export)
        with live(self.db) as port:
            self.assertEqual(LocalAPI(port).task(task)["result"], result)
            self.assertEqual(self.download(port, task), export)
        self.model.assert_not_called()

    def test_chronology_highest_version_uses_numeric_order_and_keeps_ties_offline(self):
        question = "Which attachment has the highest version?"
        self.assertIsNone(requested(question))
        with live(self.db) as port:
            api = LocalAPI(port)
            task = api.create(question, 3)["batch_id"]
            for idx, body in enumerate(("Version: 1.10", "版本号：1.2", "版本: 1.10"), 1):
                self.upload(api, task, idx, body)
            result = self.finish(api, task)["result"]
            self.assertEqual(result["mode"], "literal-fields")
            text = result["text"]
            self.assertTrue(text.startswith("版本顺序（从低到高）"), text)
            self.assertIn("最高版本 · 1.10：附件 1、附件 3（并列）", text)
            for source in ("版本: 1.10", "Version: 1.10"):
                self.assertLess(text.index("原文：版本号：1.2"), text.index("原文：" + source))
        self.model.assert_not_called()

    def test_chronology_count_is_mandatory_for_both_creation_and_manual_seal(self):
        question = "按日期排列这三份附件"
        with live(self.db, model="synthetic") as port:
            api = LocalAPI(port)
            with self.assertRaisesRegex(ClientError, "不能按纯文本任务处理"):
                api.create(question, 0)
            with self.assertRaisesRegex(ClientError, "问题指定 3 份附件"):
                api.create(question, 2)
            self.assertEqual(api.tasks(), [])
            task = api.create(question, None)["batch_id"]
            for idx in (1, 2):
                self.upload(api, task, idx, f"日期：2026-01-0{idx}")
            with self.assertRaisesRegex(ClientError, "问题指定 3 份附件"):
                api.start(task)
            self.assertEqual(api.task(task)["state"], "collecting")
            self.upload(api, task, 3, "日期：2026-02-29")
            api.start(task)
            result = self.finish(api, task)["result"]
            self.assertEqual(len(result["files"]), 3)
            self.assertTrue(result["text"].startswith("未排序"), result)
        self.model.assert_not_called()

    def test_chronology_one_ambiguous_file_blocks_the_whole_ranking_and_export(self):
        with live(self.db, model="synthetic") as port:
            api = LocalAPI(port)
            for name, body, reason in (
                ("third.txt", "截止日期：2099-09-09", "缺失"),
                ("third.md", "Date: 2024-12-01\nDate: 2024-12-02", "冲突"),
                ("third.log", "Date: 12/04/2026", "格式"),
                ("third.csv", "Date: 2024-07-31", "不支持"),
            ):
                with self.subTest(name=name):
                    task = api.create("哪份附件的日期最晚？", 3)["batch_id"]
                    self.upload(api, task, 1, "Date: 2026-01-31")
                    self.upload(api, task, 2, "Date: 2025-06-28")
                    self.upload(api, task, 3, body, name)
                    result = self.finish(api, task)["result"]
                    self.assertEqual(result["mode"], "literal-fields")
                    text = result["text"]
                    self.assertTrue(text.startswith("未排序"), text)
                    self.assertIn(reason, text)
                    export = self.download(port, task).decode()
                    self.assertIn(text, export)
                    for value in ("日期顺序（从早到晚）", "最晚日期 · ", "2026-01-31", "2025-06-28", self.draft):
                        self.assertNotIn(value, export)
        self.model.assert_not_called()

    def test_chronology_digest_failure_on_last_read_blocks_result_and_preview(self):
        docs = ["Date: 2026-01-01", "Date: 2026-01-02", "Date: 2026-01-03"]
        reads = [docs[0].encode(), docs[1].encode(), b"Date: 2099-01-01"]
        with patch("inbox.Inbox.read_bytes", side_effect=reads) as read, live(self.db, model="synthetic") as port:
            api = LocalAPI(port)
            task = api.create("Sort attachments by date", 3)["batch_id"]
            for idx, body in enumerate(docs, 1):
                self.upload(api, task, idx, body)
            row = self.finish(api, task, expected="failed")
            self.assertEqual(read.call_count, 3)
            self.assertIn("附件完整性检查未通过", row["error"])
            self.assertIsNone(row["result"])
            with self.assertRaisesRegex(ClientError, "任务完成后才能查看原文"):
                api.preview_source(task, 0)
        self.model.assert_not_called()

    def test_chronology_does_not_claim_to_understand_summaries_or_change_text_tasks(self):
        with live(self.db, model="synthetic") as port:
            api = LocalAPI(port)
            task = api.create("请总结这几份材料的版本演进原因", 2)["batch_id"]
            for idx in (1, 2):
                self.upload(api, task, idx, f"版本：1.{idx}")
            self.assertEqual(self.finish(api, task)["result"]["mode"], ATTACHMENT_WITHHELD_MODE)
            self.model.assert_not_called()
            plain = "写一句周末问候语"
            text_task = api.create(plain, 0)["batch_id"]
            result = self.finish(api, text_task)["result"]
            self.assertEqual(result, {"mode": "local-model", "text": self.draft, "files": []})
        self.model.assert_called_once_with(11434, "synthetic", plain, [])

    def test_chronology_pasted_whitespace_keeps_attachment_scope_and_no_model(self):
        question = "\u3000\t按版本号排序 \r\n"
        with live(self.db, model="synthetic") as port:
            api = LocalAPI(port)
            with self.assertRaisesRegex(ClientError, "不能按纯文本任务处理"):
                api.create(question, 0)
            self.assertEqual(api.tasks(), [])
            task = api.create(question, 2)["batch_id"]
            self.upload(api, task, 1, "版本号：v3.4.1")
            self.upload(api, task, 2, "Version: 3.4")
            result = self.finish(api, task)["result"]
            self.assertEqual(result["mode"], "literal-fields")
            self.assertTrue(result["text"].startswith("未排序"), result)
            self.assertIn("段数不一致", result["text"])
            self.assertNotIn("最高版本 · ", result["text"])
        self.model.assert_not_called()

    def test_version_changes_auditable_chronology_does_not_reorder_manifest(self):
        docs = (
            "\ufeff编号：甲\r\n版本号：1.10\r\n负责人：松岩\r\n",
            "Version: v1.2\n负责人：桂林\n过往负责人：不应引用",
            "版本：1.3\n负责人：桂林",
        )
        question = "按版本比较这些附件的「负责人」"
        self.assertIsNone(requested(question))
        with live(self.db, model="synthetic-a") as port:
            api = LocalAPI(port)
            task = api.create(question, 3)["batch_id"]
            for i, body in enumerate(docs[:2], 1):
                self.assertEqual(self.upload(api, task, i, body)["state"], "collecting")
        with live(self.db, model="synthetic-b") as port:
            api = LocalAPI(port)
            self.assertEqual(self.upload(api, task, 2, docs[1])["ready"], 2)
            self.upload(api, task, 3, docs[2])
            row = self.finish(api, task)
            result = row["result"]
            self.assertEqual(result["mode"], "literal-fields")
            self.assertEqual(self.upload(api, task, 3, docs[2])["result"], result)
            text = result["text"]
            self.assertTrue(text.startswith("字段版本对照 · 「负责人」 · 已核对全部 3 份附件"), text)
            self.assertIn("v1.2 → 1.3：未变\n1.3 → 1.10：变化", text)
            self.assertIn("不判断哪份有效", text)
            self.assertNotIn("不应引用", text)
            self.assertIn(text, details(row))
            positions = []
            for i, (body, lines) in enumerate(zip(docs, ((2, 3), (1, 2), (1, 2)), strict=True), 1):
                raw = body.encode()
                digest = sha256(raw).hexdigest()
                self.assertEqual(result["files"][i - 1], {"filename": "same.txt", "sha256": digest})
                self.assertEqual(api.preview_source(task, i - 1), raw.decode("utf-8-sig"))
                self.assertIn("SHA-256：" + digest, text)
                for lineno in lines:
                    quote = body.splitlines()[lineno - 1]
                    left = raw.index(quote.encode())
                    right = left + len(quote.encode())
                    address = f"附件 {i} · same.txt · 第 {lineno} 行 · UTF-8 字节 [{left},{right})"
                    self.assertIn(f"{address}\n原文：{quote}\nSHA-256：{digest}", text)
                    if lineno == lines[0]:
                        positions.append(text.index(address))
            self.assertLess(positions[1], positions[2], text)
            self.assertLess(positions[2], positions[0], text)
            document = self.download(port, task)
            self.assertIn(text.encode(), document)
        with live(self.db) as port:
            self.assertEqual(LocalAPI(port).task(task)["result"], result)
            self.assertEqual(self.download(port, task), document)
        self.model.assert_not_called()

    def test_version_changes_groups_equal_versions_only_when_field_values_agree(self):
        question = 'Compare the changes to "Owner" by version across three attachments'
        self.assertIsNone(requested(question))
        with live(self.db) as port:
            api = LocalAPI(port)
            task = api.create(question, 3)["batch_id"]
            docs = ("Version: V3.10\nOwner: ALMOND-510",
                    "版本：3.10\nOwner: ALMOND-510",
                    "Version: v3.2\nOwner: PLUM-342")
            for i, body in enumerate(docs, 1):
                self.upload(api, task, i, body)
            result = self.finish(api, task)["result"]
            self.assertEqual(result["mode"], "literal-fields")
            text = result["text"]
            self.assertTrue(text.startswith("字段版本对照 · 「Owner」"), text)
            self.assertIn("版本 V3.10 · 附件 1、附件 2（同版同值）：ALMOND-510", text)
            self.assertIn("v3.2 → V3.10：变化", text)
            self.assertIn("原文：Owner: ALMOND-510", text)
            self.assertIn("原文：Owner: PLUM-342", text)
            for i, body in enumerate(docs, 1):
                self.assertIn("SHA-256：" + sha256(body.encode()).hexdigest(), text)
                self.assertIn(f"附件 {i} · same.txt · 第 2 行", text)
            self.assertLess(text.index("原文：Version: v3.2"), text.index("原文：Version: V3.10"))
        self.model.assert_not_called()

    def test_version_changes_count_must_match_before_sealing_and_through_service_restart(self):
        question = "\u3000\t按版本比较这三份附件的「负责人」\r\n"
        with live(self.db, model="synthetic") as port:
            api = LocalAPI(port)
            with self.assertRaisesRegex(ClientError, "不能按纯文本任务处理"):
                api.create(question, 0)
            with self.assertRaisesRegex(ClientError, "问题指定 3 份附件"):
                api.create(question, 2)
            self.assertEqual(api.tasks(), [])
            task = api.create(question, None)["batch_id"]
            for i in (1, 2):
                self.upload(api, task, i, f"版本：1.{i}\n负责人：桂林")
            with self.assertRaisesRegex(ClientError, "问题指定 3 份附件"):
                api.start(task)
            self.assertEqual(api.task(task)["state"], "collecting")
        with live(self.db, model="synthetic") as port:
            api = LocalAPI(port)
            self.upload(api, task, 3, "版本：1.3\n负责人：桂林")
            api.start(task)
            result = self.finish(api, task)["result"]
            self.assertEqual(len(result["files"]), 3)
            self.assertTrue(result["text"].startswith("字段版本对照 · 「负责人」"), result)
        self.model.assert_not_called()

    def test_version_changes_partial_invalid_and_conflicting_input_never_publishes_comparison(self):
        question = 'Compare the changes to "Owner" by version across attachments'
        with live(self.db, model="synthetic") as port:
            api = LocalAPI(port)
            for name, body, reason in (
                ("third.txt", "Former Owner: CEDAR-009\nVersion: 1.3", "缺"),
                ("third.txt", "Owner: CEDAR-009", "缺"),
                ("third.log", "Owner: CEDAR-009\nVersion: 1.3-rc.1", "格式"),
                ("third.txt", "Owner: CEDAR-009\nVersion: 1.3.1", "段数"),
                ("third.md", "Owner: CEDAR-009\nOwner: SPICE-314\nVersion: 1.3", "冲突"),
                ("third.md", "Owner: CEDAR-009\nVersion: 1.3\n版本：1.4", "冲突"),
                ("third.txt", "Owner: CEDAR-009\nVersion: v1.2", "同一版本的原文字段值冲突"),
                ("third.csv", "Owner: CEDAR-009\nVersion: 1.3", "不支持"),
            ):
                with self.subTest(name=name, reason=reason, body=body):
                    task = api.create(question, 3)["batch_id"]
                    self.upload(api, task, 1, "Version: 1.1\nOwner: CYPRESS-213")
                    self.upload(api, task, 2, "Version: 1.2\nOwner: CYPRESS-213")
                    self.upload(api, task, 3, body, name)
                    result = self.finish(api, task)["result"]
                    self.assertEqual(result["mode"], "literal-fields")
                    self.assertEqual(len(result["files"]), 3)
                    text = result["text"]
                    self.assertTrue(text.startswith("未给出版本变化"), text)
                    self.assertIn(reason, text)
                    if reason.startswith("同一版本"):
                        for source in (2, 3):
                            for line in (1, 2):
                                self.assertIn(f"附件 {source} · " +
                                              ("third.txt" if source == 3 else "same.txt") +
                                              f" · 第 {line} 行", text)
                    document = self.download(port, task).decode()
                    self.assertIn(text, document)
                    for forbidden in ("CYPRESS-213", "CEDAR-009", "SPICE-314", self.draft):
                        self.assertNotIn(forbidden, document)
        self.model.assert_not_called()

    def test_version_changes_final_source_integrity_failure_never_yields_partial_report(self):
        docs = ("Version: 1.1\nOwner: A", "Version: 1.2\nOwner: B", "Version: 1.3\nOwner: C")
        reads = [docs[0].encode(), docs[1].encode(), b"Version: 1.4\nOwner: C"]
        with patch("inbox.Inbox.read_bytes", side_effect=reads) as read, live(self.db, model="synthetic") as port:
            api = LocalAPI(port)
            task = api.create('Compare the changes to "Owner" by version across attachments', 3)["batch_id"]
            for i, body in enumerate(docs, 1):
                self.upload(api, task, i, body)
            row = self.finish(api, task, expected="failed")
            self.assertEqual(read.call_count, 3)
            self.assertIn("附件完整性检查未通过", row["error"])
            self.assertIsNone(row["result"])
            with self.assertRaisesRegex(ClientError, "任务完成后才能查看原文"):
                api.preview_source(task, 0)
        self.model.assert_not_called()

    def test_version_changes_does_not_reclassify_open_ended_attachment_or_text_tasks(self):
        with live(self.db, model="synthetic") as port:
            api = LocalAPI(port)
            task = api.create("按版本总结负责人变化的原因，顺便判断该信哪份", 2)["batch_id"]
            for i in (1, 2):
                self.upload(api, task, i, f"版本：1.{i}\n负责人：隔离样本{i}")
            self.assertEqual(self.finish(api, task)["result"]["mode"], ATTACHMENT_WITHHELD_MODE)
            self.model.assert_not_called()
            plain = "解释一下为什么软件项目要使用版本号"
            task = api.create(plain, 0)["batch_id"]
            self.assertEqual(self.finish(api, task)["result"],
                             {"mode": "local-model", "text": self.draft, "files": []})
        self.model.assert_called_once_with(11434, "synthetic", plain, [])

"""The desktop task API answers explicit earliest/lowest questions from all originals."""
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from attachment_chronology import Chronology
from desktop import ClientError, LocalAPI
from literal_fields import requested
import test_grounded_attachment_answer as fixture
from test_server import live


class MinimumChronology(TestCase):
    upload = fixture.GroundedAttachmentAnswer.upload
    finish = fixture.GroundedAttachmentAnswer.finish
    download = fixture.GroundedAttachmentAnswer.download

    def setUp(self):
        self.db = Path(self.enterContext(TemporaryDirectory())) / "task.db"
        self.model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("unexpected inference")))

    def test_minimum_survives_cold_start_in_a_tied_same_name_batch(self):
        cases = (
            ("这三份附件中，哪一份附件的日期最早？",
             ("日期：2024-03-01", "日期：2024-02-29", "Date: 2024-02-29"),
             "最早日期 · 2024-02-29：附件 2、附件 3（并列）", "最晚日期 · "),
            ("Which attachment has the LOWEST version?",
             ("Version: 1.10", "版本号：v1.2", "版本：V1.2"),
             "最低版本 · v1.2：附件 2、附件 3（并列）", "最高版本 · "),
        )
        saved = []
        with live(self.db) as port:
            api = LocalAPI(port)
            for query, docs, expected, wrong in cases:
                self.assertIsNone(requested(query))
                key = api.create(query, 3)["batch_id"]
                for slot, body in enumerate(docs, 1):
                    self.upload(api, key, slot, body)
                result = self.finish(api, key)["result"]
                self.assertEqual(result["mode"], "literal-fields")
                self.assertIn(expected, result["text"])
                self.assertNotIn(wrong, result["text"])
                for slot, body in enumerate(docs, 1):
                    raw = body.encode()
                    self.assertIn(f"附件 {slot} · same.txt · 第 1 行 · UTF-8 字节 [0,{len(raw)})\n"
                                  f"原文：{body}\nSHA-256：{sha256(raw).hexdigest()}", result["text"])
                saved.append((key, result, self.download(port, key)))
        with live(self.db) as port:
            api = LocalAPI(port)
            for key, result, exported in saved:
                self.assertEqual(api.task(key)["result"], result)
                self.assertIn(result["text"].encode(), exported)
                self.assertEqual(self.download(port, key), exported)
        self.model.assert_not_called()

    def test_incomplete_conflicting_or_inferred_scope_never_wins(self):
        for query in ("Which file has the earliest due date?", "Which file has the oldest authoritative version?",
                      "哪份附件的日期最早并批准？", "哪份文件最早？", "哪一份文件的生效日期最早？"):
            self.assertIsNone(Chronology.parse(query), query)
        with live(self.db) as port:
            api = LocalAPI(port)
            with self.assertRaisesRegex(ClientError, "问题指定 3 份附件"):
                api.create("这三份附件中，哪份附件的版本号最低？", 2)
            for query, good, conflict in (
                ("Which file has the earliest date?", "日期：2020-01-01", "日期：2020-01-01\nDate: 1999-01-01"),
                ("哪个文件的版本号最低？", "Version: 1.0", "版本：1.0\n版本号：2.1"),
            ):
                key = api.create(query, 2)["batch_id"]
                self.upload(api, key, 1, good)
                self.upload(api, key, 2, conflict)
                text = self.finish(api, key)["result"]["text"]
                self.assertIn("不对部分附件排序", text)
                self.assertIn("第 1 行和第 2 行的值冲突", text)
                self.assertNotIn("最早日期 · ", text)
                self.assertNotIn("最低版本 · ", text)
        self.model.assert_not_called()

"""Explicit date direction on the desktop attachment service, not file-modification time."""
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from attachment_chronology import Chronology
from desktop import ClientError, LocalAPI
import test_grounded_attachment_answer as fixture
from test_server import live


class DirectedDates(TestCase):
    upload = fixture.GroundedAttachmentAnswer.upload
    finish = fixture.GroundedAttachmentAnswer.finish
    download = fixture.GroundedAttachmentAnswer.download

    def test_registered_orders_ties_and_cold_evidence_or_refuses_entire_batch(self):
        db = Path(self.enterContext(TemporaryDirectory())) / "dates.sqlite"
        ask = self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline only")))
        send = self.enterContext(patch("attachment_model_transport.PreparedRequest.send",
                                       side_effect=AssertionError("offline only")))
        saved = []
        with live(db) as port:
            api = LocalAPI(port)
            for direction, third, descending in (("从新到旧", "Date: 2026-03-01", True),
                                                  ("从早到晚", "Date: 2026-03-01", False),
                                                  ("从晚到早", "Date: 2026-02-30", None)):
                q = f"请把这三份附件按日期{direction}排序。"
                key = api.create(q, 3)["batch_id"]
                docs = ["旧截止日期：2099-12-31\r\n日期：2024-02-29", "日期：2026-03-01", third]
                for slot, body in enumerate(docs, 1):
                    self.upload(api, key, slot, body)
                result = self.finish(api, key)["result"]
                self.assertEqual(result["mode"], "literal-fields")
                self.assertEqual(result["files"], [{"filename": "same.txt", "sha256": sha256(x.encode()).hexdigest()}
                                                   for x in docs])
                body = result["text"]
                if descending is None:
                    self.assertIn("不对部分附件排序", body)
                    self.assertNotIn("原文：", body)
                else:
                    tie = "2026-03-01：附件 2、附件 3（并列）"
                    early = "2024-02-29：附件 1"
                    self.assertEqual(body.splitlines()[1:3], [tie, early] if descending else [early, tie])
                    self.assertIn("最晚日期 · "+tie, body)
                    self.assertIn("从晚到早" if descending else "从早到晚", body.splitlines()[0])
                    ids = [2,3,1] if descending else [1,2,3]
                    offsets = [body.index("附件 %d · same.txt · 第 " % i) for i in ids]
                    self.assertEqual(offsets, sorted(offsets))
                    self.assertNotIn("2099-12-31", body)
                md = self.download(port, key)
                self.assertIn(body.encode(), md)
                saved.append((key, result, md))
            with self.assertRaisesRegex(ClientError, "问题指定 3 份附件"):
                api.create("把这三份附件按日期从新到旧排序", 2)
        with live(db) as port:
            for key, result, md in saved:
                self.assertEqual(LocalAPI(port).task(key)["result"], result)
                self.assertEqual(self.download(port, key), md)
        ask.assert_not_called()
        send.assert_not_called()

    def test_modifiers_must_not_be_dropped(self):
        for q in ("把这三份附件按修改日期从新到旧排序", "把这三份附件按日期从新到旧排序后只保留第一份",
                  "把这三份附件按日期从新到旧排序并删除重复文件", "把这三份附件按日期从旧到新排序，发给同事"):
            self.assertIsNone(Chronology.parse(q))

    def test_explicit_version_order_uses_numeric_segments_and_keeps_source_spellings(self):
        db = Path(self.enterContext(TemporaryDirectory())) / "versions.sqlite"
        ask = self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline only")))
        send = self.enterContext(patch("attachment_model_transport.PreparedRequest.send",
                                       side_effect=AssertionError("offline only")))
        saved = []
        with live(db) as port:
            api = LocalAPI(port)
            for direction, third, descending in (("从高到低", "版本：v1.10", True),
                                                  ("从低到高", "版本：v1.10", False),
                                                  ("从高到低", "版本：1.10.0", None)):
                key = api.create(f"请把这三份附件按版本号{direction}排序。", 3)["batch_id"]
                docs = ["旧版本：9.99\r\n版本号：1.9", "Version: V1.10", third]
                for slot, data in enumerate(docs, 1):
                    self.upload(api, key, slot, data)
                result = self.finish(api, key)["result"]
                self.assertEqual(result["mode"], "literal-fields")
                self.assertEqual(result["files"], [{"filename": "same.txt", "sha256": sha256(x.encode()).hexdigest()}
                                                   for x in docs])
                body = result["text"]
                if descending is None:
                    self.assertIn("版本格式的段数不一致", body)
                    self.assertNotIn("原文：", body)
                else:
                    tie, first = "V1.10：附件 2、附件 3（并列）", "1.9：附件 1"
                    self.assertEqual(body.splitlines()[1:3], [tie, first] if descending else [first, tie])
                    self.assertIn(f"版本顺序（{direction}）", body.splitlines()[0])
                    self.assertIn("最高版本 · "+tie, body)
                    witnesses = ("原文：版本号：1.9", "原文：Version: V1.10", "原文：版本：v1.10")
                    seq = (1, 2, 0) if descending else (0, 1, 2)
                    positions = [body.index(witnesses[i]) for i in seq]
                    self.assertEqual(positions, sorted(positions))
                    self.assertNotIn("9.99", body)
                md = self.download(port, key)
                self.assertIn(body.encode(), md)
                saved.append((key, result, md))
            with self.assertRaisesRegex(ClientError, "问题指定 3 份附件"):
                api.create("把这三份附件按版本号从高到低排序", 2)
        with live(db) as port:
            for key, result, md in saved:
                self.assertEqual(LocalAPI(port).task(key)["result"], result)
                self.assertEqual(self.download(port, key), md)
        ask.assert_not_called()
        send.assert_not_called()
        for q in ("把这三份附件按历史版本号从高到低排序", "把这三份附件按日期从高到低排序",
                  "把这三份附件按版本号从新到旧排序", "把这三份附件按版本号从高到低排序，只保留第一份"):
            self.assertIsNone(Chronology.parse(q))

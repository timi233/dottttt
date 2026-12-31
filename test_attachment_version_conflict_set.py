"""Offline version conflicts must account for every original in the disputed group."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from attachment_version_changes import VersionChanges
from test_attachment_mixed_version import _word, _text_ref
from test_attachment_typed_field import src
from test_task_alerts import running_service
import test_word_table_source_preview as fixture


class ConflictInventory(TestCase):
    call = fixture.WordTableSourcePreview.call
    start = fixture.WordTableSourcePreview.start

    def test_whole_disputed_group_survives_export_and_restart_without_values(self):
        db = Path(self.enterContext(TemporaryDirectory())) / "inbox.sqlite"
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline")))
        names = ("版本.txt", "版本.docx", "旧版.txt", "版本.docx", "版本.txt")
        docs = tuple(src(name, raw) for name, raw in zip(names, (
            "版本：2.1\n负责人：雨杉".encode(),
            _word("Version: V2.1", "负责人：南杏"),
            "版本：1.0\n负责人：北岸".encode(),
            _word("版本号：v2.1", "", "负责人：青石"),
            "版本号：2.1\n备注：对照\n负责人：雨杉".encode(),
        ), strict=True))
        with running_service(db) as port:
            task, _, result = self.start(port, docs, prompt="按版本比较这五份附件的「负责人」")
            body = result["text"]
            self.assertTrue(body.startswith("未给出版本变化"), body)
            self.assertIn("同一版本的原文字段值冲突，不代选", body)
            offsets = []
            for slot, line in ((1, 2), (2, 2), (4, 3), (5, 3)):
                name, raw, digest = docs[slot-1]
                coords = ([_text_ref(raw, slot, n, name)[0] for n in (1, line)]
                          if name.endswith(".txt") else
                          [f"附件 {slot} · {name} · word/document.xml · 正文第 {n} 段" for n in (1, line)])
                proof = f"版本依据：{coords[0]}\n字段依据：{coords[1]}\nSHA-256：{digest}"
                self.assertIn(proof, body)
                offsets.append(body.index(proof))
            self.assertEqual(offsets, sorted(offsets))
            for hidden in ("附件 3 ·", docs[2][2], "雨杉", "南杏", "北岸", "青石", "原文：", "相邻可核对版本"):
                self.assertNotIn(hidden, body)
            status, md = self.call(port, task + "/result.md")
            self.assertEqual(status, 200)
            self.assertIn(body.encode(), md)
        with running_service(db) as port:
            self.assertEqual(self.call(port, task)[1]["result"], result)
            self.assertEqual(self.call(port, task + "/result.md"), (200, md))
        model.assert_not_called()

    def test_maximum_batch_long_names_keeps_all_coordinates_bounded(self):
        request = VersionChanges("负责人")
        for slot in range(1, 33):
            name = "档" * 250 + (".txt" if slot % 2 else ".docx")
            version = f"1.{1 + slot % 3}"
            source = (f"版本：{version}\n负责人：人选{slot}".encode() if slot % 2
                      else _word(f"版本：{version}", f"负责人：人选{slot}"))
            file, raw, digest = src(name, source)
            request.admit(file, raw, digest, slot)
        body = request.report(expected=32)
        self.assertLessEqual(len(body.encode()), 24 * 1024)
        self.assertEqual(body.count("不代选"), 3)
        for slot in range(1, 33):
            self.assertIn(f"版本依据：附件 {slot} · ", body)
            self.assertIn(f"字段依据：附件 {slot} · ", body)
        self.assertNotIn("人选", body)
        self.assertEqual(body.count("UTF-8 字节"), 32)
        self.assertEqual(body.count("正文第"), 32)

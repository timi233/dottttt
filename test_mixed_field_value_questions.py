"""Explicit per-original questions through ordinary desktop chat; no inference."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from attachment_typed_field import MixedFieldValues
from literal_fields import requested
from server import desktop_lookup
from test_attachment_typed_field import book, cols, txt, typed_row, word
from test_task_alerts import running_service
import test_word_table_source_preview as fixture


ZH = "这三份附件里「展签批号」的原文值分别是什么？"
EN = 'What is the original value of "Exhibit tag" in each of these three attachments?'


def materials(field, *, missing=False):
    return (txt(f"参考：干燥柜\n{field}：000714", name="展签记录.txt"),
            word("展台：青瓷", f"{field}：YT-082", name="展签交接.docx"),
            book(cols(4, "旧字段", "E-000"), typed_row(7, "其他" if missing else field, "n", "860.50")))


class PerOriginalQuestions(TestCase):
    call = fixture.WordTableSourcePreview.call
    start = fixture.WordTableSourcePreview.start

    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "tags.sqlite"
        self.model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline only")))

    def test_explicit_questions_open_pinned_batch_and_export_per_original_after_restart(self):
        saved = []
        with running_service(self.path) as port:
            for q, key in ((ZH, "展签批号"), (EN, "Exhibit tag")):
                with self.subTest(question=q):
                    task, _, result = self.start(port, materials(key), prompt=q)
                    self.assertEqual(result["mode"], "literal-fields")
                    self.assertIn("完整字段 1/1", result["text"])
                    for proof in ('第 2 行："000714"〔原文类型：文本〕',
                                  '正文第 2 段："YT-082"〔原文类型：文本〕',
                                  '字段 A7 / 值 B7："860.50"〔原文类型：数值（未格式化）〕'):
                        self.assertIn(proof, result["text"])
                    self.assertNotIn("E-000", result["text"])
                    md = self.call(port, task+"/result.md")
                    self.assertEqual(md[0], 200)
                    self.assertIn(result["text"].encode(), md[1])
                    saved.append((task, result, md))
        with running_service(self.path) as port:
            for task, result, md in saved:
                self.assertEqual(self.call(port, task)[1]["result"], result)
                self.assertEqual(self.call(port, task+"/result.md"), md)
        self.model.assert_not_called()

    def test_missing_original_never_yields_other_values_or_witness(self):
        with running_service(self.path) as port:
            task, _, result = self.start(port, materials("展签批号", missing=True), prompt=ZH)
            self.assertIn("完整字段 0/1", result["text"])
            self.assertIn("未找到", result["text"])
            for secret in ("000714", "YT-082", "860.50"):
                self.assertNotIn(secret, result["text"])
            self.assertEqual(self.call(port, task+"/sources/2/cell",
                                      {"field":"展签批号", "sheet":"项目", "cell":"B7", "cell_type":"number"})[0], 409)
        self.model.assert_not_called()

    def test_no_partial_match_no_scope_change_or_mobile_command(self):
        for q, key in ((ZH, "展签批号"), (EN, "Exhibit tag")):
            self.assertEqual(desktop_lookup(q, expected=3), MixedFieldValues((key,), 3))
            self.assertIsNone(requested(q))
            with self.assertRaises(ValueError):
                desktop_lookup(q, expected=2)
        for q in (ZH+" 只看第一份", ZH.replace("展签批号", " 展签批号"), ZH.replace("原文值", "合计"),
                  ZH.replace("分别", "是否一致"), ZH.replace("三份", "几份"),
                  ZH.replace("「展签批号」", "「展签批号」和「展位」"),
                  EN.replace("original value", "average"), EN+" Only use the newest.",
                  EN.replace("each of these three", "the"), EN.replace('"Exhibit tag"', '"Exhibit tag.*"')):
            try:
                intent = desktop_lookup(q, expected=3)
            except ValueError:
                continue
            self.assertNotIsInstance(intent, MixedFieldValues, q)

"""Counted first-party comparisons keep curly-quoted field names intact."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from literal_fields import CountedComparison, requested
from server import desktop_lookup
from test_attachment_typed_field import book, cols, txt, word
from test_task_alerts import running_service
import test_word_table_source_preview as fixture


QUESTION = "这三份附件的‘取件和归还标签’和‘架位’是否一致？"


class MixedCurlyQuotedComparison(TestCase):
    start = fixture.WordTableSourcePreview.start
    call = fixture.WordTableSourcePreview.call

    def test_ordinary_batch_preserves_each_quoted_field_slot_and_source(self):
        originals = (
            txt("原架位：忽略\r\n\r\n取件和归还标签：P-0081\r\n架位：C-17", "流转.txt"),
            word("架位：D-22", "取件和归还标签：P-0081", name="核点.docx"),
            book(cols(5, "架位", "C-17"), cols(17, "取件和归还标签", "P-0081")),
        )
        db = Path(self.enterContext(TemporaryDirectory())) / "ordinary.sqlite"
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline only")))
        with running_service(db) as port:
            task, _, result = self.start(port, originals, prompt=QUESTION)
            self.assertEqual(result["mode"], "literal-fields")
            self.assertEqual(result["files"], [dict(filename=n, sha256=h) for n, _, h in originals])
            intro, label, location = result["text"].split("\n\n")
            self.assertIn("2 个原文字段", intro)
            self.assertIn('字段 1 · 「取件和归还标签」', label)
            self.assertIn('3 份原件均记录为 "P-0081"', label)
            self.assertIn('字段 2 · 「架位」', location)
            self.assertIn("记录的值不同，未选择其中任何一份", location)
            for section, coords, values in (
                (label, ("第 3 行", "正文第 2 段", '工作表 "项目"，字段 A17 / 值 B17'), ("P-0081",)*3),
                (location, ("第 4 行", "正文第 1 段", '工作表 "项目"，字段 A5 / 值 B5'), ("C-17", "D-22", "C-17")),
            ):
                for i, ((name, _, _), pos, value) in enumerate(zip(originals, coords, values), 1):
                    self.assertIn(f'附件 {i} · "{name}" · {pos}："{value}"', section)
            self.assertNotIn("忽略", result["text"])
            status, md = self.call(port, task + "/result.md")
            self.assertEqual(status, 200)
            self.assertIn(result["text"].encode(), md)
        with running_service(db) as port:
            self.assertEqual(self.call(port, task)[1]["result"], result)
            self.assertEqual(self.call(port, task + "/result.md"), (200, md))
        model.assert_not_called()

    def test_quoted_names_do_not_change_scope_or_fall_back_to_partial_comparison(self):
        mixed = QUESTION.replace("‘取件和归还标签’", "「取件和归还标签」")
        self.assertEqual(CountedComparison.parse(mixed).keys, ("取件和归还标签", "架位"))
        for text, count in ((QUESTION, 2), (QUESTION.replace("架位’", "架位'"), 3),
                            (QUESTION.replace("架位", "取件和归还标签"), 3),
                            (QUESTION + "只看最后一份。", 3)):
            with self.subTest(text=text, count=count), self.assertRaises(ValueError):
                desktop_lookup(text, expected=count)
        self.assertIsNone(requested(QUESTION))  # no mobile permission/command

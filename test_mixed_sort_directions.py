"""Numeric sorting in everyday Chinese, through a real mixed-file batch and cold export."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from attachment_numeric_comparison import NumericComparison
from literal_fields import requested
from server import desktop_lookup
from test_fresh_offline_task_acceptance import local
import test_mixed_numeric_compare as fixture
from test_task_alerts import running_service


class MixedSortDirections(TestCase):
    register = fixture.MixedNumeric.register

    def test_mixed_sort_and_cold_export(self):
        db = Path(self.enterContext(TemporaryDirectory())) / "sort.sqlite"
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline only")))
        sender = self.enterContext(patch("attachment_model_transport.PreparedRequest.send",
                                         side_effect=AssertionError("no transport")))
        saved = []
        with running_service(db) as port:
            for direction, values in (("升序", ("-2.60 CNY", "0.00 CNY", "14.30 CNY")),
                                      ("降序", ("14.30 CNY", "0.00 CNY", "-2.60 CNY"))):
                with self.subTest(direction=direction):
                    prompt = "请把这三份附件按「报价」" + direction + "排序。"
                    task, result, md = self.register(port, fixture.material(
                        txt="0.00 CNY", word="14.30 CNY", sheet="-2.60 CNY"), prompt)
                    self.assertEqual(result["mode"], "literal-fields")
                    text = result["text"]
                    self.assertEqual([text.index('"'+v+'"') for v in values],
                                     sorted(text.index('"'+v+'"') for v in values))
                    for source in ('第 3 行', '正文第 2 段', '字段 A13 / 值 B13'):
                        self.assertIn(source, text)
                    self.assertNotIn("100 CNY", text)
                    self.assertIn(text.encode(), md)
                    saved.append((task, result, md))
        with running_service(db) as port:
            for task, result, md in saved:
                self.assertEqual(local(port, task)[1]["result"], result)
                self.assertEqual(local(port, task + "/result.md"), (200, md))
        model.assert_not_called()
        sender.assert_not_called()

    def test_direction_never_changes_scope(self):
        prompt = "请把这三份附件按「报价」降序排序。"
        self.assertIsNone(requested(prompt))
        with self.assertRaises(ValueError):
            desktop_lookup(prompt, expected=2)
        for phrase in (prompt + "只看最后一份。", prompt.replace("降序", "降序或升序"),
                       prompt.replace("「报价」", "「报价」和「数量」"), prompt.replace("这三份", "这些")):
            self.assertIsNone(NumericComparison.parse(phrase))

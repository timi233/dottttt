"""Exact numeric order requests in the ordinary local conversation, no model."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from attachment_numeric_comparison import NumericComparison
from literal_fields import requested
from server import desktop_lookup
from test_attachment_typed_field import book, cols, txt, word
from test_task_alerts import running_service
import test_word_table_source_preview as fixture


ZH = "请把这三份附件按「装载重量」从低到高排序。"
EN = 'Sort these three attachments by "Payload" from highest to lowest.'


def materials(field, sheet="4.71000002 kg"):
    return (txt(f"原始读数：忽略\r\n\r\n{field}：4.71000002 kg", name="台秤.txt"),
            word("批号：WX-16", f"{field}：4.71000001 kg", name="装载记录.docx"),
            book(cols(11, "Previous", "99 kg"), cols(23, field, sheet)))


class ExplicitNumericOrder(TestCase):
    start = fixture.WordTableSourcePreview.start
    call = fixture.WordTableSourcePreview.call

    def test_both_orders_with_sources_and_cold_readback(self):
        db = Path(self.enterContext(TemporaryDirectory())) / "local.sqlite"
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("local only")))
        saved = []
        with running_service(db) as port:
            for prompt, field, order in ((ZH, "装载重量", (1, 0, 2)), (EN, "Payload", (0, 2, 1))):
                with self.subTest(prompt=prompt):
                    originals = materials(field)
                    task, _, result = self.start(port, originals, prompt=prompt)
                    self.assertEqual(result["mode"], "literal-fields")
                    text = result["text"]
                    refs = (f'第 3 行：「{field}」 = "4.71000002 kg"',
                            f'正文第 2 段：「{field}」 = "4.71000001 kg"',
                            f'字段 A23 / 值 B23：「{field}」 = "4.71000002 kg"')
                    indexes = [text.index(refs[i]) for i in order]
                    self.assertEqual(indexes, sorted(indexes))
                    self.assertIn("从低到高" if prompt == ZH else "从高到低", text)
                    self.assertNotIn("99 kg", text)
                    self.assertEqual(result["files"], [{"filename": n, "sha256": h} for n, _, h in originals])
                    status, md = self.call(port, task+"/result.md")
                    self.assertEqual(status, 200)
                    self.assertIn(text.encode(), md)
                    saved.append((task, result, md))
            _, _, withheld = self.start(port, materials("装载重量", "4.71000002 g"), prompt=ZH)
            self.assertIn("单位不一致", withheld["text"])
            self.assertNotIn("4.710", withheld["text"])
            # A legacy withheld task remains withheld after an upgrade. Only a
            # newly and explicitly submitted order request is eligible.
            with patch("attachment_numeric_comparison._ORDER_QUERIES", ()):
                old, _, previous = self.start(port, materials("装载重量"), prompt=ZH)
                self.assertEqual(previous["mode"], "attachment-withheld")
                status, md = self.call(port, old+"/result.md")
                self.assertEqual(status, 200)
                saved.append((old, previous, md))
        with running_service(db) as port:
            for task, result, md in saved:
                self.assertEqual(self.call(port, task)[1]["result"], result)
                self.assertEqual(self.call(port, task+"/result.md"), (200, md))
        model.assert_not_called()

    def test_explicit_scope_only(self):
        for prompt in (ZH, EN):
            self.assertIsInstance(desktop_lookup(prompt, expected=3), NumericComparison)
            self.assertIsNone(requested(prompt))
            with self.assertRaises(ValueError):
                desktop_lookup(prompt, expected=2)
        for prompt in (ZH + "再按价格排序", ZH.replace("排序", "排序，仅看前两份"),
                       ZH.replace("三份", "几份"), ZH.replace("「装载重量」", "「装载重量」和「报价」"),
                       ZH.replace("装载重量", "日期"), EN.replace("Payload", "Revision"),
                       EN.replace("three attachments", "selected attachments"),
                       EN.replace("highest to lowest", "best value"), EN + " Choose the winner."):
            try:
                intent = desktop_lookup(prompt)
            except ValueError:
                continue
            self.assertNotIsInstance(intent, NumericComparison, prompt)

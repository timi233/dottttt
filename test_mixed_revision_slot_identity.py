"""An ordinary user checks successive revisions of the same-named originals, in a different order."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from test_attachment_typed_field import book, cols, src, txt, word
from test_task_alerts import running_service
import test_word_table_source_preview as fixture


ASK = "这三份附件里「箱封号」的原文值分别是什么？"
CELL = {"field": "箱封号", "sheet": "项目", "cell": "B14", "cell_type": "text"}


def records(mark, *, word_key="箱封号", conflicting=False):
    notes = txt("旧箱封号：不入选\r\n\r\n箱封号：" + mark + "-00019", "装箱单.txt")
    slip = word("箱封号前缀：不入选", word_key + "：" + mark + "-00027", name="装箱单.docx")
    labels = [cols(11, "旧箱封号", "不入选"), cols(14, "箱封号", mark + "-00034")]
    if conflicting:
        labels.append(cols(21, "箱封号", mark + "-00083"))
    matrix = src("装箱单.xlsx", book(*labels)[1])
    return notes, slip, matrix


class MixedRevisionSlotIdentity(TestCase):
    call = fixture.WordTableSourcePreview.call
    start = fixture.WordTableSourcePreview.start

    def test_each_revision_uses_its_own_submission_order_and_exact_cell(self):
        db = Path(self.enterContext(TemporaryDirectory())) / "ordinary.sqlite"
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline only")))
        with running_service(db) as port:
            saved = []
            for mark, order in (("甲", (2, 0, 1)), ("乙", (1, 2, 0))):
                originals = records(mark)
                batch = tuple(originals[i] for i in order)
                task, _, result = self.start(port, batch, prompt=ASK)
                self.assertEqual(result["mode"], "literal-fields")
                self.assertEqual(result["files"], [{"filename": name, "sha256": digest}
                                                   for name, _, digest in batch])
                self.assertIn("完整字段 1/1", result["text"])
                locators = ("第 3 行", "正文第 2 段", '工作表 "项目"，字段 A14 / 值 B14')
                values = (mark + "-00019", mark + "-00027", mark + "-00034")
                lines = [line for line in result["text"].splitlines() if line.startswith("附件 ")]
                self.assertEqual(lines, [
                    f'附件 {slot} · "{originals[i][0]}" · {locators[i]}："{values[i]}"〔原文类型：文本〕'
                    for slot, i in enumerate(order, 1)])
                self.assertNotIn("不入选", result["text"])
                saved.append((task, order.index(2), originals[2][2], values[2]))
            # Read the older result after creating the newer one. Identical filenames and
            # sheet/cell/field alone never license a cached answer from the other task.
            for (task, slot, digest, value), (_, other_slot, _, _) in zip(saved, reversed(saved)):
                self.assertEqual(self.call(port, f"{task}/sources/{slot}/cell", CELL), (200, {
                    "kind": "xlsx-field-cell", "task_id": task.rsplit("/", 1)[-1], "attachment": slot + 1,
                    "filename": "装箱单.xlsx", "sha256": digest, **CELL, "value": value}))
                code, body = self.call(port, f"{task}/sources/{other_slot}/cell", CELL)
                self.assertIn(code, (404, 409))
                self.assertEqual(set(body), {"error"})
                self.assertNotIn(value, body["error"])
        model.assert_not_called()

    def test_same_named_revision_with_missing_or_conflicting_field_releases_no_partial_values(self):
        db = Path(self.enterContext(TemporaryDirectory())) / "ordinary.sqlite"
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline only")))
        with running_service(db) as port:
            for kwargs, reason in (({"word_key": "原箱封号"}, "未找到"), ({"conflicting": True}, "出现 2 次")):
                with self.subTest(kwargs=kwargs):
                    notes, slip, matrix = records("丙", **kwargs)
                    task, _, result = self.start(port, (matrix, slip, notes), prompt=ASK)
                    self.assertEqual(result["mode"], "literal-fields")
                    self.assertIn("完整字段 0/1", result["text"])
                    self.assertIn(reason, result["text"])
                    self.assertNotIn("丙-", result["text"])
                    self.assertNotIn("〔原文类型", result["text"])
                    for cell in ("B14", "B21"):
                        code, body = self.call(port, task + "/sources/0/cell", {**CELL, "cell": cell})
                        self.assertEqual(code, 409)
                        self.assertEqual(set(body), {"error"})
                        self.assertNotIn("丙-", body["error"])
        model.assert_not_called()

"""Ordinary chat: an explicit request for sources must not lose its per-file scope."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from literal_fields import requested
from server import desktop_lookup
from test_attachment_typed_field import book, cols, txt, typed_row, word
from test_task_alerts import running_service
import test_word_table_source_preview as fixture

ASK = "请逐份列出这三份附件里「留样编号」和「留样净重」的原文值，并标明出处。"


def materials(*, incomplete=False):
    return (
        txt("原留样编号：不要选\r\n\r\n留样编号：000036\r\n留样净重：1.060", "收样联.txt"),
        word("复核班组：乙", "留样净重：1.0600", "留样编号：X-005", name="复核单.docx"),
        book(cols(4, "留样编号", "B-37"), typed_row(12, "旧留样净重" if incomplete else "留样净重", "n", "1.06")),
    )


class CitedRawValues(TestCase):
    start = fixture.WordTableSourcePreview.start
    call = fixture.WordTableSourcePreview.call

    def test_return_each_original_without_normalizing_and_export_exact_result(self):
        db = Path(self.enterContext(TemporaryDirectory())) / "records.db"
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline")))
        saved = []
        with running_service(db) as port:
            for incomplete in (False, True):
                rows = materials(incomplete=incomplete)
                task, _, result = self.start(port, rows, prompt=ASK)
                self.assertEqual(result["mode"], "literal-fields")
                self.assertEqual(result["files"], [dict(filename=n, sha256=d) for n, _, d in rows])
                text = result["text"]
                head, ids, weights = text.split("\n\n")
                self.assertIn("完整字段 1/2" if incomplete else "完整字段 2/2", head)
                for name, pos, value in (("收样联.txt", "第 3 行", "000036"),
                                         ("复核单.docx", "正文第 3 段", "X-005"),
                                         ("清单.xlsx", '工作表 "项目"，字段 A4 / 值 B4', "B-37")):
                    self.assertIn(f'"{name}" · {pos}："{value}"〔原文类型：文本〕', ids)
                self.assertNotIn("不要选", text)
                if incomplete:
                    self.assertIn("未找到", weights)
                    self.assertNotIn('："1.06', text)
                    self.assertEqual(self.call(port, task + "/sources/2/cell", {
                        "sheet": "项目", "cell": "B12", "cell_type": "number", "field": "留样净重"})[0], 409)
                else:
                    for pos, val, kind in (("第 4 行", "1.060", "文本"), ("正文第 2 段", "1.0600", "文本"),
                                          ('工作表 "项目"，字段 A12 / 值 B12', "1.06", "数值（未格式化）")):
                        self.assertIn(f'{pos}："{val}"〔原文类型：{kind}〕', weights)
                code, markdown = self.call(port, task + "/result.md")
                self.assertEqual(code, 200)
                self.assertIn(text.encode(), markdown)
                saved.append((task, result, markdown))
        with running_service(db) as port:
            for task, result, markdown in saved:
                self.assertEqual(self.call(port, task)[1]["result"], result)
                self.assertEqual(self.call(port, task + "/result.md"), (200, markdown))
        model.assert_not_called()

    def test_does_not_take_over_filtered_questions_or_mobile_commands(self):
        intent = desktop_lookup(ASK, expected=3)
        self.assertEqual(intent.keys, ("留样编号", "留样净重"))
        self.assertEqual(intent.source_count, 3)
        self.assertEqual(desktop_lookup("这三份附件，请逐份列出「留样编号」和「留样净重」的原始值，注明来源。", expected=3), intent)
        self.assertIsNone(requested(ASK))
        with self.assertRaises(ValueError):
            desktop_lookup(ASK, expected=2)
        for change in ("并标明出处，只列最新一份。", "并标明出处，再算平均值。", "并标明推测来源。"):
            with self.subTest(change=change), self.assertRaises(ValueError):
                desktop_lookup(ASK.replace("并标明出处。", change), expected=3)

"""Only mass-compatible quantities can rank exact weight fields in sealed originals."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from attachment_typed_field import check_mixed_numeric
import test_word_table_source_preview as fixture
from server import desktop_lookup
from test_task_alerts import running_service
from test_attachment_numeric_comparison import query
from test_attachment_typed_field import book, cols, txt, word


def reports(field, values):
    question = f"请把这三份附件按「{field}」从低到高排序。"
    lines = tuple(f"{field}：{value}" for value in values)
    flat = query(*(f"批号：{i}\n{line}" for i, line in enumerate(lines)), question=question)
    rows = (txt("批号：甲\r\n" + lines[0]), word("批号：乙", lines[1]),
            book(cols(11, "旧批号", "999"), cols(14, field, values[2])))
    mixed = check_mixed_numeric(desktop_lookup(question, expected=3), rows,
                                sealed_manifest=tuple((name, sha) for name, _, sha in rows))
    return flat.report(expected=3), mixed


class MassDimension(TestCase):
    def test_explicit_currency_length_or_ratio_cannot_win_a_weight_ranking(self):
        for field, fmt in (("装载重量", "USD {}"), ("毛重", "{} cm"), ("净重", "{}%"),
                           ("重量", "{} EUR")):
            values = tuple(fmt.format(n) for n in (12, 8, 4))
            flat, mixed = reports(field, values)
            for report in (flat, mixed.owner_text):
                with self.subTest(field=field, report=report.splitlines()[0]):
                    self.assertTrue(report.startswith("未比较数值"), report.splitlines()[0])
                    self.assertEqual(report.count("不是重量单位"), 3)
                    for value in values:
                        self.assertNotIn(value, report)
            self.assertFalse(mixed.xlsx_cells)

    def test_one_invalid_source_withholds_the_entire_group_and_no_unit_conversion(self):
        for values, reason in ((("12 kg", "8 kg", "4 台"), "不是重量单位"),
                               (("12 kg", "8 kg", "4 g"), "单位不一致"),
                               (("12 kg", "8 kg", "4"), "单位不一致")):
            flat, mixed = reports("装载重量", values)
            for report in (flat, mixed.owner_text):
                with self.subTest(values=values):
                    self.assertTrue(report.startswith("未比较数值"))
                    self.assertIn(reason, report)
                    self.assertNotIn("最低", report)
            self.assertIn("字段 A14 / 值 B14", mixed.owner_text)
            self.assertFalse(mixed.xlsx_cells)

    def test_mass_exact_bytes_ties_and_unrelated_field_names_remain_unchanged(self):
        for field, unit in (("装载重量", " kg"), ("毛重", " g"), ("净重", ""),
                            ("重量增长率", "%")):
            values = tuple(n + unit for n in ("12.0", "8.00", "8.000"))
            flat, mixed = reports(field, values)
            with self.subTest(field=field, unit=unit):
                self.assertIn("最低数值（并列）：附件 2、附件 3", flat.splitlines()[0])
                self.assertIn("最低原文数值（并列 2 份）", mixed.owner_text.splitlines()[0])
                for value, location in zip(values, ("第 2 行", "正文第 2 段", "字段 A14 / 值 B14")):
                    self.assertIn(f'原文：{field}：{value}', flat)
                    self.assertIn(f'{location}：「{field}」 = "{value}"', mixed.owner_text)
                self.assertTrue(mixed.xlsx_cells)


    start, call = fixture.WordTableSourcePreview.start, fixture.WordTableSourcePreview.call

    def test_local_task_and_download_remain_withheld_after_restart(self):
        db = Path(self.enterContext(TemporaryDirectory())) / "weighing.sqlite"
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline")))
        rows = (txt("装载重量：12 元"), word("单据：称重单", "装载重量：8 元"),
                book(cols(14, "装载重量", "4 元")))
        with running_service(db) as port:
            task, _, result = self.start(port, rows, prompt="请把这三份附件按「装载重量」从低到高排序。")
            self.assertEqual(result["mode"], "literal-fields", result["text"])
            self.assertEqual(result["files"], [{"filename": n, "sha256": h} for n, _, h in rows])
            body = result["text"]
            self.assertEqual(body.count("不是重量单位"), 3)
            self.assertNotIn("最低原文数值", body)
            self.assertNotIn("4 元", body)
            code, md = self.call(port, task + "/result.md")
            self.assertEqual(code, 200)
            self.assertIn(body.encode(), md)
        with running_service(db) as port:
            self.assertEqual(self.call(port, task)[1]["result"], result)
            self.assertEqual(self.call(port, task + "/result.md"), (200, md))
            self.assertEqual(self.call(port, task + "/sources/2/cell",
                                       {"sheet": "项目", "cell": "B14"})[0], 409)
        model.assert_not_called()

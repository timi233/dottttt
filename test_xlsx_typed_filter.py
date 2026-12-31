"""A literal text ID, a number and a Boolean bit are not one Excel filter."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import test_xlsx_sources as desktop
from test_attachment_typed_field import book, cols, typed_row
from test_server import live
from xlsx_query import XlsxQuery


def fixture():
    return book(cols(3, "文本编号", "1"), typed_row(7, "数值计数", "n", "1"),
                typed_row(9, "审核标记", "b", "1"), typed_row(12, "否决标记", "b", "0"),
                cols(15, "逐字文本", "TRUE"), cols(17, "另一个文本编号", "01"))


def query(kind="", value="1"):
    return f"在工作表「项目」中筛选 B 列{kind}等于「{value}」，列出 A 列"


class TypedExcelFilter(TestCase):
    call = desktop.XlsxDesktopSources.call
    upload = staticmethod(desktop.XlsxDesktopSources.upload)
    finish = desktop.XlsxDesktopSources.finish

    def test_unqualified_bits_are_not_false_matches_and_each_explicit_type_is_independent(self):
        db = Path(self.enterContext(TemporaryDirectory())) / "ordinary.sqlite"
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline only")))
        name, raw, digest = fixture()
        saved = []
        with live(db, model="synthetic") as port:
            for kind, value, row in (("", "1", None), ("", "TRUE", None), ("", "0", None),
                                      ("文本", "1", 3), ("数值", "1", 7), ("布尔", "真", 9),
                                      ("布尔", "假", 12), ("文本", "TRUE", 15), ("", "01", 17)):
                with self.subTest(kind=kind, value=value):
                    task = "/api/tasks/" + self.call(port, "/api/tasks", {
                        "expected": 1, "instruction": query(kind, value)}, status=201)[0]["batch_id"]
                    self.call(port, task + "/files", self.upload(1, name, raw))
                    result = self.finish(lambda: self.call(port, task)[0])["result"]
                    self.assertEqual(result["mode"], "literal-fields")
                    self.assertEqual(result["files"], [{"filename": name, "sha256": digest}])
                    if row is None:
                        self.assertIn("需先明确筛选值的类型", result["text"])
                        self.assertNotIn("找到", result["text"])
                        for label in ("文本编号", "审核标记", "数值计数", "逐字文本", "否决标记"):
                            self.assertNotIn(label, result["text"])
                        self.assertNotIn("xlsx_citations", result)
                    else:
                        self.assertIn("找到 1 行", result["text"])
                        self.assertEqual(result["xlsx_citations"]["cells"], [f"A{row}", f"B{row}"])
                    md, _ = self.call(port, task + "/result.md")
                    self.assertIn(result["text"].encode(), md)
                    saved.append((task, result, md, row))
        with live(db) as port:
            for task, result, md, row in saved:
                self.assertEqual(self.call(port, task)[0]["result"], result)
                self.assertEqual(self.call(port, task + "/result.md")[0], md)
                if row:
                    cited, _ = self.call(port, task + "/sources/0/cells", {}, origin=True)
                    self.assertEqual([e["cell"] for e in cited["cells"]], [f"A{row}", f"B{row}"])
                    # Including a different actual cell with the same raw literal.
                    for other in (3, 7, 9):
                        if other != row:
                            self.call(port, task + "/sources/0/cell", {"cell": f"B{other}"}, origin=True, status=404)
                else:
                    self.call(port, task + "/sources/0/cells", {}, origin=True, status=404)
        model.assert_not_called()

    def test_typed_value_does_not_coerce_other_spellings_or_bypass_limits(self):
        name, raw, digest = fixture()
        for kind, value in (("文本", "1.0"), ("数值", "1.00")):
            req = XlsxQuery.parse(query(kind, value))
            req.admit(name, raw, digest, 1)
            cells, report = req.output(expected=1)
            self.assertEqual(cells, {})
            self.assertIn("找到 0 行", report)
        with self.assertRaisesRegex(ValueError, "布尔"):
            XlsxQuery.parse(query("布尔", "随意"))
        self.assertIsNone(XlsxQuery.parse(query("数值", "1") + "，下单"))

    def test_same_raw_literal_but_number_date_and_text_do_not_mix(self):
        name, raw, digest = book(cols(4, "文本代码", "29"), typed_row(8, "数值代码", "n", "29"),
                                 cols(12, "文本日期", "2027-01-03"),
                                 typed_row(18, "日期常量", "d", "2027-01-03"))
        for kind, value, selected in (("", "29", None), ("文本", "29", 4), ("数值", "29", 8),
                                       ("", "2027-01-03", None), ("文本", "2027-01-03", 12),
                                       ("日期", "2027-01-03", 18)):
            with self.subTest(kind=kind, value=value):
                req = XlsxQuery.parse(query(kind, value))
                req.admit(name, raw, digest, 1)
                cells, report = req.output(expected=1)
                if selected is None:
                    self.assertEqual(cells, {})
                    self.assertIn("需先明确筛选值的类型", report)
                else:
                    self.assertEqual(list(cells), [f"A{selected}", f"B{selected}"])
                    self.assertIn("找到 1 行", report)

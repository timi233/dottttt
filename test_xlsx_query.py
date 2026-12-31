"""Independent query contract tests; real parser accepts the readiness fixture."""
from hashlib import sha256
import unittest
from unittest.mock import patch

from evidence.office.xlsx_fixture import synthetic_workbook
from xlsx_query import EXAMPLE, XlsxQuery


def make(text=EXAMPLE, name="fixture.xlsx", raw=None):
    query = XlsxQuery.parse(text)
    if raw is None:
        raw = synthetic_workbook()
    query.admit(name, raw, sha256(raw).hexdigest(), 1)
    return query


class TestXlsxQuery(unittest.TestCase):
    def test_real_const_sheet_sources_not_pooled_or_inferred(self):
        data = synthetic_workbook()
        result = make(raw=data).report(expected=1)
        for value in ("找到 2 行", "项目!A3 原值：\"T01\"", "项目!B3 原值：\"通过\"",
                      "项目!A4 原值：\"T02\"", "项目!B4 原值：\"通过\"", sha256(data).hexdigest(),
                      "未调用模型"):
            self.assertIn(value, result)
        for value in ("T03", "项目!C5", "项目!B1"):
            self.assertNotIn(value, result)

    def test_incomplete_or_wrong_workbook_no_answer(self):
        self.assertIn("需核对一份完整", make().report(expected=2))
        self.assertIn("只支持一份", make(name="workbook.txt").report(expected=1))
        self.assertIn("格式不支持", make(raw=b"not a workbook").report(expected=1))
        query = make()
        name, raw, digest, position = query.sources[0]
        query.sources[0] = (name, raw + b" ", digest, position)
        self.assertIn("未通过完整性检查", query.report(expected=1))

    def test_formula_and_errors_fail_closed_if_relevant(self):
        self.assertIn("项目!C5", make(EXAMPLE.replace("B 列", "C 列")).report(expected=1))
        with patch("xlsx_query.read_workbook", return_value=_stub(
                    {"B3": "通过", "A3": "T01", "B4": "通过"}, err=("A4",))):
            result = make().report(expected=1)
            self.assertIn("输出单元格含公式或错误", result)
            self.assertIn("项目!A4", result)
            self.assertNotIn("T01", result)
            self.assertNotIn("找到", result)

    def test_exact_match_and_order_and_no_partial_if_missing(self):
        with patch("xlsx_query.read_workbook", return_value=_stub(
                    {"B11": "通过", "A11": "late", "B2": "通过", "A2": "early", "B4": "通过 "})):
            result = make().report(expected=1)
        self.assertIn("找到 2 行", result)
        self.assertLess(result.index("项目!A2"), result.index("项目!A11"))
        self.assertNotIn("项目!B4", result)
        with patch("xlsx_query.read_workbook", return_value=_stub({"B3": "通过"})):
            self.assertIn("没有可核对的常量值", make().report(expected=1))
        self.assertIn("未找到精确名称", make(EXAMPLE.replace("项目", "不存在")).report(expected=1))

    def test_limits_do_not_publish_partial_answer(self):
        plentiful = {f"{col}{row}": value for row in range(1, 66)
                     for col, value in (("A", "token"), ("B", "通过"))}
        with patch("xlsx_query.read_workbook", return_value=_stub(plentiful)):
            result = make().report(expected=1)
            self.assertIn("超过 64 行", result)
            self.assertNotIn("token", result)
        heavy = {f"{col}{row}": value for row in range(1, 21)
                 for col, value in (("A", "字" * 900), ("B", "通过"))}
        with patch("xlsx_query.read_workbook", return_value=_stub(heavy)):
            result = make().report(expected=1)
            self.assertIn("结果超出", result)
            self.assertNotIn("原值", result)

    def test_grammar_exact(self):
        self.assertIsNone(XlsxQuery.parse("总结 Excel 附件"))
        self.assertIsNone(XlsxQuery.parse(EXAMPLE + "：再改写原表"))
        with self.assertRaisesRegex(ValueError, "A 至 XFD"):
            XlsxQuery.parse(EXAMPLE.replace("B 列", "XFE 列"))


def _stub(cells, formula=(), err=()):
    class Workbook(dict):
        pass
    result = Workbook({"项目": cells})
    result.cell_types = {"项目": {address: "text" for address in cells}}
    result.formula_cells = {"项目": frozenset(formula)}
    result.error_cells = {"项目": frozenset(err)}
    return result

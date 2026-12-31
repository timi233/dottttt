"""The result (not just the filter) must distinguish a checkmark from a count."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import test_xlsx_sources as desktop
from test_attachment_typed_field import book, cols, typed_row
from test_server import live
from xlsx_query import XlsxQuery


def query(value):
    return f"在工作表「项目」中筛选 A 列等于「{value}」，列出 B 列"


class ProjectionTypes(TestCase):
    call = desktop.XlsxDesktopSources.call
    upload = staticmethod(desktop.XlsxDesktopSources.upload)
    finish = desktop.XlsxDesktopSources.finish

    def test_mixed_types_in_export_and_cold_reopen_with_exact_raw_cells(self):
        name, raw, digest = book(cols(2, "入围", "1"), typed_row(7, "入围", "n", "1"),
            typed_row(11, "入围", "b", "1"), typed_row(13, "入围", "b", "0"),
            cols(17, "入围", "2027-01-03"), typed_row(22, "入围", "d", "2027-01-03"),
            typed_row(30, "排除", "b", "0"))
        db = Path(self.enterContext(TemporaryDirectory())) / "ordinary.sqlite"
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline only")))
        with live(db, model="synthetic") as port:
            task = "/api/tasks/" + self.call(port, "/api/tasks", {
                "expected": 1, "instruction": query("入围")}, status=201)[0]["batch_id"]
            self.call(port, task + "/files", self.upload(1, name, raw))
            result = self.finish(lambda: self.call(port, task)[0])["result"]
            self.assertEqual(result["files"], [{"filename": name, "sha256": digest}])
            self.assertIn("找到 6 行", result["text"])
            for addr, label in (("B2", '文本："1"'), ("B7", '数值："1"'),
                                ("B11", "布尔真(1)"), ("B13", "布尔假(0)"),
                                ("B17", '文本："2027-01-03"'), ("B22", '日期："2027-01-03"')):
                self.assertIn(f"项目!{addr} {label}；", result["text"])
            self.assertNotIn("B30", result["text"])
            md = self.call(port, task + "/result.md")[0]
            self.assertIn(result["text"].encode(), md)
        with live(db) as port:
            self.assertEqual(self.call(port, task)[0]["result"], result)
            self.assertEqual(self.call(port, task + "/result.md")[0], md)
            cited, _ = self.call(port, task + "/sources/0/cells", {}, origin=True)
            self.assertEqual(cited["sha256"], digest)
            self.assertEqual([(c["cell"], c["value"]) for c in cited["cells"]],
                [(f"{col}{row}", label if col == "B" else "入围")
                 for row, label in ((2, "1"), (7, "1"), (11, "1"), (13, "0"),
                                    (17, "2027-01-03"), (22, "2027-01-03")) for col in ("B", "A")])
            self.call(port, task + "/sources/0/cell", {"cell":"B30"}, origin=True, status=404)
        model.assert_not_called()

    def test_lone_boolean_still_says_false_and_ordinary_text_remains_unchanged(self):
        name, raw, digest = book(typed_row(4, "是否获批", "b", "0"), cols(8, "文字编号", "001"))
        for key, line in (("是否获批", "项目!B4 布尔假(0)；"), ("文字编号", '项目!B8 原值："001"；')):
            req = XlsxQuery.parse(query(key))
            req.admit(name, raw, digest, 1)
            self.assertIn(line, req.report(expected=1))

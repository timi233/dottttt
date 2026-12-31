"""An agreed but incompatible object classifier cannot establish headcount."""
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from test_attachment_typed_field import book, cols, txt, word
from test_task_alerts import running_service
import test_word_table_source_preview as http


class CountClassifierConsistency(TestCase):
    call = http.WordTableSourcePreview.call
    start = http.WordTableSourcePreview.start

    def test_three_formats_one_question_and_no_partial_count(self):
        db = Path(self.enterContext(TemporaryDirectory())) / "ordinary.sqlite"
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline only")))
        transport = self.enterContext(patch("attachment_model_transport.PreparedRequest.send",
                                           side_effect=AssertionError("no transport")))
        saved = []
        with running_service(db) as port:
            for field, units, accepted in (
                ("人数", ("台", "台", "台"), False),
                ("Headcount", ("人", "台", "人"), False),
                ("人数", ("人", "人", "人"), True),
                ("数量", ("台", "台", "台"), True),
            ):
                with self.subTest(field=field, units=units):
                    names = ("北场.txt", "南场.docx", "清单.xlsx")
                    values = [f"{n} {unit}" for n, unit in zip((137, 241, 353), units)]
                    rows = (txt("来源：甲班\r\n" + field + "：" + values[0], name=names[0]),
                            word("来源：乙班", field + "：" + values[1], name=names[1]),
                            book(cols(27, field, values[2])))
                    task, _, result = self.start(port, rows, prompt=f"这三份附件的「{field}」合计是多少？")
                    body = result["text"]
                    self.assertEqual(result["files"], [{"filename": n, "sha256": h} for n, _, h in rows])
                    self.assertEqual(result["mode"], "literal-fields")
                    if accepted:
                        self.assertIn(f"「{field}」合计：731 {units[0]}", body)
                        for location, value in zip(("第 2 行", "正文第 2 段", "字段 A27 / 值 B27"), values):
                            self.assertIn(f'{location}：「{field}」 = "{value}"', body)
                    else:
                        self.assertTrue(body.startswith("未合计"), body)
                        self.assertIn("与字段含义不符", body)
                        for checked, loc in zip(units, ("第 2 行", "正文第 2 段", "字段 A27 / 值 B27")):
                            if checked == "台":
                                self.assertIn(loc, body)
                        for val in ("137", "241", "353", "731"):
                            self.assertNotIn(val, body)
                    status, md = self.call(port, task + "/result.md")
                    self.assertEqual(status, 200)
                    self.assertIn(body.encode(), md)
                    saved.append((task, result, md))
        with running_service(db) as port:
            for task, result, md in saved:
                self.assertEqual(self.call(port, task)[1]["result"], result)
                self.assertEqual(self.call(port, task + "/result.md"), (200, md))
        model.assert_not_called()
        transport.assert_not_called()


    def test_flat_text_uses_the_same_count_rule_without_unit_guessing(self):
        from test_attachment_count_total import scan
        question = '这三份附件的「Headcount」合计是多少？'
        for unit in ("台", "件", "份", "个", ""):
            with self.subTest(unit=unit):
                docs = [(f"班次{i}.txt", f"Headcount: {i}{unit}") for i in (1, 2, 3)]
                report = scan(docs, question)
                if unit in ("台", "件", "份"):
                    self.assertTrue(report.startswith("未合计"), report)
                    self.assertEqual(report.count("与字段含义不符"), 3)
                    self.assertNotIn("合计：6", report)
                else:
                    self.assertIn("合计：6", report)
                    self.assertNotIn("与字段含义不符", report)


    def test_equipment_totals_do_not_count_people_as_machines(self):
        db = Path(self.enterContext(TemporaryDirectory())) / "equipment.sqlite"
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline only")))
        transport = self.enterContext(patch("attachment_model_transport.PreparedRequest.send",
                                           side_effect=AssertionError("no transport")))
        field = "设备数量"
        saved = []
        with running_service(db) as port:
            for case, units, word_key, expected in (
                ("all people", ("人", "人", "人"), field, "不能作为设备数量合计"),
                ("one person count", ("台", "人", "台"), field, "不能作为设备数量合计"),
                ("missing", ("台", "台", "台"), "旧设备数量", "未找到"),
                ("genuine counts", ("台", "台", "台"), field, None),
            ):
                with self.subTest(case=case):
                    values = [f"{n} {unit}" for n, unit in zip((115, 218, 439), units)]
                    rows = (txt("班组：甲\r\n设备数量：" + values[0]),
                            word("班组：乙", word_key + "：" + values[1]),
                            book(cols(16, "操作人数", "23 人"), cols(28, field, values[2])))
                    task, _, result = self.start(port, rows, prompt=f"这三份附件的「{field}」合计是多少？")
                    text = result["text"]
                    self.assertEqual(result["mode"], "literal-fields")
                    self.assertEqual(result["files"], [{"filename": n, "sha256": h} for n, _, h in rows])
                    locations = ("第 2 行", "正文第 2 段", "字段 A28 / 值 B28")
                    if expected:
                        self.assertTrue(text.startswith("未合计"), text)
                        self.assertIn(expected, text)
                        for unit, location in zip(units, locations):
                            if unit == "人":
                                self.assertIn(location, text)
                        for val in ("115", "218", "439", "772", ' = "'):
                            self.assertNotIn(val, text)
                    else:
                        self.assertIn("「设备数量」合计：772 台", text)
                        for loc, val in zip(locations, values):
                            self.assertIn(f'{loc}：「设备数量」 = "{val}"', text)
                    self.assertNotIn("23 人", text)
                    code, md = self.call(port, task + "/result.md")
                    self.assertEqual(code, 200)
                    self.assertIn(text.encode(), md)
                    saved.append((task, rows, result, md, bool(expected)))
        with running_service(db) as port, closing(sqlite3.connect(db)) as conn:
            for task, rows, result, md, refused in saved:
                self.assertEqual(self.call(port, task)[1]["result"], result)
                self.assertEqual(self.call(port, task + "/result.md"), (200, md))
                code, cell = self.call(port, task + "/sources/2/cell", {"sheet": "项目", "cell": "B28"})
                self.assertEqual(code, 409 if refused else 200)
                if not refused:
                    self.assertEqual((cell["value"], cell["sha256"]), ("439 台", rows[2][2]))
                self.assertEqual(dict(conn.execute("SELECT filename,content FROM files WHERE batch_id=?",
                                                   (task.rsplit("/", 1)[-1],))),
                                 {n: raw for n, raw, _ in rows})
        model.assert_not_called()
        transport.assert_not_called()

    def test_flat_equipment_and_generic_counts_remain_distinct(self):
        from test_attachment_count_total import scan
        for field, classifier, alarm in (("设备数量", "人", True), ("数量", "人", False),
                                           ("设备数量", "台", False), ("设备数量", "", False)):
            with self.subTest(field=field, classifier=classifier):
                rows = [(f"现场{i}.txt", f"{field}: {i}{classifier}") for i in (1, 2, 3)]
                text = scan(rows, f"这三份附件的「{field}」合计是多少？")
                if alarm:
                    self.assertTrue(text.startswith("未合计"), text)
                    self.assertEqual(text.count("不能作为设备数量合计"), 3)
                else:
                    self.assertIn(f"「{field}」合计：6", text)

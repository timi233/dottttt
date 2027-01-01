"""Copied spreadsheet errors are visible text, not a verified field answer."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from literal_fields import _literal_value
from test_attachment_typed_field import book, cols, txt, word
from test_task_alerts import running_service
import test_word_table_source_preview as fixtures


class ExportErrorEvidence(TestCase):
    start = fixtures.WordTableSourcePreview.start
    call = fixtures.WordTableSourcePreview.call

    def test_only_whole_canonical_tokens_withheld_for_comparison(self):
        for token in ("#NULL!", "#DIV/0!", "#VALUE!", "#REF!", "#NAME?", "#NUM!", "#N/A"):
            with self.subTest(token=token):
                self.assertIsNone(_literal_value(token, True, comparison=True))
                self.assertEqual(_literal_value(token, True, comparison=False), token)
                for identifier in ("rev/" + token, token + "-A", "[" + token + "]", token.lower()):
                    self.assertEqual(_literal_value(identifier, True, comparison=True), identifier)

    def test_text_exports_withhold_failed_field_and_keep_independent_source(self):
        db = Path(self.enterContext(TemporaryDirectory())) / "exports.sqlite"
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("local only")))
        saved = []
        field, other = "验收日期", "批次"
        prompt = "逐份列出这三份附件中「验收日期」和「批次」的原文值。"
        with running_service(db) as port:
            for tokens, bad in (
                    (("#REF!", "#REF!", "#REF!"), (0, 1, 2)),
                    (("2027-01-16", "#DIV/0!", "2027-01-18"), (1,)),
                    (("#N/A", "#VALUE!", "#NUM!"), (0, 1, 2)),
                    (("#REF!-stage-A", "A#DIV/0!", "#N/A (archived)"), ())):
                with self.subTest(tokens=tokens):
                    rows = (txt(f"{other}：北\r\n\r\n{field}：{tokens[0]}"),
                            word(f"{other}：中", f"{field}：{tokens[1]}"),
                            book(cols(11, other, "南"), cols(29, field, tokens[2])))
                    task, _, result = self.start(port, rows, prompt=prompt)
                    self.assertEqual(result["mode"], "literal-fields")
                    self.assertEqual(result["files"], [{"filename": n, "sha256": h} for n, _, h in rows])
                    header, dates, batches = result["text"].split("\n\n")
                    self.assertIn(f"完整字段 {1 if bad else 2}/2", header)
                    positions = ("第 3 行", "正文第 2 段", "字段 A29 / 值 B29")
                    for i, pos in enumerate(positions):
                        self.assertIn(pos, dates)
                        if i in bad:
                            self.assertIn(pos + "：原文是电子表格错误标记", dates)
                    if bad:
                        self.assertIn("不显示任何部分值", dates)
                        for token in tokens:
                            self.assertNotIn(token, dates)
                    else:
                        for token in tokens:
                            self.assertIn(token, dates)
                    for val in ("北", "中", "南"):
                        self.assertIn(val, batches)
                    cell = {"field":field, "cell_type":"text", "sheet":"项目", "cell":"B29"}
                    self.assertEqual(self.call(port, task+"/sources/2/cell", cell)[0], 409 if bad else 200)
                    status, export = self.call(port, task + "/result.md")
                    self.assertEqual(status, 200)
                    self.assertIn(result["text"].encode(), export)
                    saved.append((task, result, export, cell, bool(bad)))
        with running_service(db) as port:
            for task, result, export, cell, withheld in saved:
                self.assertEqual(self.call(port, task)[1]["result"], result)
                self.assertEqual(self.call(port, task+"/result.md"), (200, export))
                self.assertEqual(self.call(port, task+"/sources/2/cell", cell)[0], 409 if withheld else 200)
        model.assert_not_called()

    def test_dynamic_array_errors_cannot_confirm_agreement(self):
        db = Path(self.enterContext(TemporaryDirectory())) / "array.sqlite"
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("local only")))
        sender = self.enterContext(patch("attachment_model_transport.PreparedRequest.send",
                                         side_effect=AssertionError("no transport")))
        saved = []
        field = "调度结果"
        with running_service(db) as port:
            for token, bad_count in (("#SPILL!", 3), ("#CALC!", 3),
                                           ("only-one", 1),
                                           ("archive/#SPILL!", 0), ("#CALC!-A", 0)):
                with self.subTest(token=token):
                    values = ("ready-736", "#CALC!", "ready-736") if token == "only-one" else (token,) * 3
                    docs = (txt(f"批次：甲\r\n{field}：{values[0]}"), word("批次：乙", f"{field}：{values[1]}"),
                            book(cols(27, field, values[2])))
                    task, _, result = self.start(port, docs, prompt='What is "调度结果" across all three attachments?')
                    text = result["text"]
                    self.assertEqual(result["mode"], "literal-fields")
                    self.assertEqual(result["files"], [{"filename": n, "sha256": h} for n, _, h in docs])
                    if bad_count:
                        for value in values:
                            self.assertNotIn(value, text)
                        self.assertEqual(text.count("原文是电子表格错误标记"), bad_count)
                        for loc in (("第 2 行", "正文第 2 段", "字段 A27 / 值 B27") if bad_count == 3 else ("正文第 2 段",)):
                            self.assertIn(loc, text)
                    else:
                        self.assertIn(token, text)
                        self.assertNotIn("错误标记", text)
                    code, export = self.call(port, task + "/result.md")
                    self.assertEqual(code, 200)
                    self.assertIn(text.encode(), export)
                    saved.append((task, result, export))
        with running_service(db) as port:
            for task, result, export in saved:
                self.assertEqual(self.call(port, task)[1]["result"], result)
                self.assertEqual(self.call(port, task + "/result.md"), (200, export))
        model.assert_not_called()
        sender.assert_not_called()

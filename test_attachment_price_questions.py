"""Compare documented prices, not supplier quality or same-looking weights."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from attachment_numeric_comparison import NumericComparison
from server import desktop_lookup
from test_attachment_numeric_comparison import query
from test_attachment_typed_field import book, cols, txt, word
from test_task_alerts import running_service
from test_word_table_source_preview import WordTableSourcePreview as _Fixture
start, call = _Fixture.start, _Fixture.call
del _Fixture


Q = "这三份附件里，哪份附件的报价最便宜？"


class PriceQuestions(TestCase):
    start, call = start, call

    def test_report_rejects_nonprice_source_dimension(self):
        for label in ("报价", "单价", "总价"):
            for unit in (" kg", "台", "%"):
                with self.subTest(label=label, unit=unit):
                    docs = [f"供应商编号：{i}\n{label}：{v}{unit}" for i,v in enumerate((14, 11, 12))]
                    text = query(*docs, question=f"哪份附件的「{label}」最低？").report(expected=3)
                    self.assertTrue(text.startswith("未比较数值"), text)
                    self.assertNotIn("最低数值：", text)
                    self.assertEqual(text.count("不是金额单位"), 3)
        self.assertIn("最低数值：", query("报价涨幅：9%", "报价涨幅：7%",
                    question="哪份附件的「报价涨幅」最低？").report(expected=2))

    def test_ordinary_price_question_with_complete_cold_evidence_and_refusals(self):
        db = Path(self.enterContext(TemporaryDirectory())) / "quotes.sqlite"
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline only")))
        send = self.enterContext(patch("attachment_model_transport.PreparedRequest.send", side_effect=AssertionError))
        saved = []
        with running_service(db) as port:
            for prompt, first, second, last, sheet_field, expected in (
                (Q, "101.10 USD", "USD 99.90", "99.900 USD", "报价", "最低原文数值（并列 2 份）"),
                (Q.replace("最便宜", "最贵"), "101.10 USD", "USD 99.90", "99.900 USD", "报价", "最高原文数值"),
                (Q, "101.10 kg", "99.90 kg", "99.900 kg", "报价", None),
                (Q.replace("最便宜", "最低"), "101.10 kg", "99.90 kg", "99.900 kg", "报价", None),
                (Q, "101.10 USD", "USD 99.90", "99.900 EUR", "报价", None),
                (Q, "101.10 USD", "USD 99.90", "99.900 USD", "原报价", None),
                (Q, "101.10 USD", "USD 99.90\n报价：USD 89", "99.900 USD", "报价", None),
                (Q, "101.10", "99.90", "99.900", "报价", None),
            ):
                with self.subTest(prompt=prompt, last=last, expected=expected):
                    rows = (txt("历史报价：0.12 USD\r\n报价：" + first, "一.txt"),
                            word("摘要：合成", *("报价：" + second).splitlines(), name="二.docx"), book(cols(17, sheet_field, last)))
                    task, _, result = self.start(port, rows, prompt=prompt)
                    body = result["text"]
                    self.assertEqual(result["mode"], "literal-fields")
                    self.assertEqual(result["files"], [{"filename":n,"sha256":h} for n,_,h in rows])
                    if expected:
                        summary = body.splitlines()[0]
                        self.assertIn(expected, summary)
                        for i in ((2, 3) if "并列" in expected else (1,)):
                            self.assertIn(f"附件 {i}", summary)
                        for position, raw in zip(("第 2 行", "正文第 2 段", "字段 A17 / 值 B17"), (first, second, last)):
                            self.assertIn(f'{position}：「报价」 = "{raw}"', body)
                        self.assertNotIn("0.12 USD", body)
                    else:
                        self.assertTrue(body.startswith("未比较数值"), body)
                        self.assertNotIn("原文数值", body)
                        self.assertNotIn(' = "', body)
                    status, md = self.call(port, task + "/result.md")
                    self.assertEqual(status, 200)
                    self.assertIn(body.encode(), md)
                    saved.append((task, result, md, expected, last))
        with running_service(db) as port:
            for task, result, md, expected, last in saved:
                self.assertEqual(self.call(port, task)[1]["result"], result)
                self.assertEqual(self.call(port, task + "/result.md"), (200, md))
                status, cell = self.call(port, task + "/sources/2/cell", {"sheet":"项目","cell":"B17"})
                self.assertEqual(status, 200 if expected else 409)
                if expected:
                    self.assertEqual(cell["value"], last)
        model.assert_not_called()
        send.assert_not_called()

    def test_natural_price_scope_never_selects_a_supplier_or_guesses_a_currency(self):
        with self.assertRaisesRegex(ValueError, "问题指定 3 份"):
            desktop_lookup(Q, expected=2)
        for extra in (Q+"帮我下单", Q.replace("报价", "库存"), Q.replace("最便宜", "最划算"),
                      Q.replace("最便宜", "换算成人民币最便宜")):
            self.assertIsNone(NumericComparison.parse(extra))
        for value in ("12", "$12", "¥12"):
            self.assertIn("未比较数值", query(*(f"报价：{value}\n来源：{i}" for i in range(3)),
                                         question=Q).report(expected=3))

    def test_named_tax_basis_is_not_an_instruction_to_compute_tax(self):
        db = Path(self.enterContext(TemporaryDirectory())) / "tax-basis.sqlite"
        self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline only")))
        saved = []
        with running_service(db) as port:
            for field, other, third, edge, ok in (
                ("含税报价", "未税报价", "CNY 10.00", "最便宜", True),
                ("不含税单价", "含税单价", "CNY 10.00", "最贵", True),
                ("未税总价", "含税总价", "10.00 kg", "最便宜", False),
                ("含税报价", "未税报价", "10.00", "最便宜", False),
                ("未税报价", "含税报价", "10.00 USD", "最贵", False),
            ):
                with self.subTest(field=field, third=third):
                    rows = (txt(f"{other}：0.12 CNY\n{field}：11 CNY"),
                            word(f"{other}：500 CNY", f"{field}：CNY 9"),
                            book(cols(8, other, "36.27 CNY"), cols(17, field, third)))
                    prompt = f"这三份附件里，哪份附件的{field}{edge}？"
                    task, _, result = self.start(port, rows, prompt=prompt)
                    self.assertEqual(result["mode"], "literal-fields", result["text"])
                    text = result["text"]
                    if ok:
                        first = 2 if edge == "最便宜" else 1
                        self.assertIn(f'：附件 {first} ·', text.splitlines()[0])
                        for pos, val in zip(("第 2 行", "正文第 2 段", "字段 A17 / 值 B17"),
                                            ("11 CNY", "CNY 9", third)):
                            self.assertIn(f'{pos}：「{field}」 = "{val}"', text)
                    else:
                        self.assertTrue(text.startswith("未比较数值"), text)
                        self.assertNotIn(' = "', text)
                    self.assertNotIn("36.27", text)
                    self.assertEqual(result["files"], [{"filename":n,"sha256":h} for n,_,h in rows])
                    status, md = self.call(port, task + "/result.md")
                    self.assertEqual(status, 200)
                    self.assertIn(text.encode(), md)
                    saved.append((task,result,md,ok))
        with running_service(db) as port:
            for task,result,md,ok in saved:
                self.assertEqual(self.call(port, task)[1]["result"], result)
                self.assertEqual(self.call(port, task + "/result.md"), (200, md))
                code, _ = self.call(port, task+"/sources/2/cell", {"sheet":"项目","cell":"B17"})
                self.assertEqual(code, 200 if ok else 409)
        for q in ("哪份附件的含税报价换算成人民币最便宜？", "哪份附件的含税报价最便宜？再替我下单",
                  "哪份附件的含税报价涨幅最便宜？", "哪份附件的含税或未税报价最便宜？"):
            self.assertIsNone(NumericComparison.parse(q), q)

    def test_unit_price_keeps_the_printed_denominator_through_restart(self):
        db = Path(self.enterContext(TemporaryDirectory())) / "unit-quotes.sqlite"
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline only")))
        send = self.enterContext(patch("attachment_model_transport.PreparedRequest.send", side_effect=AssertionError))
        saved = []
        with running_service(db) as port:
            for field, last, ok in (
                ("含税单价", "9.900 CNY/件", True), ("单价", "CNY 9.900/件", True),
                ("不含税单价", "9.900 USD/件", False), ("未税单价", "9.900 CNY/台", False),
                ("单价", "9.900 CNY", False), ("单价", "9.900/件", False),
                ("单价", "约 9.900 CNY/件", False), ("单价", "9.900 CNY/十件", False),
                ("单价", "$9.900/件", False), ("含税总价", "9.900 CNY/件", False),
            ):
                with self.subTest(field=field,last=last):
                    vals = ("CNY 11.00/件", "9.90 CNY/件", last)
                    rows = (txt("旧单价：0.01 CNY/件\r\n"+field+"："+vals[0]),
                            word("批次：乙", field+"："+vals[1]),
                            book(cols(5, "旧单价", "0.01 CNY/件"), cols(17, field, last)))
                    prompt = f"这三份附件里，哪份附件的{field}最便宜？"
                    task, _, result = self.start(port, rows, prompt=prompt)
                    body = result["text"]
                    self.assertEqual(result["mode"], "literal-fields")
                    self.assertEqual(result["files"], [{"filename":n,"sha256":h} for n,_,h in rows])
                    if ok:
                        self.assertIn("最低原文数值（并列 2 份）", body.splitlines()[0])
                        self.assertIn("附件 2",body.splitlines()[0])
                        self.assertIn("附件 3",body.splitlines()[0])
                        for pos, val in zip(("第 2 行", "正文第 2 段", "字段 A17 / 值 B17"), vals):
                            self.assertIn(f'{pos}：「{field}」 = "{val}"',body)
                    else:
                        self.assertTrue(body.startswith("未比较数值"), body)
                        self.assertNotIn(' = "',body)
                    self.assertNotIn("0.01",body)
                    code, md = self.call(port,task+"/result.md")
                    self.assertEqual(code,200)
                    self.assertIn(body.encode(),md)
                    saved.append((task,result,md,ok,last))
        with running_service(db) as port:
            for task,result,md,ok,last in saved:
                self.assertEqual(self.call(port,task)[1]["result"],result)
                self.assertEqual(self.call(port,task+"/result.md"),(200,md))
                code, cell = self.call(port,task+"/sources/2/cell",{"sheet":"项目","cell":"B17"})
                self.assertEqual(code,200 if ok else 409)
                if ok:
                    self.assertEqual(cell["value"],last)
        model.assert_not_called()
        send.assert_not_called()

    def test_flat_unit_price_never_converts_currencies_or_counts(self):
        def report(field, values):
            return query(*(f"行号：{i}\n{field}：{v}" for i, v in enumerate(values)),
                         question=f"哪份附件的「{field}」最低？").report(expected=3)
        for unit in ("份", "台", "件"):
            with self.subTest(basis=unit):
                vals = (f"GBP 11.01/{unit}", f"9.90 GBP/{unit}", f"GBP 9.900/{unit}")
                self.assertIn("最低数值（并列）：附件 2、附件 3", report("单价", vals))
        for v in ("USD 8/件", "GBP 8/台", "8/件", "GBP 8", "GBP 8/10件",
                  "GBP 8/件/套", "约 GBP 8/件", "8元/台", "£8/件", "GBP 8 EUR/件"):
            with self.subTest(invalid=v):
                body = report("单价", ("GBP 12/件", "GBP 11/件", v))
                self.assertTrue(body.startswith("未比较数值"), body)
                self.assertNotIn("最低数值", body)
        for field in ("报价", "总价", "单价涨幅"):
            body = report(field, ("GBP 12/件", "GBP 11/件", "GBP 10/件"))
            self.assertTrue(body.startswith("未比较数值"), body)

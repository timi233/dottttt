"""Original-byte numeric comparisons through the desktop Workbench; no model."""
from base64 import b64encode
from contextlib import closing
from hashlib import sha256
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest import TestCase
from unittest.mock import patch

from attachment_chronology import Chronology
from attachment_numeric_comparison import NumericComparison
from literal_fields import requested
from server import Problem, Workbench, desktop_lookup


LOW = "这三份附件里，哪份附件的「报价」最低？"
HIGH = 'In the 3 files, which attachment has the highest numeric value for "Quote"? Cite sources.'


def query(*docs, question=LOW):
    reader = desktop_lookup(question)
    for i, doc in enumerate(docs, 1):
        name, text = doc if type(doc) is tuple else ("same.txt", doc)
        raw = text.encode() if type(text) is str else text
        reader.admit(name, raw, sha256(raw).hexdigest(), i)
    return reader


def finish(wb, key):
    deadline = monotonic() + 5
    while (state := wb.status(key))["state"] not in ("complete", "failed") and monotonic() < deadline:
        sleep(0.01)
    return state


class AttachmentNumericComparison(TestCase):
    def test_recognized_chinese_english_phrasings_are_desktop_only(self):
        for text, field, is_highest, count in (
            ("哪份报价最低？", "报价", False, None),
            (LOW, "报价", False, 3),
            ("哪一份文件的设备数量最高？", "设备数量", True, None),
            ('Which file has the lowest "Quote"?', "Quote", False, None),
            (HIGH, "Quote", True, 3),
        ):
            with self.subTest(text=text):
                parsed = desktop_lookup(text, expected=3)
                self.assertIsInstance(parsed, NumericComparison)
                self.assertEqual((parsed.field, parsed.highest, parsed.source_count), (field, is_highest, count))
                self.assertIsNone(requested(text))
        self.assertIsInstance(desktop_lookup("哪份附件版本最高？"), Chronology)
        self.assertIsInstance(desktop_lookup("哪份附件的日期最晚？"), Chronology)
        for other in ("哪份报价最划算？", "哪些附件的「状态」是「通过」？", "哪些附件提到「报价」？",
                      "哪份符合我们要求？", "对比附件的风险和报价。"):
            self.assertIsNone(NumericComparison.parse(other))

    def test_wrong_scope_reserved_fields_and_compound_requests_refused(self):
        for bad in (LOW + "只对比最新版本。", LOW + "然后下单。", LOW.replace("三份", "三十三份"),
                    LOW.replace("报价", "版本号"), LOW.replace("报价", "固件版本"),
                    HIGH.replace("Quote", "Software Revision"), HIGH.replace("Quote", "Date"),
                    HIGH.replace("Quote", ""), HIGH + " Summarize.",
                    'Which file has the highest "Quote" after tax?',
                    "哪份附件的「报价」最低且「质量」最好？"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                desktop_lookup(bad)
        with self.assertRaisesRegex(ValueError, "问题指定 3 份"):
            desktop_lookup(LOW, expected=2)

    def test_cents_decimal_precision_negative_values_and_stable_ties(self):
        winning = ("\ufeff历史报价：0.15 元\r\n 报价\t： 1,000.09 元 ", "报价：1000.090 元")
        docs = (winning[0], "报价：1000.1 元", winning[1])
        text = query(*docs).report(expected=3)
        self.assertTrue(text.startswith("「报价」最低数值（并列）：附件 1、附件 3 · 1,000.09 元"))
        self.assertLess(text.index("附件 3 · same.txt"), text.index("附件 2 · same.txt"))
        self.assertNotIn("0.15", text)
        prefix, line = docs[0].encode().split(b"\r\n")
        left = len(prefix) + 2
        self.assertIn(f"附件 1 · same.txt · 第 2 行 · UTF-8 字节 [{left},{left + len(line)})", text)
        self.assertIn("原文：" + line.decode(), text)
        text = query("Quote: $-30.00999999", "Quote: $-30.00999998", "Quote: $-30.00999997",
                     question=HIGH).report(expected=3)
        self.assertTrue(text.startswith("「Quote」最高数值：附件 3 · $-30.00999997"))
        self.assertLess(text.index("附件 3 · same.txt"), text.index("附件 1 · same.txt"))
        text = query("报价：90071992547410.02", "报价：90071992547410.01",
                     "报价：90071992547410.03").report(expected=3)
        self.assertIn("最低数值：附件 2", text)
        self.assertIn("全部原文均未标注单位", text)

    def test_all_orderings_do_not_promote_a_partial_group_or_an_unknown(self):
        good = ("报价：80.50 元", "报价：111 元", "报价：80.500 元")
        cases = (*good, "报价：10 万元", "旧报价：1 元", "报价：30 元\n报价：70 元",
                 "报价：未确定", "报价：20 元\n以下是旧金额")
        for order in product(range(len(cases)), repeat=3):
            with self.subTest(order=order):
                report = query(*(cases[i] for i in order)).report(expected=3)
                if max(order) >= 4 or (3 in order and order != (3, 3, 3)):
                    self.assertTrue(report.startswith("未比较数值："))
                    for value in ("80.50", "111 元", "原文：", "最低数值："):
                        self.assertNotIn(value, report)
                elif order == (3, 3, 3):
                    self.assertIn("附件 1、附件 2、附件 3 · 10 万元", report.splitlines()[0])
                    self.assertEqual(report.count("原文："), 3)
                else:
                    winners = [f"附件 {i}" for i, idx in enumerate(order, 1) if idx != 1]
                    if not winners:
                        winners = ["附件 1", "附件 2", "附件 3"]
                    self.assertIn("、".join(winners) + " · ", report.splitlines()[0])
                    self.assertEqual(report.count("原文："), 3)
                self.assertGreaterEqual(report.count("SHA-256："), 1)

    def test_invalid_quantities_mixed_units_and_untrusted_manifest_fail_closed(self):
        for bad in ("NaN", "Infinity", "1e3 元", "12,00 元", "1 200 元", "12.345678999 元", "01 元",
                    "约 70 元", "80 - 90 元", "70元/台", "¥70 元", "７０ 元", "(70)", "1.000.00 元",
                    "70", "$70", "70 CNY", "70 万元", "1.20 USD", "70元（含税）", "0.7%", "待核实"):
            with self.subTest(bad=bad):
                self.assertTrue(query("报价：100 元", "报价：200 元", f"报价：{bad}").report(expected=3)
                                .startswith("未比较数值："))
        for file in (("table.csv", "报价,70"), ("broken.txt", b"\xff"), ("file.md", "报价：70 元\n|内容|")):
            self.assertTrue(query("报价：100 元", "报价：200 元", file).report(expected=3)
                            .startswith("未比较数值："))
        reader = query("报价：100 元", "报价：200 元")
        self.assertIn("数量与任务清单不符", reader.report(expected=3))
        reader.admit("final.txt", b"Quote: 70 CNY", "0" * 64, 3)
        invalid = reader.report(expected=3)
        self.assertIn("附件 3 原件或校验值无效", invalid)
        self.assertNotIn("报价：100 元", invalid)
        self.assertIn("至少需要两份", query("报价：100 元", question="哪份报价最低？").report(expected=1))

    def test_server_batches_survive_restart_preserve_originals_and_do_not_call_models(self):
        docs = ["报价：1,800.00 CNY", "\ufeff编号：乙\r\n报价：1799.97 CNY", "报价：1799.98 CNY"]
        items = [{"event_id": str(i), "filename": "报价.txt", "data": b64encode(doc.encode()).decode()}
                 for i, doc in enumerate(docs)]
        with TemporaryDirectory() as tmp, patch("server.ask_model", side_effect=AssertionError) as ask:
            db = Path(tmp) / "bench.db"
            with closing(Workbench(db, model="unused")) as wb:
                with self.assertRaises(Problem):
                    wb.new({"instruction": LOW, "expected": 0})
                key = wb.new({"instruction": LOW})["batch_id"]
                for item in items[:2]:
                    wb.upload(key, item)
                with self.assertRaises(Problem):
                    wb.start(key)
            with closing(Workbench(db, model="unused")) as wb:
                self.assertEqual(wb.upload(key, items[1])["ready"], 2)
                self.assertEqual(wb.upload(key, items[2])["ready"], 3)
                wb.start(key)
                state = finish(wb, key)
                self.assertEqual(state["state"], "complete", state["error"])
                self.assertEqual(state["result"]["mode"], "literal-fields")
                result = state["result"]["text"]
                self.assertTrue(result.startswith("「报价」最低数值：附件 2 · 1799.97 CNY"))
                first_bytes = docs[1].encode()
                offset = first_bytes.index("报价".encode())
                self.assertIn(f"附件 2 · 报价.txt · 第 2 行 · UTF-8 字节 [{offset},{len(first_bytes)})", result)
                self.assertIn(first_bytes[offset:].decode(), result)
                exported = wb.export_result(key)
                self.assertIn(result.encode(), exported)
            with closing(Workbench(db, model="unused")) as wb:
                self.assertEqual(wb.export_result(key), exported)
                for i, doc in enumerate(docs):
                    self.assertEqual(wb.preview_desktop_source(key, i)["text"], doc.lstrip("\ufeff"))
                    self.assertIn("SHA-256：" + sha256(doc.encode()).hexdigest(), result)
                self.assertEqual(wb.db.execute("SELECT count(*) FROM assistant_task_alerts").fetchone()[0], 1)
            ask.assert_not_called()

"""A repeated mass/count/percentage is not a verified monetary amount."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from test_attachment_numeric_comparison import query
from test_attachment_typed_field import book, cols, txt, word
from test_task_alerts import running_service
import test_word_table_source_preview as fixtures


class MoneyDimension(TestCase):
    start = fixtures.WordTableSourcePreview.start
    call = fixtures.WordTableSourcePreview.call

    def test_flat_originals_distinguish_money_from_rate_and_mass(self):
        for label, suffix, expected in (
            ("金额", " kg", False), ("总额", " kg", False), ("总额", " USD", True), ("合同金额", "%", False),
            ("实付金额", " 台", False), ("金额", " CNY", True),
            ("金额", "", True), ("合同金额增长率", "%", True),
            ("含税报价", " kg", False), ("未税报价", " 件", False), ("不含税报价", " g", False),
            ("未税总价", "%", False), ("含税单价", "台", False), ("含税报价变动率", "%", True),
        ):
            with self.subTest(label=label, suffix=suffix):
                docs = [f"分组：{i}\r\n{label}：{n}{suffix}" for i, n in enumerate((841, 225, 389))]
                op = query(*docs, question=f"哪份附件的「{label}」最低？")
                body = op.report(expected=3)
                if expected:
                    self.assertIn(f"「{label}」最低数值：附件 2 · 225{suffix}", body)
                    continue
                self.assertTrue(body.startswith("未比较数值"), body)
                self.assertEqual(body.count("不是金额单位"), 3)
                for slot, (_, _, digest) in enumerate(op.admitted, 1):
                    self.assertIn(f"附件 {slot} · same.txt · 第 2 行", body)
                    self.assertIn(digest, body)
                self.assertNotIn("原文：", body)
                self.assertNotIn("最低数值", body)

    def test_first_party_mixed_batch_withholds_false_ranking_and_cold_receipt(self):
        db = Path(self.enterContext(TemporaryDirectory())) / "monetary.sqlite"
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline only")))
        checks = []
        with running_service(db) as port:
            for field, values, bad in (
                ("金额", ("841 kg", "225 kg", "389 kg"), (0,1,2)),
                ("总额", ("841 kg", "225 kg", "389 kg"), (0,1,2)),
                ("总额", ("841 USD", "225 USD", "389 USD"), ()),
                ("总额增长率", ("841‰", "225‰", "389‰"), ()),
                ("合同金额", ("841 CNY", "225‰", "389 CNY"), (1,)),
                ("发票金额", ("841 CNY", "225 CNY", "389 CNY"), ()),
                ("金额变化率", ("841‰", "225‰", "389‰"), ()),
                ("未税报价", ("841 kg", "225 kg", "389 kg"), (0,1,2)),
                ("含税报价", ("841 CNY", "225 CNY", "389 kg"), (2,)),
                ("不含税单价", ("841 USD", "225 USD", "389 USD"), ()),
                ("含税报价变动率", ("841‰", "225‰", "389‰"), ()),
            ):
                rows = (txt("导出批次：001\n" + field + "：" + values[0]),
                        word("导出批次：002", field + "：" + values[1]),
                        book(cols(19, field, values[2])))
                task, _, result = self.start(port, rows, prompt=f"请把这三份附件按「{field}」升序排序。")
                self.assertEqual(result["mode"], "literal-fields")
                self.assertEqual(result["files"], [{"filename": n, "sha256": h} for n, _, h in rows])
                body = result["text"]
                locations = ("第 2 行", "正文第 2 段", "字段 A19 / 值 B19")
                if bad:
                    self.assertTrue(body.startswith("未比较数值"), body)
                    self.assertEqual(body.count("不是金额单位"), len(bad))
                    for i in bad:
                        self.assertIn(locations[i], body)
                    for v in values:
                        self.assertNotIn(v, body)
                    self.assertNotIn("最低原文数值", body)
                else:
                    self.assertIn(f"「{field}」最低原文数值：附件 2", body)
                    for val, pos in zip(values, locations):
                        self.assertIn(f'{pos}：「{field}」 = "{val}"', body)
                status, md = self.call(port, task+"/result.md")
                self.assertEqual(status, 200)
                self.assertIn(body.encode(), md)
                checks.append((task, result, md, bad))
        with running_service(db) as port:
            for task, expected, md, bad in checks:
                self.assertEqual(self.call(port, task)[1]["result"], expected)
                self.assertEqual(self.call(port, task+"/result.md"), (200, md))
                status, _ = self.call(port, task+"/sources/2/cell", {"sheet":"项目","cell":"B19"})
                self.assertEqual(status, 409 if bad else 200)
        model.assert_not_called()

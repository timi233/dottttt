"""A minimum, maximum or sort does not turn fractional people or people into machines."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from test_attachment_numeric_comparison import query
from test_attachment_typed_field import book, cols, txt, word
from test_task_alerts import running_service
import test_word_table_source_preview as fixture


class CountRankDimension(TestCase):
    start, call = fixture.WordTableSourcePreview.start, fixture.WordTableSourcePreview.call

    def test_all_flat_count_directions_and_unconstrained_adjustments(self):
        cases = [
            ('哪份附件的「人数」最高？', '人数', ('43 人','71.25 人','36 人'), '非负整数', 2),
            ('Which file has the lowest "Headcount"?', 'Headcount', ('12','3','−1'), '非负整数', 3),
            ('把这三份附件按「设备数量」从低到高排序', '设备数量', ('13 人','77 人','15 人'), '单位', 1),
            ('哪份附件的设备数量最低？', '设备数量', ('CNY 12','CNY 33','CNY 17'), '单位', 3),
        ]
        for question, field, values, why, slot in cases:
            with self.subTest(question=question):
                docs = [f'编号：{i}\r\n{field}：{v}' for i,v in enumerate(values)]
                reader = query(*docs, question=question)
                report = reader.report(expected=3)
                self.assertTrue(report.startswith('未比较数值'), report)
                self.assertIn(why, report)
                self.assertIn(f'附件 {slot} · same.txt · 第 2 行', report)
                self.assertIn(reader.admitted[slot-1][2], report)
                self.assertNotIn('首份原文写法', report)
                self.assertNotIn('原文：', report)
        for field, values, expected in (
            ('人数', ('0.0 人','10 人','10.00 人'), '最高数值（并列）：附件 2、附件 3'),
            ('设备数量', ('2 个','5 个','4 个'), '最高数值：附件 2'),
            ('人数变化率', ('−1.5%','0%','0.25%'), '最高数值：附件 3'),
            ('数量', ('−1.50 kg','−2 kg','−3 kg'), '最高数值：附件 1'),
        ):
            with self.subTest(field=field):
                report = query(*(f'{field}：{v}' for v in values),
                               question=f'哪份附件的「{field}」最高？').report(expected=3)
                self.assertIn(expected, report)
                self.assertIn(values[0], report)

    def test_http_withheld_positions_and_no_reopen_then_valid_integer_witness(self):
        db = Path(self.enterContext(TemporaryDirectory())) / 'ranks.sqlite'
        model = self.enterContext(patch('server.ask_model',side_effect=AssertionError('offline only')))
        saved = []
        with running_service(db) as port:
            for field, values, why in (
                ('人数', ('80 人','19 人','105.50 人'), '非负整数'),
                ('设备数量', ('−4 台','9 台','4 台'), '非负整数'),
                ('设备数量', ('25 人','12 人','77 人'), '单位'),
                ('人数', ('46.0 人','77 人','77.00 人'), None),
            ):
                rows = (txt('原记录：ABC\r\n'+field+'：'+values[0]),word('原记录：ABC', field+'：'+values[1]),
                        book(cols(18,field,values[2])))
                task, _, result = self.start(port,rows,prompt=f'哪份附件的「{field}」最高？')
                body = result['text']
                self.assertEqual(result['mode'],'literal-fields')
                if why:
                    self.assertTrue(body.startswith('未比较数值'), body)
                    self.assertIn(why, body)
                    loc = '第 2 行' if values[0].startswith('−') else '字段 A18 / 值 B18'
                    self.assertIn(loc,body)
                    for v in values:
                        self.assertNotIn(v,body)
                    self.assertNotIn('最高原文数值',body)
                else:
                    self.assertIn('最高原文数值（并列 2 份）：附件 2',body)
                    self.assertIn('字段 A18 / 值 B18',body)
                    self.assertIn('77.00 人',body)
                code, md = self.call(port,task+'/result.md')
                self.assertEqual(code,200)
                self.assertIn(body.encode(),md)
                saved.append((task,result,md,why))
        with running_service(db) as port:
            for task,result,md,why in saved:
                self.assertEqual(self.call(port,task)[1]['result'],result)
                self.assertEqual(self.call(port,task+'/result.md'),(200,md))
                code, proof = self.call(port,task+'/sources/2/cell',{'sheet':'项目','cell':'B18'})
                self.assertEqual(code,409 if why else 200)
                if not why:
                    self.assertEqual(proof['value'],'77.00 人')
        model.assert_not_called()

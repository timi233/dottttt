"""Total and rank must agree on what can count as a piece of equipment."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from test_attachment_count_total import scan
from test_attachment_typed_field import book, cols, txt, word
from test_task_alerts import running_service
import test_word_table_source_preview as fixture


class EquipmentTotalDimension(TestCase):
    call, start = fixture.WordTableSourcePreview.call, fixture.WordTableSourcePreview.start

    def test_identical_document_classifiers_do_not_establish_equipment_count(self):
        def originals(field, unit):
            return [('盘点.txt', f'库房：{i}\r\n{field}：{v} {unit}')
                    for i,v in enumerate((100,203,301), 1)]
        for field, unit, accepted in (('设备数量','份',False), ('设备数量','人',False),
                                      ('设备数量','件',True), ('设备数量','个',True),
                                      ('设备数量','台',True), ('数量','份',True)):
            with self.subTest(field=field, unit=unit):
                answer = scan(originals(field,unit),f'这三份附件的「{field}」合计是多少？')
                if accepted:
                    self.assertIn(f'「{field}」合计：604 {unit}', answer)
                else:
                    self.assertTrue(answer.startswith('未合计：'),answer)
                    self.assertEqual(answer.count(f'单位「{unit}」与字段含义不符'),3)
                    for i in range(1,4):
                        self.assertIn(f'附件 {i} · 盘点.txt · 第 2 行',answer)
                    self.assertNotIn('原文：',answer)
                    self.assertNotIn('合计：604',answer)

    def test_mixed_office_evidence_does_not_certify_document_units(self):
        db=Path(self.enterContext(TemporaryDirectory()))/'local.sqlite'
        ask=self.enterContext(patch('server.ask_model',side_effect=AssertionError('offline only')))
        saved=[]
        with running_service(db) as port:
            for unit, ok in (('份',False),('台',True)):
                values=[str(v)+' '+unit for v in (100,203,301)]
                rows=(txt('库房：甲\r\n设备数量：'+values[0]),
                      word('库房：乙','设备数量：'+values[1]),
                      book(cols(5,'旧设备数量','899 台'),cols(21,'设备数量',values[2])))
                task,_,result=self.start(port,rows,prompt='这三份附件的「设备数量」合计是多少？')
                self.assertEqual(result['mode'],'literal-fields')
                self.assertEqual(result['files'],[{'filename':n,'sha256':h} for n,_,h in rows])
                body=result['text']
                coords=('第 2 行','正文第 2 段','字段 A21 / 值 B21')
                for where in coords:
                    self.assertIn(where,body)
                if ok:
                    self.assertIn('「设备数量」合计：604 台',body)
                    for where, value in zip(coords,values):
                        self.assertIn(f'{where}：「设备数量」 = "{value}"',body)
                else:
                    self.assertTrue(body.startswith('未合计：'),body)
                    self.assertEqual(body.count('单位「份」与字段含义不符'),3)
                    for forbidden in (*values,'604',' = "'):
                        self.assertNotIn(forbidden,body)
                self.assertNotIn('899 台',body)
                code,md=self.call(port,task+'/result.md')
                self.assertEqual(code,200)
                self.assertIn(body.encode(),md)
                saved.append((task,result,md,rows[2][2],ok))
        with running_service(db) as port:
            for task,result,md,digest,ok in saved:
                self.assertEqual(self.call(port,task)[1]['result'],result)
                self.assertEqual(self.call(port,task+'/result.md'),(200,md))
                code, proof=self.call(port,task+'/sources/2/cell',{'sheet':'项目','cell':'B21'})
                self.assertEqual(code,200 if ok else 409)
                if ok:
                    self.assertEqual((proof['value'],proof['sha256']),('301 台',digest))
        ask.assert_not_called()

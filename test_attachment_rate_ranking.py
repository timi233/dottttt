"""Explicit per-mille and per-ten-thousand rates compare only at identical scales."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from test_attachment_numeric_comparison import query
from test_attachment_typed_field import book, cols, txt, word
from test_task_alerts import running_service
import test_word_table_source_preview as fixture


class RateRanking(TestCase):
    call, start = fixture.WordTableSourcePreview.call, fixture.WordTableSourcePreview.start

    def test_flat_keeps_source_spelling_and_never_converts_scales(self):
        prompt = '把这三份附件按「损耗率」从低到高排序'
        for mark in ('‰', '‱'):
            values = [f'0.810 {mark}', f'−0.25{mark}', f'-0.250 {mark}']
            answer = query(*(f'损耗率：{v}' for v in values), question=prompt).report(expected=3)
            self.assertTrue(answer.startswith('「损耗率」最低数值（并列）：附件 2、附件 3'), answer)
            for v in values:
                self.assertIn('原文：损耗率：'+v, answer)
        for last in ('1%', '1％', '1‱', '1', '约1‰', '1‰%', '1‰/月'):
            with self.subTest(last=last):
                answer = query('损耗率：7.25‰', '损耗率：6.125 ‰', '损耗率：'+last,
                               question=prompt).report(expected=3)
                self.assertTrue(answer.startswith('未比较数值'), answer)
                self.assertNotIn('原文：', answer)
                self.assertNotIn('最低数值', answer)

    def test_percent_typography_ranks_equal_scores_without_rewriting_originals(self):
        prompt = '这三份附件中，哪份附件的合格率最高？'
        values = ('98.00％', '98%', '97.5 ％')
        flat = query(*(f'合格率：{v}' for v in values), question=prompt).report(expected=3)
        self.assertIn('最高数值（并列）：附件 1、附件 2', flat)
        for value in values:
            self.assertIn('原文：合格率：'+value, flat)

    def test_registered_mixed_width_percent_and_non_percent_control(self):
        db = Path(self.enterContext(TemporaryDirectory()))/'percent.sqlite'
        ask = self.enterContext(patch('server.ask_model', side_effect=AssertionError('offline only')))
        send = self.enterContext(patch('attachment_model_transport.PreparedRequest.send',
                                       side_effect=AssertionError('offline only')))
        saved = []
        with running_service(db) as port:
            for last, accepted in (('97.5 ％', True), ('975‰', False), ('0.975', False)):
                rows = (txt('旧合格率：100%\r\n合格率：98.00％', name='甲.txt'),
                        word('项目：乙', '合格率：98%', name='乙.docx'), book(cols(28, '合格率', last)))
                task, _, result = self.start(port, rows, prompt='这三份附件中，哪份附件的合格率最高？')
                self.assertEqual(result['mode'], 'literal-fields')
                self.assertEqual(result['files'], [{'filename': n, 'sha256': h} for n, _, h in rows])
                body = result['text']
                if accepted:
                    self.assertIn('最高原文数值（并列 2 份）：附件 1 · "甲.txt"；附件 2 · "乙.docx"', body)
                    for loc, value in (('第 2 行', '98.00％'), ('正文第 2 段', '98%'), ('字段 A28 / 值 B28', last)):
                        self.assertIn(f'{loc}：「合格率」 = "{value}"', body)
                    self.assertNotIn('100%', body)
                else:
                    self.assertTrue(body.startswith('未比较数值'), body)
                    self.assertNotIn('最高原文数值', body)
                    self.assertNotIn(' = "', body)
                code, md = self.call(port, task+'/result.md')
                self.assertEqual(code, 200)
                self.assertIn(body.encode(), md)
                saved.append((task, result, md, last, accepted))
        with running_service(db) as port:
            for task, result, md, last, accepted in saved:
                self.assertEqual(self.call(port, task)[1]['result'], result)
                self.assertEqual(self.call(port, task+'/result.md'), (200, md))
                code, cell = self.call(port, task+'/sources/2/cell', {'sheet':'项目','cell':'B28'})
                self.assertEqual(code, 200 if accepted else 409)
                if accepted:
                    self.assertEqual((cell['value'], cell['sha256']), (last, result['files'][2]['sha256']))
        ask.assert_not_called()
        send.assert_not_called()

    def test_sealed_mixed_batch_positive_and_withheld_after_reopen(self):
        db = Path(self.enterContext(TemporaryDirectory()))/'rates.sqlite'
        ask = self.enterContext(patch('server.ask_model',side_effect=AssertionError('offline only')))
        send = self.enterContext(patch('attachment_model_transport.PreparedRequest.send',
                                       side_effect=AssertionError('no model transport')))
        saved = []
        question = '哪份附件的「损耗率」最高？'
        with running_service(db) as port:
            for mark, sheet_mark, accepted in (('‰', '‰', True), ('‱', '‱', True),
                                              ('‰', '%', False), ('‱', '‰', False)):
                rows = (txt('点位：北仓\r\n损耗率：7.25 '+mark, name='北仓.txt'),
                        word('点位：南仓', '损耗率：7.250'+mark, name='南仓.docx'),
                        book(cols(24, '旧损耗率', '99'+sheet_mark),
                             cols(28, '损耗率', '−0.125 '+sheet_mark)))
                task, _, result = self.start(port,rows,prompt=question)
                self.assertEqual(result['mode'],'literal-fields')
                self.assertEqual(result['files'],[{'filename':n,'sha256':h} for n,_,h in rows])
                body=result['text']
                if accepted:
                    self.assertIn('最高原文数值（并列 2 份）：附件 1 · "北仓.txt"；附件 2 · "南仓.docx"',body)
                    for loc, value in (('第 2 行','7.25 '+mark), ('正文第 2 段','7.250'+mark),
                                       ('字段 A28 / 值 B28','−0.125 '+sheet_mark)):
                        self.assertIn(f'{loc}：「损耗率」 = "{value}"',body)
                else:
                    self.assertTrue(body.startswith('未比较数值'),body)
                    self.assertIn('单位不一致',body)
                    self.assertIn('字段 A28 / 值 B28',body)
                    for v in ('7.25','0.125','最高原文数值',' = "'):
                        self.assertNotIn(v,body)
                self.assertNotIn('99'+sheet_mark,body)
                code,md=self.call(port,task+'/result.md')
                self.assertEqual(code,200)
                self.assertIn(body.encode(),md)
                saved.append((task,result,md,rows[2][2],sheet_mark,accepted))
        with running_service(db) as port:
            for task,result,md,digest,mark,accepted in saved:
                self.assertEqual(self.call(port,task)[1]['result'],result)
                self.assertEqual(self.call(port,task+'/result.md'),(200,md))
                code,source=self.call(port,task+'/sources/2/cell',{'sheet':'项目','cell':'B28'})
                self.assertEqual(code,200 if accepted else 409)
                if accepted:
                    self.assertEqual((source['value'],source['sha256']),('−0.125 '+mark,digest))
        ask.assert_not_called()
        send.assert_not_called()

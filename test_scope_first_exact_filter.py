"""Counted equality filters use the existing text evidence path, not Office or model QA."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from attachment_evidence_packet import EvidencePacket
from literal_fields import requested
from server import desktop_lookup
from test_attachment_typed_field import book, cols, txt, word
from test_task_alerts import running_service
import test_word_table_source_preview as http

ZH = '这三份附件中，「验收状态」等于「通过」的是哪些？'
EN = 'Among these three attachments, which ones have "Review status" equal to "Pass"?'


class CountedFilterQuestions(TestCase):
    call = http.WordTableSourcePreview.call
    start = http.WordTableSourcePreview.start

    def test_report_exact_text_sources_and_unknowns_in_both_languages(self):
        db = Path(self.enterContext(TemporaryDirectory()))/'batch.sqlite'
        model = self.enterContext(patch('server.ask_model',side_effect=AssertionError('must stay offline')))
        with running_service(db) as port:
            for q, label, value, third in ((ZH,'验收状态','通过','Other: missing'),
                                          (EN,'Review status','Pass','Review status: Pass\nReview status: Stale')):
                with self.subTest(q=q):
                    original = f'{label}: {value}'
                    first = txt('ID: X\r\n'+original, name='same.txt')
                    rows = (first, txt(f'{label}: {value}-Extra',name='same.txt'),txt(third,name='last.txt'))
                    task,_,result = self.start(port,rows,prompt=q)
                    self.assertEqual(result['mode'],'literal-fields')
                    report = result['text']
                    self.assertTrue(report.startswith('精确匹配：附件 1。'),report)
                    self.assertIn('1 份匹配，1 份不匹配，1 份无法判定',report)
                    self.assertIn(f'附件 1 · same.txt · 第 2 行 · UTF-8 字节 [7,{7+len(original.encode())})',report)
                    self.assertIn('原文：'+original,report)
                    self.assertIn('不匹配 · 附件 2 · same.txt · 第 1 行',report)
                    self.assertIn('无法判定 · 附件 3',report)
                    self.assertEqual(report.count('SHA-256：'),3)
                    for _,_,digest in rows:
                        self.assertIn('SHA-256：'+digest,report)
                    for hidden in ('-Extra','Stale','Other: missing'):
                        self.assertNotIn(hidden,report)
                    self.assertEqual(self.call(port,task+'/sources/0',{})[1]['text'],'ID: X\r\n'+original)
        model.assert_not_called()

    def test_scope_and_operands_not_inferred_and_mixed_office_remains_withheld(self):
        for q in (ZH,EN):
            op=desktop_lookup(q,expected=3)
            self.assertIsInstance(op,EvidencePacket)
            self.assertEqual(op.source_count,3)
            self.assertIsNone(requested(q))
            with self.assertRaises(ValueError):
                desktop_lookup(q,expected=2)
        for q in (ZH.replace('「验收状态」','验收状态'),ZH.replace('等于','包含'),ZH+'只看最新一份',
                  ZH.replace('「通过」','「通过」或「暂缓」'),EN.replace('equal to','similar to'),
                  EN.replace('three','latest three'),EN.replace('"Pass"','Pass'),EN+' And summarize.',
                  EN.replace('equal to "Pass"','equal to "Pass" or "Open"')):
            with self.subTest(q=q):
                try:
                    op=desktop_lookup(q,expected=3)
                except ValueError:
                    continue
                self.assertNotIsInstance(op,EvidencePacket)
        db = Path(self.enterContext(TemporaryDirectory()))/'office.sqlite'
        model=self.enterContext(patch('server.ask_model',side_effect=AssertionError('must stay offline')))
        rows=(txt('Review status: Pass'),word('Review status: Pass'),book(cols(7,'Review status','Pass')))
        with running_service(db) as port:
            _,_,result=self.start(port,rows,prompt=EN)
            self.assertNotEqual(result['mode'],'literal-fields')
            self.assertNotIn('Pass',result['text'])
            self.assertNotIn('精确匹配',result['text'])
        model.assert_not_called()

"""Ordinary chat and Workbench status for synthetic cross-original comparisons."""
import json
from time import monotonic
from unittest import TestCase, main
from unittest.mock import patch

from evidence.browser import check_inline_evidence_refresh_webkit as inline
from evidence.browser.measure_offline_first_turn_webkit import private_display
from test_attachment_typed_field import book, cols, txt, word
import test_word_table_source_preview as fixture


class ComparisonLabels(TestCase):
    setUp = inline.InlineEvidenceRefresh.setUp
    poll = inline.InlineEvidenceRefresh.poll
    choose = inline.InlineEvidenceRefresh.choose
    start = fixture.WordTableSourcePreview.start
    call = fixture.WordTableSourcePreview.call

    def actual(self, js):
        self.b.act('document.title="observed:"+JSON.stringify('+js+')')
        end=monotonic()+2
        while monotonic()<end:
            self.b.spin(.02)
            title=(self.b._title(self.b.view) or b"").decode()
            if title.startswith('observed:'):
                return json.loads(title[9:])
        self.fail('missing DOM observation')

    def labels(self, surface):
        port=self.srv.server_port
        model=self.enterContext(patch("server.ask_model",side_effect=AssertionError("offline only")))
        missing="证据不全，无法判定一致或冲突，不显示该字段的部分值。"
        hidden="雾杉馆-保留值"
        q="三份附件的「舱位」和「计量号」一致吗？"
        rows=(txt("舱位："+missing+"\n计量号："+hidden),word("舱位："+missing,"计量号："+hidden))
        cases=[("部分核对",book(cols(4,"舱位",missing),cols(5,"其他","X"))),
               ("未完成字段核对",book(cols(4,"旧号","A"),cols(5,"其他","X"))),
               ("已完成",book(cols(4,"舱位",missing),cols(5,"计量号","三号")))]
        tasks=[(label,*self.start(port,(*rows,sheet),prompt=q)) for label,sheet in cases]
        if surface=="chat":
            self.poll()
        else:
            self.b.navigate(f"http://127.0.0.1:{port}/")
            self.b.expect("document.querySelectorAll('#list [data-task-id] button').length===3","three batch records not available")
        outcomes=[]
        for label,path,owner,report in tasks:
            tid=path.rsplit("/",1)[1]
            self.assertEqual(report["mode"],"literal-fields")
            if label!="已完成":
                self.assertNotIn(hidden,report["text"])
            if surface=="chat":
                self.choose(owner)
                row=f'document.querySelector(\'[data-inline-batch="{tid}"]\')'
                self.b.expect(row+"?.querySelector('.inline-task-result')?.textContent==="+json.dumps(report["text"]),"exact chat result missing")
                self.b.act(row+".querySelector('details[data-inline-receipt] summary').click()")
                self.b.expect(row+".querySelector('[data-inline-receipt] ol')?.children.length===3","receipt not opened")
                outcomes.append(self.actual("["+row+".querySelector('small').textContent,"+row+".querySelector('[data-inline-receipt] div > p:nth-child(2)').textContent]"))
            else:
                self.b.act(f'document.querySelector(\'#list [data-task-id="{tid}"] button\').click()')
                self.b.expect(f"selected==='{tid}'&&document.getElementById('result').textContent==="+json.dumps(report["text"]),"exact workbench result missing")
                row=f'document.querySelector(\'#list [data-task-id="{tid}"] button\')'
                outcomes.append(self.actual("[el('state').textContent,"+row+".textContent.split(' · ',1)[0]]"))
        model.assert_not_called()
        if surface=="workbench":
            self.assertEqual(outcomes,[[label,label] for label,_ in cases])
        else:
            self.assertEqual(outcomes,[
                ["部分核对","仅部分字段完成全批核对，具体字段见原结果。"],
                ["未完成字段核对","没有字段完成全批核对，原因见原结果。"],
                ["已完成","已有原文核对报告；逐项完成范围以原结果为准，不从收件状态推断处理。"]])

    def test_chat_card_and_receipt(self):
        self.labels("chat")

    def test_workbench_details_and_list(self):
        self.labels("workbench")


if __name__=="__main__":
    private_display()
    main(verbosity=2)

"""Outcome labels for ordinary mixed-file comparison, not worker completion."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from assistant_desktop import AssistantAPI, read_attachment_card
from desktop import LocalAPI, details, incomplete_field_listing_label
from test_attachment_typed_field import book, cols, txt, word
from test_task_alerts import running_service
import test_word_table_source_preview as fixture


class NativeComparisonStatus(TestCase):
    call = fixture.WordTableSourcePreview.call
    start = fixture.WordTableSourcePreview.start

    def test_mixed_partial_missing_and_complete_headers_match_original_reports(self):
        q = "这三份附件的「点位」和「凭证」一致吗？"
        hidden = "勿展示-K014"
        partial_line = "证据不全，无法判定一致或冲突，不显示该字段的部分值。"
        source1 = txt("点位：" + partial_line + "\n凭证：" + hidden)
        source2 = word("点位：" + partial_line, "凭证：" + hidden)
        cases = (("部分核对", "部分核对", book(cols(4,"点位",partial_line),cols(5,"旁注","B"))),
                 ("未完成字段核对", "未完成字段核对", book(cols(4,"代号","A"),cols(5,"旁注","B"))),
                 ("已完成", "原文核对", book(cols(4,"点位",partial_line),cols(5,"凭证","不同"))))
        path = Path(self.enterContext(TemporaryDirectory())) / "selection.db"
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline only")))
        saved = []
        with running_service(path) as port:
            for state_label, chat_label, sheet in cases:
                with self.subTest(label=state_label):
                    task, owner, report = self.start(port,(source1,source2,sheet),prompt=q)
                    task_id = task.rsplit("/",1)[-1]
                    task_state = LocalAPI(port).task(task_id)
                    self.assertEqual(task_state["state"],"complete")
                    self.assertEqual(task_state["result"],report)
                    self.assertTrue(details(task_state).startswith("状态："+state_label),
                                    details(task_state).partition("\n")[0])
                    card = read_attachment_card(AssistantAPI(port),owner,task_id)
                    self.assertTrue(card.startswith(chat_label+" · 3 份附件\n"),card.partition("\n")[0])
                    self.assertIn(report["text"],card)
                    if state_label != "已完成":
                        self.assertNotIn(hidden,card)
                        self.assertIn('附件 3 · "清单.xlsx"',card)
                        self.assertIn("未找到",card)
                    saved.append((task,owner,report,self.call(port,task+"/result.md"),chat_label))
        with running_service(path) as port:
            for task,owner,report,markdown,label in saved:
                self.assertEqual(self.call(port,task)[1]["result"],report)
                self.assertEqual(self.call(port,task+"/result.md"),markdown)
                self.assertTrue(read_attachment_card(AssistantAPI(port),owner,task.rsplit("/",1)[-1]).startswith(label+" · "))
        model.assert_not_called()

    def test_unknown_or_malformed_report_is_not_classified(self):
        head = "3 份原件 · 2 个原文字段逐份对照 · 未调用模型"
        missing = "证据不全，无法判定一致或冲突，不显示该字段的部分值。"
        first = "字段 1 · 「A」\n" + missing + "\n位置一"
        second = "字段 2 · 「B」\n" + missing + "\n位置二"
        def check(mode, *sections):
            return incomplete_field_listing_label({"mode": mode, "files": [{}, {}, {}],
                                                   "text": "\n\n".join((head, *sections))})
        self.assertFalse(check("offline", first, second))
        self.assertFalse(check("literal-fields", first))
        for altered in (second.replace("字段 2","字段 7"), second.replace("「B」","「A」"),
                        second.replace(missing, "其他结果"),
                        second.replace(missing, "已逐份核对字段「B」：3 份原件均记录为 非引用值")):
            self.assertFalse(check("literal-fields", first, altered))

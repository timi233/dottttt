"""Scope-first, quoted multi-field requests, exercised through ordinary batch HTTP."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from attachment_typed_field import MixedFieldValues
from literal_fields import requested
from server import desktop_lookup
from test_attachment_typed_field import book, cols, txt, typed_row, word
from test_task_alerts import running_service
import test_word_table_source_preview as http


ZH = "这三份附件，请逐份列出「货架编号」和「封箱编号」的原文值。"
EN = 'For each of these three attachments, list the original values of "Rack ID" and "Seal ID".'

ZH_QUESTION = "这三份附件各自的「货架编号」和「封箱编号」原文值是什么？"
EN_QUESTION = "For each of these three attachments, what are the original values of “Rack ID” and “Seal ID”?"


def make_rows(rack, seal, issue=None):
    sheet = [typed_row(3, rack, "n", "407.50")]
    if issue != "missing":
        sheet.append(cols(9, seal, "S-019"))
    if issue == "duplicate":
        sheet.append(cols(11, seal, "S-022"))
    return (txt(f"{seal}：S-007\n{rack}：000042", name="north.txt"),
            word(f"{rack}：G-364", f"{seal}：S-010", name="transfer.docx"), book(*sheet))


class ScopeFirstLists(TestCase):
    start = http.WordTableSourcePreview.start
    call = http.WordTableSourcePreview.call

    def setUp(self):
        self.db = Path(self.enterContext(TemporaryDirectory()))/"scoped.sqlite"
        self.model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("must stay offline")))

    def test_two_quoted_fields_in_two_languages_are_returned_in_request_order(self):
        with running_service(self.db) as port:
            for prompt, rack, seal in ((ZH,"货架编号","封箱编号"), (EN,"Rack ID","Seal ID"),
                                      (ZH_QUESTION,"货架编号","封箱编号"), (EN_QUESTION,"Rack ID","Seal ID")):
                with self.subTest(prompt=prompt):
                    task, _, result = self.start(port, make_rows(rack, seal), prompt=prompt)
                    self.assertEqual(result["mode"], "literal-fields")
                    text = result["text"]
                    self.assertIn("完整字段 2/2", text)
                    first, second = text.split(f"字段 2 · 「{seal}」")
                    self.assertIn(f"字段 1 · 「{rack}」", first)
                    for section, values in ((first, ('第 2 行："000042"', '正文第 1 段："G-364"', '字段 A3 / 值 B3："407.50"')),
                                            (second, ('第 1 行："S-007"', '正文第 2 段："S-010"', '字段 A9 / 值 B9："S-019"'))):
                        for proof in values:
                            self.assertIn(proof, section)
                    code, cell = self.call(port, task + "/sources/2/cell",
                                           {"field":rack, "sheet":"项目", "cell":"B3", "cell_type":"number"})
                    self.assertEqual((code, cell["field"],cell["value"]), (200,rack,"407.50"))
        self.model.assert_not_called()

    def test_missing_and_ambiguous_second_field_never_disclose_partial_values(self):
        with running_service(self.db) as port:
            for prompt, issue, reason in ((EN,"missing","未找到"), (EN,"duplicate","出现 2 次"),
                                          (EN_QUESTION,"missing","未找到"), (EN_QUESTION,"duplicate","出现 2 次")):
                with self.subTest(prompt=prompt, issue=issue):
                    task, _, result = self.start(port, make_rows("Rack ID","Seal ID",issue), prompt=prompt)
                    self.assertEqual(result["mode"], "literal-fields")
                    self.assertIn("完整字段 1/2", result["text"])
                    self.assertIn(reason, result["text"])
                    self.assertIn('字段 A3 / 值 B3："407.50"',result["text"])
                    for withheld in ("S-007","S-010","S-019","S-022"):
                        self.assertNotIn(withheld, result["text"])
                    self.assertEqual(self.call(port,task+"/sources/2/cell",
                        {"field":"Seal ID","sheet":"项目","cell":"B9","cell_type":"text"})[0],409)
        self.model.assert_not_called()

    def test_scoped_command_is_never_a_filter_or_an_unquoted_or_mobile_request(self):
        for prompt, keys in ((ZH,("货架编号","封箱编号")), (EN,("Rack ID","Seal ID")),
                             (ZH_QUESTION,("货架编号","封箱编号")), (EN_QUESTION,("Rack ID","Seal ID"))):
            self.assertEqual(desktop_lookup(prompt,expected=3), MixedFieldValues(keys,3))
            self.assertIsNone(requested(prompt))
            with self.assertRaises(ValueError):
                desktop_lookup(prompt,expected=2)
        # Scope alone must not commandeer open-ended questions.
        self.assertIsNone(MixedFieldValues.parse("这三份附件各自的主要观点是什么？"))
        self.assertIsNone(MixedFieldValues.parse("这三份附件各自的「项目」有哪些风险？"))
        for bad in (EN.replace("three","nine"), EN.replace("each","the newest"),
                    EN.replace('"Seal ID"', '"Rack ID"'), EN.replace('and "Seal ID"', 'or "Seal ID"'),
                    EN.replace('"Rack ID"', 'Rack ID'), EN+" Use the latest version only.",
                    ZH.replace("逐份","汇总"), ZH.replace("原文值","合计值"), ZH.replace("附件","附件中最新的一份"),
                    ZH+"仅看第一份", ZH.replace("封箱编号","货架编号"),
                    ZH_QUESTION.replace("各自", "最新"), ZH_QUESTION.replace("和", "或"), ZH_QUESTION+"只看最新一份",
                    EN_QUESTION.replace("each of these three", "the latest"), EN_QUESTION+" Ignore the second file.",
                    EN_QUESTION.replace("Seal ID", "Rack ID"), EN_QUESTION.replace(" and ", " or "),
                    EN_QUESTION.replace("“Rack ID”", "Rack ID")):
            with self.subTest(bad=bad):
                try:
                    parsed = desktop_lookup(bad, expected=3)
                except ValueError:
                    continue
                self.assertNotIsInstance(parsed, MixedFieldValues)

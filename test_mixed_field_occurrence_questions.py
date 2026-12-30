"""Ask how often an exact field label occurs, not how often its text appears."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from attachment_typed_field import MixedFieldLocations
from literal_fields import requested
from server import desktop_lookup
from test_attachment_typed_field import book, cols, txt, typed_row, word
from test_task_alerts import running_service
import test_word_table_source_preview as fixture


ZH = "这三份附件里字段「交验标志」各出现了几次？请标出位置，不要显示字段值。"
EN = 'How many times does the field "Acceptance mark" appear in each of these three attachments? Show the locations, not the values.'


def originals(field):
    return (txt(f"备注：{field}\r\n\r\n{field}：Lake-534\r\n旧{field}：Lake-535", name="交验甲.txt"),
            word(f"旧{field}：Bay-142", f"说明：{field}", name="交验乙.docx"),
            book(cols(9, field, "Pine-731"), cols(15, "记录", field),
                 cols(21, field, "Pine-732"), cols(34, field, "Pine-733")))


class MixedOccurrenceQuestions(TestCase):
    start = fixture.WordTableSourcePreview.start
    call = fixture.WordTableSourcePreview.call

    def test_count_label_occurrences_without_disclosing_values(self):
        db = Path(self.enterContext(TemporaryDirectory())) / "ordinary.sqlite"
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("local only")))
        saved = []
        with running_service(db) as port:
            for prompt, field in ((ZH, "交验标志"), (EN, "Acceptance mark")):
                with self.subTest(prompt=prompt):
                    rows = originals(field)
                    task, _, result = self.start(port, rows, prompt=prompt)
                    self.assertEqual(result["mode"], "literal-fields")
                    text = result["text"]
                    self.assertEqual(result["files"], [{"filename": n, "sha256": h} for n, _, h in rows])
                    expected = ['附件 1 · "交验甲.txt"：1 处', '第 3 行', '附件 2 · "交验乙.docx"：0 处',
                                '附件 3 · "清单.xlsx"：3 处', '字段 A9 / 值 B9', '字段 A21 / 值 B21', '字段 A34 / 值 B34']
                    self.assertEqual([text.index(x) for x in expected], sorted(text.index(x) for x in expected))
                    for unrelated in ("Lake-", "Bay-", "Pine-", "字段 A15", "第 1 行", "正文第"):
                        self.assertNotIn(unrelated, text)
                    code, md = self.call(port, task + "/result.md")
                    self.assertEqual(code, 200)
                    self.assertIn(text.encode(), md)
                    # A label-count request is not a verified claim about a cell's value.
                    self.assertEqual(self.call(port, task + "/sources/2/cell",
                                               {"field":field,"sheet":"项目","cell":"B9","cell_type":"text"})[0], 409)
                    saved.append((task, result, md))
        with running_service(db) as port:
            for task, result, md in saved:
                self.assertEqual(self.call(port, task)[1]["result"], result)
                self.assertEqual(self.call(port, task+"/result.md"), (200, md))
        model.assert_not_called()

    def test_unsupported_layout_withholds_whole_result_and_old_receipt_is_unchanged(self):
        db = Path(self.enterContext(TemporaryDirectory())) / "holds.sqlite"
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("local only")))
        rows = originals("Acceptance mark")
        with running_service(db) as port:
            # Existing location exactness contract excludes typed non-text values.
            unsupported = rows[:2] + (book(typed_row(18, "Acceptance mark", "n", "788")),)
            _, _, withheld = self.start(port, unsupported, prompt=EN)
            self.assertEqual(withheld["mode"], "attachment-withheld")
            self.assertNotIn("1 处", withheld["text"])
            self.assertNotIn("788", withheld["text"])
            with patch("attachment_typed_field._FIELD_OCCURRENCE_QUESTIONS", ()):
                task, _, old = self.start(port, rows, prompt=EN)
                self.assertEqual(old["mode"], "attachment-withheld")
                old_md = self.call(port, task + "/result.md")
                self.assertEqual(old_md[0], 200)
        with running_service(db) as port:
            self.assertEqual(self.call(port, task)[1]["result"], old)
            self.assertEqual(self.call(port, task + "/result.md"), old_md)
        model.assert_not_called()

    def test_requires_exact_field_count_and_unqualified_scope(self):
        for q, f in ((ZH, "交验标志"), (EN, "Acceptance mark")):
            self.assertEqual(desktop_lookup(q, expected=3), MixedFieldLocations(f, 3))
            self.assertIsNone(requested(q))
            with self.assertRaises(ValueError):
                desktop_lookup(q, expected=2)
        for q in (ZH.replace("三份", "一份"), ZH.replace("标出位置", "只看第一份"),
                  ZH.replace("标志」", "标志」和「备注」"), ZH.replace("各出现", "的值各出现"),
                  EN + " Then summarize.", EN.replace("the field", "the value"),
                  EN.replace('three attachments', 'selected attachments')):
            self.assertIsNone(MixedFieldLocations.parse(q))

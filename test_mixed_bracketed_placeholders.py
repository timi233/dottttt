"""Template chips must not become a verified contact, but real bracketed names stay literal."""
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from test_attachment_typed_field import book, cols, src, txt, word
from test_task_alerts import running_service
import test_word_table_source_preview as fixture

FIELD = "轮班交接联系人"
QUESTION = f'What is "{FIELD}" across all three attachments?'


def material(a, b, c):
    return (
        txt(f"上一班联系人：旁项\r\n\r\n{FIELD}：{a}", "晨班交接.txt"),
        word("上一班联系人：旁项", "", f"{FIELD}：{b}", name="午班交接.docx"),
        src("夜班交接.xlsx", book(cols(4, "上一班联系人", "旁项"), cols(17, FIELD, c))[1]),
    )


class MixedBracketedPlaceholders(TestCase):
    start = fixture.WordTableSourcePreview.start
    call = fixture.WordTableSourcePreview.call

    def test_complete_versus_template_across_three_originals(self):
        path = Path(self.enterContext(TemporaryDirectory())) / "records.sqlite"
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline only")))
        pinned = {}
        # The same symbol in a real team name is content, not a reason to
        # drop part of the name. Only whole conventional placeholders count.
        with running_service(path) as port:
            for values, complete in (
                (("【待确认】",) * 3, False),
                (("星岑二班", "【 待确认 】", "谷野三班"), False),
                (("【待确认组】",) * 3, True),
                (("星岑【待确认】",) * 3, True),
            ):
                with self.subTest(values=values):
                    rows = material(*values)
                    task, _, result = self.start(port, rows, prompt=QUESTION)
                    self.assertEqual(result["files"], [{"filename": name, "sha256": digest}
                                     for name, _, digest in rows])
                    text = result["text"]
                    if not complete:
                        self.assertIn("未完成整批字段核对", text, text)
                        self.assertIn("占位", text)
                        self.assertNotIn("份原件均记录为", text)
                        self.assertNotIn("记录的值不同", text)
                        for value in values:
                            self.assertNotIn(value, text)
                        self.assertIn('午班交接.docx" · 正文第 3 段', text)
                    else:
                        self.assertIn(f'3 份原件均记录为 "{values[0]}"', text)
                        self.assertIn('第 3 行', text)
                        self.assertIn('正文第 3 段', text)
                        self.assertIn('字段 A17 / 值 B17', text)
                    code, markdown = self.call(port, task + "/result.md")
                    self.assertEqual(code, 200)
                    self.assertIn(text.encode(), markdown)
                    pinned[task] = (result, markdown, rows)
        with running_service(path) as port:
            for task, (result, markdown, _) in pinned.items():
                self.assertEqual(self.call(port, task)[1]["result"], result)
                self.assertEqual(self.call(port, task + "/result.md"), (200, markdown))
        with closing(sqlite3.connect(path)) as db:
            for task, (_, _, rows) in pinned.items():
                stored = dict(db.execute("SELECT filename, content FROM files WHERE batch_id=?",
                                         (task.rsplit("/", 1)[-1],)))
                self.assertEqual(stored, {n: data for n, data, _ in rows})
        model.assert_not_called()

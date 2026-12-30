"""Version-order equivalence is not proof that duplicate source spellings match."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from test_attachment_mixed_version import _word
from test_attachment_typed_field import src
from test_task_alerts import running_service
import test_word_table_source_preview as fixture


class VersionSpellingEvidence(TestCase):
    call = fixture.WordTableSourcePreview.call
    start = fixture.WordTableSourcePreview.start

    def test_equal_order_distinct_spellings_keep_both_provenance_coordinates(self):
        db = Path(self.enterContext(TemporaryDirectory())) / "state.sqlite"
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline only")))
        docs = (src("交接.txt", "\ufeff版本：v2.4\r\n负责人：东岸\r\n版本号：2.4\r\n版本：v2.4".encode()),
                src("交接.docx", _word("Version: 2.6", "", "Version: V2.6", "负责人：西岸")),
                src("交接.docx", _word("Version: V2.7", "", "Version: V2.7", "负责人：南岸")))
        with running_service(db) as port:
            task, _, result = self.start(port, docs, prompt="按版本比较这三份附件的「负责人」")
            self.assertEqual(result["mode"], "literal-fields")
            body = result["text"]
            self.assertIn("v2.4 → 2.6：变化", body)
            self.assertIn("2.6 → V2.7：变化", body)
            self.assertEqual(body.count("排序版本相同，但原文写法不同"), 2, body)
            self.assertIn("共 3 处排序版本相同，但原文写法不同", body)
            self.assertIn("共 2 处排序版本相同，但原文写法不同", body)
            a = docs[0][1]
            alt = "版本号：2.4".encode()
            start = a.index(alt)
            self.assertIn(f"异写示例：附件 1 · 交接.txt · 第 3 行 · UTF-8 字节 [{start},{start+len(alt)})\n原文：版本号：2.4", body)
            self.assertIn("异写示例：附件 2 · 交接.docx · word/document.xml · 正文第 3 段\n原文：Version: V2.6", body)
            self.assertEqual(body.count("共 2 处同值，列首处。"), 1)
            self.assertEqual(body.count("异写示例："), 2)
            self.assertTrue(all(f["sha256"] == h for f, (_, _, h) in zip(result["files"], docs, strict=True)))
            status, md = self.call(port, task+"/result.md")
            self.assertEqual(status, 200)
            self.assertIn(body.encode(), md)
        with running_service(db) as port:
            self.assertEqual(self.call(port, task)[1]["result"], result)
            self.assertEqual(self.call(port, task+"/result.md"), (200, md))
        model.assert_not_called()

    def test_existing_saved_report_does_not_rewrite_its_spelling_or_export(self):
        db = Path(self.enterContext(TemporaryDirectory())) / "old.sqlite"
        docs = (src("早期.txt", "版本：V2.4\n版本号：2.4\n负责人：甲".encode()),
                src("后来.docx", _word("版本：V2.5", "负责人：乙")))
        def legacy_repeats(count, _alternative):
            return f"\n共 {count} 处同值，列首处。" if count > 1 else ""
        with patch("attachment_version_changes._repeat_note", side_effect=legacy_repeats):
            with running_service(db) as port:
                task, _, old = self.start(port, docs, prompt="按版本比较这两份附件的「负责人」")
                self.assertIn("共 2 处同值，列首处。", old["text"])
                md = self.call(port, task+"/result.md")
                self.assertEqual(md[0], 200)
        with running_service(db) as port:
            self.assertEqual(self.call(port, task)[1]["result"], old)
            self.assertEqual(self.call(port, task+"/result.md"), md)

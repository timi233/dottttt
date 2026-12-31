"""Offline Word findings must not hide repeated matching rows in the same original."""
from base64 import b64encode
from unittest import TestCase
from unittest.mock import patch

from docx_evidence import read_docx
from record_word_pair import WordPairRequest
from test_task_alerts import running_service
from test_word_pair_workbench import RID, SAME_NAME, WordPairWorkbench as _Workbench


class RepeatedWordField(TestCase):
    setUp, call, thread = _Workbench.setUp, _Workbench.call, _Workbench.thread
    scope, batch, slot, result = staticmethod(_Workbench.scope), _Workbench.batch, _Workbench.slot, _Workbench.result

    def test_same_named_files_do_not_hide_repetition_or_call_conflicts_agreement(self):
        docs = [t.encode() for t in (
            "\ufeff编号：A\r\n负责人：合成 Équipe\r\n备注：不导出这段\r\n负责人： 合成 Équipe \r\n负责人：合成 Équipe",
            "负责人：合成 Équipe",
            "负责人：合成甲\n负责人：合成甲\n负责人：合成乙",
        )]
        with running_service(self.db) as port:
            owner = self.thread(port)
            task, manifest = self.batch(port, owner, docs=docs)
            for i, raw in enumerate(docs):
                self.assertEqual(self.call(port, f"/api/tasks/{task}/files", {
                    "event_id": f"{RID}:{i}", "filename": SAME_NAME, "data": b64encode(raw).decode(),
                })[0], 200)
            self.assertEqual(self.result(port, task)["result"]["files"], manifest)
            downloads = []
            for i in (1, 2):
                status, doc, _ = self.slot(port, owner, task, i)
                self.assertEqual(status, 200)
                downloads.append(doc)
            report, review = map(read_docx, downloads)
            expected = (
                "附件 1 · 同名.txt · 共 3 处同值，首处第 2 行 · 原文字段值：合成 Équipe",
                "附件 2 · 同名.txt · 第 1 行 · 原文字段值：合成 Équipe",
                "附件 3 · 同名.txt：无法确认可引用的值。",
            )
            for line, source in zip(expected, manifest):
                self.assertIn(line, report)
                self.assertEqual(report[report.index(line) + 1], "原件 SHA-256：" + source["sha256"])
            self.assertTrue(any("冲突位于第 1 行和第 3 行" in p for p in review))
            self.assertEqual(sum("处同值" in p for p in report), 1)
            self.assertNotIn("合成 Équipe", "".join(review))
            for absent in ("合成甲", "合成乙", "不导出这段"):
                self.assertNotIn(absent, "".join(report + review))
        with patch.object(WordPairRequest, "outputs", side_effect=AssertionError("re-rendered")), running_service(self.db) as port:
            for i, doc in enumerate(downloads, 1):
                self.assertEqual(self.slot(port, owner, task, i)[:2], (200, doc))
        self.inference.assert_not_called()


del _Workbench

"""An explicit field-first request must yield both files, not a generic task receipt."""
from base64 import b64encode
from unittest import TestCase
from unittest.mock import patch

from docx_evidence import read_docx
from record_word_pair import WordPairRequest
from test_task_alerts import running_service
from test_word_pair_workbench import RID, SAME_NAME, WordPairWorkbench as _Workbench


class FieldFirstWordPair(TestCase):
    setUp, call, thread = _Workbench.setUp, _Workbench.call, _Workbench.thread
    scope, batch, slot, result = staticmethod(_Workbench.scope), _Workbench.batch, _Workbench.slot, _Workbench.result

    def test_exact_field_first_request_downloads_pair_and_reopens_originals(self):
        request = '请核对“Record ID”，并生成两份 Word 文档。'
        docs = [s.encode() for s in ("Record ID：SYN-7\nrecord ID：wrong", "record ID：unrelated")]
        with running_service(self.db) as port:
            owner, other = self.thread(port), self.thread(port)
            key, manifest = self.batch(port, owner, instruction=request, docs=docs)
            for i, raw in enumerate(docs):
                self.assertEqual(self.call(port, f"/api/tasks/{key}/files", {
                    "event_id": f"{RID}:{i}", "filename": SAME_NAME, "data": b64encode(raw).decode()})[0], 200)
            result = self.result(port, key)
            self.assertEqual((result["instruction"], result["result"]["files"]), (request, manifest))
            pair = []
            for slot in (1, 2):
                code, doc, _ = self.slot(port, owner, key, slot)
                self.assertEqual(code, 200, "explicit two-document request completed without a downloadable pair")
                pair.append(doc)
            report, review = map(read_docx, pair)
            self.assertIn(f"附件 1 · {SAME_NAME} · 第 1 行 · 原文字段值：SYN-7", report)
            self.assertIn(f"附件 2 · {SAME_NAME}：请补齐原件中的字段。", review)
            for text in ("wrong", "unrelated"):
                self.assertNotIn(text, "".join(report + review))
            for doc, digest in zip((report, review), (m["sha256"] for m in manifest)):
                self.assertIn("原件 SHA-256：" + digest, doc)
            self.assertEqual(self.call(port, "/api/tasks", dict(instruction=request, expected=2))[0], 400)
        with patch.object(WordPairRequest, "outputs", side_effect=AssertionError("unexpected rerender")), running_service(self.db) as port:
            for slot, original in enumerate(pair, 1):
                self.assertEqual(self.slot(port, owner, key, slot)[:2], (200, original))
                self.assertEqual(self.slot(port, other, key, slot)[0], 404)
        self.inference.assert_not_called()

    def test_reverse_clause_requires_same_complete_explicit_action(self):
        valid = '核对「版本２」,生成2份word'
        self.assertEqual(WordPairRequest.parse(valid, 3).field, "版本２")
        for extra in ("并转发", "和一份PDF", "，再改写原文"):
            with self.assertRaises(ValueError):
                WordPairRequest.parse(valid + extra, 2)
        for invalid in ("不要" + valid, "她说" + valid, valid.replace("生成", "不要生成"),
                        valid.replace("2份", "1份"), '核对「版本２」是否需要生成两份 Word'):
            self.assertIsNone(WordPairRequest.parse(invalid, 2))
        with self.assertRaises(ValueError):
            WordPairRequest.parse(valid, 1)


del _Workbench

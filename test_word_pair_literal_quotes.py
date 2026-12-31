"""First-party Word requests accept matched keyboard quotes without changing the literal key."""
from base64 import b64encode
from hashlib import sha256
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from docx_evidence import read_docx
from record_word_pair import WordPairRequest
from test_task_alerts import running_service
from test_word_pair_workbench import SAME_NAME, WordPairWorkbench as _Workbench


class WordLiteralQuotes(TestCase):
    setUp, call, thread = _Workbench.setUp, _Workbench.call, _Workbench.thread
    scope, batch, slot, result = staticmethod(_Workbench.scope), _Workbench.batch, _Workbench.slot, _Workbench.result

    def test_correct_only_the_quotes_reuse_originals_then_download_both_after_restart(self):
        docs = [s.encode() for s in ("Review ID：SYN-27\nreview id：wrong", "review id：also wrong")]
        manifest = [{"filename": SAME_NAME, "sha256": sha256(raw).hexdigest()} for raw in docs]
        rid = uuid4().hex
        head = "生成两份 Word：核对"
        with running_service(self.db) as port:
            owner, other = self.thread(port), self.thread(port)
            path = self.scope(owner, "attachment-batches")
            payload = dict(request_id=rid, expected=2, files=manifest)
            code, error, _ = self.call(port, path, dict(payload, instruction=head + '“Review ID"'))
            self.assertEqual(code, 400)
            self.assertIn("引号", error["error"])
            self.assertNotIn("请添加", error["error"])
            self.assertEqual(self.call(port, path)[1]["batches"], [])
            command = head + "“Review ID”。"
            code, data, _ = self.call(port, path, dict(payload, instruction=command))
            self.assertEqual(code, 201)
            task = data["batch_id"]
            for i, raw in enumerate(docs):
                self.assertEqual(self.call(port, f"/api/tasks/{task}/files", {
                    "event_id": f"{rid}:{i}", "filename": SAME_NAME, "data": b64encode(raw).decode(),
                })[0], 200)
            final = self.result(port, task)
            self.assertEqual(final["instruction"], command)
            self.assertEqual(final["result"]["files"], manifest)
            saved = []
            for slot in (1, 2):
                code, doc, _ = self.slot(port, owner, task, slot)
                self.assertEqual(code, 200)
                saved.append(doc)
            report, review = map(read_docx, saved)
            self.assertIn("附件 1 · 同名.txt · 第 1 行 · 原文字段值：SYN-27", report)
            self.assertIn("附件 2 · 同名.txt：请补齐原件中的字段。", review)
            self.assertNotIn("wrong", "".join(report + review))
            self.assertEqual(self.call(port, "/api/tasks", dict(expected=2, instruction=command))[0], 400)
        with patch.object(WordPairRequest, "outputs", side_effect=AssertionError("unexpected re-render")), running_service(self.db) as port:
            for slot, doc in enumerate(saved, 1):
                self.assertEqual(self.slot(port, owner, task, slot)[:2], (200, doc))
                self.assertEqual(self.slot(port, other, task, slot)[0], 404)
        self.inference.assert_not_called()

    def test_matched_keyboard_quotes_preserve_field_limits_and_refuse_compound_commands(self):
        head = "生成两份 Word：核对"
        field = "𠮷" * 48
        for left, right in (("「", "」"), ('"', '"'), ("'", "'"), ("“", "”"), ("‘", "’")):
            with self.subTest(left=left):
                self.assertEqual(WordPairRequest.parse(head + left + field + right, 8).field, field)
                for invalid in (field + "甲", " Review ID", "Review ID ", "", "状态」和「负责人"):
                    with self.assertRaisesRegex(ValueError, "引号"):
                        WordPairRequest.parse(head + left + invalid + right, 2)
                with self.assertRaisesRegex(ValueError, "引号"):
                    WordPairRequest.parse(head + left + "甲" + right + "并发给别人", 2)
                with self.assertRaisesRegex(ValueError, "2–8"):
                    WordPairRequest.parse(head + left + "甲" + right, 9)


del _Workbench

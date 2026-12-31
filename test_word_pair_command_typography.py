"""Typing Word without a Latin/Chinese separator must still deliver the explicitly requested documents."""
from base64 import b64encode
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from docx_evidence import read_docx
from record_word_pair import WordPairRequest
from test_task_alerts import running_service
from test_word_pair_workbench import SAME_NAME, WordPairWorkbench as _Workbench


class WordCommandTypography(TestCase):
    setUp, call, thread = _Workbench.setUp, _Workbench.call, _Workbench.thread
    scope, batch, slot, result = staticmethod(_Workbench.scope), _Workbench.batch, _Workbench.slot, _Workbench.result

    def test_natural_typography_downloads_exact_field_from_original_conversation_after_restart(self):
        # ASCII case changes only the word "Word", never the field or the saved instruction.
        docs = tuple(s.encode() for s in (
            "ReviewID：EXACT-17\nreviewid：WRONG-29", "reviewid：WRONG-30"))
        with running_service(self.db) as port:
            owner, other = self.thread(port), self.thread(port)
            command = "生成两份word：核对「ReviewID」"
            rid = uuid4().hex
            task, manifest = self.batch(port, owner, instruction=command, rid=rid, docs=docs)
            for pos, raw in enumerate(docs):
                code, _, _ = self.call(port, f"/api/tasks/{task}/files", {
                    "event_id": f"{rid}:{pos}", "filename": SAME_NAME, "data": b64encode(raw).decode(),
                })
                self.assertEqual(code, 200)
            receipt = self.result(port, task)["result"]
            self.assertEqual(receipt["files"], manifest)
            status, report, _ = self.slot(port, owner, task, 1)
            self.assertEqual(status, 200, "explicit Word request completed without the requested files")
            status, checklist, _ = self.slot(port, owner, task, 2)
            self.assertEqual(status, 200)
            self.assertIn("原文字段值：EXACT-17", "\n".join(read_docx(report)))
            self.assertIn("附件 2 · 同名.txt：请补齐原件中的字段。", read_docx(checklist))
            self.assertNotIn("WRONG", "\n".join(read_docx(report) + read_docx(checklist)))
            for n in (1, 2):
                self.assertEqual(self.slot(port, other, task, n)[0], 404)
            self.assertEqual(self.call(port, "/api/tasks", {"instruction": command, "expected": 2})[0], 400)
        with patch.object(WordPairRequest, "outputs", side_effect=AssertionError("re-rendered")), running_service(self.db) as port:
            for n, doc in enumerate((report, checklist), 1):
                self.assertEqual(self.slot(port, owner, task, n)[:2], (200, doc))
        self.inference.assert_not_called()

    def test_only_command_typography_varies_not_the_literal_field_or_request_scope(self):
        for prefix in ("word", " WORD ", "　WoRd　", "Word"):
            command = "生成两份" + prefix + ":　核对「ReviewID」"
            with self.subTest(command=command):
                self.assertEqual(WordPairRequest.parse(command, expected=2).field, "ReviewID")
                for expected in (1, 9):
                    with self.assertRaises(ValueError):
                        WordPairRequest.parse(command, expected=expected)
                with self.assertRaises(ValueError):
                    WordPairRequest.parse(command + "并发给同事", expected=2)
        self.assertIsNone(WordPairRequest.parse("解释如何生成两份word：核对「ReviewID」", expected=2))


del _Workbench

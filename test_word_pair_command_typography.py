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

    def test_numeric_two_delivers_two_sealed_documents_not_a_generic_completed_task(self):
        # The numeric count is the number of OUTPUTS, not the number of inputs.
        command = "生成 2 份 Word：核对「Batch ID」"
        docs = tuple(s.encode() for s in (
            "Batch ID：SYN-A1", "batch id：WRONG-CASE", "Batch ID：SYN-C3"))
        rid = uuid4().hex
        with running_service(self.db) as port:
            owner, other = self.thread(port), self.thread(port)
            task, manifest = self.batch(port, owner, instruction=command, rid=rid, docs=docs)
            for pos, raw in enumerate(docs):
                self.assertEqual(self.call(port, f"/api/tasks/{task}/files", {
                    "event_id": f"{rid}:{pos}", "filename": SAME_NAME, "data": b64encode(raw).decode(),
                })[0], 200)
            result = self.result(port, task)
            self.assertEqual((result["instruction"], result["result"]["files"]), (command, manifest))
            originals = []
            for slot in (1, 2):
                code, doc, _ = self.slot(port, owner, task, slot)
                self.assertEqual(code, 200, "task marked complete without the requested Word pair")
                originals.append(doc)
            report, checklist = map(read_docx, originals)
            self.assertIn("附件 1 · 同名.txt · 第 1 行 · 原文字段值：SYN-A1", report)
            self.assertIn("附件 3 · 同名.txt · 第 1 行 · 原文字段值：SYN-C3", report)
            self.assertIn("附件 2 · 同名.txt：请补齐原件中的字段。", checklist)
            self.assertNotIn("WRONG-CASE", "\n".join(report + checklist))
            self.assertEqual(self.call(port, "/api/tasks", {"expected": 3, "instruction": command})[0], 400)
        with patch.object(WordPairRequest, "outputs", side_effect=AssertionError("re-rendered")), running_service(self.db) as port:
            for slot, doc in enumerate(originals, 1):
                self.assertEqual(self.slot(port, owner, task, slot)[:2], (200, doc))
                self.assertEqual(self.slot(port, other, task, slot)[0], 404)
        self.inference.assert_not_called()

    def test_only_unambiguous_numeric_two_with_literal_field_is_a_word_pair(self):
        for prefix in ("生成2份word", "生成　２　份 Word"):
            cmd = prefix + "：核对「版本２」"
            with self.subTest(cmd=cmd):
                self.assertEqual(WordPairRequest.parse(cmd, expected=3).field, "版本２")
                for bad in (cmd + "并发送", cmd.replace("「", "“"), prefix + "：核对「」"):
                    with self.assertRaises(ValueError):
                        WordPairRequest.parse(bad, expected=3)
                with self.assertRaises(ValueError):
                    WordPairRequest.parse(cmd, expected=1)
        for count in ("1", "3", "12", "2.0", "20"):
            self.assertIsNone(WordPairRequest.parse(f"生成{count}份 Word：核对「版本２」", 3))


del _Workbench

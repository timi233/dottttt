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
        self._verify_pair('请核对“Record ID”，并生成两份 Word 文档。')

    def test_spoken_first_then_downloads_two_files_after_cold_restart(self):
        self._verify_pair('请先核对“Record ID”，然后生成两份 Word 文档。')

    def test_spoken_then_is_not_a_condition_or_a_third_action(self):
        first = '请先核对「Record ID」'
        output = '生成两份 Word 文档'
        cmd = first + '然后' + output
        self.assertEqual(WordPairRequest.parse(cmd, 2).field, 'Record ID')
        for middle in ('，然后考虑', '，如果一致然后', '，然后决定是否', '，然后不'):
            with self.subTest(middle=middle):
                self.assertIsNone(WordPairRequest.parse(first + middle + output, 2))
        for ending in ('并发送', '吗？', '和一份PDF'):
            with self.assertRaises(ValueError):
                WordPairRequest.parse(cmd + ending, 2)

    def _verify_pair(self, request):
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

    def test_document_first_comma_request_with_spaced_field_delivers_two_files(self):
        # Natural imperative, no new action or implicit field selection. Case
        # and internal spaces inside the quotes remain part of the source key.
        command = '请生成两份 Word 文档，核对 “Record ID”。'
        docs = [s.encode() for s in ("Record ID：SYN-7\nrecord id：wrong", "负责人：unrelated")]
        with running_service(self.db) as port:
            owner, other = self.thread(port), self.thread(port)
            key, manifest = self.batch(port, owner, instruction=command, docs=docs)
            for i, raw in enumerate(docs):
                self.assertEqual(self.call(port, f"/api/tasks/{key}/files", {
                    "event_id": f"{RID}:{i}", "filename": SAME_NAME, "data": b64encode(raw).decode()})[0], 200)
            result = self.result(port, key)
            self.assertEqual((result["instruction"], result["result"]["files"]), (command, manifest))
            pair = []
            for slot in (1, 2):
                code, doc, _ = self.slot(port, owner, key, slot)
                self.assertEqual(code, 200)
                pair.append(doc)
            report, review = map(read_docx, pair)
            self.assertIn(f"附件 1 · {SAME_NAME} · 第 1 行 · 原文字段值：SYN-7", report)
            self.assertIn(f"附件 2 · {SAME_NAME}：请补齐原件中的字段。", review)
            for body, source in zip((report, review), manifest):
                self.assertIn("原件 SHA-256：" + source["sha256"], body)
                self.assertNotIn("wrong", "".join(body))
            self.assertEqual(self.call(port, "/api/tasks", dict(instruction=command, expected=2))[0], 400)
        with patch.object(WordPairRequest, "outputs", side_effect=AssertionError("unexpected rerender")), running_service(self.db) as port:
            for slot, original in enumerate(pair, 1):
                self.assertEqual(self.slot(port, owner, key, slot)[:2], (200, original))
                self.assertEqual(self.slot(port, other, key, slot)[0], 404)
        self.inference.assert_not_called()

    def test_document_first_comma_requires_one_complete_literal_instruction(self):
        for sep in (",", "，", ":", "："):
            cmd = f'生成2份Word　{sep}　核对　「版本２」'
            self.assertEqual(WordPairRequest.parse(cmd, 2).field, "版本２")
            for bad in (cmd + "并转发", cmd + "？", cmd.replace("核对", "不要核对"),
                        cmd.replace("核对", "是否核对"), cmd.replace("「", "“"), cmd + "和「所有者」"):
                with self.assertRaises(ValueError):
                    WordPairRequest.parse(bad, 2)
            self.assertIsNone(WordPairRequest.parse("他说" + cmd, 2))
            with self.assertRaises(ValueError):
                WordPairRequest.parse(cmd, 1)

    def test_explicit_field_noun_keeps_full_quoted_key_and_returns_two_files(self):
        # The noun outside the quotes is grammar; the same characters inside
        # the quotes are part of the exact key. Do not select the shorter key.
        commands = ('请核对字段「字段编号」，并生成两份 Word 文档。',
                    '生成两份 Word：核对 字段 「字段编号」',
                    '请核对「字段编号」字段，并生成两份 Word 文档。',
                    '生成两份 Word：核对「字段编号」 字段',
                    '请先核对「字段编号」字段，再生成两份 Word 文档。',
                    '先核对字段「字段编号」再生成两份 Word')
        docs = [s.encode() for s in ("编号：WRONG-A\n字段编号：SYN-17", "编号：WRONG-B")]
        saved = []
        with running_service(self.db) as port:
            owner, other = self.thread(port), self.thread(port)
            for i, command in enumerate(commands, 1):
                with self.subTest(command=command):
                    rid = str(i) * 32
                    task, manifest = self.batch(port, owner, instruction=command, docs=docs, rid=rid)
                    for n, raw in enumerate(docs):
                        self.assertEqual(self.call(port, f"/api/tasks/{task}/files", {
                            "event_id": f"{rid}:{n}", "filename": SAME_NAME, "data": b64encode(raw).decode()})[0], 200)
                    receipt = self.result(port, task)
                    self.assertEqual((receipt["instruction"], receipt["result"]["files"]), (command, manifest))
                    pair = []
                    for slot in (1, 2):
                        code, body, _ = self.slot(port, owner, task, slot)
                        self.assertEqual(code, 200, "explicit two-document instruction lost its Word deliverables")
                        pair.append(body)
                    report, checklist = map(read_docx, pair)
                    self.assertIn(f"附件 1 · {SAME_NAME} · 第 2 行 · 原文字段值：SYN-17", report)
                    self.assertIn(f"附件 2 · {SAME_NAME}：请补齐原件中的字段。", checklist)
                    for body, source in zip((report, checklist), manifest):
                        self.assertIn("原件 SHA-256：" + source["sha256"], body)
                    self.assertNotIn("WRONG", "".join(report + checklist))
                    saved.append((task, pair))
        with patch.object(WordPairRequest, "outputs", side_effect=AssertionError("unexpected rerender")), running_service(self.db) as port:
            for task, pair in saved:
                for slot, original in enumerate(pair, 1):
                    self.assertEqual(self.slot(port, owner, task, slot)[:2], (200, original))
                    self.assertEqual(self.slot(port, other, task, slot)[0], 404)
        self.inference.assert_not_called()

    def test_first_then_requires_two_unconditional_complete_clauses(self):
        clause = '请先核对「字段编号」字段'
        action = '生成两份 Word 文档'
        for middle in ('，是否再', '，如果有误再', '再考虑', '，不要再', '，稍后再决定是否'):
            self.assertIsNone(WordPairRequest.parse(clause + middle + action, 2))
        for extra in ('吗？', '再发送', '和一份 PDF'):
            with self.assertRaises(ValueError):
                WordPairRequest.parse(clause + '，再' + action + extra, 2)
        self.assertIsNone(WordPairRequest.parse('她说' + clause + '，再' + action, 2))

    def test_noun_does_not_allow_unquoted_extra_or_negated_field(self):
        cmd = "生成两份 Word：核对字段「字段编号」"
        for invalid in (cmd.replace("「字段编号」", "字段编号"), cmd + "和「状态」", cmd + "并发送",
                        cmd.replace("核对字段", "不要核对字段"), cmd.replace("字段「", "字段字段「"),
                        cmd + "字段", cmd.replace("核对字段", "核对") + "字段字段",
                        cmd.replace("核对字段", "核对") + "字段和「状态」"):
            with self.assertRaises(ValueError):
                WordPairRequest.parse(invalid, 2)
        self.assertIsNone(WordPairRequest.parse("他说" + cmd, 2))
        with self.assertRaises(ValueError):
            WordPairRequest.parse(cmd, 1)

    def test_spoken_conjunction_returns_original_word_pair_without_comma(self):
        # Voice entry commonly leaves out punctuation; an explicit conjunction
        # still separates the two clauses, without accepting a bare juxtaposition.
        command = "请核对字段「批次 ID」并生成两份 Word 文档"
        docs = [s.encode() for s in ("批次 ID：J-73", "批次ID：WRONG")]
        with running_service(self.db) as port:
            owner = self.thread(port)
            task, manifest = self.batch(port, owner, instruction=command, docs=docs)
            for i, raw in enumerate(docs):
                self.assertEqual(self.call(port, f"/api/tasks/{task}/files", {
                    "event_id": f"{RID}:{i}", "filename": SAME_NAME, "data": b64encode(raw).decode()})[0], 200)
            result = self.result(port, task)
            self.assertEqual((result["instruction"], result["result"]["files"]), (command, manifest))
            pair = []
            for slot in (1, 2):
                code, doc, _ = self.slot(port, owner, task, slot)
                self.assertEqual(code, 200, "a completed field-check request did not deliver the two Word files")
                pair.append(doc)
            report, review = map(read_docx, pair)
            self.assertIn(f"附件 1 · {SAME_NAME} · 第 1 行 · 原文字段值：J-73", report)
            self.assertIn(f"附件 2 · {SAME_NAME}：请补齐原件中的字段。", review)
            for doc, original in zip((report, review), manifest):
                self.assertIn("原件 SHA-256：" + original["sha256"], doc)
            self.assertNotIn("WRONG", "".join(report + review))
        with patch.object(WordPairRequest, "outputs", side_effect=AssertionError("unexpected rerender")), running_service(self.db) as port:
            for slot, original in enumerate(pair, 1):
                self.assertEqual(self.slot(port, owner, task, slot)[:2], (200, original))
        self.inference.assert_not_called()

    def test_unpunctuated_request_still_needs_explicit_conjunction_and_complete_action(self):
        for connector in ("并", "　并　"):
            text = f"核对「批次 ID」{connector}生成2份Word"
            self.assertEqual(WordPairRequest.parse(text, 3).field, "批次 ID")
            for bad in (text + "并转发", text + "吗？", text + "和一份PDF"):
                with self.assertRaises(ValueError):
                    WordPairRequest.parse(bad, 3)
        for connector in ("", "是否", "并不", "后可选择"):
            self.assertIsNone(WordPairRequest.parse(f"核对「批次 ID」{connector}生成2份Word", 3))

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

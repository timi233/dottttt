"""A detached Word review checklist must tell an empty field from an overlong row."""
from base64 import b64encode
from unittest import TestCase
from unittest.mock import patch

from docx_evidence import read_docx
from literal_fields import blank_field_original
from record_word_pair import WordPairRequest
from test_task_alerts import running_service
from test_word_pair_workbench import RID, SAME_NAME, WordPairWorkbench as _Workbench


class WordReviewReasons(TestCase):
    setUp, call, thread = _Workbench.setUp, _Workbench.call, _Workbench.thread
    scope, batch, slot, result = staticmethod(_Workbench.scope), _Workbench.batch, _Workbench.slot, _Workbench.result

    def test_typeset_blank_diagnostic_requires_supported_text_without_other_content(self):
        for space in ("\u00a0", "\u1680", "\u2002", "\u2007", "\u202f", "\u205f", "\u3000"):
            with self.subTest(space=space):
                original = ("\ufeff \r\n" + space + "\t").encode()
                self.assertTrue(blank_field_original("a.MD", original))
                self.assertFalse(blank_field_original("a.pdf", original))
        for tail in (b"x", b"\xff", b"\x0b", "\u2028".encode(), "\u200b".encode(), "\ufeff".encode()):
            with self.subTest(tail=tail):
                self.assertFalse(blank_field_original("a.txt", "\u3000".encode() + tail))

    def test_typeset_blank_source_and_blank_field_get_distinct_review_actions(self):
        value = "\u3000Équipe 東京\u00a0"
        docs = [source.encode() for source in (
            "\ufeff\u3000\t\r\n\u00a0\u202f", "编号：甲\r\n负责人：\u3000\u00a0\u202f",
            "负责人：" + value, "负责人：\u3000待确认\u00a0", "备注：非空",
            "负责人：\u200b",
        )]
        with running_service(self.db) as port:
            owner, other = self.thread(port), self.thread(port)
            key, files = self.batch(port, owner, docs=docs)
            for i, raw in enumerate(docs):
                self.assertEqual(self.call(port, f"/api/tasks/{key}/files", {
                    "event_id": f"{RID}:{i}", "filename": SAME_NAME, "data": b64encode(raw).decode(),
                })[0], 200)
            self.assertEqual(self.result(port, key)["result"]["files"], files)
            saved = []
            for slot in (1, 2):
                code, payload, _ = self.slot(port, owner, key, slot)
                self.assertEqual(code, 200)
                self.assertEqual(self.slot(port, other, key, slot)[0], 404)
                saved.append(payload)
            report, review = map(read_docx, saved)
            self.assertIn(f"附件 3 · {SAME_NAME} · 第 1 行 · 原文字段值：{value}", report)
            for i, action in ((1, "请补交有正文的原件。"), (2, "第 2 行的字段值为空"),
                              (4, "第 1 行仍是占位内容"), (5, "请补齐原件中的字段。"),
                              (6, "请提供普通正文 UTF-8")):
                with self.subTest(attachment=i):
                    entry = next(p for p in review if p.startswith(f"附件 {i} · "))
                    self.assertIn(action, entry)
                    self.assertEqual(review[review.index(entry)+1], "原件 SHA-256：" + files[i-1]["sha256"])
                    self.assertIn(f"附件 {i} · {SAME_NAME}：无法确认可引用的值。", report)
            self.assertNotIn(value, "".join(review))
        with patch.object(WordPairRequest, "outputs", side_effect=AssertionError("unexpected rerender")), running_service(self.db) as port:
            for slot, original in enumerate(saved, 1):
                self.assertEqual(self.slot(port, owner, key, slot)[:2], (200, original))
        self.inference.assert_not_called()

    def test_exported_spreadsheet_errors_with_layout_spaces_never_become_verified_values(self):
        # Spreadsheet/plain-text exports can put non-ASCII layout spaces
        # around Excel's whole error token. Values containing that token
        # as only part of a real ID keep their literal spelling, including
        # layout spaces. Same-name originals must remain independent.
        errors = ("\u00a0#REF!\u00a0", "\u3000#DIV/0!\u202f", "\u3000#SPILL!\u202f", "#CALC!")
        real = "\u3000#REF!-2027\u00a0"
        values = (*errors, real, "#calc!", "【待确认】")
        docs = tuple(("备注：同一批原件\r\n负责人：" + v).encode() for v in values)
        with running_service(self.db) as port:
            owner, other = self.thread(port), self.thread(port)
            key, files = self.batch(port, owner, docs=docs)
            for i, raw in enumerate(docs):
                self.assertEqual(self.call(port, f"/api/tasks/{key}/files", {
                    "event_id": f"{RID}:{i}", "filename": SAME_NAME, "data": b64encode(raw).decode(),
                })[0], 200)
            self.assertEqual(self.result(port, key)["result"]["files"], files)
            saved = []
            for slot in (1, 2):
                code, body, _ = self.slot(port, owner, key, slot)
                self.assertEqual(code, 200)
                saved.append(body)
                self.assertEqual(self.slot(port, other, key, slot)[0], 404)
            report, review = map(read_docx, saved)
            for i, error in enumerate(errors, 1):
                self.assertNotIn(error, "".join(report + review), "a spreadsheet error was published as a verified value")
                self.assertIn(f"附件 {i} · {SAME_NAME}：无法确认可引用的值。", report)
                action = next(p for p in review if p.startswith(f"附件 {i} · "))
                self.assertIn("第 2 行是电子表格错误标记", action)
                self.assertIn("请核对源表", action)
                self.assertNotIn("占位", action)
                self.assertEqual(review[review.index(action)+1], "原件 SHA-256：" + files[i-1]["sha256"])
            for i, literal in ((5, real), (6, "#calc!")):
                self.assertIn(f"附件 {i} · {SAME_NAME} · 第 2 行 · 原文字段值：{literal}", report)
                self.assertFalse(any(p.startswith(f"附件 {i} · ") for p in review))
            placeholder = next(p for p in review if p.startswith("附件 7 · "))
            self.assertIn("第 2 行仍是占位内容", placeholder)
            self.assertNotIn("源表", placeholder)
            self.assertNotIn("【待确认】", "".join(review + report))
        with patch.object(WordPairRequest, "outputs", side_effect=AssertionError("unexpected rerender")), running_service(self.db) as port:
            for slot, original in enumerate(saved, 1):
                self.assertEqual(self.slot(port, owner, key, slot)[:2], (200, original))
        self.inference.assert_not_called()

    def test_pending_export_is_not_a_value_but_similar_record_id_stays_literal(self):
        self._check_export_errors(("\u202f#GETTING_DATA\u00a0",), ("#GETTING_DATA-17", "#getting_data"))

    def test_linked_data_errors_not_verified_as_ids(self):
        self._check_export_errors(("\u3000#CONNECT!\u00a0", "#BLOCKED!"), ("#CONNECT!-17", "#blocked!"))

    def _check_export_errors(self, errors, valid):
        command = "请先核对「Record ID」字段，再生成两份 Word 文档。"
        docs = [("record ID：WRONG\r\nRecord ID：" + error).encode() for error in errors]
        docs += [("Record ID：" + literal).encode() for literal in valid]
        with running_service(self.db) as port:
            owner, other = self.thread(port), self.thread(port)
            task, originals = self.batch(port, owner, instruction=command, docs=docs)
            for i, raw in enumerate(docs):
                self.assertEqual(self.call(port, f"/api/tasks/{task}/files", {
                    "event_id": f"{RID}:{i}", "filename": SAME_NAME, "data": b64encode(raw).decode()})[0], 200)
            result = self.result(port, task)
            self.assertEqual((result["instruction"], result["result"]["files"]), (command, originals))
            saved = []
            for slot in (1, 2):
                code, body, _ = self.slot(port, owner, task, slot)
                self.assertEqual(code, 200)
                saved.append(body)
            report, review = map(read_docx, saved)
            self.assertNotIn("WRONG", "".join(report + review))
            for i, error in enumerate(errors, 1):
                self.assertNotIn(error, "".join(report + review),
                                 "spreadsheet error published as a verified ID")
                item = next(p for p in review if p.startswith(f"附件 {i} · "))
                self.assertIn("第 2 行是电子表格错误标记", item)
                self.assertEqual(review[review.index(item) + 1], "原件 SHA-256：" + originals[i-1]["sha256"])
                self.assertIn(f"附件 {i} · {SAME_NAME}：无法确认可引用的值。", report)
            for i, value in enumerate(valid, len(errors) + 1):
                item = f"附件 {i} · {SAME_NAME} · 第 1 行 · 原文字段值：{value}"
                self.assertEqual(report[report.index(item) + 1], "原件 SHA-256：" + originals[i-1]["sha256"])
                self.assertFalse(any(p.startswith(f"附件 {i} · ") for p in review))
        with patch.object(WordPairRequest, "outputs", side_effect=AssertionError("unexpected rerender")), running_service(self.db) as port:
            for slot, original in enumerate(saved, 1):
                self.assertEqual(self.slot(port, owner, task, slot)[:2], (200, original))
                self.assertEqual(self.slot(port, other, task, slot)[0], 404)
        self.inference.assert_not_called()

    def test_download_distinguishes_empty_placeholder_and_oversize_and_survives_restart(self):
        prefix = "负责人："
        limit = 2048
        # Exactly 2048 UTF-8 bytes remains fully quotable; one more byte must
        # not cause an instruction to fill in an already overlong original.
        at_limit = "q" * (limit - len(prefix.encode()))
        over = "z" + at_limit
        docs = [text.encode() for text in (
            prefix + " \t ", "备注：x\r\n" + prefix + "【待确认】",
            prefix + over, prefix + "合成甲\n" + prefix + "合成乙\n" + prefix + over,
            prefix + at_limit,
        )]
        with running_service(self.db) as port:
            owner = self.thread(port)
            key, manifest = self.batch(port, owner, docs=docs)
            for i, raw in enumerate(docs):
                self.assertEqual(self.call(port, f"/api/tasks/{key}/files", {
                    "event_id": f"{RID}:{i}", "filename": SAME_NAME, "data": b64encode(raw).decode(),
                })[0], 200)
            self.assertEqual(self.result(port, key)["result"]["files"], manifest)
            saved = []
            for slot in (1, 2):
                status, doc, _ = self.slot(port, owner, key, slot)
                self.assertEqual(status, 200)
                saved.append(doc)
            report, review = map(read_docx, saved)
            self.assertTrue(any("原文字段值：" + at_limit in p for p in report))
            for i, message in enumerate(("第 1 行的字段值为空", "第 2 行仍是占位内容",
                                         "第 1 行超过单行核对上限", "第 3 行超过单行核对上限"), 1):
                paragraph = next(p for p in review if p.startswith(f"附件 {i} · {SAME_NAME}："))
                self.assertIn(message, paragraph)
                self.assertEqual(review[review.index(paragraph)+1], "原件 SHA-256：" + manifest[i-1]["sha256"])
                self.assertNotIn("需要补全", paragraph)
                if i == 4:
                    self.assertIn("冲突位于第 1 行和第 2 行", paragraph)
            for withheld in (over, "【待确认】", "合成甲", "合成乙"):
                self.assertNotIn(withheld, "".join(report + review))
        with patch.object(WordPairRequest, "outputs", side_effect=AssertionError("unexpected rerender")), running_service(self.db) as port:
            for i, doc in enumerate(saved, 1):
                self.assertEqual(self.slot(port, owner, key, i)[:2], (200, doc))
        self.inference.assert_not_called()


del _Workbench

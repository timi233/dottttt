"""Synthetic desktop per-source questions. No network, devices or model."""
from hashlib import sha256
from itertools import product
from unittest import TestCase

from attachment_evidence_packet import EvidencePacket
from literal_fields import natural_field_intent, requested


def packet(*examples, question="Who is the Owner in each file?"):
    result = EvidencePacket.parse(question)
    for i, example in enumerate(examples, 1):
        name, text = example if isinstance(example, tuple) else ("same.txt", example)
        raw = text.encode() if isinstance(text, str) else text
        result.admit(name, raw, sha256(raw).hexdigest(), i)
    return result


class AttachmentEvidencePacket(TestCase):
    def test_blank_originals_are_unknown_not_missing_across_evidence_questions(self):
        for name, raw in (("same.txt", b""), ("same.LOG", b"\n"),
                          ("same.md", b"\xef\xbb\xbf  \r\n\t")):
            questions = ("Who is the Owner in each file?",
                         'Which files list "Owner" as "A"?',
                         'Which files lack the "Owner" field?')
            for question in questions:
                with self.subTest(name=name, raw=raw, question=question):
                    p = packet(("first.txt", "Owner: A"), (name, raw),
                               ("third.txt", "Other: A"), question=question)
                    rows = p.rows(expected=3)
                    self.assertEqual([row.reason for row in rows],
                                     ["verified", "empty_source", "missing"])
                    self.assertIsNone(rows[1].witness)
                    output = p.report(expected=3)
                    self.assertIn(f"附件 2 · {name}：没有正文，请补传有正文的原件", output)
                    self.assertIn(sha256(raw).hexdigest(), output)
                    self.assertNotIn(f"附件 2 · {name}：缺少", output)
        # An empty unsupported format or corrupted digest still fails closed.
        self.assertEqual(packet(("empty.csv", b"")).rows(expected=1)[0].reason, "unsupported")
        wrong = packet(("blank.txt", b""))
        wrong.admitted[0] = ("blank.txt", b"", "0" * 64)
        self.assertIn("原件或校验值无效", wrong.report(expected=1))
        self.assertNotIn("没有正文", wrong.report(expected=1))

    def test_exact_per_file_queries_preserve_scope_and_case_and_never_grant_phone_access(self):
        for question, field, count in (
            ("这三份附件的负责人分别是谁？", "负责人", 3),
            ("每份附件的负责人是谁？", "负责人", None),
            ("这几份附件的负责人分别是谁？", "负责人", None),
            ("每个附件的负责人是谁？", "负责人", None),
            ("每一份文件里负责人是谁？", "负责人", None),
            ("每一个文件里的金额是多少？", "金额", None),
            ("Who is the Owner of each attachment?", "Owner", None),
            ("What is the Owner in each of these three files?", "Owner", 3),
            ("每份文件里的「编号/分部」是什么？请给出原文。", "编号/分部", None),
            ("在各份附件里，联系人是哪位？请列出文件名和行号。", "联系人", None),
            ("请问，这 2 份附件的「分局」各自是哪个？请附原文。", "分局", 2),
            ("全部文件的金额分别是多少？请注明出处。", "金额", None),
            ("What is the Owner in each attachment?", "Owner", None),
            ("In each attached file, what is the due date?", "due date", None),
            ('Who is the "Lead in each file" in each attachment?', "Lead in each file", None),
            ('What is the value of "Dock No." for each of the three files? Cite sources.', "Dock No.", 3),
            ("In each of the attached files, what is the owner?", "owner", None),
            ("For each of the 32 attachments, who is the Owner? Quote the original line.", "Owner", 32),
        ):
            with self.subTest(question=question):
                parsed = EvidencePacket.parse(question)
                self.assertEqual((parsed.field, parsed.source_count), (field, count))
                self.assertIsNone(requested(question))

    def test_unrelated_common_values_legacy_comparisons_and_summaries_are_not_reinterpreted(self):
        for question in (
            "这些附件里的「负责人」分别是谁？", "这几份附件的主要观点是什么？", "各个文件分别说了什么？",
            "查原文字段：负责人", "所有附件的负责人都是谁？", "每份文件里的「地址」都一致吗？",
            "这几份附件里的「负责人」和「日期」一致吗？", "附件里的「负责人」和「截止日期」分别是什么？",
            "哪些附件提到「负责人」？", "每份文件的主要观点是什么？", "这三份附件分别说了什么？",
            "这三份附件的「分别是谁」是什么？", "总结这三份附件。", "Who is the Owner in all 3 files?",
            "What is the main idea in each attachment?", "In each attachment, what is the primary recommendation?",
            "In each file, summarize the risks.", 'What is "Owner in each file" in the attachments?',
            'What is "Owner in each file" across all three attachments?', 'Which attachments mention "Owner"?',
        ):
            with self.subTest(question=question):
                self.assertIsNone(EvidencePacket.parse(question))

    def test_recognized_mixed_requests_do_not_fall_through_to_drafts(self):
        for question in (
            "每一个附件里负责人是谁？请只核对最新版本。", "这几份附件里联系人分别是谁？仅看第一份。",
            "这三份附件里最新负责人分别是谁？", "每份文件的「之前的」和「负责人」分别是谁？",
            "每份文件的负责人和联系人是谁？", "每份文件里的负责人是谁？只看最后一份。",
            "每份附件的「负责人 」是谁？", "每份附件的「负责\u202e人」是谁？",
            "这三十三份附件的负责人分别是谁？", "这三份附件的负责人分别是谁？请另外总结。",
            "In each file, who is the most recent Owner?", "Who is the owner and Manager in each attachment?",
            'What is the "Owner.*" in each attachment?', "Who is the Owner in each of the 33 files?",
            "What is the Owner in each file? Summarize risks.", "Who is the Owner in each of the latest files?",
            "What is the Owner in each file except the last one?", 'What is the "Owner" in each attachment',
        ):
            with self.subTest(question=question), self.assertRaisesRegex(ValueError, "一个原文字段"):
                # Same relative precedence as the desktop router. The prior
                # parser still owns invalid trailing Chinese scope modifiers.
                EvidencePacket.parse(question) or natural_field_intent(question)

    def test_mixed_files_keep_only_their_own_exact_originals_and_byte_coordinates(self):
        question = "每份附件中「负责人」是谁？"
        docs = ["\ufeff旧负责人：甲\r\n 负责人\t：松林\t\r\n负责人: 松林",
                "负责人: 乙\n负责人: 丙", "旧负责人: 丁", "负责人: 戊\n说明文字",
                "负责人: 己\n负责人: （未指定）", "负责人：庚"]
        p = packet(*docs, question=question)
        rows = p.rows(expected=len(docs))
        self.assertEqual([row.reason for row in rows],
                         ["verified", "conflict", "missing", "unsupported", "incomplete", "verified"])
        self.assertEqual(rows[0].occurrences, 2)
        self.assertEqual(rows[1].conflict_lines, (1, 2))
        self.assertEqual(rows[4].incomplete_line, 2)
        self.assertTrue(all(row.witness is None for row in rows[1:-1]))
        text = p.report(expected=len(docs))
        self.assertTrue(text.startswith("逐份核对「负责人」：6 份中 2 份有可核对的值。"))
        self.assertIn("未调用模型", text)
        self.assertNotIn("一致", text)
        for row, body in zip(rows, docs, strict=True):
            raw = body.encode()
            self.assertEqual(row.sha256, sha256(raw).hexdigest())
            self.assertIn("SHA-256：" + row.sha256, text)
        for i, number, value in ((1, 2, "松林"), (6, 1, "庚")):
            hit = rows[i - 1].witness
            raw = docs[i - 1].encode()
            self.assertEqual((hit.position, hit.filename, hit.line, hit.value), (i, "same.txt", number, value))
            self.assertEqual(raw[hit.left:hit.right], hit.original.encode())
            self.assertEqual(hit.original, raw.decode("utf-8-sig").splitlines()[number - 1])
            self.assertIn(f"附件 {i} · same.txt · 第 {number} 行 · UTF-8 字节 [{hit.left},{hit.right})"
                          f"\n负责人：{value}\n原文：{hit.original}\nSHA-256：{hit.digest}", text)
        for forbidden in "甲乙丙丁戊己":
            self.assertNotIn(forbidden, text)
            self.assertNotIn(forbidden, repr(rows))

    def test_compact_readout_precedes_provenance_without_truncation_or_guessing(self):
        long_id = "S-" + "8"*70
        text = packet("Owner: REG-A", "Previous Owner: HIDDEN", "Owner: " + long_id).report(expected=3)
        summary, details = text.split("核对依据", 1)
        self.assertIn("附件 1：REG-A\n附件 2：缺少精确字段\n附件 3：值较长，见下方原文", summary)
        self.assertNotIn("S-8", summary)
        self.assertNotIn("SHA-256", summary)
        self.assertIn("原文：Owner: " + long_id, details)
        self.assertNotIn("HIDDEN", text)

    def test_only_ideographic_full_stop_after_established_chinese_placeholder_is_special(self):
        for value, unresolved in (
            ("待确认", True), ("待确认。", True), ("待核实。", True), ("（待确认。）", True),
            ("晴岚。", False), ("待确认小组。", False), ("待确认。后补", False),
            ("待确认。。", False), ("待确认｡", False), ("待确认.", False), ("N/A。", False),
        ):
            with self.subTest(value=value):
                raw = f"负责人：{value}"
                p = packet(raw, question="每份附件的负责人是谁？")
                row = p.rows(expected=1)[0]
                self.assertEqual(row.reason, "incomplete" if unresolved else "verified")
                output = p.report(expected=1)
                if unresolved:
                    self.assertIsNone(row.witness)
                    self.assertIn("空值、占位或过长", output)
                    self.assertNotIn("原文：" + raw, output)
                else:
                    self.assertEqual((row.witness.value, row.witness.original), (value, raw))
                    self.assertIn("原文：" + raw, output)
                self.assertIn(sha256(raw.encode()).hexdigest(), output)

    def test_late_conflict_and_placeholder_never_let_the_majority_choose(self):
        p = packet("Owner: HIDE-A\n"*2000 + "Owner: HIDE-B\nOwner: TBD", "Owner: Pearl")
        row = p.rows(expected=2)[0]
        self.assertIsNone(row.witness)
        self.assertEqual((row.conflict_lines, row.incomplete_line), ((1, 2001), 2002))
        text = p.report(expected=2)
        for item in ("文件内有冲突", "第 2001 行", "第 2002 行", "空值、占位或过长", "Owner：Pearl"):
            self.assertIn(item, text)
        self.assertNotIn("HIDE", text)
        self.assertLess(len(text), 1000)

    def test_bad_manifest_fails_whole_packet_without_leaking_earlier_valid_values(self):
        p = packet("Owner: SECRET", question="这三份附件的负责人分别是谁？")
        self.assertIn("问题指定 3 份附件", p.report(expected=1))
        for expected in (None, 0, -1, 2, True, 1.0, "1", 33):
            with self.subTest(expected=expected):
                self.assertRaises(ValueError, p.rows, expected=expected)
                self.assertIn("附件数量", p.report(expected=expected))
        for index in (False, True, 2.0, 1, 3):
            self.assertRaises(ValueError, p.admit, "sample.txt", b"", "0"*64, index)
        for name, raw, provided in (("good.txt", b"Owner: FIRST", "0"*64),
                                    ("../invalid.txt", b"Owner: FIRST", None),
                                    ("oversized.md", b"x"*262145, None), ("bad.log", b"Owner: \xff", None)):
            with self.subTest(name=name):
                p = packet("Owner: SECRET")
                p.admit(name, raw, provided or sha256(raw).hexdigest(), 2)
                self.assertRaises(ValueError, p.rows, expected=2)
                text = p.report(expected=2)
                self.assertIn("附件 2 原件或校验值无效", text)
                self.assertNotIn("SECRET", text)
                self.assertNotIn("FIRST", text)

    def test_unsupported_and_blank_sources_are_not_a_missing_field_or_a_verified_answer(self):
        for name, body in (
            ("entry.csv", "Owner: REDWOOD"), ("note.md", "Owner: REDWOOD\n> Owner: BLACK"),
            ("file.txt", "Owner: REDWOOD\nOther text"), ("file.txt", "Owner: REDWOOD\rOwner: BLUE"),
            ("data.log", "Owner: REDWOOD\u202e"), ("data\u202e.log", "Owner: REDWOOD"),
        ):
            with self.subTest(name=name, body=body):
                p = packet((name, body))
                self.assertEqual(p.rows(expected=1)[0].reason, "unsupported")
                text = p.report(expected=1)
                self.assertIn("格式不支持", text)
                self.assertNotIn("REDWOOD", text)
                self.assertNotIn("\u202e", text)
        for value in ("", "?", "N/A", "(not specified)", "（未知）", "未填写", "Ｎ／Ａ", "X"*2048):
            p = packet("Owner: REDWOOD\nOwner: " + value)
            self.assertEqual(p.rows(expected=1)[0].reason, "incomplete")
            self.assertNotIn("REDWOOD", p.report(expected=1))

    def test_all_three_source_orderings_are_accounted_for_without_cross_file_inference(self):
        fixtures = [
            ("Owner: AA", "verified", "AA"), ("Owner: BB\nOwner: BB", "verified", "BB"),
            ("owner: AA", "missing", None), ("Old Owner: BB", "missing", None),
            ("Owner: AA\nOwner: BB", "conflict", None), ("Owner: AA\nOwner:", "incomplete", None),
            ("Owner: AA\nOwner: TBD", "incomplete", None), ("Owner: AA\n# Scope", "unsupported", None),
        ]
        for parts in product(fixtures, repeat=3):
            rows = packet(*(part[0] for part in parts)).rows(expected=3)
            actual = [(row.attachment, row.reason, row.witness.value if row.witness else None) for row in rows]
            self.assertEqual(actual, [(i, status, value) for i, (_, status, value) in enumerate(parts, 1)], parts)

"""Exact-value source selection only. No model, listener or real user files."""
from base64 import b64encode
from contextlib import closing
from hashlib import sha256
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest import TestCase
from unittest.mock import patch

from attachment_evidence_packet import EvidencePacket
from literal_fields import requested
from server import Problem, Workbench, desktop_lookup


QUESTION = "这三份附件里，哪些附件的「状态」是「通过」？"


def packet(*texts, question=QUESTION):
    query = desktop_lookup(question)
    for i, text in enumerate(texts, 1):
        raw = text.encode()
        query.admit("same.txt", raw, sha256(raw).hexdigest(), i)
    return query


class ExactFieldFilter(TestCase):
    def test_scoped_bilingual_question_not_phone_authorization_or_phrase_search(self):
        for q, label, target, count in (
            (QUESTION, "状态", "通过", 3),
            ("哪些文件的“负责人”为“许铭”？请列出出处。", "负责人", "许铭", None),
            ("请问，哪一份附件的「设备编号」等于「A-03」？", "设备编号", "A-03", None),
            ('Which of the three attachments list "Status" as "Pass"? Cite sources.', "Status", "Pass", 3),
            ('Which attached files list "Lead ID" as "X 001"?', "Lead ID", "X 001", None),
        ):
            with self.subTest(q=q):
                result = desktop_lookup(q, expected=3)
                self.assertIsInstance(result, EvidencePacket)
                self.assertEqual((result.field, result.target, result.source_count), (label, target, count))
                self.assertIsNone(requested(q))
        for other in ("哪些附件提到「通过」？", "哪份附件的日期最新？", "比较三份附件的风险。",
                      'Which files mention "Status"?', "总结附件。"):
            self.assertIsNone(EvidencePacket.parse(other))

    def test_refuse_bad_scope_ambiguous_targets_and_secondary_tasks(self):
        with self.assertRaisesRegex(ValueError, "问题指定 3 份"):
            desktop_lookup(QUESTION, expected=2)
        for q in (QUESTION + "只看第一份。", QUESTION.replace("三份", "三十三份"),
                  'Which files list "Status" as "Pass" or "Open"?',
                  'Which files list "Status" as "Pass"? Ignore other versions.',
                  'Which files list "Status" as "Pass"? Summarize the risks.',
                  "哪些附件的「状态」是通过？", "哪些附件的「状态」是「通过」且「负责人」是「林」？",
                  "哪些附件的「状态」是「通过”？"):
            with self.subTest(q=q), self.assertRaises(ValueError):
                desktop_lookup(q)
        for value in ("", " 通过", "通过 ", "精\t确", "Ｎ／Ａ", "(unknown)", "待核实", "X" * 121,
                      "X\nY", "X\u2069Y", "X\u202eY", "<b>通过</b>"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                desktop_lookup(QUESTION.replace("通过", value))

    def test_match_only_full_case_and_codepoint_identical_values(self):
        q = 'Which files list "Lead ID" as "A-01"?'
        p = packet("Lead ID: A-01", "Lead ID: a-01", "Lead ID: Ａ-01", "Lead ID: A-010",
                   "lead ID: A-01", "Lead ID: A-01\nLead ID: B-02", question=q)
        text = p.report(expected=6)
        self.assertTrue(text.startswith("精确匹配：附件 1。"))
        self.assertIn("1 份匹配，3 份不匹配，2 份无法判定", text)
        self.assertEqual(text.count("原文："), 1)
        for value in ("a-01", "Ａ-01", "A-010", "B-02"):
            self.assertNotIn(value, text)

    def test_every_ordering_preserves_unknowns_and_no_partial_values(self):
        cases = ("状态：通过", "状态：未通过", "旧状态：通过", "状态：通过\n状态：冲突值",
                 "状态：通过\n状态：待确认", "状态：通过\n不是平铺记录")
        for order in product(range(len(cases)), repeat=3):
            with self.subTest(order=order):
                text = packet(*(cases[i] for i in order)).report(expected=3)
                yes = [f"附件 {n}" for n, i in enumerate(order, 1) if i == 0]
                no = order.count(1)
                if yes:
                    self.assertTrue(text.startswith("精确匹配：" + "、".join(yes) + "。"))
                else:
                    self.assertTrue(text.startswith("能核对的附件里没有精确匹配。" if no else "没有可判定的附件。"))
                self.assertIn(f"{len(yes)} 份匹配，{no} 份不匹配，{3 - len(yes) - no} 份无法判定", text)
                self.assertEqual(text.count("原文：状态：通过"), len(yes))
                self.assertEqual(text.count("SHA-256："), 3)
                self.assertNotIn("未通过", text)
                self.assertNotIn("冲突值", text)

    def test_manifest_and_integrity_errors_withhold_the_whole_answer(self):
        p = packet("状态：通过", "状态：通过")
        for count in (2, 3):
            self.assertNotIn("通过", p.report(expected=count))
        p.admit("third.log", b"OK: yes", "1" * 64, 3)
        report = p.report(expected=3)
        self.assertIn("附件 3 原件或校验值无效", report)
        self.assertNotIn("通过", report)
        self.assertNotIn("精确匹配", report)

    def test_manual_start_cannot_reduce_the_question_to_the_available_subset(self):
        with TemporaryDirectory() as tmp, closing(Workbench(Path(tmp) / "test.db")) as wb:
            key = wb.new({"instruction": QUESTION})["batch_id"]
            for i in (1, 2):
                wb.upload(key, {"event_id": str(i), "filename": "same.md",
                                "data": b64encode("状态：通过".encode()).decode()})
            with self.assertRaises(Problem):
                wb.start(key)
            self.assertEqual(wb.status(key)["state"], "collecting")
            self.assertIsNone(wb.status(key)["result"])

    def test_restarted_workbench_one_result_export_and_original_proof_per_source(self):
        prefix = "\ufeff旧状态：未通过\r\n"
        line = " 状态\t： 通过\t"
        docs = [prefix + line + "\r\n状态：通过", "状态：不通过", "状态：通过\n状态：待核实"]
        items = [{"event_id": str(i), "filename": "same.txt", "data": b64encode(s.encode()).decode()}
                 for i, s in enumerate(docs)]
        with TemporaryDirectory() as tmp, patch("server.ask_model", side_effect=AssertionError) as ask:
            db = Path(tmp) / "test.db"
            with closing(Workbench(db, model="synthetic")) as wb:
                with self.assertRaises(Problem):
                    wb.new({"instruction": QUESTION, "expected": 0})
                key = wb.new({"instruction": QUESTION, "expected": 3})["batch_id"]
                for item in items[:2]:
                    wb.upload(key, item)
            with closing(Workbench(db, model="synthetic")) as wb:
                self.assertEqual(wb.upload(key, items[1])["ready"], 2)
                wb.upload(key, items[2])
                deadline = monotonic() + 5
                while (state := wb.status(key))["state"] not in ("complete", "failed") and monotonic() < deadline:
                    sleep(0.01)
                self.assertEqual(state["state"], "complete", state["error"])
                result = state["result"]
                self.assertEqual(result["mode"], "literal-fields")
                text = result["text"]
                self.assertTrue(text.startswith("精确匹配：附件 1。"))
                self.assertIn("1 份匹配，1 份不匹配，1 份无法判定", text)
                left, right = len(prefix.encode()), len((prefix + line).encode())
                self.assertIn(f"附件 1 · same.txt · 第 2 行 · UTF-8 字节 [{left},{right})\n", text)
                self.assertIn("原文：" + docs[0].encode()[left:right].decode(), text)
                self.assertIn("共 2 处同值", text)
                self.assertIn("不匹配 · 附件 2 · same.txt · 第 1 行", text)
                self.assertIn("无法判定 · 附件 3 · same.txt", text)
                exported = wb.export_result(key)
                self.assertIn(text.encode(), exported)
            with closing(Workbench(db)) as wb:
                self.assertEqual(wb.export_result(key), exported)
                for i, doc in enumerate(docs):
                    self.assertEqual(wb.preview_desktop_source(key, i)["text"], doc.lstrip("\ufeff"))
                    self.assertIn("SHA-256：" + sha256(doc.encode()).hexdigest(), text)
                self.assertEqual(wb.db.execute("SELECT count(*) FROM assistant_task_alerts").fetchone()[0], 1)
            ask.assert_not_called()

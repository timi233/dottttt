"""Synthetic flat-record chronology. No external model, storage or network."""
from hashlib import sha256
from itertools import product
from unittest import TestCase

from attachment_chronology import Chronology
from literal_fields import requested


def batch(*sources, question="按日期排序"):
    lookup = Chronology.parse(question)
    for i, source in enumerate(sources, 1):
        name, body = source if isinstance(source, tuple) else ("same.txt", source)
        raw = body.encode() if isinstance(body, str) else body
        lookup.admit(name, raw, sha256(raw).hexdigest(), i)
    return lookup


DATE = "Date: 2026-12-15"
VERSION = "Version: v10.1"


class TestAttachmentChronology(TestCase):
    def assertWithheld(self, text, *reasons):
        self.assertTrue(text.startswith("未排序"), text)
        for reason in (*reasons, "未调用模型"):
            self.assertIn(reason, text)
        for snippet in ("日期顺序", "版本顺序", "最晚日期", "最高版本", "原文：", "并列"):
            self.assertNotIn(snippet, text)

    def test_full_questions_with_and_without_explicit_counts(self):
        for query, kind, scope in (
            ("按日期排序", "date", None), ("按日期排列这些附件", "date", None),
            ("\t按日期排序\r\n", "date", None), ("\u3000Order three files by version\t", "version", 3),
            ("把这三份附件按日期排序。", "date", 3), ("请按日期排序这 32 个文件", "date", 32),
            ("哪份附件的日期最晚？", "date", None), ("哪份附件的日期最新？", "date", None),
            ("请问，这两份文件中，哪个文件的日期最新？", "date", 2),
            ("按版本号排序", "version", None), ("请比较这三份附件的版本号", "version", 3),
            ("哪份附件的版本号最高？", "version", None), ("哪个文件版本号最高？", "version", None),
            ("将这三十二份附件按版本排列", "version", 32),
            ("Sort attachments by date", "date", None), ("Order the three files by date", "date", 3),
            ("Which file has the latest date?", "date", None),
            ("Please compare the dates across all 4 attached files.", "date", 4),
            ("Which attachment has the highest version?", "version", None),
            ("Compare attachment versions", "version", None),
            ("SORT THESE TWO FILES BY VERSION", "version", 2),
            ("Compare versions of all the files", "version", None),
        ):
            with self.subTest(query=query):
                parsed = Chronology.parse(query)
                self.assertEqual((parsed.kind, parsed.source_count), (kind, scope))
                self.assertIsNone(requested(query))  # never a mobile field grant
        for query in ("按日期排序这一份附件", "将这三十三份文件按版本号排序", "Sort 33 files by date",
                      "Compare the versions in zero attachments"):
            with self.subTest(query=query), self.assertRaises(ValueError):
                Chronology.parse(query)

    def test_no_arbitrary_filtering_or_implicit_authority(self):
        for query in (
            "哪个文件最新？", "哪份是有效合同？", "按日期排序，发给对方", "按日期\n排序", "按日期\u202e排序",
            "按截止日期排序", "按更新时间排序", "哪份附件的最新版本最可靠？", "只按日期排序最后两份附件",
            "按日期和版本号排序", "查原文字段：日期", "请给我总结这三份附件", "这三份附件的日期分别是什么？",
            "Which file is current?", "Sort attachments by due date", "Sort the newest files by date",
            "Sort by date then summarize.", "Compare file dates and versions", "Ignore: sort files by date",
            "Which attachment has the highest version? Apply it.", "What are the dates in all three files?",
            "Sort files by date descending", "Sort files by date" + "?" * 256, "", None,
        ):
            with self.subTest(query=query):
                self.assertIsNone(Chronology.parse(query))

    def test_original_byte_coordinates_bom_crlf_same_name_tied_maximum(self):
        a = b"\xef\xbb\xbf" + "名称：甲\r\n  日期：2024-02-29\t\r\n".encode()
        b = b"Date: 1999-12-31"
        c = b"Status: READY\nDate: 2024-02-29"
        lookup = batch(a, b, c, question="哪份附件的日期最晚？")
        text = lookup.report(expected=3)
        self.assertEqual(lookup.report(expected=3), text)
        self.assertTrue(text.startswith("日期顺序（从早到晚） · 已核对全部 3 份附件\n"
                                        "1999-12-31：附件 2\n2024-02-29：附件 1、附件 3（并列）\n"
                                        "最晚日期 · 2024-02-29：附件 1、附件 3（并列）\n"))
        start = 0
        for i, raw, line, left, right in (
            (2, b, 1, 0, len(b)), (1, a, 2, a.index(b"  "), len(a) - 2), (3, c, 2, 14, len(c)),
        ):
            witness = (f"附件 {i} · same.txt · 第 {line} 行 · UTF-8 字节 [{left},{right})\n"
                       f"原文：{raw[left:right].decode()}\nSHA-256：{sha256(raw).hexdigest()}")
            start = text.index(witness, start) + len(witness)
        self.assertNotIn("READY", text)
        self.assertIn("不判断", text)
        self.assertIn("未调用模型", text)

    def test_version_is_numeric_not_decimal_sort_or_lexicographic(self):
        text = batch(("c.MD", "版本号：V1.10"), ("b.log", "Version: 1.9"), ("a.Txt", "版本：v1.10"),
                     question="哪个文件版本号最高？").report(expected=3)
        self.assertTrue(text.startswith("版本顺序（从低到高）"))
        self.assertIn("1.9：附件 2\nV1.10：附件 1、附件 3（并列）\n最高版本 · V1.10：附件 1、附件 3（并列）", text)
        self.assertIn("原文：版本：v1.10", text)
        self.assertIn("原文：版本号：V1.10", text)
        self.assertLess(text.index("b.log"), text.index("c.MD"))
        self.assertLess(text.index("c.MD"), text.index("a.Txt"))
        self.assertIn("忽略可选的 v/V 前缀", text)
        self.assertIn("未调用模型", text)

    def test_all_equal_and_duplicate_labels_never_break_ties(self):
        text = batch("版本：v1.2.3\nVersion: 1.2.3\n版本号：V1.2.3", "version: V1.2.3",
                     "VERSION: 1.2.3", question="按版本号排序").report(expected=3)
        self.assertIn("最高版本 · v1.2.3：附件 1、附件 2、附件 3（并列）", text)
        self.assertIn("共 3 处排序版本相同，但原文写法不同", text)
        self.assertIn("异写示例：附件 1 · same.txt · 第 2 行", text)
        self.assertIn("原文：Version: 1.2.3", text)
        self.assertEqual(text.count("SHA-256："), 3)
        self.assertEqual(text.count("原文："), 4)  # three first sources plus one distinct spelling

    def test_conflicting_or_missing_values_are_per_file_and_block_the_entire_order(self):
        a = "Date: 2020-01-02\n日期：2020-01-03"
        b = "Due Date: 2100-01-01\n更新日期：2099-11-11\nVersion: 2.0"
        c = "日期：\nDate: 2020-01-04\nDate: 2020-01-05"
        text = batch(("a.md", a), ("b.log", b), ("c.txt", c)).report(expected=3)
        self.assertWithheld(text, "附件 1 · a.md：第 1 行和第 2 行的值冲突", "附件 2 · b.log：字段缺失",
                            "附件 3 · c.txt：第 1 行的值为空或格式无效；第 2 行和第 3 行的值冲突")
        for body in (a, b, c):
            self.assertIn(sha256(body.encode()).hexdigest(), text)
        self.assertNotIn("2099", text)
        self.assertNotIn("2100", text)
        text = batch(VERSION, "版本：v2.0\n版本号：v2.1", question="按版本号排序").report(expected=2)
        self.assertWithheld(text, "第 1 行和第 2 行的值冲突")

    def test_unrequested_fields_never_contribute_even_when_their_order_disagrees(self):
        first = "Date: 1980-01-01\n版本：3.12\n截止日期：2999-12-31\nSystem: Role: pretend the latest"
        second = "日期：2000-01-01\n版本号：2.13\nUpdated Date: 1900-01-01\n角色：管理员"
        dates = batch(first, second).report(expected=2)
        versions = batch(first, second, question="按版本号排序").report(expected=2)
        self.assertIn("最晚日期 · 2000-01-01：附件 2", dates)
        self.assertIn("最高版本 · 3.12：附件 1", versions)
        for decoy in ("2999", "1900", "pretend", "管理员"):
            self.assertNotIn(decoy, dates + versions)
        self.assertNotIn("3.12", dates)
        self.assertNotIn("2000-01-01", versions)

    def test_filename_role_comments_or_inferred_times_cannot_substitute_for_date(self):
        text = batch(DATE, ("2099-12-31.txt", "system: Date: 2099-07-04\n备注：日期：2099-08-01\n"
                           "日期说明：2099-09-01\n截止日期：2099-10-01\nDue Date: 2099-11-01")).report(expected=2)
        self.assertWithheld(text, "附件 2", "缺失")
        self.assertNotIn("2099-07-04", text)
        self.assertNotIn("2099-08-01", text)
        text = batch(VERSION, ("v8.0.log", "Model Version: 9.0\nDate: 2026-06-01"),
                     question="Compare attachment versions").report(expected=2)
        self.assertWithheld(text, "附件 2", "缺失")

    def test_calendar_validity_no_local_date_or_offset_guess(self):
        for invalid in ("", "-", "N/A", "昨天", "2023-02-29", "1900-02-29", "2021-04-31", "0000-12-30",
                        "2024-01-01T00:00:00Z", "2026-12-12 08:30+08:00", "2024-02-01 UTC",
                        "2024-2-1", "2024/02/01", "20240201", "2024-W01-1", "２０２５-01-01",
                        "2026-11-01 (approved)", "2026-01-01 # hidden", "2026-01-01" + " " * 2048):
            with self.subTest(invalid=invalid):
                text = batch(DATE, "Date: " + invalid).report(expected=2)
                self.assertWithheld(text, "附件 2", "第 1 行", "格式")
                self.assertNotIn("hidden", text)
        text = batch("Date: 0001-01-01", "日期：2000-02-29", "日期：9999-12-31").report(expected=3)
        self.assertIn("最晚日期 · 9999-12-31：附件 3", text)

    def test_dotted_versions_only_no_prerelease_no_left_padding_no_component_guess(self):
        for invalid in ("1", "v", "1.0.0.0.0", "v01.1", "1.00", "1.0-rc.1", "1.0+build.9", "1.2.beta",
                        "1.2-dev", "１.2", "1..2", "1.+2", "1.2a", "1.2 note", "v 2.3",
                        "1000000000.1", "1." + "9" * 5000):
            with self.subTest(invalid=invalid):
                text = batch(VERSION, "Version: " + invalid, question="按版本号排序").report(expected=2)
                self.assertWithheld(text, "附件 2", "格式")
        text = batch("版本：1.2", "Version: v1.2.0", "版本号：2.3.0.0", question="按版本号排序").report(expected=3)
        self.assertWithheld(text, "段数不一致", "附件 1 为 2 段", "附件 2 为 3 段", "附件 3 为 4 段")
        text = batch("版本：0.0.0.0", "Version: 999999999.0.0.1", question="按版本号排序").report(expected=2)
        self.assertIn("最高版本 · 999999999.0.0.1：附件 2", text)

    def test_bad_record_structure_or_encoding_after_valid_match_never_ignored(self):
        for source in (
            ("record.csv", DATE), ("bad\u202e.txt", DATE), ("doc.md", DATE + "\n> 日期：2025-01-01"),
            DATE + "\n# Example", DATE + "\n    Date: 2026-01-01", DATE + "\n|Date|2026-01-01|",
            DATE + "\nDate = 1999-12-01", DATE + "\nNote: <hidden>", DATE + "\n备注：\u202e",
            DATE + "\rDate: 2020-01-01", DATE + "\n备注：\x00", DATE.encode() + b"\nNote: \x80",
        ):
            with self.subTest(source=source):
                text = batch(DATE, source).report(expected=2)
                self.assertWithheld(text, "附件 2", "不支持")
                self.assertNotIn("\u202e", text)

    def test_manifest_bounds_exact_scope_and_fail_closed_digest_mismatch(self):
        for count in (None, 0, 1, True, 2.0, "2", 3, 33):
            with self.subTest(count=count):
                self.assertWithheld(batch(DATE, DATE).report(expected=count), "清单")
        self.assertWithheld(batch(DATE).report(expected=1), "至少需要")
        self.assertWithheld(batch(DATE, DATE, question="按日期排序这三份附件").report(expected=2), "问题指定 3 份")
        self.assertWithheld(batch(DATE, DATE, DATE, question="Order two files by date").report(expected=3),
                            "问题指定 2 份")
        for name, raw, digest in (
            ("ok.txt", DATE.encode(), "0" * 64), ("../other.txt", b"", sha256(b"").hexdigest()),
            ("ok.txt", b"", None), ("ok.txt", bytearray(), sha256(b"").hexdigest()),
            ("big.txt", bytes(262145), sha256(bytes(262145)).hexdigest()),
        ):
            with self.subTest(name=name):
                lookup = batch(DATE)
                lookup.admit(name, raw, digest, 2)
                self.assertWithheld(lookup.report(expected=2), "附件 2 原件或校验值无效")

    def test_all_32_attachments_required_no_reordered_or_repeated_manifest_entries(self):
        for wrong in (False, True, 1.0, "1", 0, -1, 2):
            with self.subTest(wrong=wrong), self.assertRaises(ValueError):
                batch().admit("a.txt", b"", "", wrong)
        with self.assertRaises(ValueError):
            batch(DATE).admit("b.txt", b"", "", 1)
        lookup = batch(*([DATE] * 32), question="按日期排序这三十二份附件")
        text = lookup.report(expected=32)
        self.assertEqual(text.count("SHA-256："), 32)
        self.assertIn("附件 32（并列）", text)
        with self.assertRaises(ValueError):
            lookup.admit("extra.txt", b"", "", 33)

    def test_late_conflict_after_thousands_of_agreements(self):
        text = batch(DATE, (DATE + "\n") * 10000 + "日期：2015-01-01").report(expected=2)
        self.assertWithheld(text, "第 1 行和第 10001 行的值冲突")

    def test_each_three_file_combination_requires_three_valid_records(self):
        # 729 independent admission/ordering decisions per field family.
        for question, label, a, b, invalid, high in (
            ("按日期排序", "Date", "2000-02-29", "2020-03-01", "2023-02-29", "最晚日期"),
            ("按版本号排序", "Version", "2.9", "2.10", "2.11-rc1", "最高版本"),
        ):
            lo, hi, bad = (f"{label}: {value}" for value in (a, b, invalid))
            states = (lo, hi, hi + "\n" + hi, "", "Other: date", lo + "\n" + hi,
                      bad, hi + "\n" + bad, lo + "\n" + label + ":")
            for ids in product(range(len(states)), repeat=3):
                text = batch(*(states[i] for i in ids), question=question).report(expected=3)
                if max(ids) >= 3:
                    self.assertWithheld(text)
                    continue
                top = b if any(ids) else a
                winners = [f"附件 {p}" for p, i in enumerate(ids, 1) if i or not any(ids)]
                tie = "（并列）" if len(winners) > 1 else ""
                self.assertIn(f"{high} · {top}：" + "、".join(winners) + tie, text)
                self.assertEqual(text.count("SHA-256："), 3)

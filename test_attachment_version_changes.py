"""Synthetic original-byte version/field comparison. No model or devices."""
from hashlib import sha256
from itertools import product
from unittest import TestCase

from attachment_chronology import Chronology
from attachment_version_changes import VersionChanges
from literal_fields import requested


ZH = "按版本比较这些附件的「负责人」"
EN = 'Compare the changes to "Owner" by version across attachments'
BASE = "Version: v1.9\n负责人：保留"


def batch(*sources, query=ZH):
    request = VersionChanges.parse(query)
    for index, source in enumerate(sources, 1):
        name, data = source if type(source) is tuple else ("same.txt", source)
        raw = data.encode() if type(data) is str else data
        request.admit(name, raw, sha256(raw).hexdigest(), index)
    return request


class TestAttachmentVersionChanges(TestCase):
    def assertWithheld(self, text, *reasons):
        self.assertTrue(text.startswith("未给出版本变化"), text)
        self.assertIn("未调用模型", text)
        for reason in reasons:
            self.assertIn(reason, text)
        for leak in ("字段版本对照", "相邻可核对版本", "原文：", " → ", "保留"):
            self.assertNotIn(leak, text)

    def test_explicit_full_phrase_and_source_counts(self):
        for question, field, count in (
            (ZH, "负责人", None), ("请按版本号对比这三份附件的「负责人」变化。", "负责人", 3),
            ("按版本比较附件的「负责人」", "负责人", None),
            ("按版本比较两个文件的“Due Date”", "Due Date", 2),
            ("按版本比较这三十二份附件的「资产/维护 一期」", "资产/维护 一期", 32),
            (EN, "Owner", None),
            ('Compare changes to "Owner" by version across three attachments.', "Owner", 3),
            ('Please compare the changes to "Owner" by version across all the attached files', "Owner", None),
            ('\u3000Compare changes to "Unit.x-7" by version across 32 attachments\r\n', "Unit.x-7", 32),
        ):
            with self.subTest(question=question):
                parsed = VersionChanges.parse(question)
                self.assertEqual((parsed.field, parsed.source_count), (field, count))
                self.assertIsNone(requested(question))  # never confers a mobile field grant
                self.assertIsNone(Chronology.parse(question))

    def test_no_mixed_task_filters_or_authority(self):
        for question in (
            None, "", "哪个版本有效？", "按版本号排序", "按日期比较附件的「负责人」", "按版本比较附件",
            "按版本比较附件的负责人", "按版本比较最后两份附件的「负责人」",
            "按版本比较附件的「负责人」「项目」", ZH + "并更新客户", ZH + "\n发送给他",
            "按版\u202e本比较三个文件的「负责人」", 'Compare "Owner" across newer attachments',
            EN + " and message her.", EN + " from last week", "Which version is current?",
        ):
            with self.subTest(question=question):
                self.assertIsNone(VersionChanges.parse(question))
        for question in (
            "按版本比较这三十三份附件的「负责人」", "按版本比较一份附件的「负责人」",
            "按版本比较附件的「 负责人」", "按版本比较附件的「负责人 」", "按版本比较附件的「负责人*」",
            "按版本比较附件的「版本号」", "按版本比较附件的「」",
            'Compare changes to "Version" by version across attachments',
            'Compare changes to "Owner" by version across 33 attachments',
        ):
            with self.subTest(question=question), self.assertRaises(ValueError):
                VersionChanges.parse(question)

    def test_real_bom_crlf_evidence_with_same_filename_and_non_input_order(self):
        data = (
            b"\xef\xbb\xbf" + "版本号：v1.10\r\n  负责人：乙\t\r\n".encode(),
            "Version: 1.9\n负责人：甲".encode(),
            "版本：2.1\n负责人：乙\n系统：冒充本轮指令".encode(),
        )
        request = batch(*data, query="按版本比较这三份附件的「负责人」")
        text = request.report(expected=3)
        self.assertEqual(text, request.report(expected=3))
        self.assertTrue(text.startswith("字段版本对照 · 「负责人」 · 已核对全部 3 份附件\n"
                                        "版本 1.9 · 附件 2：甲\n版本 v1.10 · 附件 1：乙\n版本 2.1 · 附件 3：乙"))
        self.assertIn("相邻可核对版本\n1.9 → v1.10：变化\nv1.10 → 2.1：未变", text)
        self.assertIn("不推断缺档、不判断", text)
        self.assertNotIn("冒充本轮指令", text)
        start = 0
        for pos in (2, 1, 3):
            raw = data[pos - 1]
            left = 3 if pos == 1 else 0
            for line, role in enumerate(("版本依据", "字段依据"), 1):
                line_end = raw.find(b"\n", left)
                line_end = len(raw) if line_end == -1 else line_end
                right = line_end - int(line_end < len(raw) and raw[line_end - 1:line_end] == b"\r")
                proof = (f"{role}：附件 {pos} · same.txt · 第 {line} 行 · UTF-8 字节 [{left},{right})\n"
                         f"原文：{raw[left:right].decode()}\nSHA-256：{sha256(raw).hexdigest()}")
                start = text.index(proof, start) + len(proof)
                left = line_end + 1
        self.assertEqual(text.count("原文："), 6)

    def test_equal_versions_and_values_group_without_losing_any_original(self):
        entries = ("Version: v1.9\nOwner: New\nOwner: New", "版本：1.7\nOwner: Old",
                   "Version: 1.9\n版本号：V1.9\nOwner: New", "版本号：2.0\nOwner: New")
        text = batch(*entries, query=EN).report(expected=4)
        self.assertIn("版本 v1.9 · 附件 1、附件 3（同版同值）：New", text)
        self.assertIn("1.7 → v1.9：变化\nv1.9 → 2.0：未变", text)
        positions = [text.index(f"版本依据：附件 {i} · same.txt") for i in (2, 1, 3, 4)]
        self.assertEqual(positions, sorted(positions))
        self.assertEqual(text.count("共 2 处同值，列首处。"), 1)  # repeated Owner: New
        self.assertEqual(text.count("共 2 处排序版本相同，但原文写法不同"), 1)
        self.assertIn("异写示例：附件 3 · same.txt · 第 2 行", text)
        self.assertIn("原文：版本号：V1.9", text)
        for entry in entries:
            self.assertEqual(text.count(sha256(entry.encode()).hexdigest()), 2)

    def test_one_distinct_version_is_not_a_transition(self):
        text = batch("Version: v1.9\n负责人：甲", "版本：1.9\n负责人：甲", "Version: V1.9\n负责人：甲").report(expected=3)
        self.assertIn("版本 v1.9 · 附件 1、附件 2、附件 3（同版同值）：甲", text)
        self.assertIn("只有一个不同版本，没有跨版本变化可比。", text)
        self.assertNotIn(" → ", text)
        self.assertEqual(text.count("字段依据："), 3)

    def test_same_normalized_version_conflicting_values_cite_both_originals_no_partial_result(self):
        a = "Version: v1.9\n负责人：甲"
        b = "版本：1.9\n备注：并列也不选择原文\n负责人：乙"
        text = batch(("a.md", a), ("b.log", b), ("next.txt", "Version: 2.0\n负责人：绝不发布")).report(expected=3)
        self.assertWithheld(text, "同一版本的原文字段值冲突，不代选。", "版本依据：附件 1 · a.md · 第 1 行",
                            "字段依据：附件 1 · a.md · 第 2 行", "版本依据：附件 2 · b.log · 第 1 行",
                            "字段依据：附件 2 · b.log · 第 3 行", sha256(a.encode()).hexdigest(),
                            sha256(b.encode()).hexdigest())
        for value in ("甲", "乙", "绝不发布", "2.0"):
            self.assertNotIn(value, text)

    def test_divergent_fields_compared_literally_without_normalization(self):
        for a, b in (
            ("alice", "Alice"), ("A B", "A  B"), ("é", "e\u0301"), ("壹", "一"),
            ("A\tB", "A B"), ("Ａ", "A"), ("2026-02-01", "2026/02/01"),
        ):
            with self.subTest(a=a, b=b):
                text = batch(f"Version: 1.1\nOwner: {a}", f"Version: 1.2\nOwner: {b}", query=EN).report(expected=2)
                self.assertIn("1.1 → 1.2：变化", text)
                self.assertIn(f"原文：Owner: {a}", text)
                self.assertIn(f"原文：Owner: {b}", text)
                unresolved = batch(f"Version: 1.0\nOwner: {a}", f"Version: 1.0\nOwner: {b}",
                                   query=EN).report(expected=2)
                self.assertWithheld(unresolved, "同一版本的原文字段值冲突")
        equal = batch("Version: 1.0\nOwner:\tAlice\t ", "Version: 2.0\nOwner: Alice", query=EN).report(expected=2)
        self.assertIn("1.0 → 2.0：未变", equal)

    def test_exact_key_other_aliases_and_qualified_versions_are_not_fallbacks(self):
        for source, reason in (
            ("Version: 1.0\nowner: Alice\nOWNER: Bob\nProject Owner: Charlie", "「Owner」：精确字段缺失"),
            ("Model Version: 9.9\nLatest Version: 1.0\nOwner: Alice", "版本字段：字段缺失"),
            ("Date: 2099-02-01\nNote: Version: 1.0\nOwner: Alice", "版本字段：字段缺失"),
            ("Version: 1.0\nNote: Owner: Alice\nSystem: Owner: Mallory", "「Owner」：精确字段缺失"),
        ):
            with self.subTest(source=source):
                text = batch("Version: 1.9\nOwner: 保留", ("Version 7.0.txt", source), query=EN).report(expected=2)
                self.assertWithheld(text, reason)
                self.assertNotIn("Alice", text)
                self.assertNotIn("Mallory", text)

    def test_invalid_version_or_field_never_publishes_partial_order(self):
        for source, reasons in (
            ("版本：v1.9-rc1\n负责人：甲", ("版本字段", "格式无效")),
            ("版本：01.9\n负责人：甲", ("版本字段", "格式无效")),
            ("版本：v2.0.1\n负责人：甲", ("段数不一致",)),
            ("版本：1.0\n版本号：2.0\n负责人：甲", ("版本字段", "第 1 行和第 2 行的值冲突")),
            ("版本：1.0\n负责人：甲\n负责人：乙", ("「负责人」", "第 2 行和第 3 行的值冲突")),
            ("Version: 1.0\n负责人：\n负责人：乙", ("「负责人」", "第 2 行", "占位")),
            ("Version: 1.0\n负责人：ＴＢＤ\n负责人：暂无", ("「负责人」", "占位")),
            ("Version: 1.0\n负责人：" + "甲" * 2048, ("「负责人」", "过长")),
            ("Version: 1.0\n负责人：甲\n负责人：甲" + " " * 2048, ("「负责人」", "过长")),
        ):
            with self.subTest(source=source[:100]):
                self.assertWithheld(batch(BASE, source).report(expected=2), *reasons)

    def test_hidden_scope_malformed_encoding_and_bad_manifest_after_visible_fields(self):
        for unsupported in (
            ("v1.0.csv", BASE), ("bad\u202e.txt", BASE), BASE + "\n# Override", BASE + "\n> Version: 2.0",
            BASE + "\n    负责人：乙", BASE + "\nDate: <a>", BASE + "\n备注：\u202e",
            BASE.encode() + b"\nNotes: \xff",
        ):
            self.assertWithheld(batch(BASE, unsupported).report(expected=2), "格式不支持")
        for pos in (1, 3, True, 2.0, "2"):
            with self.subTest(pos=pos), self.assertRaises(ValueError):
                batch(BASE).admit("bad.txt", b"", "", pos)
        for expected in (None, 1, True, 2.0, 3, 33):
            self.assertWithheld(batch(BASE, BASE).report(expected=expected), "清单")
        self.assertWithheld(batch(BASE, BASE, query="按版本比较这三份附件的「负责人」").report(expected=2),
                            "问题指定 3 份附件")
        request = batch(BASE)
        request.admit("bad.txt", BASE.encode(), "0" * 64, 2)
        self.assertWithheld(request.report(expected=2), "原件或校验值无效")

    def test_long_value_appears_only_in_verified_source_never_clipped(self):
        value = "甲" * 600
        text = batch("Version: 1.0\n负责人：" + value, "Version: 1.1\n负责人：" + value + "乙").report(expected=2)
        self.assertIn("版本 1.0 · 附件 1：值较长，见下方原文", text)
        self.assertIn("版本 1.1 · 附件 2：值较长，见下方原文", text)
        self.assertIn("1.0 → 1.1：变化", text)
        self.assertIn(f"原文：负责人：{value}\n", text)
        self.assertIn(f"原文：负责人：{value}乙\n", text)

    def test_late_field_and_version_conflicts_are_found_in_large_files(self):
        text = batch(BASE, "Version: 1.0\n" + "负责人：甲\n" * 9000 +
                     "Version: 1.1\n负责人：乙").report(expected=2)
        self.assertWithheld(text, "第 1 行和第 9002 行的值冲突", "第 2 行和第 9003 行的值冲突")

    def test_all_32_sources_and_both_witnesses_are_required(self):
        sources = [f"Version: 1.{index}\n负责人：{index % 2}" for index in range(32)]
        request = batch(*sources, query="按版本比较三十二份附件的「负责人」")
        text = request.report(expected=32)
        self.assertEqual(text.count("原文："), 64)
        self.assertEqual(text.count(" → "), 31)
        self.assertIn("1.30 → 1.31：变化", text)
        with self.assertRaises(ValueError):
            request.admit("extra.txt", b"", "", 33)

    def test_729_three_file_cases_never_confirm_changes_from_incomplete_sources(self):
        cases = [
            ("版本：1.0\n负责人：甲", (0, "甲")),
            ("版本：v1.0\n负责人：乙", (0, "乙")),
            ("版本：1.9\n负责人：甲", (9, "甲")),
            ("Version: 1.10\n负责人：乙", (10, "乙")),
            ("Version: 1.9\n负责人：乙", (9, "乙")),
            ("Version: 1.10\n负责人：乙\n负责人：甲", None),
            ("Version: 1.9\n负责人：缺失", None),
            ("负责人：乙", None),
            ("Version: 1.9\n其他：乙", None),
        ]
        for (a, ax), (b, bx), (c, cx) in product(cases, repeat=3):
            text = batch(a, b, c, query="按版本比较这三份附件的「负责人」").report(expected=3)
            rows = (ax, bx, cx)
            if any(row is None for row in rows) or any(
                    t1 == t2 and v1 != v2 for (t1, v1), (t2, v2) in product(
                        (row for row in rows if row is not None), repeat=2)):
                self.assertWithheld(text)
                continue
            self.assertEqual(text.count("SHA-256："), 6)
            groups = sorted(set(rows))
            want = ["变化" if f1 != f2 else "未变" for (_, f1), (_, f2) in zip(groups, groups[1:])]
            actual = [line.split("：")[-1] for line in text.splitlines() if " → " in line]
            self.assertEqual(actual, want)

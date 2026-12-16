"""Field coverage is desktop-only exact original evidence, not inferred absence."""
from hashlib import sha256
from itertools import product
from unittest import TestCase

from attachment_evidence_packet import FieldCoverage
from literal_fields import requested
from server import desktop_lookup


ZH = "这三份附件里，哪些附件缺少「负责人」字段？"
EN = 'Which of the three attached files are missing the "Owner" field? Cite sources.'


def scan(*docs, question=ZH):
    packet = desktop_lookup(question)
    for i, doc in enumerate(docs, 1):
        name, text = doc if type(doc) is tuple else ("same.txt", doc)
        raw = text if type(text) is bytes else text.encode()
        packet.admit(name, raw, sha256(raw).hexdigest(), i)
    return packet


class TestAttachmentFieldCoverage(TestCase):
    def test_routes_only_exact_questions_and_binds_count(self):
        for question, field, scope in (
            (ZH, "负责人", 3),
            (EN, "Owner", 3),
            ("请问，哪些附件缺少负责人字段？", "负责人", None),
            ("哪些文件没有「截止日期」字段？请给出出处。", "截止日期", None),
            ('Which attachments lack the "Owner" field?', "Owner", None),
        ):
            with self.subTest(question=question):
                reader = desktop_lookup(question, expected=3)
                self.assertIsInstance(reader, FieldCoverage)
                self.assertEqual((reader.field, reader.source_count), (field, scope))
                self.assertIsNone(requested(question))
        for expected in (0, 1, 2, 4):
            with self.subTest(expected=expected), self.assertRaisesRegex(ValueError, "问题指定 3 份"):
                desktop_lookup(ZH, expected=expected)

    def test_compound_malformed_requests_never_get_a_coverage_answer(self):
        for text in (ZH + "只看第一份。", ZH + "然后填写名字。", ZH.replace("三份", "三十三份"),
                     ZH.replace("负责人", "负责人 "), ZH.replace("负责人", "负\u202e责人"),
                     EN + " Summarize risks.", EN.replace('"Owner"', '"Owner.*"'),
                     'Which attachments lack the "Owner" field in the latest version?',
                     "哪些附件缺少「负责人」字段和「联系人」字段？"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                desktop_lookup(text)
        for text in ("哪些附件缺少专业感？", "告诉我这些合同缺少什么要素。", "每份文件的负责人是谁？",
                     "哪些附件提到「负责人」？", "哪些附件的「负责人」是「许铭」？"):
            self.assertNotIsInstance(desktop_lookup(text), FieldCoverage)

    def test_all_three_source_combinations_never_promote_unknown_as_missing(self):
        cases = (
            ("旧负责人：DUMMY-1\n备注：负责人：DUMMY-2", "missing"),
            ("负责人：DUMMY-3\n负责人：DUMMY-3", "present"),
            ("负责人：DUMMY-4\n负责人：DUMMY-5", "conflict"),
            ("负责人：\t", "empty"),
            ("负责人：\u3000", "empty"),
            ("负责人：未填写", "empty"),
            ("负责人：DUMMY-6\n> quoted", "format"),
            ("\ufeff   \r\n\t", "blank"),
        )
        for picks in product(cases, repeat=3):
            with self.subTest(status=[kind for _, kind in picks]):
                text = scan(*(body for body, _ in picks)).report(expected=3)
                missing = [f"附件 {i}" for i, (_, kind) in enumerate(picks, 1) if kind == "missing"]
                present = sum(kind == "present" for _, kind in picks)
                bad_values = sum(kind in ("conflict", "empty") for _, kind in picks)
                if missing:
                    self.assertTrue(text.startswith("缺少「负责人」字段：" + "、".join(missing) + "。"))
                elif present or bad_values:
                    self.assertTrue(text.startswith("能判定的附件中，没有缺少"))
                else:
                    self.assertTrue(text.startswith("没有能判定"))
                self.assertIn(f"{len(missing)} 份缺少，{present} 份有可核对的值，"
                              f"{bad_values} 份有字段但值需核对，"
                              f"{3 - len(missing) - present - bad_values} 份无法判定。", text)
                self.assertNotIn("DUMMY", text)
                self.assertNotIn("原文：", text)
                blocks = text.split("\n\n")[2:]
                self.assertEqual(len(blocks), 3)
                for i, ((body, kind), block) in enumerate(zip(picks, blocks), 1):
                    raw = body.encode()
                    self.assertEqual(block.count(f"附件 {i} · same.txt"), 1)
                    self.assertIn("SHA-256：" + sha256(raw).hexdigest(), block)
                    if kind == "missing":
                        self.assertTrue(block.startswith("缺少字段"))
                        self.assertIn(f"全文 UTF-8 字节 [0,{len(raw)})", block)
                        self.assertNotIn(" 行", block)
                    elif kind == "present":
                        self.assertTrue(block.startswith("字段存在"))
                    else:
                        self.assertTrue(block.startswith("字段存在，值需核对" if kind in ("conflict", "empty")
                                                         else "无法判定"))
                        self.assertIn({"conflict": "第 1 行和第 2 行", "empty": "为空值、占位或过长",
                                       "format": "格式不支持", "blank": "没有正文"}[kind], block)

    def test_late_exact_key_preserves_physical_position_and_near_matches_do_not_count(self):
        prefix = "\ufeffowner: OTHER\r\n" + "Former Owner: OTHER\r\n" * 500
        quote = " Owner\t: LATE_VALUE"
        missing = "\ufeffowner: WRONG_CASE\r\nFormer Owner: WRONG_FIELD"
        bad = ("wrong.csv", "Owner,LATE_VALUE")
        text = scan(prefix + quote + "\r\n", missing, bad, question=EN).report(expected=3)
        self.assertTrue(text.startswith("缺少「Owner」字段：附件 2。"))
        left = len(prefix.encode())
        self.assertIn(f"附件 1 · same.txt · 第 502 行 · UTF-8 字节 [{left},{left + len(quote.encode())})", text)
        self.assertIn("附件 3 · wrong.csv：格式不支持", text)
        for value in ("WRONG_CASE", "WRONG_FIELD", "LATE_VALUE", "OTHER"):
            self.assertNotIn(value, text)

    def test_manifest_and_invalid_original_fail_entire_report(self):
        packet = scan("旧负责人：P1", "负责人：P2")
        self.assertIn("附件数量与任务清单不符", packet.report(expected=3))
        packet.admit("same.txt", b"invalid sha", "0" * 64, 3)
        output = packet.report(expected=3)
        self.assertIn("附件 3 原件或校验值无效", output)
        self.assertNotIn("缺少「负责人」字段：", output)
        self.assertNotIn("P1", output)
        self.assertNotIn("P2", output)

"""Synthetic, in-memory tests: two Word packages, not two views of one text."""
from dataclasses import FrozenInstanceError, replace
from hashlib import sha256
from io import BytesIO
from unittest import TestCase
from unittest.mock import patch
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from paired_docx import WordSection, render_word_pair
from record_word_pair import WordPairRequest

TASK = "0" * 31 + "a"
OTHER = "0" * 31 + "b"
A = WordSection(TASK, "核对清单 <A>", (" 甲：合成苹果 & 核对 ", "再核对 <w:br/>。"))
B = WordSection(TASK, "跟进安排 B", ("乙：合成松鼠", "只安排复核。"))
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
TYPES = "{http://schemas.openxmlformats.org/package/2006/content-types}"


def read_package(raw):
    # Independent OOXML reader, not a production serializer round-trip.
    with ZipFile(BytesIO(raw)) as z:
        assert z.testzip() is None
        assert sorted(z.namelist()) == ["[Content_Types].xml", "_rels/.rels", "word/document.xml"]
        types = ET.fromstring(z.read("[Content_Types].xml"))
        override, = types.findall(TYPES + "Override")
        assert override.attrib == {
            "PartName": "/word/document.xml",
            "ContentType": "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"}
        rel, = ET.fromstring(z.read("_rels/.rels"))
        assert rel.tag == "{http://schemas.openxmlformats.org/package/2006/relationships}Relationship"
        assert rel.attrib == {
            "Type": "http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument",
            "Target": "word/document.xml", "Id": "main"}
        doc = ET.fromstring(z.read(rel.attrib["Target"]))
        assert doc.tag == W + "document"
        body, = doc
        assert body.tag == W + "body"
        paragraphs = list(body)
        assert all(p.tag == W + "p" for p in paragraphs)
        assert paragraphs[0].find("./" + W + "pPr/" + W + "outlineLvl").get(W + "val") == "0"
        return tuple("".join(p.itertext()) for p in paragraphs)


class PairedWordTests(TestCase):
    def test_two_real_packages_with_exact_text_and_separate_identities(self):
        a, b = render_word_pair(TASK, (A, B))
        self.assertEqual([(p.task_id, p.slot, p.filename, p.title) for p in (a, b)],
                         [(TASK, 1, "document-1.docx", A.title), (TASK, 2, "document-2.docx", B.title)])
        self.assertNotEqual(a.content, b.content)
        self.assertEqual(read_package(a.content), (A.title, *A.paragraphs))
        self.assertEqual(read_package(b.content), (B.title, *B.paragraphs))
        self.assertNotIn(TASK.encode(), a.content)
        with self.assertRaises(FrozenInstanceError):
            a.content = b.content

    def test_long_multilingual_report_rows_stay_with_their_own_digest_on_page_breaks(self):
        # An actual eight-file fixture: at the default LibreOffice page boundary,
        # the last filename used to begin on page 1 and lose its ordinal on page 2.
        request = WordPairRequest.parse("生成两份 Word：核对「负责人」", expected=8)
        names, hashes = [], []
        value = "华东人工样本 équipe de vérification — 対象調書 受付 Révision «Atlas»"
        for i in range(8):
            repeats = 0 if i == 2 else (2 if i < 4 else 3)
            name = (f"{i+1:02d} 合成记录 dépôt 月次確認 " + "往来材料 Planungsunterlagen " * repeats
                    + "— 交接表." + ("md", "txt", "log")[i % 3])
            records = ["编号：synthetic fixture", f"内部旁注：OMIT-NONFIELD-{i}"]
            records += (["负责人：" + value] if i in (5, 7) else
                        ["负责人：合成 Alpha", "负责人：合成 Beta"] if i == 3 else ["项目：合成"])
            raw = ("\r\n" if i % 2 == 0 else "\n").join(records).encode()
            digest = sha256(raw).hexdigest()
            names.append(name)
            hashes.append(digest)
            request.admit(name, raw, digest, i + 1)
        (report, review), unresolved = request.outputs(TASK, expected=8)
        self.assertEqual(unresolved, 6)
        for doc in (report, review):
            with ZipFile(BytesIO(doc.content)) as archive:
                rows = ET.fromstring(archive.read("word/document.xml")).findall(f"{W}body/{W}p")
            for pos, para in enumerate(rows[1:], start=1):
                # The introduction must not chain successive records into a single block.
                should_join = doc.slot == 1 and pos >= 2 and pos % 2 == 0
                self.assertEqual(para.find(f"{W}pPr/{W}keepNext") is not None, should_join)
                self.assertIsNotNone(para.find(f"{W}pPr/{W}keepLines"))
        report_text = read_package(report.content)
        review_text = read_package(review.content)
        for i, (name, digest) in enumerate(zip(names, hashes)):
            label = f"附件 {i+1} · {name}"
            self.assertEqual(report_text[2+2*i],
                             label + (f" · 第 3 行 · 原文字段值：{value}" if i in (5, 7)
                                      else "：无法确认可引用的值。"))
            self.assertEqual(report_text[3+2*i], f"原件 SHA-256：{digest}")
            self.assertEqual(any(p.startswith(label + "：") for p in review_text), i not in (5, 7))

    def test_same_request_is_byte_stable_and_editing_one_never_changes_the_other(self):
        a, b = render_word_pair(TASK, (A, B))
        self.assertEqual((a, b), render_word_pair(TASK, (A, B)))
        again, different = render_word_pair(TASK, (A, replace(B, paragraphs=("更换乙的合成标记",))))
        self.assertEqual(again, a)
        self.assertNotEqual(different.content, b.content)
        self.assertEqual(read_package(different.content)[1:], ("更换乙的合成标记",))

    def test_no_prose_or_inferred_split(self):
        for sections in (A.title + "\n\n" + B.title, (A,), [A, B], (A, B, A),
                         (A, {"title": B.title, "paragraphs": B.paragraphs}), (A, replace(B, paragraphs="合并回答"))):
            with self.subTest(value=type(sections).__name__), self.assertRaises(ValueError):
                render_word_pair(TASK, sections)

    def test_wrong_task_or_mixed_section_is_rejected(self):
        for task, sections in ((None, (A, B)), ("x" * 32, (A, B)), (OTHER, (A, B)),
                               (TASK, (A, replace(B, task_id=OTHER)))):
            with self.subTest(task=task), self.assertRaises(ValueError):
                render_word_pair(task, sections)

    def test_aliases_of_title_or_body_are_rejected_even_after_renaming(self):
        left = WordSection(TASK, "Report A", (" X ", "Y"))
        for right in (left, replace(B, title="　ＲＥＰＯＲＴ  a "), replace(B, paragraphs=("x   Ｙ",))):
            with self.subTest(title=right.title), self.assertRaises(ValueError):
                render_word_pair(TASK, (left, right))

    def test_invalid_second_section_rejected_before_any_package_written(self):
        for right in (replace(B, title=" "), replace(B, title="甲" * 86),
                      replace(B, paragraphs=()), replace(B, paragraphs=(" ",)),
                      replace(B, paragraphs=("甲" * 1366,)), replace(B, paragraphs=("x",) * 33),
                      replace(B, paragraphs=("x" * 4096,) * 5),
                      replace(B, paragraphs=("a\x00b",)), replace(B, paragraphs=("a\u202eb",)),
                      replace(B, paragraphs=("a\ud800b",)), replace(B, paragraphs=("a\uffffb",)),
                      replace(B, paragraphs=("a\nb",)), replace(B, paragraphs=("a\u2028b",)),
                      replace(B, keep_with_next=(-1,)), replace(B, keep_with_next=(len(B.paragraphs)-1,))):
            with self.subTest(fields=(len(right.title), len(right.paragraphs))), patch("paired_docx._package") as make:
                with self.assertRaises(ValueError):
                    render_word_pair(TASK, (A, right))
                make.assert_not_called()

    def test_exact_utf8_limit_and_escaped_xml_size_remain_bounded(self):
        section = WordSection(TASK, "A", ("&" * 4096,) * 4 + ("<" * 4095,))
        a, _ = render_word_pair(TASK, (section, B))
        self.assertLess(len(a.content), 128 * 1024)
        self.assertEqual(read_package(a.content)[1:], section.paragraphs)

    def test_second_packaging_failure_exposes_no_partial_pair(self):
        with patch("paired_docx._package", side_effect=[b"internal first item", OSError("injected")]) as make:
            with self.assertRaises(OSError):
                render_word_pair(TASK, (A, B))
            self.assertEqual(make.call_count, 2)

"""Exact, local Workbench acceptance for explicit mixed version-field changes.

Run: python3 -B -m unittest -v test_attachment_mixed_version
Uses synthetic originals and a private in-memory Inbox; no model or network.
"""
from contextlib import closing
from hashlib import sha256
from io import BytesIO
from threading import RLock
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from xml.sax.saxutils import escape
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from docx_evidence import read_docx
from inbox import Inbox
from openqa_publication import ATTACHMENT_WITHHELD_MODE, project_attachment_result
from result_export import render_markdown
from server import Problem, Workbench


_INSTRUCTION = "按版本比较这四份附件的「负责人」"
_LOOSE = "按版本比较这些附件的「负责人」"
_ENGLISH = 'Compare changes to "负责人" by version across four attachments.'
_WORD = "同名.docx"
_TEXT = "同名.txt"
_LATER = ("\ufeff备注：负责人：雨杉\r\n版本号：2.10\r\n"
          "负责人：雨杉\r\n负责人：雨杉\r\n").encode()
_EARLIER = "备注：Version: v2.2\nVersion: v2.2\n负责人：青石\n".encode()


def _p(*chunks):
    return "<w:p>" + "".join(f'<w:r><w:t xml:space="preserve">{escape(s)}</w:t></w:r>'
                            for s in chunks) + "</w:p>"


def _word_xml(*body_parts):
    body = "".join(body_parts)
    parts = {
        "[Content_Types].xml": '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Override PartName="/word/document.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>',
        "_rels/.rels": '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="main" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/'
        'officeDocument" Target="word/document.xml"/></Relationships>',
        "word/document.xml": '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f'<w:body>{body}</w:body></w:document>',
    }
    output = BytesIO()
    with ZipFile(output, "w") as target:
        for name, text in parts.items():
            target.writestr(ZipInfo(name, (2020, 1, 1, 0, 0, 0)), text, compress_type=ZIP_DEFLATED)
    return output.getvalue()



def _word(*paragraphs):
    return _word_xml(*(_p(s) for s in paragraphs))


def _text_ref(raw, slot, n, name=_TEXT):
    lines = raw.split(b"\n")
    left = sum(len(line) + 1 for line in lines[:n - 1])
    quote = lines[n - 1].removesuffix(b"\r")
    if n == 1 and quote.startswith(b"\xef\xbb\xbf"):
        left += 3
        quote = quote[3:]
    reference = f"附件 {slot} · {name} · 第 {n} 行 · UTF-8 字节 [{left},{left + len(quote)})"
    return reference, quote.decode("utf-8")


def _word_ref(slot, n):
    return f"附件 {slot} · {_WORD} · word/document.xml · 正文第 {n} 段"


class MixedVersionAcceptance(unittest.TestCase):
    def setUp(self):
        trap = patch("server.ask_model", side_effect=AssertionError("model invoked"))
        self.provider = trap.start()
        self.addCleanup(trap.stop)
        self.earlier_word = _word("Version: 2.2", "", "负责人：青石")
        self.later_word = _word_xml(_p("版本：", "V2.10"), _p(""), _p("负责", "人：雨杉"))
        self.records = ((_TEXT, _LATER), (_WORD, self.earlier_word),
                        (_TEXT, _EARLIER), (_WORD, self.later_word))

    def tearDown(self):
        self.provider.assert_not_called()

    def process(self, records, instruction=_INSTRUCTION, *, scope=None, mutate=None, manual=False):
        scope = scope or Workbench.scope("mixed-version-regression")
        with closing(Inbox(":memory:")) as inbox:
            task = inbox.begin(scope, instruction, None if manual else len(records))
            for n, (name, raw) in enumerate(records, 1):
                inbox.receive(scope, str(n), name, raw)
            if manual:
                inbox.start(scope, task)
            self.assertEqual(inbox.status(scope, task)["state"], "queued")
            self.assertEqual(len(inbox.jobs()), 1)
            if mutate:
                mutate(inbox._db, task)
            owner = SimpleNamespace(core=inbox, db=inbox._db, scope=Workbench.scope,
                                    lock=RLock(), model="provider-must-not-be-used")
            result, projection = Workbench._process(owner, task, scope)
            self.assertIsNone(projection)
        manifest = [{"filename": name, "sha256": sha256(raw).hexdigest()} for name, raw in records]
        self.assertEqual(result["files"], manifest)
        checked = project_attachment_result(result)
        exported = render_markdown(checked, [entry | {"size": len(raw)}
                                            for entry, (_, raw) in zip(manifest, records, strict=True)]).decode()
        self.assertIn(result["text"], exported)
        return checked, exported

    def no_claim(self, result, *additional):
        self.assertTrue(result["text"].startswith("未给出版本变化：")
                        or result["mode"] == ATTACHMENT_WITHHELD_MODE)
        for term in ("字段版本对照", "相邻可核对版本", "原文：", "雨杉", "南杏", "青石", *additional):
            self.assertNotIn(term, result["text"])

    def test_exact_mixed_gold_ordered_versions_and_original_slots(self):
        self.assertEqual(read_docx(self.later_word), ("版本：V2.10", "", "负责人：雨杉"))
        positive, exported = self.process(self.records)
        self.assertEqual(positive.keys(), {"mode", "text", "files"})
        self.assertEqual(positive["mode"], "literal-fields")
        self.assertIn("2.2 → 2.10：变化", positive["text"])
        self.assertIn("版本 2.2 · 附件 2、附件 3（同版同值）：青石", positive["text"])
        self.assertIn("版本 2.10 · 附件 1、附件 4（同版同值）：雨杉", positive["text"])
        self.assertIn("不判断哪份有效", positive["text"])
        self.assertEqual(positive, self.process(self.records, _ENGLISH)[0])
        markers = []
        for slot, (name, raw) in enumerate(self.records, 1):
            for title, coord in zip(("版本依据", "字段依据"), (1, 3) if name == _WORD else (2, 3)):
                ref, quote = ((_word_ref(slot, coord), read_docx(raw)[coord - 1]) if name == _WORD
                              else _text_ref(raw, slot, coord))
                marker = f"{title}：{ref}\n原文：{quote}\nSHA-256：{sha256(raw).hexdigest()}"
                self.assertIn(marker, exported)
                markers.append(positive["text"].index(marker))
        self.assertEqual(markers, sorted(markers))
        self.assertEqual(positive["text"].count("原文："), 8)
        self.assertEqual(positive["text"].count("UTF-8 字节"), 4)
        self.assertEqual(positive["text"].count("word/document.xml"), 4)
        self.assertNotIn("原文：备注", positive["text"])

    def test_equal_version_contradiction_across_formats_is_all_or_none(self):
        contradictory = _word("Version: V2.10", "", "负责人：南杏")
        result, exported = self.process((*self.records[:3], (_WORD, contradictory)))
        self.no_claim(result)
        self.assertIn("同一版本的原文字段值冲突，不代选", exported)
        for n in (2, 3):
            self.assertIn(_text_ref(_LATER, 1, n)[0], exported)
        for n in (1, 3):
            self.assertIn(_word_ref(4, n), exported)
        for raw in (_LATER, contradictory):
            self.assertIn(f"SHA-256：{sha256(raw).hexdigest()}", result["text"])

    def test_unsupported_word_rejects_even_after_both_valid_keys(self):
        p = (_p("版本：V2.10"), _p("负责人：雨杉"))
        bad_layouts = {
            "hidden": '<w:p><w:r><w:rPr><w:vanish/></w:rPr><w:t>负责人：南杏</w:t></w:r></w:p>',
            "revision": '<w:p><w:ins><w:r><w:t>负责人：南杏</w:t></w:r></w:ins></w:p>',
            "table": "<w:tbl/>",
            "prose": _p("以下仅为其他示例"),
            "quote": _p("> 负责人：南杏"),
            "invalid-key-padding": _p("负责人\u00a0：南杏"),
        }
        for issue, extra in bad_layouts.items():
            with self.subTest(issue=issue):
                self.no_claim(self.process((*self.records[:3], (_WORD, _word_xml(*p, extra))))[0])
        self.no_claim(self.process((*self.records[:3], (_WORD, b"bad package")))[0])

    def test_missing_duplicate_pending_or_segment_mismatch_rejects_whole_batch(self):
        bad = [
            (_word("Version: V2.10", "", "备注：负责人：雨杉"), "精确字段缺失"),
            (_word("Version: V2.10", "负责人", "：雨杉"), "Word 正文无法核对"),
            (_word("Version: V2.10", "负责人：雨杉", "负责人：南杏"), "第 2 段和第 3 段的值冲突"),
            (_word("Version: V2.10", "版本号：v2.2", "负责人：雨杉"), "第 1 段和第 2 段的值冲突"),
            (_word("Version: V2.10", "版本号：v02.10", "负责人：雨杉"), "第 2 段的值为空或格式无效"),
            (_word("Version: V2.10", "负责人：雨杉", "负责人：待核实"), "第 3 段的值为空、占位或过长"),
            (_word("Version: 2.10.0", "负责人：雨杉"), "版本格式的段数不一致"),
        ]
        for raw, reason in bad:
            with self.subTest(reason=reason):
                result = self.process((*self.records[:3], (_WORD, raw)))[0]
                self.no_claim(result)
                self.assertIn(reason, result["text"])
        broken_text = _LATER + b"\n> possible later issue"
        self.no_claim(self.process(((_TEXT, broken_text), *self.records[1:]))[0])

    def test_digest_drift_or_lost_queued_original_cannot_publish(self):
        for statement, code in (("UPDATE files SET content=x'4142' WHERE batch_id=? AND event_id='4'", 500),
                                ("DELETE FROM files WHERE batch_id=? AND event_id='4'", 409)):
            with self.subTest(code=code):
                with self.assertRaises(Problem) as raised:
                    self.process(self.records, mutate=lambda db, task: db.execute(statement, (task,)))
                self.assertEqual(raised.exception.status, code)
        self.no_claim(self.process(self.records[:3])[0])

    def test_complete_manual_seal_allows_review(self):
        original_rows = (self.records[0], self.records[2], self.records[3])
        valid, _ = self.process(original_rows, _LOOSE, manual=True)
        self.assertEqual(valid["text"].count("原文："), 6)

    def test_manual_seal_blocks_lost_last_word_and_slot_replacement(self):
        original_rows = (self.records[0], self.records[2], self.records[3])
        for statement in ("DELETE FROM files WHERE batch_id=? AND event_id='3'",
                          "UPDATE files SET filename='substituted.txt' WHERE batch_id=? AND event_id='1'",
                          "UPDATE files SET seq=seq+30 WHERE batch_id=? AND event_id='1'",
                          "DELETE FROM outbox WHERE batch_id=?"):
            with self.subTest(statement=statement), self.assertRaises(Problem) as raised:
                self.process(original_rows, _LOOSE, manual=True,
                             mutate=lambda db, task: db.execute(statement, (task,)))
            self.assertEqual(raised.exception.status, 409)
            self.assertIn("已封存的任务清单", raised.exception.text)

    def test_oversized_single_quote_and_complete_report_are_not_truncated(self):
        oversized = _word("Version: V2.10", "负责人：" + "截" * 900)
        single = self.process((*self.records[:3], (_WORD, oversized)))[0]
        self.no_claim(single, "截截截")
        self.assertIn("第 2 段的值为空、占位或过长", single["text"])
        long = tuple((_WORD if n % 2 else _TEXT,
                      _word(f"版本：3.{n}", "负责人：" + "证" * 630) if n % 2 else
                      f"版本：3.{n}\n负责人：{('证' * 630)}".encode()) for n in range(14))
        many = self.process(long, _LOOSE)[0]
        self.no_claim(many, "证证证")
        self.assertIn("完整的跨格式引文超过结果核对上限", many["text"])

    def test_other_attachments_instructions_and_external_still_withhold(self):
        for rows, instruction in (
            (self.records, "说一下这些文件哪个版本应该生效"),
            (self.records, _INSTRUCTION + "并总结所有变化"),
            (self.records, "按版本号排序"),
            ((self.records[1], self.records[3]), _LOOSE),
            ((*self.records[:3], ("unsupported.csv", b"version,owner\n1,x")), _LOOSE),
            ((*self.records[:3], ("unsupported.xlsx", b"unused office")), _LOOSE),
        ):
            with self.subTest(instruction=instruction, filenames=[x[0] for x in rows]):
                result = self.process(rows, instruction)[0]
                self.no_claim(result)
                self.assertEqual(result["mode"], ATTACHMENT_WITHHELD_MODE)
        with self.assertRaises(Problem) as raised:
            self.process(self.records, scope=("feishu", "test", "room", "thread", "author"))
        self.assertEqual(raised.exception.status, 409)

    def test_pure_text_contract_retains_text_refs_and_sorted_output(self):
        rows = ((_TEXT, _LATER), ("same.MD", _EARLIER), ("same.LOG", b"Version: V2.10\n" +
                "负责人：雨杉".encode()))
        result, _ = self.process(rows, _LOOSE)
        body = result["text"]
        self.assertIn("v2.2 → 2.10：变化", body)
        self.assertEqual(body.count("UTF-8 字节"), 6)
        self.assertNotIn("word/document.xml", body)
        self.assertLess(body.index("版本依据：附件 2"), body.index("版本依据：附件 1"))


if __name__ == "__main__":
    unittest.main()

"""Respect the scale of literal rates when projecting source excerpts."""
import json
from hashlib import sha256
from unittest import TestCase
from xml.sax.saxutils import escape

from attachment_model_projection import project_reply
from attachment_typed_projection import project_typed_reply
from evidence.office.docx_fixture import document
from test_xlsx_intake import packed, parts, sheet


QUESTION = "请摘录盘点记录里的损耗率与备用读数原文。".encode()
LOCS = ({"kind": "text_line", "line": 2}, {"kind": "word_paragraph", "paragraph": 3},
        {"kind": "xlsx_cell", "sheet": "项目", "address": "D5"})


def project(literal, value, typed):
    cell = f'<row r="5"><c r="D5" t="inlineStr"><is><t>{escape(literal)}</t></is></c></row>'
    source = (("复点记录.txt", ("南区\n" + literal + "\n").encode()),
              ("复点记录.docx", document("交接表", "台账", literal)),
              ("复点记录.xlsx", packed(parts(sheet(cell)))))
    originals = tuple((name, data, sha256(data).hexdigest()) for name, data in source)
    if typed:
        fn = project_typed_reply
        refs = [{"slot": i, "locator": loc} for i, loc in enumerate(LOCS, 1)]
    else:
        fn, originals, refs = project_reply, originals[:1], [{"slot": 1, "line": 2}]
    raw = json.dumps({"status": "answer", "claims": [{"value": value, "citations": refs}]},
                     ensure_ascii=False)
    return fn(QUESTION, originals, raw, sealed_manifest=tuple((n, h) for n, _, h in originals),
              question_sha256=sha256(QUESTION).hexdigest()), originals


class RateExcerpt(TestCase):
    def test_bare_number_cannot_drop_a_spaced_scale_mark(self):
        for gap, suffix in ((" ", "%"), ("  ", "％"), (" ", "‰"), (" ", "‱"), ("\u202f", "%")):
            literal = f"复点损耗率：7.25{gap}{suffix}"
            for value in ("7.25", suffix):
                for typed in (False, True):
                    with self.subTest(typed=typed, sep=repr(gap), suffix=suffix, value=value):
                        card, _ = project(literal, value, typed)
                        self.assertEqual((card.kind, card.receipt()["groups"]), ("unavailable", []))

    def test_full_rate_and_independent_bare_reading_keep_exact_byte_coordinates(self):
        literal = "复点损耗率：7.25 ‰；备用读数：7.25"
        for value, pos in (("7.25 ‰", literal.index("7.25")), ("7.25", literal.rindex("7.25"))):
            for typed in (False, True):
                with self.subTest(typed=typed, value=value):
                    card, originals = project(literal, value, typed)
                    self.assertEqual(card.kind, "source_excerpts")
                    group, = card.receipt()["groups"]
                    self.assertEqual(len(group), 3 if typed else 1)
                    for i, a in enumerate(group):
                        self.assertEqual(a["slot"], i + 1)
                        start = len(literal[:pos].encode())
                        if typed:
                            self.assertEqual(a["locator"], LOCS[i])
                            data, lo, hi = literal.encode(), a["unit_utf8_start"], a["unit_utf8_end"]
                        else:
                            self.assertEqual(a["line"], 2)
                            start += len("南区\n".encode())
                            data, lo, hi = originals[0][1], a["byte_start"], a["byte_end"]
                        self.assertEqual((lo, hi, data[lo:hi]), (start, start + len(value.encode()), value.encode()))

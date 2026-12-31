"""Fresh local originals and hand-authored candidates; no model or blind data."""
from hashlib import sha256
import json
from unittest import TestCase
from xml.sax.saxutils import escape

from attachment_model_projection import project_reply
from attachment_typed_projection import project_typed_reply
from evidence.office.docx_fixture import document
from test_xlsx_intake import packed, parts, sheet


_Q = "请从交接记录里摘出所选的原文字面。".encode()
_TYPED_REFS = (
    {"slot": 1, "locator": {"kind": "text_line", "line": 2}},
    {"slot": 2, "locator": {"kind": "word_paragraph", "paragraph": 2}},
    {"slot": 3, "locator": {"kind": "xlsx_cell", "sheet": "项目", "address": "B7"}},
)


def originals(line):
    cell = f'<row r="7"><c r="B7" t="inlineStr"><is><t>{escape(line)}</t></is></c></row>'
    data = (("雾桥日记.txt", ("日结摘记\n" + line + "\n").encode()),
            ("岚湾交接.docx", document("交班记录", line)),
            ("清渠台账.xlsx", packed(parts(sheet(cell)))))
    return tuple((n, d, sha256(d).hexdigest()) for n, d in data)


def inspect(rows, value, refs, *, typed):
    proposal = {"status": "answer", "claims": [{"value": value, "citations": refs}]}
    return (project_typed_reply if typed else project_reply)(
        _Q, rows, json.dumps(proposal, ensure_ascii=False),
        sealed_manifest=tuple((n, h) for n, _, h in rows), question_sha256=sha256(_Q).hexdigest())


class NonbreakingDigitGroups(TestCase):
    def test_prefix_and_suffix_of_grouped_amount_are_not_standalone(self):
        for space in ("\u00a0", "\u202f"):
            rows = originals("实收款：18" + space + "730,45")
            for value in ("18", "730,45"):
                for typed in (False, True):
                    with self.subTest(separator=hex(ord(space)), value=value, typed=typed):
                        projection = (inspect(rows, value, _TYPED_REFS, typed=True) if typed else
                                      inspect(rows[:1], value, [{"slot": 1, "line": 2}], typed=False))
                        self.assertEqual(projection.kind, "unavailable")
                        self.assertEqual(projection.receipt()["groups"], [])
                        self.assertNotIn(value, projection.owner_text)

    def test_standalone_amount_still_has_exact_original_offsets_in_each_format(self):
        for space in ("\u00a0", "\u202f"):
            line = "实收款：" + space + "730,45"
            rows = originals(line)
            for typed in (False, True):
                with self.subTest(separator=hex(ord(space)), typed=typed):
                    projection = (inspect(rows, "730,45", _TYPED_REFS, typed=True) if typed else
                                  inspect(rows[:1], "730,45", [{"slot": 1, "line": 2}], typed=False))
                    self.assertEqual(projection.kind, "source_excerpts")
                    anchors, = projection.receipt()["groups"]
                    self.assertEqual(len(anchors), 3 if typed else 1)
                    for index, a in enumerate(anchors):
                        if typed:
                            self.assertEqual((a["slot"], a["locator"]),
                                             (index + 1, _TYPED_REFS[index]["locator"]))
                            quoted = line.encode()[a["unit_utf8_start"]:a["unit_utf8_end"]]
                        else:
                            quoted = rows[0][1][a["byte_start"]:a["byte_end"]]
                        self.assertEqual(quoted, b"730,45")

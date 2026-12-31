"""An explicit comparison operator is part of a quoted numeric threshold."""
from hashlib import sha256
import json
from unittest import TestCase
from xml.sax.saxutils import escape

from attachment_model_projection import project_reply
from attachment_typed_projection import project_typed_reply
from evidence.office.docx_fixture import document
from test_xlsx_intake import packed, parts, sheet


_QUESTION = "请摘录三份复核记录中的限值原文。".encode()
_LOCS = ({"kind": "text_line", "line": 3},
         {"kind": "word_paragraph", "paragraph": 2},
         {"kind": "xlsx_cell", "sheet": "项目", "address": "C9"})


def _rows(literal):
    cell = f'<row r="9"><c r="C9" t="inlineStr"><is><t>{escape(literal)}</t></is></c></row>'
    entries = (("照泉复核.txt", ("交接\n午班\n" + literal + "\n").encode()),
               ("林台复测.docx", document("复测记录", literal)),
               ("湾口偏差.xlsx", packed(parts(sheet(cell)))))
    return tuple((name, data, sha256(data).hexdigest()) for name, data in entries)


def _project(rows, value, typed):
    if typed:
        fn = project_typed_reply
        refs = [{"slot": s, "locator": loc} for s, loc in enumerate(_LOCS, 1)]
    else:
        fn, rows = project_reply, rows[:1]
        refs = [{"slot": 1, "line": 3}]
    candidate = {"status": "answer", "claims": [{"value": value, "citations": refs}]}
    return fn(_QUESTION, rows, json.dumps(candidate, ensure_ascii=False),
              sealed_manifest=tuple((n, h) for n, _, h in rows),
              question_sha256=sha256(_QUESTION).hexdigest())


class ComparatorExcerpts(TestCase):
    def test_numeric_threshold_cannot_be_displayed_without_its_comparator(self):
        for expression, partial in (("≤ 43.75", "43.75"), ("<=43.75", "43.75"),
                                    ("≥ -43.75", "-43.75"), ("!= 43.75", "43.75"),
                                    ("≈  .375", ".375"), ("＜　９", "９")):
            rows = _rows("复核偏差门限：" + expression)
            for typed in (False, True):
                with self.subTest(expression=expression, typed=typed):
                    card = _project(rows, partial, typed)
                    self.assertEqual((card.kind, card.receipt()["groups"]), ("unavailable", []))
                    self.assertNotIn(partial, card.owner_text)

    def test_full_thresholds_and_standalone_measurements_keep_exact_positions(self):
        for expression, value in (("≤ 43.75", "≤ 43.75"), ("<=43.75", "<=43.75"),
                                  ("≥ -43.75", "≥ -43.75"), ("实测 = 43.75", "43.75")):
            line = "复核偏差：" + expression
            rows = _rows(line)
            for typed in (False, True):
                with self.subTest(expression=expression, typed=typed):
                    card = _project(rows, value, typed)
                    self.assertEqual(card.kind, "source_excerpts")
                    group, = card.receipt()["groups"]
                    self.assertEqual(len(group), 3 if typed else 1)
                    for idx, a in enumerate(group):
                        self.assertEqual(a["slot"], idx + 1)
                        if typed:
                            self.assertEqual(a["locator"], _LOCS[idx])
                            data, lo, hi = line.encode(), a["unit_utf8_start"], a["unit_utf8_end"]
                        else:
                            self.assertEqual(a["line"], 3)
                            data, lo, hi = rows[0][1], a["byte_start"], a["byte_end"]
                        self.assertEqual(data[lo:hi], value.encode())

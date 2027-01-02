"""Do not turn a measured value with explicit uncertainty into an exact one."""
from unittest import TestCase

from test_attachment_comparator_excerpts import _LOCS, _project, _rows


class UncertaintyExcerpts(TestCase):
    def test_partial_center_and_tolerance_are_not_independent_original_measurements(self):
        for center, gap, tolerance in (("12.5", " ", "0.3"), ("−12.5", "", "0.3"),
                                       ("12", "\u202f", ".25")):
            full = center + gap + "±" + gap + tolerance
            rows = _rows("复测结果：" + full)
            for value in (center, tolerance, "±" + gap + tolerance, center + gap + "±"):
                for typed in (False, True):
                    with self.subTest(full=full, value=value, typed=typed):
                        card = _project(rows, value, typed)
                        self.assertEqual((card.kind, card.receipt()["groups"]), ("unavailable", []))

    def test_full_measurement_and_separate_bare_reading_keep_their_exact_originals(self):
        line = "尺寸复测：12.5 ± 0.3；独立读数：12.5"
        rows = _rows(line)
        for val, start in (("12.5 ± 0.3", line.index("12.5")), ("12.5", line.rindex("12.5"))):
            for typed in (False, True):
                with self.subTest(value=val, typed=typed):
                    card = _project(rows, val, typed)
                    self.assertEqual(card.kind, "source_excerpts")
                    refs, = card.receipt()["groups"]
                    self.assertEqual(len(refs), 3 if typed else 1)
                    for idx, ref in enumerate(refs):
                        self.assertEqual(ref["slot"], idx + 1)
                        offset = len(line[:start].encode())
                        if typed:
                            self.assertEqual(ref["locator"], _LOCS[idx])
                            raw = line.encode()
                            lo, hi = ref["unit_utf8_start"], ref["unit_utf8_end"]
                        else:
                            self.assertEqual(ref["line"], 3)
                            offset += len("交接\n午班\n".encode())
                            raw = rows[0][1]
                            lo, hi = ref["byte_start"], ref["byte_end"]
                        self.assertEqual((lo, hi, raw[lo:hi]), (offset, offset + len(val.encode()), val.encode()))

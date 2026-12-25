"""Whole-batch local synthetic originals. No connection, live file, or model."""
from dataclasses import FrozenInstanceError
from hashlib import sha256
from io import BytesIO
import json
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZIP_STORED, ZipFile

from attachment_typed_sources import (
    MAX_OFFICE_RAW_BYTES, MAX_TXT_RAW_BYTES, MAX_UNITS, MAX_UNIT_BYTES,
    TypedSourceError, pack_sources, wire_sources,
)
from evidence.office.docx_fixture import document
from test_xlsx_intake import parts, packed, sheet


def src(name, b):
    return name, b, sha256(b).hexdigest()


def pins(*rows):
    return tuple((n, digest) for n, _, digest in rows)


def pack(*rows):
    return pack_sources(rows, sealed_manifest=pins(*rows))


def book(literal="001.200"):
    body = f'<row r="19"><c r="G19"><v>{literal}</v></c></row>'
    return packed(parts(sheet(body)))


def limit_word():
    # A valid, full-size ZIP_STORED original. Trailing XML whitespace is
    # uninteresting package overhead, never an alternative display string.
    with ZipFile(BytesIO(document("甲"))) as archive:
        chunks = {name: archive.read(name) for name in archive.namelist()}
    def stored():
        output = BytesIO()
        with ZipFile(output, "w", compression=ZIP_STORED) as archive:
            for name, b in chunks.items():
                archive.writestr(name, b)
        return output.getvalue()
    chunks["[Content_Types].xml"] += b" " * (MAX_OFFICE_RAW_BYTES - len(stored()))
    return stored()


class TypedSourcesTest(TestCase):
    def test_order_same_basename_and_three_distinct_source_positions(self):
        rows = (src("一.TXT", "首行\n\n  保留\t空格  \n".encode()),
                src("报价.docx", document("字一", "", "  字三  ")),
                src("数表.xlsx", book()),
                src("报价.docx", document("另一份同名")))
        result = pack(*rows)
        out = wire_sources(result)
        self.assertEqual(list(range(1, 5)), [s["slot"] for s in out])
        self.assertEqual([n for n, b, d in rows], [s["name"] for s in out])
        self.assertEqual([d for n, b, d in rows], [s["sha256"] for s in out])
        self.assertEqual(["txt", "docx", "xlsx", "docx"], [s["format"] for s in out])
        self.assertEqual(out, json.loads(json.dumps(out)))
        self.assertEqual([{"locator": {"kind": "text_line", "line": i}, "text": t}
                          for i, t in enumerate(("首行", "", "  保留\t空格  "), 1)], out[0]["units"])
        self.assertEqual({"locator": {"kind": "word_paragraph", "paragraph": 3}, "text":"  字三  "},
                         out[1]["units"][1])
        self.assertEqual([{"locator": {"kind": "xlsx_cell", "sheet": "项目", "address": "G19"},
                           "text": "001.200", "cell_type":"number"}], out[2]["units"])
        self.assertEqual([{"locator": {"kind": "word_paragraph", "paragraph": 1},
                           "text": "另一份同名"}], out[3]["units"])
        for s in out:
            self.assertEqual(set(s), {"name", "slot", "sha256", "format", "units"})

    def test_immutable_pack_mutable_wire_is_a_copy_and_repr_omits_literals(self):
        source, = pack(src("私有.xlsx", book()))
        unit, = source.units
        with self.assertRaises(FrozenInstanceError):
            source.slot = 3
        with self.assertRaises(FrozenInstanceError):
            unit.literal = "replace"
        with self.assertRaises(FrozenInstanceError):
            unit.locator.address = "C3"
        self.assertIsInstance(source.units, tuple)
        self.assertNotIn("私有", repr(source))
        self.assertNotIn("001.200", repr(unit))
        self.assertNotIn("项目", repr(unit.locator))
        out, = wire_sources((source,))
        out["units"][0]["locator"]["address"] = "Q99"
        fresh, = wire_sources((source,))
        self.assertEqual(fresh["units"][0]["locator"]["address"], "G19")

    def test_independent_manifest_preflight_no_open_if_order_or_digest_changes(self):
        a = src("同名.docx", document("甲")); b = src("同名.docx", document("乙"))
        for rows, pin in (((a,b),pins(b,a)), ((a,b),pins(a)), ((a,),pins(a,b)),
                          ((a,(b[0],a[1],b[2])),pins(a,b)), ((a,(b[0],bytearray(b[1]),b[2])),pins(a,b)),
                          ((a,b),[pins(a)[0],pins(b)[0]]), ((a,b),((*pins(a)[0],),["B", "X"])),
                          ((a,b),pins(a,("other.docx",b[1],b[2]))),
                          (((a[0],a[1],a[2].upper()),),((a[0],a[2].upper()),))):
            with self.subTest(), patch("attachment_typed_sources.read_office_units") as reader:
                with self.assertRaises(TypedSourceError):
                    pack_sources(rows, sealed_manifest=pin)
                reader.assert_not_called()

    def test_bad_sibling_always_withholds_no_paths_content_or_partial_evidence(self):
        valid = src("报价.docx", document("xxxx-private-literal-xxxx"))
        cases = [
            ("x.pdf", b"unsupported"), ("../x.txt", b"x"), ("a:b.txt", b"x"),
            ("x\u200e.txt", b"x"), ("x.txt", b"\xff"), ("x.txt", b"x\r\ny"),
            ("x.txt", "x\u202ey".encode()), ("x.txt", b"\t\n"), ("x.txt", b""),
            ("x.xlsx", document("wrong type")), ("x.docx", book()),
            ("x.xlsx", packed(parts(sheet('<row r="2"><c r="C2"><f>1+1</f><v>2</v></c></row>')))),
            ("x.docx", document(body='<w:p><w:r><w:rPr><w:vanish/></w:rPr>'
                                      '<w:t>hidden</w:t></w:r></w:p>')),
        ]
        for n, content in cases:
            with self.subTest(name=n), self.assertRaises(TypedSourceError) as caught:
                pack(valid, src(n, content))
            self.assertEqual(caught.exception.slot, 2)
            self.assertNotIn("private", str(caught.exception))
            self.assertNotIn(n, str(caught.exception))

    def test_complete_batch_count_raw_limits_and_inclusive_total(self):
        one = src("满.docx", limit_word())
        self.assertEqual(len(one[1]), MAX_OFFICE_RAW_BYTES)
        self.assertEqual([len(i.units) for i in pack(*(one,) * 4)], [1, 1, 1, 1])
        txt = src("x.txt", b"x")
        self.assertEqual(len(pack(*(txt,) * 7, one)), 8)
        for rows in ((), (txt,) * 8 + (one,), (one,) * 4 + (txt,),
                     (src("x.docx", one[1] + b"x"),),
                     (src("x.txt", b"x" * (MAX_TXT_RAW_BYTES + 1)),)):
            with self.subTest(n=len(rows)), patch("attachment_typed_sources.read_office_units") as reader:
                with self.assertRaises(TypedSourceError):
                    pack(*rows)
                reader.assert_not_called()
        full_txt = (b"a" * 2047 + b"\n") * 4
        self.assertEqual(len(full_txt), MAX_TXT_RAW_BYTES)
        self.assertEqual(len(pack(src("x.txt", full_txt), one)[0].units), 4)

    def test_utf8_byte_limit_unit_count_and_batch_aggregate_include_all_formats(self):
        t = src("满.txt", b"x\n" * (MAX_UNITS - 2)); w = src("一.docx", document("甲"))
        x = src("一.xlsx", book("1"))
        self.assertEqual(sum(len(s.units) for s in pack(t,w,x)), MAX_UNITS)
        a = "甲" * 682 + "ab"  # 2048 bytes, not 2048 characters.
        self.assertEqual(len(a.encode()), MAX_UNIT_BYTES)
        large = src("大.docx", document(*([a]*7)))
        txt = src("行.txt", a.encode())
        self.assertEqual(len(pack(large, txt)), 2)
        for rows in ((t,w,x,x), (large,txt,x), (src("行.txt", (a+"c").encode()), w),
                     (x,src("长.docx", document(a+"c")))):
            with self.subTest(n=len(rows)), self.assertRaisesRegex(TypedSourceError, "over_budget"):
                pack(*rows)

    def test_fresh_native_writer_default_files_and_custom_style_reject_mixed_whole(self):
        # Optional producers for realistic ZIP profiles; runtime has no
        # python-docx/openpyxl dependency. Other tests use standalone fixtures.
        try:
            import docx
            import openpyxl
            from docx.shared import RGBColor
        except ImportError:
            self.skipTest("optional actual Office writers unavailable")
        if (docx.__version__, openpyxl.__version__) != ("1.2.0", "3.1.5"):
            self.skipTest("unsupported producer default profiles")
        def saved(name, obj):
            buf = BytesIO()
            obj.save(buf)
            return src(name, buf.getvalue())
        doc = docx.Document()
        doc.add_paragraph("")
        doc.add_paragraph("真正段落一")
        book = openpyxl.Workbook()
        book.active.title = "清单"
        book.active["C7"] = "真正单元格"
        text = src("三.txt", b"seen")
        a = saved("甲.docx", doc)
        b = saved("乙.xlsx", book)
        wires = wire_sources(pack(text, a, b))
        self.assertEqual(wires[1]["units"], [{"locator": {"kind":"word_paragraph", "paragraph":2},
                                              "text":"真正段落一"}])
        self.assertEqual(wires[2]["units"], [{"locator":{"kind":"xlsx_cell","sheet":"清单","address":"C7"},
                                              "text":"真正单元格","cell_type":"text"}])
        doc.styles["Normal"].font.color.rgb = RGBColor.from_string("FFFFFF")
        with self.assertRaises(TypedSourceError) as changed:
            pack(text, saved("甲.docx",doc), b)
        self.assertEqual(changed.exception.slot, 2)
        book.active["C7"].number_format = ";;;"
        with self.assertRaises(TypedSourceError) as changed:
            pack(text, a, saved("乙.xlsx",book))
        self.assertEqual(changed.exception.slot, 3)

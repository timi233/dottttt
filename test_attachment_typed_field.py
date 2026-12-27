"""Fresh synthetic fixtures for the pure, offline, complete-batch field feature."""
from hashlib import sha256
from io import BytesIO
from unittest import TestCase, skipUnless
from unittest.mock import patch
from attachment_typed_field import check_typed_field
from evidence.office.docx_fixture import document
from test_xlsx_intake import packed, parts, sheet

try:
    import docx
    import openpyxl
except ImportError:
    docx = openpyxl = None


def src(n, b):
    return n, b, sha256(b).hexdigest()


def txt(text, name="盘点.txt"):
    return src(name, text.encode())


def word(*ps, name="交接.docx"):
    return src(name, document(*ps))


def book_xml(body, secondary=None):
    return src("清单.xlsx", packed(parts(sheet(body), secondary=sheet(secondary) if secondary else None)))


def cols(n, a=None, b=None, *, qty=None):
    cells = "".join(f'<c r="{col}{n}" t="inlineStr"><is><t>{v}</t></is></c>'
                    for col,v in (("A",a),("B",b)) if v is not None)
    if qty is not None:
        cells += f'<c r="B{n}" t="n"><v>{qty}</v></c>'
    return f'<row r="{n}">{cells}</row>'

def typed_row(n, key, kind, literal):
    # Actual bounded OOXML constant cells, not a substituted parser result.
    return cols(n, key).replace("</row>", f'<c r="B{n}" t="{kind}"><v>{literal}</v></c></row>')


HEAD = cols(1, "Field", "Value")
KEY = "Archive rack / label"
VALUE = "Tessera-031"


def book(*body, **kw):
    return book_xml(HEAD + "".join(body), **kw)


def check(rows, field=KEY, pins=None):
    pins = tuple((n,h) for n,_,h in rows) if pins is None else pins
    return check_typed_field(field, rows, sealed_manifest=pins)


class MixedField(TestCase):
    def test_complete_positional_proof_equal_names(self):
        items = (txt("Archive rack / label: Tessera-031"), word("", KEY+": "+VALUE),
                 word(KEY+": "+VALUE), book(cols(9, KEY, VALUE)))
        card = check(items)
        self.assertEqual(card.kind,"agreement")
        for label in ('附件 2 · "交接.docx" · 正文第 2 段', '附件 3 · "交接.docx" · 正文第 1 段',
                      '附件 1 · "盘点.txt" · 第 1 行','字段 A9 / 值 B9',VALUE):
            self.assertIn(label,card.owner_text)
        self.assertNotIn(VALUE, repr(card))

    def test_windows_text_in_offline_field_check_preserves_coordinates_and_dialect(self):
        from attachment_typed_sources import TypedSourceError, pack_sources
        key, value = "点验区", "北台 09"
        first = "领用：回架".encode()
        last = (key + "：" + value).encode()
        other = (word(key + "：" + value), book(cols(7, key, value)))
        for bom, sep, ending in ((b"", b"\r\n", b""), (b"\xef\xbb\xbf", b"\r\n", b"\r\n"),
                                 (b"\xef\xbb\xbf", b"\n", b"\n")):
            body = bom + first + sep + b"\n" + last + ending
            rows = (src("交接.txt", body), *other)
            with self.subTest(bom=bom, sep=sep, ending=ending):
                result = check(rows, key)
                self.assertEqual(result.kind, "agreement")
                self.assertIn('附件 1 · "交接.txt" · 第 3 行', result.owner_text)
                self.assertIn(value, result.owner_text)
                pins = tuple((n,h) for n,_,h in rows)
                # This compatibility is local only. Do not change the
                # provider's wire dialect, even after owner approval.
                with self.assertRaises(TypedSourceError):
                    pack_sources(rows, sealed_manifest=pins)
                normalized = body.removeprefix(b"\xef\xbb\xbf").replace(b"\r\n", b"\n")
                self.assertEqual(check((src("交接.txt", normalized), *other), key, pins=pins).kind,
                                 "unavailable")
        # Other controls never turn into separators or silently disappear.
        for broken in (first + b"\r" + last, last + b"\r", last + b"\r\r\n", b"\xff" + last,
                       b"\xef\xbb\xbf" * 2 + last, first + b"\n\xef\xbb\xbf" + last,
                       last + "\u2028".encode(), last + "\u202e".encode()):
            result = check((src("交接.txt", broken), *other), key)
            self.assertEqual(result.kind, "unsupported")
            self.assertNotIn(value, result.owner_text)

    def test_difference_is_physical_not_adjudicated(self):
        items = (txt(KEY+": Indigo"), book(cols(4, KEY, "INDIGO")), word(KEY+": Indigo"))
        res = check(items)
        self.assertEqual(res.kind, "different")
        self.assertIn('"INDIGO"',res.owner_text)
        self.assertIn('"Indigo"',res.owner_text)
        self.assertIn("未选择",res.owner_text)

    def test_duplicate_does_not_vote_even_if_identical(self):
        for twin in (VALUE, "something else"):
            for repeated in (word(KEY+": "+VALUE, KEY+": "+twin),
                             book(cols(2,KEY,VALUE), secondary=HEAD+cols(8,KEY,twin))):
                card = check((txt(KEY+": "+VALUE),repeated))
                self.assertEqual(card.kind,"ambiguous")
                self.assertIn("附件 2",card.owner_text)
                self.assertNotIn(VALUE,card.owner_text)

    def test_missing_unrelated_and_partial_do_not_leak_values(self):
        items = (txt(KEY+": "+VALUE),word("Archive rack / previous label: "+VALUE),
                 book(cols(2,"Other",VALUE)))
        res = check(items)
        self.assertEqual(res.kind,"missing")
        self.assertIn("附件 2",res.owner_text)
        self.assertIn("附件 3",res.owner_text)
        self.assertNotIn(VALUE,res.owner_text)

    def test_fresh_inspection_only_locations_bounded_no_partial_and_no_receipt_change(self):
        key = "Index leaf"
        word_data = word("Former Index leaf: Delta-730", *(
            key+": Wax-"+str(i) for i in range(10,20)))
        rows = (txt(key+": Delta-730"), word_data, book(cols(9,key,"TBD")))
        def inspect(items, pins=None):
            return check_typed_field(key, items, sealed_manifest=(tuple((n,h) for n,_,h in items)
                                     if pins is None else pins), diagnostic_locations=True)
        canonical = check(rows, key)
        self.assertEqual(canonical.owner_text,
                        '未完成整批字段核对，不显示部分值。\n'
                        '附件 2 · "交接.docx"：字段出现 10 次，未选择其中一条。\n'
                        '附件 3 · "清单.xlsx" · 工作表 "项目"，字段 A9 / 值 B9：值为空、占位或不符合文字限制。')
        local = inspect(rows)
        self.assertEqual(local.kind,canonical.kind)
        self.assertIn('附件 1 · "盘点.txt" · 第 1 行',local.owner_text)
        self.assertIn("字段出现 10 次",local.owner_text)
        self.assertIn("另有 6 处未列出",local.owner_text)
        for pos in range(2,6):
            self.assertIn(f"正文第 {pos} 段",local.owner_text)
        for pos in (1,*range(6,12)):
            self.assertNotIn(f"正文第 {pos} 段",local.owner_text)
        self.assertIn("字段 A9 / 值 B9",local.owner_text)
        for value in ("Delta-730","Wax-","TBD","Former Index leaf"):
            self.assertNotIn(value,local.owner_text)
        self.assertEqual(check(rows,key),canonical)
        # Unknown originals/layout or unsupported mixed cell type must never
        # be upgraded to a partial location/value result.
        for replacement in (book(typed_row(9,key,"b","1")),
                            word(key+": Delta-730","unstructured trailing paragraph")):
            bad = (rows[0],rows[1],replacement)
            self.assertEqual(inspect(bad),check(bad,key))
            # Both ambiguity and an unsupported source exist, so the
            # unchanged canonical overall kind is incomplete.
            self.assertEqual(inspect(bad).kind,"incomplete")
            self.assertNotIn("第 1 行",inspect(bad).owner_text)
            self.assertNotIn("Delta-730",inspect(bad).owner_text)
        pins = tuple((n,h) for n,_,h in rows)
        tampered = rows[:2] + (book(cols(9,key,"Delta-730")),)
        self.assertEqual(inspect(tampered,pins=pins).kind,"unavailable")
        self.assertNotIn("Delta-730",inspect(tampered,pins=pins).owner_text)
        for end in ("Delta-730","Delta-731"):
            full = (rows[0],word(key+": Delta-730"),book(cols(9,key,end)))
            self.assertEqual(inspect(full),check(full,key))

    def test_empty_placeholder_padding_not_zero_or_omission(self):
        for source in (word(KEY+"："), book(cols(2,KEY,None)), book(cols(2,KEY,"TBD")),
                       book(cols(2,KEY," 031 ")), word(KEY+": "+("V"*257))):
            res = check((txt(KEY+": "+VALUE),source))
            self.assertEqual(res.kind,"incomplete")
            self.assertNotIn(VALUE,res.owner_text)

    def test_reject_unrelated_bad_layout_or_guessing_neighbors(self):
        standard = book(cols(2,KEY,VALUE))
        for other in (book_xml(cols(1,KEY,VALUE)), book_xml(cols(1,"Value","Field")+cols(2,VALUE,KEY)),
                      book_xml(HEAD+cols(2,KEY,VALUE)+'<row r="3"><c r="C3" t="n"><v>1</v></c></row>'),
                      book(cols(2,KEY,VALUE),cols(4,None,"value")),
                      book(cols(2,KEY,VALUE),cols(4,"Other",None)),
                      book(cols(2,KEY,VALUE),secondary=cols(8,"Other","Value")),
                      word(KEY+": "+VALUE,"旁白不是字段"),txt("unrelated paragraph\n"+KEY+": "+VALUE)):
            res = check((standard,other))
            self.assertEqual(res.kind,"unsupported")
            self.assertNotIn(VALUE,res.owner_text)

    def test_typed_excel_text_vs_number_boolean_and_formula(self):
        content = '<row r="3"><c r="A3" t="inlineStr"><is><t>Archive rack / label</t></is></c>{}</row>'
        for data in ('<c r="B3"><v>1</v></c>', '<c r="B3" t="b"><v>1</v></c>',
                     '<c r="B3"><f>1</f><v>1</v></c>'):
            res=check((txt(KEY+": 1"),book_xml(HEAD+content.format(data))))
            self.assertEqual(res.kind,"unsupported")
        self.assertEqual(check((txt(KEY+": 001"),book(cols(2,KEY,"1")))).kind,"different")

    def test_unrelated_typed_workbook_values_do_not_hide_exact_text_field(self):
        key, label = "Dispatch stamp", "WILLOW-519"
        siblings = (typed_row(4, "Quantity", "n", "117.65"),
                    typed_row(9, "Released", "b", "0"),
                    typed_row(16, "Date", "d", "2029-08-17"))
        rows = (txt(f"{key}: {label}"), word("", f"{key}: {label}"),
                book(*siblings[:1], cols(6, key, label), *siblings[1:]))
        result = check(rows, key)
        self.assertEqual(result.kind, "agreement")
        self.assertIn("3 份原件均记录为", result.owner_text)
        self.assertIn("字段 A6 / 值 B6", result.owner_text)
        self.assertIn(label, result.owner_text)
        for unused in ("Quantity", "Released", "Date", "117.65", "2029-08-17"):
            self.assertNotIn(unused, result.owner_text)
        disagree = check((*rows[:2], book(cols(6, key, "LARCH-638"), *siblings[1:])), key)
        self.assertEqual(disagree.kind, "different")
        self.assertIn("LARCH-638", disagree.owner_text)
        # Non-text keys and every unsupported populated column/layout still
        # invalidate the entire sheet, irrespective of the requested key.
        for extra in ('<row r="7"><c r="A7" t="n"><v>371</v></c>'
                      '<c r="B7" t="inlineStr"><is><t>Unused</t></is></c></row>',
                      '<row r="7"><c r="C7" t="n"><v>371</v></c></row>',
                      typed_row(7, key, "n", "371"), cols(7, "Unpaired"),
                      '<row r="7"><c r="A7" t="inlineStr"><is><t>Formula</t></is></c>'
                      '<c r="B7"><f>17+5</f><v>22</v></c></row>'):
            denied = check((*rows[:2], book(cols(6, key, label), extra)), key)
            self.assertNotIn(denied.kind, ("agreement", "different"))
            self.assertNotIn(label, denied.owner_text)

    def test_offline_workbooks_compare_raw_types_and_values_without_coercion(self):
        key = "Transfer mark"
        number = book(typed_row(3, key, "n", "1"))
        boolean = book(typed_row(7, key, "b", "1"))
        text = book(cols(9, key, "1"))
        date = book(typed_row(10, key, "d", "2028-06-13"))
        for rows, indicator in (((number, number), "数值（未格式化）"),
                                ((boolean, boolean), "布尔值（1 = TRUE）"),
                                ((date, date), "日期（未格式化）")):
            result = check(rows, key)
            self.assertEqual(result.kind, "agreement")
            self.assertIn("原始类型与字面值", result.owner_text)
            self.assertIn(indicator, result.owner_text)
        result = check((number, boolean, text), key)
        self.assertEqual(result.kind, "different")
        self.assertIn("原始类型或字面值不同", result.owner_text)
        self.assertIn("字段 A3 / 值 B3", result.owner_text)
        self.assertIn("字段 A7 / 值 B7", result.owner_text)
        self.assertIn("字段 A9 / 值 B9", result.owner_text)
        self.assertIn("数值（未格式化）", result.owner_text)
        self.assertIn("布尔值（1 = TRUE）", result.owner_text)
        self.assertIn("原始单元格类型：文本", result.owner_text)
        self.assertIn("不判断数值等价", result.owner_text)
        result = check((number, book(typed_row(11, key, "n", "1.00"))), key)
        self.assertEqual(result.kind, "different")
        self.assertIn("不判断数值等价", result.owner_text)
        false = check((boolean, book(typed_row(11, key, "b", "0"))), key)
        self.assertIn("布尔值（0 = FALSE）", false.owner_text)
        date_text = check((date, book(cols(10, key, "2028-06-13"))), key)
        self.assertEqual(date_text.kind, "different")
        # Any missing/ambiguous/unsupported field blocks the entire result;
        # never display another workbook's private literal value.
        for sibling in (book(cols(4, "Other", "17")),
                        book(typed_row(3, key, "n", "18"), cols(4, key, "18")),
                        book(cols(4, key, None)),
                        book(typed_row(4, key, "n", "9").replace('r="4">', 'r="4" hidden="1">', 1))):
            denied = check((date, sibling), key)
            self.assertNotIn(denied.kind, ("agreement", "different"))
            self.assertNotIn("2028-06-13", denied.owner_text)
        self.assertEqual(check((txt(f"{key}: 1"), boolean), key).kind, "unsupported")

    def test_independent_complete_manifest_and_hidden_sibling(self):
        a,b=word(KEY+": "+VALUE),book(cols(2,KEY,VALUE))
        pin=tuple((n,h) for n,_,h in (a,b))
        for rows in ((b,a),(a,),(a,(b[0],b[1]+b" ",b[2]))):
            with patch("attachment_typed_sources.read_office_units",side_effect=AssertionError):
                self.assertEqual(check(rows,pins=pin).kind,"unavailable")
        hidden=book_xml(HEAD+cols(2,KEY,VALUE).replace('r="2">','r="2" hidden="1">',1))
        self.assertEqual(check((a,hidden)).kind,"unsupported")

    def test_exact_key_only_and_no_duplicate_name_or_unicode_normalization(self):
        rows=(txt("Réf: "+VALUE),word("Re\u0301f: "+VALUE))
        self.assertNotEqual(check(rows,"Réf").kind,"agreement")
        for f in ("Réf?","*",None," Réf","Over\nwrite"):
            self.assertEqual(check(rows,f).kind,"unavailable")

    @skipUnless(docx and openpyxl and (docx.__version__,openpyxl.__version__)==("1.2.0","3.1.5"),
                "stock real writer fixtures unavailable")
    def test_actual_writers_qualified_physical_addresses_and_distinct_sheets(self):
        d=docx.Document();d.add_paragraph("北架编号："+VALUE); w=BytesIO();d.save(w)
        b=openpyxl.Workbook(); s=b.active;s.title="展馆甲"
        s.append(["字段","值"]);s.append(["南架编号","别的值"])
        s2=b.create_sheet("展馆乙"); s2.append(["Field","Value"]);s2['A10']="北架编号";s2['B10']=VALUE
        x=BytesIO();b.save(x)
        found=check((src("材料.docx",w.getvalue()),src("记录.xlsx",x.getvalue()),txt("北架编号："+VALUE)), "北架编号")
        self.assertEqual(found.kind,"agreement")
        self.assertIn('工作表 "展馆乙"，字段 A10 / 值 B10',found.owner_text)
        self.assertNotIn("别的值",found.owner_text)

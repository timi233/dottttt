"""New in-memory originals only: deterministic relation, no model or egress."""
from dataclasses import replace
from hashlib import sha256
from unittest import TestCase, skipUnless
from unittest.mock import patch

from attachment_row_witness import (
    CellRef, RowWitness, RowWitnessPlan, derive_row_witness, verify_row_witness,
)
from test_attachment_typed_field import book_xml, cols, src, txt, typed_row
from test_word_table_offline_field import DOCX_AVAILABLE, stock_table

HEADER = ("设备代码", "交接库位")
ENTITY = "Glacier-X7"
OTHER = "Harbor-A4"
VALUE = "Cobalt-42"
Q = f"逐份核对这3份附件中「{HEADER[0]}」为「{ENTITY}」的「{HEADER[1]}」原文值".encode()
PINS = lambda sources: tuple((n, h) for n, _, h in sources)


def table(*rows, secondary=None, name="合成.xlsx"):
    _, raw, _ = book_xml(cols(1, *HEADER) + "".join(rows), secondary=secondary)
    return src(name, raw)


def tsv(*rows, name="合成.txt", header=HEADER):
    return txt("\n".join("\t".join(row) for row in (header, *rows)), name=name)


def derive(sources, *, question=Q, pins=None):
    return derive_row_witness(question, sources, sealed_manifest=PINS(sources) if pins is None else pins,
                              question_sha256=sha256(question).hexdigest())


def verify(sources, candidate, *, question=Q, pins=None):
    return verify_row_witness(question, sources, candidate,
                              sealed_manifest=PINS(sources) if pins is None else pins,
                              question_sha256=sha256(question).hexdigest())


class RowWitnessTests(TestCase):
    def setUp(self):
        self.enterContext(patch("server.ask_model", side_effect=AssertionError("no model")))
        self.enterContext(patch("attachment_model_transport.PreparedRequest.send",
                                side_effect=AssertionError("no egress")))
        self.items = (
            tsv((ENTITY, VALUE), (OTHER, VALUE)),
            table(cols(6, OTHER, VALUE), cols(8, ENTITY, VALUE)),
            table(cols(7, ENTITY, VALUE), cols(9, OTHER, VALUE)),
        )

    def test_explicit_bound_plan_and_all_slots_distinct_physical_context(self):
        w = derive(self.items)
        self.assertIsNotNone(w)
        self.assertEqual(w.schema, "row-witness-v2")
        self.assertEqual(w.plan, RowWitnessPlan(3, HEADER[0], ENTITY, HEADER[1]))
        self.assertEqual((w.value, w.cell_type), (VALUE, "text"))
        self.assertEqual(tuple((r.filename, r.sha256) for r in w.rows), PINS(self.items))
        # The two workbooks intentionally have identical names but differing
        # hashes and positions. Each source identifies its exact physical row.
        expected = [(1, "txt", None, 2), (2, "xlsx", "项目", 8), (3, "xlsx", "项目", 7)]
        for r, (slot, kind, region, row) in zip(w.rows, expected, strict=True):
            self.assertEqual(r.slot, slot)
            self.assertEqual(r.context_refs, (CellRef(kind, region, 1, 1),
                CellRef(kind, region, 1, 2), CellRef(kind, region, row, 1)))
            self.assertEqual(r.value_anchor, CellRef(kind, region, row, 2))
        rederived = verify(self.items, w)
        self.assertEqual(rederived, w)
        self.assertIsNot(rederived, w)
        self.assertNotIn(ENTITY, repr(w))
        self.assertNotIn(VALUE, repr(w))

    def test_wrong_same_value_row_or_context_never_satisfies_witness(self):
        w = derive(self.items)
        a,b,c = w.rows
        for wrong in (
                replace(c, value_anchor=replace(c.value_anchor, row=9)),
                replace(c, context_refs=(*c.context_refs[:2], replace(c.context_refs[2], row=9))),
                replace(c, context_refs=(*c.context_refs[:2], replace(c.context_refs[2], row=9)),
                    value_anchor=replace(c.value_anchor, row=9)),
                replace(c, value_anchor=replace(c.value_anchor, column=1)),
                replace(c, context_refs=(c.context_refs[1],c.context_refs[0],c.context_refs[2])),
                replace(c, value_anchor=replace(c.value_anchor, region="项目2")),
                replace(c, sha256=b.sha256), b, replace(c, slot=True)):
            self.assertIsNone(verify(self.items, replace(w, rows=(a,b,wrong))))
        self.assertIsNone(verify(self.items, replace(w, rows=(a,b,c), plan=replace(w.plan, entity=OTHER))))
        # Header row / column bools would compare as 1 with plain dataclass equality.
        wrong_header = replace(a.context_refs[0], row=True, column=True)
        self.assertIsNone(verify(self.items, replace(w, rows=(replace(a, context_refs=(
            wrong_header,*a.context_refs[1:])), b,c))))
        self.assertIsNone(verify(self.items, object.__new__(RowWitness)))

    def test_unambiguity_checks_across_complete_batch(self):
        a,b,_ = self.items
        variants = (
            table(cols(7, OTHER, VALUE)),  # same literal, missing target
            table(cols(7, ENTITY, VALUE), cols(8, ENTITY, VALUE)),  # duplicate
            table(cols(7, ENTITY, "Cobalt-43")),  # conflict
            table(cols(7, ENTITY)),  # missing value
            table(cols(7, ENTITY, VALUE), cols(9, OTHER)),  # unrelated incomplete row
            table(cols(7, ENTITY, VALUE), cols(8, OTHER, VALUE), cols(9, OTHER, "Z")), # unrelated ambiguity
            table(cols(7, ENTITY, VALUE), secondary=cols(1, *HEADER)+cols(2, ENTITY, VALUE)),
            table(cols(7, ENTITY, VALUE), secondary=cols(1, "错误实体列", HEADER[1])+cols(2, OTHER, VALUE)),
            tsv((ENTITY, VALUE), header=(HEADER[1], HEADER[0])),
            tsv((ENTITY, VALUE), (OTHER, ""), header=HEADER),
            txt("任意上下文陈述，不能算成结构化关系"),
            tsv(("glacier-X7", VALUE)),
            tsv(("Glacier-X7-suffix", VALUE)),
        )
        for index, variant in enumerate(variants):
            with self.subTest(index=index):
                self.assertIsNone(derive((a,b,variant)))

    def test_all_hashes_checked_before_parsing_and_unselected_changes_never_replay(self):
        w = derive(self.items)
        a,b,c = self.items
        # Other entity changes but target is untouched. Old scope goes stale.
        moved = tsv((ENTITY, VALUE), (OTHER, "Other location"))
        with patch("attachment_row_witness._field_units", side_effect=AssertionError("parse before pin check")):
            self.assertIsNone(derive((moved,b,c), pins=PINS(self.items)))
            self.assertIsNone(derive((a,b), pins=PINS(self.items)))
            self.assertIsNone(derive((a,c,b), pins=PINS(self.items)))
        self.assertIsNone(verify((moved,b,c), w))
        self.assertIsNotNone(derive((moved,b,c)))  # separately sealed fresh scope
        self.assertIsNone(derive((a,b,b)))  # duplicate original file bytes
        self.assertIsNone(derive((a,b,src("renamed.xlsx",b[1])))) # same bytes, new name

    def test_original_types_not_collapsed_by_equal_rendered_strings(self):
        question = Q.replace(b"3",b"2",1)
        for kind, literal, expected in (("n","1","number"),("b","1","boolean"),("d","2026-10-02","date")):
            a = table(typed_row(7, ENTITY, kind, literal))
            b = table(typed_row(9, ENTITY, kind, literal))
            w = derive((a,b),question=question)
            self.assertIsNotNone(w)
            self.assertEqual((w.value,w.cell_type),(literal,expected))
            self.assertIsNotNone(verify((a,b),w,question=question))
            self.assertIsNone(verify((a,b),replace(w,cell_type="text"),question=question))
            text_b = table(cols(9,ENTITY,literal))
            self.assertIsNone(derive((a,text_b),question=question))
        self.assertIsNone(derive((table(typed_row(7,ENTITY,"n","1")),
                                  table(typed_row(9,ENTITY,"b","1"))),question=question))

    def test_wrong_question_hash_or_nonexplicit_scope_no_candidate(self):
        w = derive(self.items)
        self.assertIsNone(derive_row_witness(Q,self.items,sealed_manifest=PINS(self.items),
                          question_sha256="0"*64))
        for q in (Q.replace(b"3",b"2",1), Q+b" extra",
                  f"{ENTITY}在哪里？".encode(), Q.replace(b"Glacier-X7",b"Harbor-A4")):
            self.assertIsNone(verify(self.items,w,question=q))
        padded = Q+b"?"
        self.assertIsNotNone(derive(self.items,question=padded))
        self.assertIsNone(verify(self.items,w,question=padded))

    @skipUnless(DOCX_AVAILABLE, "pinned stock python-docx writer unavailable")
    def test_strict_word_table_entity_and_header_physical_rows(self):
        a,_,c = self.items
        d = src("合成.docx", stock_table((HEADER,("Another","OTHER-23")),
                                       (HEADER,(OTHER,VALUE),(ENTITY,VALUE))))
        w = derive((a,d,c))
        self.assertIsNotNone(w)
        self.assertEqual(w.rows[1].context_refs, (CellRef("docx",2,1,1),
                         CellRef("docx",2,1,2), CellRef("docx",2,3,1)))
        self.assertEqual(w.rows[1].value_anchor, CellRef("docx",2,3,2))
        self.assertIsNotNone(verify((a,d,c),w))
        for bad in (src("合成.docx",stock_table((HEADER,(ENTITY,VALUE)),(HEADER,(ENTITY,VALUE)))),
                    src("合成.docx",stock_table((HEADER,(ENTITY,VALUE)),(("Field","Value"),(OTHER,VALUE)))),
                    src("合成.docx",stock_table((HEADER,(OTHER,VALUE),(ENTITY,VALUE)),
                    tweak=lambda doc: setattr(doc.tables[0].cell(2,1).paragraphs[0].runs[0].font,"hidden",True)))):
            self.assertIsNone(derive((a,bad,c)))

    def test_existing_desktop_report_route_not_implicitly_changed(self):
        # This proposal remains disconnected from ordinary model/UI/report
        # routes. Production entry needs a separate consent/receipt review.
        from server import desktop_lookup
        self.assertIsNone(desktop_lookup(Q.decode(),expected=3))
        self.assertIsNotNone(derive(self.items))

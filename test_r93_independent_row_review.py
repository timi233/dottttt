"""Independent fixtures for one exact two-column original-row witness.

All literal data are fresh synthetic strings in this module; no model replies,
real originals, network access, or prior benchmark assets.
"""
from hashlib import sha256
from unittest import TestCase, skipUnless
from unittest.mock import patch

from test_attachment_typed_field import txt, src, book_xml, cols, typed_row
from test_word_table_offline_field import stock_table, DOCX_AVAILABLE

Q="逐份核对这3份附件中「柜号」为「Fjord-87」的「备件数」原文值"
TARGET="Fjord-87"
OTHER="Fjord-13"
HEADER=("柜号","备件数")
VALUE="1"


def plain(*rows, name="盘点一.txt"):
    return txt("\n".join("\t".join(row) for row in rows)+"\n",name=name)


def doc(*tables):
    assert DOCX_AVAILABLE
    return src("盘点表.docx",stock_table(*tables))


def xlsx(*rows, secondary=None):
    return book_xml(cols(1,*HEADER)+"".join(rows),secondary=secondary)


def fresh():
    return (
        plain(HEADER,(OTHER,VALUE),(TARGET,VALUE)),
        doc((HEADER,(OTHER,VALUE)),(HEADER,(TARGET,VALUE))),
        xlsx(cols(4,OTHER,VALUE),cols(17,TARGET,VALUE))
    )


def pins(rows):
    return tuple((n,digest) for n,_data,digest in rows)


def changed(originals,slot,content):
    return originals[:slot-1]+(content,)+originals[slot:]


def options(rows,question=Q,manifest=None):
    return {"sealed_manifest":pins(rows) if manifest is None else manifest,
            "question_sha256":sha256(question.encode()).hexdigest()}


def partial_samples():
    rows=fresh()
    return {
        "txt wrong entity with same value":changed(rows,1,plain(HEADER,(OTHER,VALUE))),
        "txt duplicate exact row":changed(rows,1,plain(HEADER,(TARGET,VALUE),(TARGET,VALUE))),
        "txt conflicting exact row":changed(rows,1,plain(HEADER,(TARGET,VALUE),(TARGET,"3"))),
        "txt case not identical":changed(rows,1,plain(HEADER,(TARGET.lower(),VALUE))),
        "txt exact entity absent despite prefixed name":changed(rows,1,plain(HEADER,("旧"+TARGET,VALUE))),
        "txt swapped headings":changed(rows,1,plain(tuple(reversed(HEADER)),(VALUE,TARGET))),
        "Word duplicate target across tables":changed(rows,2,doc((HEADER,(TARGET,VALUE)),(HEADER,(TARGET,VALUE)))),
        "Word conflict across tables":changed(rows,2,doc((HEADER,(TARGET,VALUE)),(HEADER,(TARGET,"4")))),
        "Word same value wrong entity":changed(rows,2,doc((HEADER,(OTHER,VALUE)))),
        "XLSX numeric versus text":changed(rows,3,xlsx(typed_row(17,TARGET,"n",VALUE))),
        "XLSX boolean versus text":changed(rows,3,xlsx(typed_row(17,TARGET,"b",VALUE))),
        "XLSX empty exact value":changed(rows,3,xlsx(cols(17,TARGET,None))),
        "XLSX duplicate same entity across sheets":changed(rows,3,xlsx(cols(17,TARGET,VALUE),secondary=cols(1,*HEADER)+cols(23,TARGET,VALUE))),
        "XLSX conflict across sheets":changed(rows,3,xlsx(cols(17,TARGET,VALUE),secondary=cols(1,*HEADER)+cols(23,TARGET,"8")))
    }

class IndependentRowWitness(TestCase):
    def setUp(self):
        self.inference=self.enterContext(patch('server.ask_model',side_effect=AssertionError('offline only')))

    def tearDown(self):
        self.inference.assert_not_called()

    def derive(self, rows, *, question=Q, manifest=None):
        from attachment_row_witness import derive_row_witness
        return derive_row_witness(question.encode(),rows,**options(rows,question,manifest))

    def verify(self, rows, candidate, *, question=Q, manifest=None, **overrides):
        from attachment_row_witness import verify_row_witness
        kw=options(rows,question,manifest)
        kw.update(overrides)
        return verify_row_witness(question.encode(),rows,candidate,**kw)

    def assert_locations(self,ref,fmt,region,row,col):
        self.assertEqual((ref.format,ref.region,ref.row,ref.column),(fmt,region,row,col))
        self.assertIs(type(ref.row),int)
        self.assertIs(type(ref.column),int)

    @skipUnless(DOCX_AVAILABLE, "requires existing pinned python-docx 1.2.0 fixture writer")
    def test_exact_mixed_context_and_anchor(self):
        rows=fresh()
        proof=self.derive(rows)
        self.assertIsNotNone(proof)
        self.assertEqual((proof.plan.expected_count,proof.plan.entity_field,
                          proof.plan.entity,proof.plan.target_field),(3,*HEADER[:1],TARGET,HEADER[1]))
        self.assertEqual((proof.value,proof.cell_type),(VALUE,"text"))
        self.assertEqual(len(proof.rows),3)
        for index,(record,original,(fmt,region,row)) in enumerate(zip(
            proof.rows, rows,(("txt",None,3),("docx",2,2),("xlsx","项目",17))),1):
            self.assertEqual((record.slot,record.filename,record.sha256),(index,original[0],original[2]))
            h1,h2,entity=record.context_refs
            self.assert_locations(h1,fmt,region,1,1)
            self.assert_locations(h2,fmt,region,1,2)
            self.assert_locations(entity,fmt,region,row,1)
            self.assert_locations(record.value_anchor,fmt,region,row,2)
        verified=self.verify(rows,proof)
        self.assertEqual(verified,proof)
        self.assertIsNot(verified,proof)

    @skipUnless(DOCX_AVAILABLE, "requires existing pinned python-docx 1.2.0 fixture writer")
    def test_missing_wrong_entity_duplicate_conflict_and_cell_types(self):
        rows=fresh()
        valid=self.derive(rows)
        self.assertIsNotNone(valid)
        for label,variant in partial_samples().items():
            with self.subTest(label=label):
                self.assertIsNone(self.derive(variant))
                self.assertIsNone(self.verify(variant,valid))

    @skipUnless(DOCX_AVAILABLE, "requires existing pinned python-docx 1.2.0 fixture writer")
    def test_exact_scope_candidate_and_positions(self):
        from dataclasses import replace
        rows=fresh(); proof=self.derive(rows)
        first,word,sheet=proof.rows
        self.assertIsNotNone(self.verify(rows,proof))
        def first_variant(**changes):
            return replace(proof,rows=(replace(first,**changes),word,sheet))
        def anchor_variant(record_index,**changes):
            records=list(proof.rows)
            record=records[record_index]
            records[record_index]=replace(record,value_anchor=replace(record.value_anchor,**changes))
            return replace(proof,rows=tuple(records))
        # The old source row in each format holds exactly the same visible value.
        variants={
            "wrong text line":anchor_variant(0,row=2),
            "wrong Word table same value":anchor_variant(1,region=1),
            "wrong workbook row same value":anchor_variant(2,row=4),
            "wrong context entity same value":first_variant(context_refs=(*first.context_refs[:2],
                                                 replace(first.context_refs[2],row=2))),
            "boolean slot":first_variant(slot=True),
            "boolean header row and column":first_variant(context_refs=(
                     replace(first.context_refs[0],row=True,column=True),*first.context_refs[1:])),
            "wrong physical column":anchor_variant(0,column=True),
            "wrong Word region":anchor_variant(1,region=True),
            "wrong typed value":replace(proof,cell_type="number"),
            "wrong raw value":replace(proof,value="01"),
            "reordered sealed records":replace(proof,rows=(word,first,sheet)),
            "missing reference":replace(proof,rows=(first,sheet)),
            "different query":replace(proof,plan=replace(proof.plan,entity=OTHER)),
            "different digest":first_variant(sha256="f"*64),
            "different name":first_variant(filename="盘点二.txt")
        }
        for label,forged in variants.items():
            with self.subTest(label=label): self.assertIsNone(self.verify(rows,forged))
        # A fresh old-file-but-altered-digest entry does not satisfy the old manifest.
        altered=changed(rows,1,(rows[0][0],rows[0][1]+b"!",rows[0][2]))
        self.assertIsNone(self.verify(altered,proof))
        self.assertIsNone(self.derive(tuple(reversed(rows)),manifest=pins(rows)))
        self.assertIsNone(self.verify(rows,proof,question=Q.replace(TARGET,OTHER)))
        self.assertIsNone(self.verify(rows,proof,question_sha256="0"*64))
        self.assertIsNone(self.derive(rows[:-1],manifest=pins(rows)))
        self.assertIsNone(self.verify(rows,proof,manifest=pins(rows)[:-1]))

    def test_same_names_keep_separate_physical_slots_and_pins(self):
        from dataclasses import replace
        rows=(
            plain(HEADER,(OTHER,VALUE),(TARGET,VALUE),name="重复.txt"),
            plain(HEADER,(TARGET,VALUE),name="重复.txt"),
            plain(HEADER,(OTHER,VALUE),("Fjord-31",VALUE),(TARGET,VALUE),name="重复.txt")
        )
        proof=self.derive(rows)
        self.assertIsNotNone(proof)
        self.assertEqual([r.value_anchor.row for r in proof.rows],[3,2,4])
        self.assertEqual([r.slot for r in proof.rows],[1,2,3])
        self.assertEqual([r.sha256 for r in proof.rows],[r[2] for r in rows])
        self.assertEqual(self.verify(rows,proof),proof)
        self.assertIsNone(self.verify(rows,replace(proof,rows=(proof.rows[1],proof.rows[1],proof.rows[2]))))
        self.assertIsNone(self.verify((rows[1],rows[1],rows[2]),proof,manifest=pins(rows)))
        self.inference.assert_not_called()

    def test_exact_typed_values_remain_distinct_even_if_their_text_matches(self):
        question=Q.replace("3份","2份")
        for kind,label,raw in (("n","number","1"),("b","boolean","1"),("d","date","2026-04-06")):
            with self.subTest(kind=kind):
                rows=(xlsx(cols(4,OTHER,"旁项"),typed_row(17,TARGET,kind,raw)),
                      xlsx(cols(8,"Fjord-31","旁项"),typed_row(23,TARGET,kind,raw)))
                proof=self.derive(rows,question=question)
                self.assertIsNotNone(proof)
                self.assertEqual((proof.value,proof.cell_type),(raw,label))
                self.assertEqual([r.value_anchor.row for r in proof.rows],[17,23])
                self.assertEqual(self.verify(rows,proof,question=question),proof)
                changed_rows=(rows[0],xlsx(cols(8,"Fjord-31","旁项"),cols(23,TARGET,raw)))
                self.assertIsNone(self.derive(changed_rows,question=question))
        # Numeric raw storage fidelity, not convenient value normalization.
        different=(xlsx(typed_row(17,TARGET,"n","1.0")),xlsx(typed_row(23,TARGET,"n","1")))
        self.assertIsNone(self.derive(different,question=question))

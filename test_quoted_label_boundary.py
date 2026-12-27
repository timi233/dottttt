"""New synthetic multilingual standalone quoted literals, not blind test items."""
from hashlib import sha256
import json
from unittest import TestCase

from attachment_typed_projection import project_typed_reply
from evidence.office.docx_fixture import document
from test_xlsx_intake import packed,parts,sheet
from test_attachment_typed_projection import claim,line,word,cell,pins,reply,row

Q="Which exact exhibit title appears in the selected records?".encode()
VALUE="Étoile calme"
REFS=((1,line(2)),(2,word(3)),(3,cell(addr="C9")))


def material(a="«"+VALUE+"»",b="《"+VALUE+"》",c="‹"+VALUE+"›"):
    # Each quoted label occupies a complete actual source unit; no other
    # prose or values are cast as evidence for the selected literal.
    return (row("notice.txt",("Programme\n"+a+"\n").encode()),
            row("display.docx",document("Notice","",b)),
            row("catalogue.xlsx",packed(parts(sheet(
                '<row r="9"><c r="C9" t="inlineStr"><is><t>'+c+'</t></is></c></row>')))))


def project(rows,candidate=VALUE,refs=REFS,q=Q,raw=None):
    return project_typed_reply(q,rows,raw if raw is not None else reply(claim(candidate,*refs)),
                               sealed_manifest=pins(rows),question_sha256=sha256(q).hexdigest())


class QuotedStandaloneLabel(TestCase):
    def test_exact_multilingual_pairs_cover_complete_standalone_label_only(self):
        for value,a,b,c in ((VALUE,"«"+VALUE+"»","《"+VALUE+"》","‹"+VALUE+"›"),
                            ("青岚图","《青岚图》","〈青岚图〉","«青岚图»")):
            with self.subTest(value=value):
                got=project(material(a,b,c),value)
                self.assertEqual(got.kind,"source_excerpts")
                self.assertIn("不能据此作答或判定矛盾",got.owner_text)
                self.assertNotIn("原文记录的值为",got.owner_text)
                for source in (a,b,c):self.assertIn(source,got.owner_text)
                group,=got.receipt()["groups"]
                self.assertEqual([anchor["slot"] for anchor in group],[1,2,3])
                for anchor,source in zip(group,(a,b,c),strict=True):
                    raw=source.encode()
                    self.assertEqual(raw[anchor["unit_utf8_start"]:anchor["unit_utf8_end"]],value.encode())

    def test_mismatch_open_nested_embedded_partial_and_duplicate_stay_unavailable(self):
        malformed=("«"+VALUE+"》","«"+VALUE,"《«"+VALUE+"»》","Prefix «"+VALUE+"»",
                   "«"+VALUE+"» suffix","«"+VALUE+" encore»","«"+VALUE+"» «"+VALUE+"»",
                   "«"+VALUE+"»unit")
        for text in malformed:
            with self.subTest(text=text):
                rejected=project(material(a=text))
                self.assertEqual((rejected.kind,rejected.receipt()["groups"]),("unavailable",[]))
                self.assertNotIn(VALUE,rejected.owner_text)
        for candidate in ("Étoile","calme"):
            bad=project(material(),candidate)
            self.assertEqual((bad.kind,bad.receipt()["groups"]),("unavailable",[]))

    def test_new_quote_boundary_never_admits_numeric_units_or_qualified_tokens(self):
        for value in ("25","-25","25 kPa","25%","A-25","A/B","1.5","€25"):
            with self.subTest(value=value):
                bad=project(material("«"+value+"»","《"+value+"》","‹"+value+"›"),value)
                self.assertEqual((bad.kind,bad.receipt()["groups"]),("unavailable",[]))
                self.assertNotIn(value,bad.owner_text)

    def test_exact_field_value_wrong_position_and_invalid_claim_remain_denied(self):
        rows=material()
        wrong_refs=((1,line(1)),*REFS[1:])
        exact_q=b'What is "Exhibit title" across all three attachments?'
        for bad in (project(rows,refs=wrong_refs),project(rows,q=exact_q),
                    project(rows,raw='{"status":"answer","claims":[],"extra":true}')):
            self.assertEqual((bad.kind,bad.receipt()["groups"]),("unavailable",[]))
        # A model's conflict flag still cannot establish a contradiction;
        # both independently cited nonoverlapping literals remain excerpts.
        excerpts=project(rows,raw=reply(claim(VALUE,*REFS),claim("Programme",(1,line(1))),status="conflict"))
        self.assertEqual(excerpts.kind,"source_excerpts")
        self.assertIn("不能据此作答或判定矛盾",excerpts.owner_text)
        self.assertNotIn("原文记录的值为",excerpts.owner_text)
        # Whole-scope exact-field agreement has a separate verifier. A
        # wrongly stripped enclosure or same-value cell from another field
        # must still fail while the complete original field succeeds.
        from test_attachment_typed_field import book,cols
        exact="«"+VALUE+"»"
        fieldrows=(row("a.txt",("Exhibit title: "+exact+"\nSpare: "+exact).encode()),
                   row("b.docx",document("Exhibit title: "+exact)),
                   book(cols(3,"Exhibit title",exact),cols(7,"Spare",exact)))
        fullrefs=((1,line(1)),(2,word(1)),(3,cell(addr="B3")))
        self.assertEqual(project(fieldrows,VALUE,fullrefs,q=exact_q).kind,"unavailable")
        good=project(fieldrows,exact,fullrefs,q=exact_q)
        self.assertEqual(good.kind,"literal_field_agreement")
        wrong_cell=(*fullrefs[:2],(3,cell(addr="B7")))
        self.assertEqual(project(fieldrows,exact,wrong_cell,q=exact_q).kind,"unavailable")

    def test_legacy_text_only_projection_uses_the_same_narrow_pair_policy(self):
        from attachment_model_projection import project_reply
        from test_attachment_model_projection import claim as plain_claim,reply as plain_reply
        texts=("«"+VALUE+"»","《"+VALUE+"》","‹"+VALUE+"›")
        rows=tuple(row("record.txt",t.encode()) for t in texts)
        raw=plain_reply(plain_claim(VALUE,(1,1),(2,1),(3,1)))
        def see(orig):
            return project_reply(Q,orig,raw,sealed_manifest=pins(orig),question_sha256=sha256(Q).hexdigest())
        ok=see(rows)
        self.assertEqual(ok.kind,"source_excerpts")
        anchors,=ok.receipt()["groups"]
        for anchor,(_,body,_) in zip(anchors,rows,strict=True):
            self.assertEqual(body[anchor["byte_start"]:anchor["byte_end"]],VALUE.encode())
        for text in ("«"+VALUE+"» suffix","«"+VALUE,"«"+VALUE+" encore»"):
            self.assertEqual(see((row("record.txt",text.encode()),*rows[1:])).kind,"unavailable")

    def test_quote_boundary_does_not_coerce_typed_excel_numeric_or_boolean_cells(self):
        base=material("«1»","《1》","‹1›")
        # Same raw token in a genuinely typed spreadsheet source cannot
        # make the newly quoted numeric substring a supported text label.
        for kind in ("n","b"):
            grid='<row r="9"><c r="C9" t="'+kind+'"><v>1</v></c></row>'
            checked=(base[0],base[1],row("typed.xlsx",packed(parts(sheet(grid)))))
            self.assertEqual(project(checked,"1").kind,"unavailable")

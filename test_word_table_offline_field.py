"""Actual stock writer output, complete mixed batch, unchanged model boundary."""
from io import BytesIO
from unittest import TestCase, skipUnless
from unittest.mock import patch
from zipfile import ZipFile, ZIP_DEFLATED

from attachment_typed_sources import pack_sources, TypedSourceError
from test_attachment_typed_field import src, txt, book, cols, check
try:
    import docx
    DOCX_AVAILABLE = docx.__version__ == '1.2.0'
except ImportError:
    DOCX_AVAILABLE = False

H = ("字段","值")
K, V = "柜架", "西仓29"


def stock_table(*groups, tweak=None):
    d = docx.Document()
    for rows in groups:
        t = d.add_table(rows=len(rows),cols=2)
        for row, values in zip(t.rows,rows):
            for cell, val in zip(row.cells,values):
                cell.text = val
    if tweak:
        tweak(d)
    out = BytesIO()
    d.save(out)
    return out.getvalue()


def word(*groups, tweak=None):
    return src("检查单.docx",stock_table(*groups,tweak=tweak))


def test_part(source, filename, old, new):
    out = BytesIO()
    with ZipFile(BytesIO(source[1])) as original, ZipFile(out,'w',ZIP_DEFLATED) as newer:
        for name in original.namelist():
            raw = original.read(name)
            if name == filename:
                assert old in raw
                raw = raw.replace(old,new,1)
            newer.writestr(name,raw)
    return src(source[0],out.getvalue())
test_part.__test__ = False


@skipUnless(DOCX_AVAILABLE,'pinned real python-docx writer unavailable')
class WordTableField(TestCase):
    def setUp(self):
        self.good = word((H,("备注","南门")),(("Field","Value"),("Other","123"),(K,V)))
        self.txt = txt(K+"："+V)
        self.excel = book(cols(2,K,V))

    def test_mix_agrees_by_actual_direct_table_row_and_column_without_model(self):
        card = check((self.excel,self.good,self.txt),K)
        self.assertEqual(card.kind,"agreement")
        for pos in ('附件 2 · "检查单.docx" · 正文第 2 张表，第 3 行（字段第 1 列 / 值第 2 列）',
                    '字段 A2 / 值 B2','第 1 行',V):
            self.assertIn(pos,card.owner_text)
        self.assertNotIn("南门",card.owner_text)
        with self.assertRaises(TypedSourceError):
            pack_sources((self.good,),sealed_manifest=((self.good[0],self.good[2]),))

    def test_different_missing_duplicate_and_blank_make_no_partial_answers(self):
        self.assertEqual(check((self.good,word((H,(K,"东仓13")))),K).kind,"different")
        for outcome,other in [
            ("missing",word((H,("别名",V)))),
            ("ambiguous",word((H,(K,V)),(H,(K,V)))),
            ("incomplete",word((H,(K,"")))),
            ("incomplete",word((H,(K," "+V)))),
            ("unsupported",word((H,(K,V),("残缺","")))),
            ("unsupported",word((("值","字段"),(K,V)))),
        ]:
            res = check((self.good,other,self.excel),K)
            self.assertEqual(res.kind,outcome); self.assertNotIn(V,res.owner_text)

    def test_hidden_merged_nested_styled_extra_content_refuse_entire_batch(self):
        base=(H,(K,V))
        for other in [
            word(base,tweak=lambda d:d.tables[0].cell(1,1).paragraphs[0].runs[0].font.__setattr__('hidden',True)),
            word(base,tweak=lambda d:d.tables[0].cell(1,0).merge(d.tables[0].cell(1,1))),
            word(base,tweak=lambda d:d.tables[0].cell(1,1).add_table(rows=1,cols=2)),
            word(base,tweak=lambda d:setattr(d.tables[0],'style','Table Grid')),
            word(base,tweak=lambda d:d.add_paragraph(K+"：另一个值")),
            word(base,tweak=lambda d:d.tables[0].cell(1,1).add_paragraph("other")),
            test_part(self.good,"word/document.xml",b'<w:t>',b'<w:t other="formatting">'),
            test_part(self.good,"word/document.xml",b'<w:r>',b'<w:r><w:fldChar w:fldCharType="begin"/>'),
            test_part(self.good,"word/document.xml",b'<w:r>',b'<w:r><w:del/>'),
            test_part(self.good,"word/document.xml",b'w:w="4320"',b'w:w="1"'),
            test_part(self.good,"word/styles.xml",b'styleId="TableNormal"',b'styleId="ChangedDefault"'),
        ]:
            res=check((self.txt,other),K)
            self.assertEqual(res.kind,"unsupported"); self.assertNotIn(V,res.owner_text)

    def test_bound_all_source_hashes_before_parsing_and_global_unit_budget(self):
        a,b=self.good,self.txt
        pins=tuple((r[0],r[2]) for r in (a,b))
        with patch("attachment_typed_field._known_parts",side_effect=AssertionError):
            for originals in ((b,a),(a,), (a,(b[0],b[1]+b'!',b[2]))):
                self.assertEqual(check(originals,K,pins).kind,"unavailable")
        # Each 128-unit table is independently within 256; the full batch is not.
        many=word(tuple([H,(K,V)]+[(f"说明{i}","值") for i in range(62)]))
        res=check((many,many,self.txt),K)
        self.assertEqual(res.kind,"unsupported");self.assertNotIn(V,res.owner_text)

    def test_unregistered_pure_or_mismatched_origin_never_stores_table(self):
        from base64 import b64encode
        from contextlib import closing
        from pathlib import Path
        import sqlite3
        from tempfile import TemporaryDirectory
        from uuid import uuid4
        from assistant_store import AssistantStore
        from mobile_first_party_attachments import _safe_file
        from server import Workbench, Problem
        folder=self.enterContext(TemporaryDirectory())
        db=Path(folder)/"offline.sqlite"
        store=self.enterContext(closing(AssistantStore(str(db))))
        wb=self.enterContext(closing(Workbench(db)))
        thread=store.new_thread("合成验收")["id"]
        self.assertFalse(_safe_file(self.good[0],self.good[1]))
        for mode in ("manual","pure","orphan","changed"):
            rid=uuid4().hex
            group=(self.good,) if mode=="pure" else (self.good,self.txt)
            if mode=="manual":
                tid=wb.new({"instruction":"核对附件","expected":2})["batch_id"]
                wb.link_chat_task(thread,{"task_id":tid})
            else:
                _,created=wb.new_chat_batch(thread,{"request_id":rid,"instruction":"核对附件",
                    "expected":len(group),"files":[{"filename":n,"sha256":h} for n,_,h in group]})
                tid=created["batch_id"]
            if mode=="orphan":
                # Simulate a structurally inconsistent recovered synthetic DB.
                with wb.lock, closing(sqlite3.connect(db)) as copy:
                    copy.execute("DELETE FROM workbench_chat_task_links WHERE task_id=?",(tid,))
                    copy.commit()
            raw=self.good[1]+b"!" if mode=="changed" else self.good[1]
            with self.subTest(mode=mode), self.assertRaises(Problem) as err:
                wb.upload(tid,{"event_id":rid+":0","filename":self.good[0],"data":b64encode(raw).decode()})
            self.assertEqual(err.exception.status,409 if mode=="changed" else 400)
            self.assertEqual(wb.status(tid)["ready"],0)

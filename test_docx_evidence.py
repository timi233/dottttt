"""Fictitious OOXML packages: test real read-only Workbench intake and abstention."""
from base64 import b64encode
from contextlib import closing
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest import TestCase
from unittest.mock import patch
from xml.sax.saxutils import escape
from zipfile import ZIP_DEFLATED, ZipFile

from docx_evidence import DocxError, DocxFields, read_docx
from literal_fields import requested
from server import Problem, Workbench, desktop_lookup

QUERY = "逐份查 Word 原文字段：负责人"
ML = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
PR = "http://schemas.openxmlformats.org/package/2006/relationships"
OR = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
MAIN_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"


def para(text):
    return f'<w:p><w:r><w:t xml:space="preserve">{escape(text)}</w:t></w:r></w:p>'


def document(*paragraphs, body=None, extra=(), overrides="", rels=None, mime=MAIN_MIME):
    body = "".join(para(text) for text in paragraphs) if body is None else body
    xml = f'<w:document xmlns:w="{ML}" xmlns:r="{OR}"><w:body>{body}</w:body></w:document>'
    types = '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">' \
            f'<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>' \
            f'<Override PartName="/word/document.xml" ContentType="{mime}"/>{overrides}</Types>'
    relationships = f'<Relationships xmlns="{PR}"><Relationship Id="main" Type="{OR}/officeDocument" ' \
                    'Target="word/document.xml"/></Relationships>'
    entries = [("[Content_Types].xml", types), ("_rels/.rels", rels or relationships), ("word/document.xml", xml), *extra]
    output = BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        for name, payload in entries:
            archive.writestr(name, payload)
    return output.getvalue()


def item(name, blob, index):
    return {"filename": name, "data": b64encode(blob).decode(), "event_id": str(index)}


def finish(wb, key):
    deadline = monotonic() + 6
    while (row := wb.status(key))["state"] not in ("complete", "failed") and monotonic() < deadline:
        sleep(0.01)
    return row


class TestDocxEvidence(TestCase):
    def test_physical_body_order_split_runs_and_special_entities(self):
        body = para("先读这一段") + "<w:p/>" + (
            '<w:p><w:r><w:rPr><w:b/></w:rPr><w:t>负责人：</w:t></w:r>'
            '<w:r><w:t>甲 &amp; 乙 &lt; 9</w:t></w:r></w:p>'
        )
        self.assertEqual(read_docx(document(body=body)), ("先读这一段", "", "负责人：甲 & 乙 < 9"))

    def test_withhold_unsupported_mixed_layout_and_containers(self):
        tabs = "<w:p><w:r><w:t>负责人：</w:t><w:tab/><w:t>乙</w:t></w:r></w:p>"
        hidden = "<w:p><w:r><w:rPr><w:vanish/></w:rPr><w:t>负责人：乙</w:t></w:r></w:p>"
        deleted = '<w:p><w:del><w:r><w:delText>负责人：乙</w:delText></w:r></w:del></w:p>'
        linked = '<w:p><w:hyperlink r:id="internal"><w:r><w:t>负责人：乙</w:t></w:r></w:hyperlink></w:p>'
        table = "<w:tbl><w:tr><w:tc>" + para("负责人：乙") + "</w:tc></w:tr></w:tbl>"
        field = '<w:p><w:fldSimple w:instr="TEST">' + '<w:r><w:t>负责人：乙</w:t></w:r></w:fldSimple></w:p>'
        alternate = '<mc:AlternateContent xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"/>'
        for content in (tabs, hidden, deleted, linked, table, field, alternate, "<w:altChunk/>",
                        "<w:sectPr><w:headerReference r:id='internal'/></w:sectPr>",
                        "<w:p><w:r><w:drawing/></w:r></w:p>", para("负责人：人\u202e名"),
                        para("负责人：" + "长" * 1200)):
            with self.subTest(content=content[:90]), self.assertRaises(DocxError):
                read_docx(document(body=para("负责人：甲") + content))
        external = (f'<Relationships xmlns="{PR}"><Relationship Id="main" Type="{OR}/officeDocument" '
                    'Target="https://fixture.invalid/document.xml" TargetMode="External"/></Relationships>')
        for package in (b"not a word file",
                        document("负责人：甲", extra=(("word/unknown.xml", "<part/>"),)),
                        document("负责人：甲", rels=external),
                        document("负责人：甲", mime="application/vnd.ms-word.document.macroEnabled.main+xml"),
                        document("负责人：甲") + b"trailing", document("负责人：甲")[:-8]):
            with self.subTest(len=len(package)), self.assertRaises(DocxError):
                read_docx(package)

    def test_query_field_scope_no_phone_and_unverified_original_is_never_partial(self):
        self.assertIsInstance(desktop_lookup(QUERY), DocxFields)
        self.assertIsNone(requested(QUERY))
        self.assertEqual(desktop_lookup("逐份查 Word 原文字段：「项目负责人」").field, "项目负责人")
        for instruction in (QUERY + " 和联系人", QUERY + "？只看最新的一份"):
            with self.assertRaises(ValueError):
                desktop_lookup(instruction)
        one = document("负责人：甲")
        two = document("负责人：乙")
        first = desktop_lookup(QUERY)
        first.admit("任务.docx", one, sha256(one).hexdigest(), 1)
        first.admit("任务.docx", two, "0" * 64, 2)
        self.assertIn("附件 2 原件无法核对", first.report(expected=2))
        self.assertNotIn("负责人：甲", first.report(expected=2))
        self.assertIn("附件清单不完整", first.report(expected=3))

    def test_normal_style_inherits_hidden_text_and_never_becomes_a_literal_answer(self):
        content_type = ('<Override PartName="/word/styles.xml" '
                        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>')
        relation = (f'<Relationships xmlns="{PR}"><Relationship Id="styles" '
                    f'Type="{OR}/styles" Target="styles.xml"/></Relationships>')
        for marker in ("<w:rPr><w:b/></w:rPr>", "<w:rPr><w:vanish/></w:rPr>"):
            styles = (f'<w:styles xmlns:w="{ML}"><w:style w:styleId="Base" w:type="paragraph">{marker}</w:style>'
                      '<w:style w:styleId="Normal" w:type="paragraph" w:default="1">'
                      '<w:basedOn w:val="Base"/></w:style></w:styles>')
            data = document("负责人：青松", overrides=content_type,
                            extra=(("word/_rels/document.xml.rels", relation), ("word/styles.xml", styles)))
            if "vanish" in marker:
                with self.assertRaises(DocxError):
                    read_docx(data)
            else:
                self.assertEqual(read_docx(data), ("负责人：青松",))

    def test_one_batch_three_word_originals_reopen_workbench_sources_and_export(self):
        docs = (document("审批正文", "负责人：甲"), document("旧负责人：丙", "备注：负责人：丁"),
                document("负责人：私人内容", "另一段", "负责人：待确认"))
        with TemporaryDirectory() as folder, patch("server.ask_model", side_effect=AssertionError) as provider:
            db = Path(folder) / "bench.db"
            with closing(Workbench(db, model="unused")) as wb:
                with self.assertRaises(Problem):
                    wb.new({"instruction": QUERY, "expected": 0})
                key = wb.new({"instruction": QUERY, "expected": 3})["batch_id"]
                for i, blob in enumerate(docs[:2], 1):
                    row = wb.upload(key, item("同名.docx", blob, i))
                    self.assertEqual(row["state"], "collecting")
                    self.assertIsNone(row["result"])
            with closing(Workbench(db, model="unused")) as wb:
                self.assertEqual(wb.upload(key, item("同名.docx", docs[1], 2))["ready"], 2)
                wb.upload(key, item("同名.docx", docs[2], 3))
                row = finish(wb, key)
                self.assertEqual(row["state"], "complete", row["error"])
                text = row["result"]["text"]
                self.assertIn("附件 1 · 同名.docx · word/document.xml · 正文第 2 段\n原文段落：负责人：甲", text)
                self.assertIn("附件 2 · 同名.docx · 正文段落未找到该精确字段", text)
                self.assertIn("核对正文第 1、3 段", text)
                self.assertNotIn("私人内容", text)
                for blob in docs:
                    self.assertIn(sha256(blob).hexdigest(), text)
                exported = wb.export_result(key)
                self.assertIn(text.encode(), exported)
            with closing(Workbench(db)) as wb:
                self.assertEqual(wb.export_result(key), exported)
                with self.assertRaises(Problem):
                    wb.preview_source(key, 0)
                self.assertIn("正文第 2 段：负责人：甲", wb.preview_desktop_source(key, 0)["text"])
                self.assertEqual(wb.db.execute("SELECT count(*) FROM assistant_task_alerts").fetchone()[0], 1)
            provider.assert_not_called()

    def test_mixed_and_unclear_prompt_do_not_expose_partial_paragraphs(self):
        with TemporaryDirectory() as folder, patch("server.ask_model", side_effect=AssertionError) as provider:
            db = Path(folder) / "bench.db"
            doc = item("a.docx", document("负责人：需保护"), 1)
            txt = item("b.txt", "负责人：不可部分发布".encode(), 2)
            with closing(Workbench(db, model="unused")) as wb:
                for question, expected, warning in ((QUERY, 2, "混合格式"),
                                                    ("请总结这几份文件", 1, "Word 核对只支持")):
                    key = wb.new({"instruction": question, "expected": expected})["batch_id"]
                    wb.upload(key, doc)
                    if expected == 2:
                        wb.upload(key, txt)
                    row = finish(wb, key)
                    self.assertEqual(row["state"], "complete")
                    text = row["result"]["text"]
                    self.assertIn(warning, text)
                    self.assertNotIn("需保护", text)
                    self.assertNotIn("不可部分发布", text)
                key = wb.new({"instruction": QUERY, "expected": 1})["batch_id"]
                with self.assertRaises(Problem):
                    wb.upload(key, item("伪装.docx", b"plain text", 1))
                self.assertEqual(wb.status(key)["ready"], 0)
            provider.assert_not_called()

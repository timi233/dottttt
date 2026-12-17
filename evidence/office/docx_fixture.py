"""Synthetic OOXML bytes for source and installed tests; no service or model."""
from io import BytesIO
from xml.sax.saxutils import escape
from zipfile import ZIP_DEFLATED, ZipFile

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

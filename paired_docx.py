"""Render exactly two independently authored, task-bound documents in memory.

Private formatting primitive, not an author/verifier, persisted task result or
download API. The caller supplies verified structured sections; this module
does not infer sections from prose, consult chat history, or interpret markup.
"""
from dataclasses import dataclass
from io import BytesIO
import re
import unicodedata
from xml.sax.saxutils import escape
from zipfile import ZIP_STORED, ZipFile, ZipInfo

_TASK = re.compile(r"[0-9a-f]{32}")
_MAX_TITLE = 256
_MAX_PARAGRAPH = 4096
_MAX_PARAGRAPHS = 32
_MAX_TEXT = 20 * 1024  # combined UTF-8 title + body bytes per generic document
WORD_PAIR_MAX_BYTES = 128 * 1024
# The verified literal-review author accepts 2–8 originals, a basename of
# <=255 code points (<=1020 UTF-8 bytes), and an exact <=2048-byte field line.
# Bound its *formatted* report: title, introduction (<=48-code-point field
# and pair code), then a finding and separate digest for each of eight rows.
# 256 bytes per finding cover the ordinal, location/count, tab notation or
# review reason, while 128 bytes cover the fixed SHA-256 label and digest.
# This budget does not apply to the generic formatter or its callers.
_MAX_LITERAL_REVIEW_PARAGRAPHS = 1 + 2 * 8
_MAX_LITERAL_REVIEW_TEXT = _MAX_TITLE + 512 + 8 * (255 * 4 + 2048 + 256 + 128)
_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
_OFFICE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_TYPES = (
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    '<Override PartName="/word/document.xml" '
    'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>'
)
_RELS = (f'<Relationships xmlns="{_REL}"><Relationship Id="main" Type="{_OFFICE}/officeDocument" '
         'Target="word/document.xml"/></Relationships>')


@dataclass(frozen=True, slots=True)
class WordSection:
    task_id: str
    title: str
    paragraphs: tuple[str, ...]
    # Zero-based body paragraphs grouped with their successor by the author.
    keep_with_next: tuple[int, ...] = ()


@dataclass(frozen=True, slots=True)
class WordOutput:
    task_id: str
    slot: int  # 1-based, scoped by task_id
    title: str
    content: bytes

    @property
    def filename(self):
        # Display titles never become paths, ZIP part names or headers.
        return f"document-{self.slot}.docx"


def _size(text, limit):
    if type(text) is not str or not 0 < len(text) <= limit or not text.strip():
        raise ValueError("missing or oversized document text")
    for ch in text:
        value = ord(ch)
        if (unicodedata.category(ch) in {"Cc", "Cf", "Cs", "Zl", "Zp"}
                or 0xfdd0 <= value <= 0xfdef or (value & 0xffff) in {0xfffe, 0xffff}):
            raise ValueError("unsupported document text")
    size = len(text.encode("utf-8"))
    if size > limit:
        raise ValueError("oversized document text")
    return size


def _comparison(text):
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def _check(task_id, section, *, max_paragraphs, max_text):
    if type(section) is not WordSection or type(section.task_id) is not str or section.task_id != task_id:
        raise ValueError("document section is not bound to this task")
    size = _size(section.title, _MAX_TITLE)
    if type(section.paragraphs) is not tuple or not 1 <= len(section.paragraphs) <= max_paragraphs:
        raise ValueError("expected a bounded tuple of paragraphs")
    if (type(section.keep_with_next) is not tuple or len(section.keep_with_next) >= len(section.paragraphs)
            or any(type(i) is not int or not 0 <= i < len(section.paragraphs) - 1 for i in section.keep_with_next)):
        raise ValueError("invalid paragraph grouping")
    for paragraph in section.paragraphs:
        size += _size(paragraph, _MAX_PARAGRAPH)
        if size > max_text:
            raise ValueError("oversized document section")
    return _comparison(section.title), _comparison(" ".join(section.paragraphs))


def _paragraph(text, *, title=False, keep_next=False):
    keep = "<w:keepNext/>" if keep_next else ""
    layout = ('<w:pPr><w:keepNext/><w:spacing w:after="240"/><w:outlineLvl w:val="0"/></w:pPr>'
              if title else f'<w:pPr>{keep}<w:keepLines/><w:spacing w:after="120"/></w:pPr>')
    style = '<w:rPr><w:b/><w:sz w:val="36"/></w:rPr>' if title else '<w:rPr><w:sz w:val="24"/></w:rPr>'
    return f'<w:p>{layout}<w:r>{style}<w:t xml:space="preserve">{escape(text)}</w:t></w:r></w:p>'


def _package(section):
    body = _paragraph(section.title, title=True) + "".join(
        _paragraph(p, keep_next=i in section.keep_with_next) for i, p in enumerate(section.paragraphs))
    xml = f'<w:document xmlns:w="{_W}"><w:body>{body}</w:body></w:document>'
    output = BytesIO()
    with ZipFile(output, "w") as archive:
        for name, value in (("[Content_Types].xml", _TYPES), ("_rels/.rels", _RELS), ("word/document.xml", xml)):
            # Stored, bounded, and deterministic (no clock, OS stamp or high-ratio compression).
            part = ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            part.create_system = 0
            archive.writestr(part, value.encode("utf-8"), compress_type=ZIP_STORED)
    content = output.getvalue()
    # Keep the persisted/downloaded package limit, including actual XML
    # escaping and ZIP overhead. The complete pair is still all-or-nothing.
    if len(content) > WORD_PAIR_MAX_BYTES:
        raise ValueError("oversized document package")
    return content


def render_word_pair(task_id: str, sections: tuple[WordSection, WordSection]) -> tuple[WordOutput, WordOutput]:
    """Return the complete pair or raise; never emit a partial result.

    Reject a repeated title or a duplicated normalized body, regardless of
    paragraph breaks. This does not establish semantic independence or prove
    provenance: the trusted caller is responsible for both before rendering.
    """
    return _render_pair(task_id, sections, max_paragraphs=_MAX_PARAGRAPHS, max_text=_MAX_TEXT)


def _render_literal_review_pair(task_id, sections):
    """Only for the sealed, already verified 2–8-original literal review."""
    return _render_pair(task_id, sections, max_paragraphs=_MAX_LITERAL_REVIEW_PARAGRAPHS,
                        max_text=_MAX_LITERAL_REVIEW_TEXT)


def _render_pair(task_id, sections, *, max_paragraphs, max_text):
    if type(task_id) is not str or not _TASK.fullmatch(task_id):
        raise ValueError("invalid task id")
    if type(sections) is not tuple or len(sections) != 2:
        raise ValueError("two structured document sections are required")
    first, second = sections
    a_title, a_body = _check(task_id, first, max_paragraphs=max_paragraphs, max_text=max_text)
    b_title, b_body = _check(task_id, second, max_paragraphs=max_paragraphs, max_text=max_text)
    if a_title == b_title or a_body == b_body:
        raise ValueError("the two titles and bodies must be distinct")
    return (WordOutput(task_id, 1, first.title, _package(first)),
            WordOutput(task_id, 2, second.title, _package(second)))

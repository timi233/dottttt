"""Read-only literal field evidence from a narrow WordprocessingML body.

No Office process, filesystem extraction, rendering, relationship resolution
outside the whitelist, model, or mobile projection.
"""
from hashlib import sha256
from pathlib import PurePath
import re
from struct import error as StructError
from unicodedata import normalize
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile
from zlib import error as ZipError

from inbox import MAX_FILES, _filename
from literal_fields import (_CN_NUMBER, _CN_PLAIN_FIELDS, _EN_PLAIN_FIELDS, _LIMIT,
                            _NAT_EN_COUNT, _natural_label, _source_count, _unresolved, _unsafe)
from xlsx_intake import XlsxError, _part, _relationships, _unpack, _xml


GUIDE = "Word 核对只支持普通正文段落中的原文字段。例如：逐份查 Word 原文字段：负责人"
_HELP = "只核对整批原始 .docx，不混入其他格式，不读取表格、图片、修订、页眉或链接。"
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_W14 = "{http://schemas.microsoft.com/office/word/2010/wordml}"
_C = "{http://schemas.openxmlformats.org/package/2006/content-types}"
_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/"
_P = "http://schemas.openxmlformats.org/package/2006/relationships/"
_MC = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"
_A = "application/vnd.openxmlformats-officedocument."
_M = _A + "wordprocessingml."
_MAIN = "word/document.xml"
_TYPES = "[Content_Types].xml"
_ROOT = "_rels/.rels"
_DOC_RELS = "word/_rels/document.xml.rels"
_BIB_RELS = "customXml/_rels/item1.xml.rels"
_RELS_TYPE = "application/vnd.openxmlformats-package.relationships+xml"
_XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"
_BIB = "{http://schemas.openxmlformats.org/officeDocument/2006/bibliography}Sources"
_DATA = "{http://schemas.openxmlformats.org/officeDocument/2006/customXml}datastoreItem"
_PARTS = {
    _MAIN: (_M + "document.main+xml", _W + "document"),
    _ROOT: (_RELS_TYPE, None),
    _DOC_RELS: (_RELS_TYPE, None),
    _BIB_RELS: (_RELS_TYPE, None),
    "docProps/core.xml": ("application/vnd.openxmlformats-package.core-properties+xml",
                          "{http://schemas.openxmlformats.org/package/2006/metadata/core-properties}coreProperties"),
    "docProps/app.xml": (_A + "extended-properties+xml",
                         "{http://schemas.openxmlformats.org/officeDocument/2006/extended-properties}Properties"),
    "docProps/thumbnail.jpeg": ("image/jpeg", None),  # Package thumbnail bytes are never interpreted.
    "word/theme/theme1.xml": (_A + "theme+xml", "{http://schemas.openxmlformats.org/drawingml/2006/main}theme"),
    "word/stylesWithEffects.xml": ("application/vnd.ms-word.stylesWithEffects+xml", _W + "styles"),
    "customXml/item1.xml": ("application/xml", _BIB),
    "customXml/itemProps1.xml": (_A + "customXmlProperties+xml", _DATA),
    **{f"word/{kind}.xml": (_M + kind + "+xml", _W + ("fonts" if kind == "fontTable" else kind))
       for kind in ("styles", "settings", "webSettings", "fontTable", "numbering")},
}
_ROOT_ROLES = {
    _R + "officeDocument": _MAIN,
    _P + "metadata/core-properties": "docProps/core.xml",
    _R + "extended-properties": "docProps/app.xml",
    _P + "metadata/thumbnail": "docProps/thumbnail.jpeg",
}
_DOC_ROLES = {
    "http://schemas.microsoft.com/office/2007/relationships/stylesWithEffects": "word/stylesWithEffects.xml",
    _R + "theme": "word/theme/theme1.xml",
    **{_R + kind: f"word/{kind}.xml"
       for kind in ("styles", "settings", "webSettings", "fontTable", "numbering")},
}
_BIB_ROLES = {_R + "customXmlProps": "customXml/itemProps1.xml"}
_MAX_PARAGRAPHS = 512
_MAX_PARAGRAPH_BYTES = 16 * 1024
_MAX_TEXT = 64 * 1024
_MAX_RESULT = 24 * 1024
_MAX_CHECKED_XML = 2 * 1024 * 1024
_ID = re.compile(r"[0-9a-fA-F]{8}")
_STYLE = re.compile(r"[\w. -]{1,96}")
_R_FREQ = {"rsidR", "rsidRPr", "rsidDel", "rsidRDefault", "rsidP", "rsidSect"}
_UNSAFE_STYLE = {"vanish", "specVanish", "webHidden", "numPr", "pPrChange", "rPrChange", "bidi", "rtl",
                 "ins", "del", "moveFrom", "moveTo", "drawing", "object", "tbl", "fldSimple", "altChunk"}


class DocxError(ValueError):
    pass


class DocxLimitError(DocxError):
    """Human-actionable limits of structurally supported Word body text."""


def _require(ok):
    if not ok:
        raise DocxError("Word 格式不在可安全核对的范围内。")


def _parsed(raw):
    text = raw.decode("utf-8-sig")
    # XML processing instructions must not smuggle a stylesheet or any
    # alternate rendering instructions into the trusted part projection.
    if text.startswith("<?xml "):
        end = text.find("?>")
        _require(end >= 0)
        text = text[end + 2:]
    _require("<?" not in text)
    return _xml(raw)


def _separate(root):
    _require(not (root.text or "").strip() and all(not (el.tail or "").strip() for el in root))


def _types(parts, root):
    _require(root.tag == _C + "Types" and not root.attrib)
    _separate(root)
    defaults, overrides = {}, {}
    optional_mimes = {"xml": "application/xml", "rels": _RELS_TYPE, "jpeg": "image/jpeg"}
    for node in root:
        _require(not len(node) and not (node.text or "").strip())
        if node.tag == _C + "Default" and node.attrib.keys() == {"Extension", "ContentType"}:
            ext, mime = node.get("Extension"), node.get("ContentType")
            _require(ext not in defaults and optional_mimes.get(ext) == mime)
            defaults[ext] = mime
        elif node.tag == _C + "Override" and node.attrib.keys() == {"PartName", "ContentType"}:
            path, mime = node.get("PartName"), node.get("ContentType")
            _require(path.startswith("/"))
            name = _part(path[1:])
            _require(name in parts and name in _PARTS and name not in overrides and _PARTS[name][0] == mime)
            overrides[name] = mime
        else:
            _require(False)
    for name in parts.keys() - {_TYPES}:
        _require(overrides.get(name, defaults.get(name.rsplit(".", 1)[-1])) == _PARTS[name][0])


def _links(root, roles, *, prefix="", bibliography=False):
    _separate(root)
    roles = dict(roles)
    # The default Word template may contain exactly an empty bibliography
    # part. Never resolve a relative path from the package dynamically.
    if bibliography:
        roles[_R + "customXml"] = "customXml/item1.xml"
    parsed = {}
    for node in root:
        if (bibliography and node.get("Type") == _R + "customXml"
                and node.get("Target") == "../customXml/item1.xml"):
            node.set("Target", "/customXml/item1.xml")
    for kind, target in _relationships(root, roles, base=prefix).values():
        _require(kind == target and target not in parsed)
        parsed[target] = kind
    return set(parsed)


def _known_parts(blob):
    parts = _unpack(blob)
    _require({_TYPES, _ROOT, _MAIN} <= parts.keys() <= {_TYPES, *_PARTS})
    _require(sum(map(len, parts.values())) <= _MAX_CHECKED_XML)
    _types(parts, _parsed(parts[_TYPES]))
    roots = {name: _parsed(parts[name]) for name in parts if name not in {_TYPES, "docProps/thumbnail.jpeg"}}
    reached = {_TYPES, _ROOT} | _links(roots[_ROOT], _ROOT_ROLES)
    _require(_MAIN in reached)
    if _DOC_RELS in roots:
        reached.add(_DOC_RELS)
        reached |= _links(roots[_DOC_RELS], _DOC_ROLES, prefix="word/", bibliography=True)
    if "customXml/item1.xml" in reached:
        item = roots["customXml/item1.xml"]
        _require(item.tag == _BIB and not len(item) and not (item.text or "").strip()
                 and _BIB_RELS in roots)
        reached.add(_BIB_RELS)
        reached |= _links(roots[_BIB_RELS], _BIB_ROLES, prefix="customXml/")
        _require("customXml/itemProps1.xml" in reached)
    _require(reached == parts.keys())
    for name, root in roots.items():
        expected_root = _PARTS[name][1]
        _require(expected_root is None or root.tag == expected_root)
    settings = roots.get("word/settings.xml")
    if settings is not None:
        _require(not any(node.tag in {_W + x for x in ("attachedTemplate", "trackRevisions", "documentProtection",
                                                        "mailMerge", "updateFields", "linkStyles")}
                         for node in settings.iter()))
    return roots


def _ids(node):
    for key, value in node.attrib.items():
        _require((key in {_W14 + "paraId", _W14 + "textId"} or key.removeprefix(_W) in _R_FREQ
                  and key.startswith(_W)) and bool(_ID.fullmatch(value)))


def _properties(node, allowed):
    _require(not node.attrib)
    _separate(node)
    seen = set()
    for item in node:
        name = item.tag.removeprefix(_W)
        _require(item.tag.startswith(_W) and name in allowed and name not in seen and not len(item)
                 and not (item.text or "").strip()
                 and all(k.startswith(_W) and not _unsafe(v) for k, v in item.attrib.items()))
        seen.add(name)
    return {item.tag.removeprefix(_W): item for item in node}


def _styles(roots, used):
    blocked = {_W + tag for tag in _UNSAFE_STYLE}
    struck = {_W + "strike", _W + "dstrike"}

    def supported(node):
        # A plain citation cannot preserve a crossed-out field. Follow
        # the used/default style chains, not every style in a template.
        return not any(n.tag in blocked or (n.tag in struck and n.get(_W + "val") not in {"0", "off", "false"})
                       for n in node.iter())

    had_styles = False
    for path in ("word/styles.xml", "word/stylesWithEffects.xml"):
        root = roots.get(path)
        if root is None:
            continue
        had_styles = True
        styles = {}
        names = set(used)
        for node in root:
            if node.tag == _W + "docDefaults":
                _require(supported(node))
            if node.tag == _W + "style":
                ident = node.get(_W + "styleId", "")
                _require(bool(_STYLE.fullmatch(ident)) and ident not in styles)
                styles[ident] = node
                if node.get(_W + "default") in {"1", "true", "on"} and node.get(_W + "type") in {"paragraph", "character"}:
                    names.add(ident)
        checked = set()
        for name in sorted(names):
            chain = set()
            while name not in checked:
                _require(name in styles and name not in chain)
                chain.add(name)
                node = styles[name]
                _require(supported(node))
                bases = node.findall(_W + "basedOn")
                _require(len(bases) <= 1)
                if not bases:
                    break
                name = bases[0].get(_W + "val", "")
            checked.update(chain)
    _require(had_styles or not used)


def _paragraphs(roots):
    root = roots[_MAIN]
    _require(root.attrib.keys() <= {_MC + "Ignorable"} and len(root) == 1 and root[0].tag == _W + "body")
    _separate(root)
    body = root[0]
    _require(not body.attrib)
    _separate(body)
    lines, styles = [], set()
    total = 0
    for index, item in enumerate(body):
        _ids(item)
        _separate(item)
        if item.tag == _W + "sectPr" and index == len(body) - 1:
            _require(all(child.tag in {_W + x for x in ("pgSz", "pgMar", "cols", "docGrid", "type",
                                                       "pgNumType", "titlePg", "formProt", "vAlign")}
                         and not len(child) and not (child.text or "").strip()
                         and all(k.startswith(_W) and not _unsafe(v) for k, v in child.attrib.items())
                         for child in item))
            continue
        _require(item.tag == _W + "p")
        if len(lines) >= _MAX_PARAGRAPHS:
            raise DocxLimitError(f"正文超过 {_MAX_PARAGRAPHS} 段。")
        chunks = []
        for order, run in enumerate(item):
            if run.tag == _W + "pPr" and order == 0:
                props = _properties(run, {"pStyle", "keepNext", "keepLines", "spacing", "ind", "jc", "widowControl",
                                          "outlineLvl", "contextualSpacing", "pageBreakBefore"})
                if "pStyle" in props:
                    ident = props["pStyle"].get(_W + "val", "")
                    _require(bool(_STYLE.fullmatch(ident)))
                    styles.add(ident)
                continue
            _require(run.tag == _W + "r")
            _ids(run)
            _separate(run)
            for num, token in enumerate(run):
                if token.tag == _W + "rPr" and num == 0:
                    props = _properties(token, {"rStyle", "b", "bCs", "i", "iCs", "u", "color", "lang", "sz",
                                                "szCs", "rFonts", "highlight", "noProof"})
                    if "rStyle" in props:
                        ident = props["rStyle"].get(_W + "val", "")
                        _require(bool(_STYLE.fullmatch(ident)))
                        styles.add(ident)
                elif token.tag == _W + "t":
                    _require(not len(token) and token.attrib.keys() <= {_XML_SPACE}
                             and token.get(_XML_SPACE, "default") in {"default", "preserve"})
                    value = token.text or ""
                    _require(not _unsafe(value) and "\t" not in value
                             and (token.get(_XML_SPACE) == "preserve" or value == value.strip(" ")))
                    chunks.append(value)
                else:
                    _require(False)
        text = "".join(chunks)
        size = len(text.encode("utf-8"))
        if size > _MAX_PARAGRAPH_BYTES:
            raise DocxLimitError(f"正文第 {len(lines) + 1} 段超过 {_MAX_PARAGRAPH_BYTES // 1024} KiB（按 UTF-8 计）。")
        total += size
        if total > _MAX_TEXT:
            raise DocxLimitError(f"正文合计超过 {_MAX_TEXT // 1024} KiB（按 UTF-8 计）。")
        lines.append(text)
    _styles(roots, styles)
    return tuple(lines)


def read_docx(blob):
    """Return logical main-body paragraph text in XML order (not page order)."""
    try:
        return _paragraphs(_known_parts(blob))
    except (XlsxError, BadZipFile, ParseError, StructError, UnicodeError, ZipError, OverflowError, KeyError):
        raise DocxError("Word 的压缩包、XML 或内部关系不在可安全核对的范围内。") from None


def is_docx(name):
    return type(name) is str and PurePath(name).suffix.lower() == ".docx"


_QUERY = re.compile(r"逐份查 ?Word ?原文字段[：:] *(?P<field>[^。？?]+)[。？?]?", re.I | re.ASCII)


# The document type and per-file scope must both be explicit. Never drop
# a filter, a second task, or a request for a single batch-wide answer.
_FLAGS = re.I | re.ASCII
_WORD_ZH = re.compile(
    rf"(?:请问[，, ]*)?(?:(?P<each>每一?份|各份)|这几份|(?:这)? *(?P<count>{_CN_NUMBER}) *份)"
    r" *Word *(?:文档|文件|附件)?(?:里|中)?的 *(?P<field>.{1,66}?) *"
    r"(?P<separate>分别|各自)?是(?:什么|多少|谁|哪位|哪个)[？?]?"
    r"(?:[，, ]*(?:请)?(?:注明|列出|给出|标明|附上|引用)(?:原文|出处|来源|文件名和段号)[。.]?)?", _FLAGS)
_WORD_EN = re.compile(
    r"(?:what|who) is (?:the )?(?P<field>.{1,66}?) (?:in|for|of) each "
    rf"(?:Word (?:document|file)|of (?:(?:the|these) )?(?:{_NAT_EN_COUNT} )??Word (?:documents|files))"
    r"\?(?: (?:please )?cite (?:the )?sources?\.?)?", _FLAGS)


_WORD_COMPARE_ZH = re.compile(
    rf"(?:请问[，, ]*)?(?:这些|这几份|所有|全部|(?:这)? *(?P<count>{_CN_NUMBER}) *份)"
    r" *Word *(?:文档|文件|附件)?(?:里|中)?的 *(?P<field>.{1,66}?) *"
    r"(?:都)?(?:(?P<doubt>是否|是不是)|是)?(?:一致|相同|一样)(?:的)?(?P<tail>吗|么)?(?P<punct>[？?])?"
    r"(?:[，, ]*(?:请)?(?:注明|列出|给出?|标明|附上|引用)(?:原文|出处|来源|文件名和段号)[。.]?)?", _FLAGS)
_WORD_COMPARE_EN = re.compile(
    r"is (?:the )?(?P<field>.{1,66}?) (?:consistent|the same|identical) (?:across|in) "
    rf"(?:all(?: the| {_NAT_EN_COUNT})?|these|the) Word (?:documents|files)"
    r"\?(?: (?:please )?cite (?:the )?sources?\.?)?", _FLAGS)


_WORD_COVERAGE_ZH = re.compile(
    rf"(?:请问[，, ]*)?(?:(?:这)? *(?P<count>{_CN_NUMBER}) *份"
    r" *Word *(?:文档|文件|附件)?(?:里|中)[，, ]*哪(?:些|几份|份)(?:的)?正文"
    r"|哪(?:些|几份|份) *Word *(?:文档|文件|附件)?的正文) *"
    r"(?:缺少|没有) *(?P<field>.{1,66}?) *字段[？?]?"
    r"(?:[，, ]*(?:请)?(?:注明|列出|给出?|标明)(?:出处|来源|文件名和段号)[。.]?)?", _FLAGS)
_WORD_COVERAGE_EN = re.compile(
    rf"which (?:of (?:(?:the|these) )?(?:{_NAT_EN_COUNT} )??)?Word (?:documents|files) "
    r"(?:lack|are missing) (?:the )?(?P<field>.{1,66}?) field in (?:the |their )?(?:main )?body"
    r"\?(?: (?:please )?cite (?:the )?sources?\.?)?", _FLAGS)


def _word_question(text):
    if len(text) > 256 or _unsafe(text):
        return None
    zh = _WORD_COVERAGE_ZH.fullmatch(text)
    match = zh or _WORD_COVERAGE_EN.fullmatch(text)
    coverage = match is not None
    compare = False
    if not coverage:
        zh = _WORD_COMPARE_ZH.fullmatch(text)
        if zh and not (zh["doubt"] or zh["tail"] or zh["punct"]):
            return None
        match = zh or _WORD_COMPARE_EN.fullmatch(text)
        compare = match is not None
        if not compare:
            zh = _WORD_ZH.fullmatch(text)
            if zh and not (zh["each"] or zh["separate"]):
                return None
            match = zh or _WORD_EN.fullmatch(text)
            if not match:
                return None
    try:
        field = _natural_label(match["field"], _CN_PLAIN_FIELDS if zh else _EN_PLAIN_FIELDS)
    except ValueError:
        # Unsupported questions still take the ordinary Office abstention
        # path. Do not infer a field name from prose or remove qualifiers.
        return None
    try:
        return field, _source_count(match["count"]), compare, coverage
    except ValueError:
        raise ValueError("请核对 Word 份数；可直接问：每份 Word 文档的负责人是谁？") from None


def _word_field(paragraph, field):
    # Word often pads labels with NBSP or ideographic spaces. Mismatched
    # padding must not hide a second, conflicting occurrence. Leave the
    # interior of the key, the cited paragraph and value semantics intact.
    label, *values = re.split(r"[:：]", paragraph, maxsplit=1)
    return values[0].strip(" ") if values and label.strip() == field else None


def _coverage_observation(field, paragraphs, matches):
    """Classify text that was completely parsed from one verified Word body."""
    if matches:
        positions = "、".join(str(n) for n, _, _ in matches)
        origin = f"word/document.xml · 正文第 {positions} 段"
        known = {value for _, _, value in matches if not _unresolved(value)}
        conditions = []
        if any(_unresolved(value) for _, _, value in matches):
            conditions.append("有空值或占位")
        if len(known) > 1:
            conditions.append("值有冲突")
        if conditions:
            return "check", f"字段存在，值需核对（{'、'.join(conditions)}） · {origin}"
        return "found", f"字段存在 · {origin}"
    if not any(paragraph.strip() for paragraph in paragraphs):
        return "unknown", "无法判定：未找到可核对的正文内容"

    # Textual or differently formatted mentions may be relevant. Fold only
    # to conservatively withhold a negative claim, never to verify a field.
    term = normalize("NFKC", field).casefold()
    mentions = [str(n) for n, paragraph in enumerate(paragraphs, 1)
                if term in normalize("NFKC", paragraph).casefold()]
    if mentions:
        return "unknown", ("无法判定：正文提及字段名或相似写法，但没有独立的「字段：值」段落"
                           f" · word/document.xml · 正文第 {'、'.join(mentions)} 段")

    span = "1" if len(paragraphs) == 1 else f"1–{len(paragraphs)}"
    return "missing", ("在可核对的 Word 正文中未找到明确字段"
                       f" · word/document.xml · 已扫描正文第 {span} 段（含空段）")


class DocxFields:
    @classmethod
    def parse(cls, instruction):
        text = instruction.strip()
        if not re.match(r"逐份查 ?Word ?原文字段[：:]", text, re.I | re.ASCII):
            question = _word_question(text)
            return cls(*question) if question else None
        matched = _QUERY.fullmatch(text) if len(text) <= 100 else None
        try:
            if not matched:
                raise ValueError()
            return cls(_natural_label(matched["field"], _CN_PLAIN_FIELDS))
        except ValueError:
            raise ValueError(GUIDE) from None

    def __init__(self, field, source_count=None, compare=False, coverage=False):
        self.field, self.source_count, self.compare, self.coverage = field, source_count, compare, coverage
        self.sources = []

    def admit(self, name, raw, digest, index):
        if index != len(self.sources) + 1 or index > MAX_FILES:
            raise ValueError("附件顺序与任务清单不符。")
        self.sources.append((name, raw, digest))

    def report(self, *, expected):
        return self.output(expected=expected)[0]

    def matches_quote(self, paragraph):
        value = _word_field(paragraph, self.field)
        return not self.coverage and value is not None and not _unresolved(value)

    def output(self, *, expected):
        """Build the readable result and exact, ordered paragraph references together."""
        def stop(why):
            return f"未给出 Word 字段结果：{why}。未调用模型。", []

        if type(expected) is not int or not 1 <= expected <= MAX_FILES or expected != len(self.sources):
            return stop("附件清单不完整")
        if self.source_count is not None and self.source_count != expected:
            return stop("提问中的 Word 份数与实际附件清单不符")
        if self.compare and expected < 2:
            return stop("跨文档比对至少需要两份 Word 原件")
        if any(not is_docx(name) or _unsafe(name) for name, _, _ in self.sources):
            return stop("只核对完整 DOCX 批次，不从混合格式里只挑一部分")
        reports, citations, values, coverage = [], [], [], []
        for index, (name, raw, digest) in enumerate(self.sources, 1):
            label = f"附件 {index} · {name}"
            try:
                _filename(name)
                _require(type(raw) is bytes and sha256(raw).hexdigest() == digest)
                paragraphs = read_docx(raw)
            except ValueError:
                return stop(f"附件 {index} 原件无法核对，不给部分结果")
            matches = []
            for n, paragraph in enumerate(paragraphs, 1):
                content = _word_field(paragraph, self.field)
                if content is not None:
                    # Scan long narrative paragraphs within the existing
                    # body budget, but never truncate an actual matching
                    # field. A later long match must block the entire batch.
                    if len(paragraph.encode("utf-8")) > _LIMIT:
                        text, _ = stop(f"{label} · word/document.xml · 正文第 {n} 段"
                                       f"命中字段，但原文超过 {_LIMIT // 1024} KiB，不截断或给部分结果")
                        return text + f"\nSHA-256：{digest}", []
                    matches.append((n, paragraph, content))
            if self.coverage:
                state, note = _coverage_observation(self.field, paragraphs, matches)
                coverage.append(state)
            elif not matches:
                note = "正文段落未找到该精确字段，不推断全文缺失"
            elif any(_unresolved(value) or value != matches[0][2] for _, _, value in matches):
                note = "存在空值、占位或冲突，未代选；核对正文第 " + "、".join(str(n) for n, _, _ in matches) + " 段"
            else:
                n, paragraph, value = matches[0]
                values.append(value)
                note = f"word/document.xml · 正文第 {n} 段\n原文段落：{paragraph}"
                citations.append({"attachment": index, "paragraph": n, "quote": paragraph, "sha256": digest})
                if len(matches) > 1:
                    note += f"\n共 {len(matches)} 处同值，列首处。"
            reports.append(f"{label} · {note}\nSHA-256：{digest}")
        heading = f"逐份核对 Word 原文字段「{self.field}」 · {expected} 份"
        if self.compare:
            if len(values) != expected:
                outcome = "暂不能判断这批文档是否一致"
            elif len(set(values)) == 1:
                outcome = "原文字段值一致"
            else:
                outcome = "原文字段值有差异"
            heading = (f"Word 原文字段「{self.field}」：{outcome}。\n"
                       f"{len(values)}/{expected} 份可核对。只比对原文字段值，不推断含义。")
        if self.coverage:
            absent = coverage.count("missing")
            if absent:
                slots = "、".join(f"附件 {n}" for n, state in enumerate(coverage, 1) if state == "missing")
                headline = f"在可核对的 Word 正文中未找到明确字段：{slots}。"
            elif coverage.count("unknown") == expected:
                headline = "没有能判定是否有明确字段的 Word 正文。"
            else:
                headline = "可判定的 Word 正文均有该字段。"
            heading = (f"Word 正文字段「{self.field}」 · {expected} 份\n{headline}\n"
                       f"{absent} 份未找到，{coverage.count('found')} 份字段存在，"
                       f"{coverage.count('check')} 份字段存在但值需核对，{coverage.count('unknown')} 份无法判定。\n"
                       "仅核对普通正文的精确「字段：值」格式，不推断全文缺项；结果不显示字段值。")
        text = "\n\n".join([heading, _HELP + " 段号按正文 XML 的段落顺序计算（含空段），不是页码。未调用模型。",
                             *reports])
        return (text, citations) if len(text.encode("utf-8")) <= _MAX_RESULT else stop("证据超出可展示上限，未截取部分结果")

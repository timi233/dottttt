"""Desktop-only, one exact field *per file*, not a batch-wide conclusion.

The trusted Workbench supplies the ordered, sealed task. Never select a
subset from a question, attachment, draft answer or search result. There is
no generated text to trust: every published value and quote comes from a
complete scan of its own original. This is not a phone authorization path.
"""
from dataclasses import dataclass
import re

from attachment_answer_verifier import _read
from inbox import MAX_FILES
from literal_fields import (
    _CN_NUMBER, _CN_PLAIN_FIELDS, _EN_PLAIN_FIELDS, _Hit, _KEY, _NAT_EN_ASK, _NAT_EN_COUNT,
    _NAT_EN_FILES, _NAT_EN_HEAD, _NAT_EN_SUMMARY, _NAT_QUOTED, _NAT_ZH_START,
    _NAT_ZH_SUMMARY, _SHEET_ERROR_TOKENS, _natural_label, _source_count, _unresolved, _unsafe, blank_field_original,
)


_HELP = ("请逐份核对一个原文字段，例如：每份附件的「负责人」是谁？"
         "不筛选版本或部分附件，不推断含义。")
# A few spoken variants outside the common-value grammar. Keep "这些附件"
# and "这批附件" with the existing multi-field command, even with 分别.
_ZH_VARIANT = re.compile(
    r"(?:请问[，, ]*)?在?(?:(?P<each>每一份|每一?个|各个)|这几份)(?:附件|文件)(?:里|中)?的?[，, ]*")
_ZH_END = re.compile(
    r" *(?P<separate>分别|各自)?是(?:什么|多少|谁|哪位|哪个)[？?]?"
    r"(?:[，, ]*(?:请)?(?:注明|列出|给出|标明|附上?|引用)(?:原文|出处|来源|文件名和行号)[。.]?)?\Z")
_FLAGS = re.I | re.ASCII
# Prefer uncounted "attached files" to treating "attached" as a number.
_EACH = rf"each (?:attachment|(?:attached )?file|of (?:(?:the|these) )?(?:{_NAT_EN_COUNT} )??{_NAT_EN_FILES})"
_EN_FRONT = re.compile(rf"(?:in|for) {_EACH}, +", _FLAGS)
_EN_SCOPE = re.compile(rf" (?:in|for|of) {_EACH}(?=\W|\Z)", _FLAGS)
_EN_END = re.compile(
    r"\?(?: (?:please )?(?:cite (?:the )?(?:sources?|original lines?)|"
    r"(?:show|give|quote) (?:the )?original lines?)\.?)?\Z", _FLAGS)


_MATCH_HELP = ("请用引号指定一个原文字段和一个完整值，例如：哪些附件的「状态」是「通过」？"
               "不接受占位值、额外条件或其他任务。")
_MATCH_ZH = re.compile(
    rf"(?:请问[，, ]*)?(?:(?:这)? *(?P<count>{_CN_NUMBER}) *份(?:附件|文件)(?:里|中)[，, ]*)?"
    rf"哪(?:些|一?份|几份)(?:附件|文件)的 *(?P<field>{_NAT_QUOTED.pattern}) *(?:是|为|等于) *")
_MATCH_ZH_END = re.compile(
    r"[？?]?(?:[，, ]*(?:请)?(?:给出|附上|注明|列出|引用)(?:原文|出处|来源|文件名和行号)[。.]?)?")
_MATCH_EN = re.compile(
    rf"which (?:of (?:(?:the|these) )?(?:{_NAT_EN_COUNT} )??)?{_NAT_EN_FILES} "
    rf"list (?P<field>{_NAT_QUOTED.pattern}) as +", _FLAGS)
# Count-first aliases must still identify a complete quoted equality, not a
# general request about a value. Preserve both literal operands unchanged.
_MATCH_COUNTED_ZH = re.compile(
    rf"(?:请问[，, ]*)?(?:在)?这 *(?P<count>{_CN_NUMBER}) *份(?:附件|文件)(?:里|中)[，,] *"
    rf"(?P<field>{_NAT_QUOTED.pattern}) *等于 *")
_MATCH_COUNTED_ZH_END = re.compile(r" *的是哪些(?:附件|文件)?[？?]")
_MATCH_COUNTED_EN = re.compile(
    rf"among these {_NAT_EN_COUNT} {_NAT_EN_FILES}, which (?:ones )?have "
    rf"(?P<field>{_NAT_QUOTED.pattern}) equal to +", _FLAGS)
_COVERAGE_HELP = ("请一次指定一个原文字段，例如：哪些附件缺少「负责人」字段？"
                  "只核对字段是否存在，不筛选部分附件。")
_COVERAGE_ZH = re.compile(
    rf"(?:请问[，, ]*)?(?:(?:这)? *(?P<count>{_CN_NUMBER}) *份(?:附件|文件)(?:里|中)[，, ]*)?"
    rf"哪(?:些|一?份|几份)(?:附件|文件)(?:缺少|缺了|没有) *(?P<field>{_NAT_QUOTED.pattern}|"
    rf"{'|'.join(sorted(_CN_PLAIN_FIELDS))}) *字段 *")
_COVERAGE_EN = re.compile(
    rf"which (?:of (?:(?:the|these) )?(?:{_NAT_EN_COUNT} )??)?{_NAT_EN_FILES} "
    rf"(?:are missing|lack|do not contain) (?:the )?(?P<field>{_NAT_QUOTED.pattern}) field *", _FLAGS)


def _match_question(text):
    # Require both operands to be literal and quoted. Never interpret a
    # second condition, subset, extra task or placeholder as a source value.
    for head, end in ((_MATCH_ZH, _MATCH_ZH_END), (_MATCH_EN, _EN_END),
                      (_MATCH_COUNTED_ZH, _MATCH_COUNTED_ZH_END), (_MATCH_COUNTED_EN, _EN_END)):
        match = head.match(text)
        if match:
            quoted = _NAT_QUOTED.match(text, match.end())
            if not quoted or not end.fullmatch(text, quoted.end()):
                raise ValueError(_MATCH_HELP)
            try:
                label = _natural_label(match["field"], frozenset())
                count = _source_count(match["count"])
            except ValueError:
                raise ValueError(_MATCH_HELP) from None
            return label, count, quoted[0][1:-1]
    return None


def _coverage_question(text):
    for head, end in ((_COVERAGE_ZH, _MATCH_ZH_END), (_COVERAGE_EN, _EN_END)):
        if matched := head.match(text):
            if len(text) > 256 or _unsafe(text) or not end.fullmatch(text, matched.end()):
                raise ValueError(_COVERAGE_HELP)
            try:
                return _natural_label(matched["field"], _CN_PLAIN_FIELDS), _source_count(matched["count"])
            except ValueError:
                raise ValueError(_COVERAGE_HELP) from None
    return None


def _question(text):
    """Leave common-value, summary, comparison and other intents to their parsers."""
    zh = _NAT_ZH_START.match(text) or _ZH_VARIANT.match(text)
    if zh:
        rest = text[zh.end():]
        if _NAT_ZH_SUMMARY.fullmatch(rest):
            return None
        quoted = _NAT_QUOTED.match(rest)
        start = quoted.end() if quoted else 0
        end = _ZH_END.search(rest, start)
        if not end or not (zh["each"] or end["separate"]):
            # These variants have no later common-value guard. Do not route
            # a recognizable question plus a filter or second task to a draft.
            if (zh.re is _ZH_VARIANT and not end
                    and (zh["each"] or re.search(r"(?:分别|各自)是", rest[start:]))
                    and re.search(r"是(?:什么|多少|谁|哪位|哪个)", rest[start:])):
                raise ValueError(_HELP)
            return None
        label = _natural_label(rest[:end.start()], _CN_PLAIN_FIELDS)
        return label, _source_count(zh.groupdict().get("count"))

    scope = _EN_FRONT.match(text)
    start = scope.end() if scope else 0
    if not _NAT_EN_ASK.match(text, start):
        return None
    if scope:
        end = _EN_END.search(text, start)
        if not end:
            raise ValueError(_HELP)
        question = text[start:end.start()]
    else:
        # "Owner in each file" inside quotes could itself be a field name.
        masked = _NAT_QUOTED.sub(lambda m: "_" * len(m[0]), text)
        scope = _EN_SCOPE.search(masked)
        if not scope:
            return None
        if not _EN_END.fullmatch(text[scope.end():]):
            raise ValueError(_HELP)
        question = text[:scope.start()]
    if _NAT_EN_SUMMARY.fullmatch(question):
        return None
    prefix = _NAT_EN_HEAD.match(question)
    if not prefix:
        raise ValueError(_HELP)
    return _natural_label(question[prefix.end():], _EN_PLAIN_FIELDS), _source_count(scope["count"])


@dataclass(frozen=True)
class EvidenceRow:
    """Withheld rows retain diagnostics, never tentative values or source text."""
    attachment: int
    filename: str | None
    sha256: str
    reason: str
    witness: _Hit | None = None
    occurrences: int = 0
    conflict_lines: tuple[int, int] | None = None
    incomplete_line: int | None = None
    incomplete_kind: str | None = None

    def summary(self):
        if self.witness is not None:
            value = self.witness.value
            # Never present a clipped identifier, amount or other partial
            # literal as an answer. The full evidence always follows.
            label = value if len(value) <= 64 else "值较长，见下方原文"
        else:
            label = {"unsupported": "格式不支持", "empty_source": "没有正文", "missing": "缺少精确字段",
                     "conflict": "文件内有冲突", "incomplete": "空值、占位或过长"}[self.reason]
        return f"附件 {self.attachment}：{label}"

    def render(self, field):
        if self.witness is not None:
            hit = self.witness
            body = f"{hit.reference()}\n{field}：{hit.value}\n原文：{hit.original}"
        else:
            name = f"附件 {self.attachment}"
            if self.filename is not None:
                name += f" · {self.filename}"
            notes = []
            if self.reason == "unsupported":
                notes.append("格式不支持，无法核对")
            if self.reason == "empty_source":
                notes.append("没有正文，请补传有正文的原件")
            if self.reason == "missing":
                notes.append("缺少精确字段")
            if self.conflict_lines:
                a, b = self.conflict_lines
                notes.append(f"文件内有冲突（第 {a} 行和第 {b} 行），不代选")
            if self.incomplete_line:
                notes.append(f"第 {self.incomplete_line} 行为空值、占位或过长")
            body = name + "：" + "；".join(notes)
        result = f"{body}\nSHA-256：{self.sha256}"
        if self.witness is not None and self.occurrences > 1:
            result += f"\n共 {self.occurrences} 处同值，列首处。"
        return result


def _row(field, entry, position):
    try:
        # The same strict, all-occurrence and placeholder checks as the
        # common-value verifier; a later malformed line voids earlier hits.
        hits = _read(field, entry, position, line=None)
    except ValueError:
        raise ValueError(f"附件 {position} 原件或校验值无效，请重新核对原文件。") from None
    name, raw, digest = entry
    source = position, None if _unsafe(name) else name, digest
    # Integrity and name validation already ran. A blank *supported* text
    # original cannot establish that a particular field is missing.
    if blank_field_original(name, raw):
        return EvidenceRow(*source, "empty_source")
    if hits is None:
        return EvidenceRow(*source, "unsupported")
    if not hits.count:
        return EvidenceRow(*source, "missing")
    if hits.conflict or hits.incomplete:
        # Retain only the cause of the first withheld line, never its text.
        # The strict parser omits original on oversize, and withholds either
        # a blank or a recognized placeholder on a complete matching line.
        incomplete = hits.incomplete
        kind = None
        if incomplete:
            if incomplete.original is None:
                kind = "oversize"
            else:
                content = re.split(r"[:：]", incomplete.original, maxsplit=1)[1]
                # Only classify this already-withheld row. _record_parts
                # excluded controls/line separators; typographic spaces
                # alone do not mean the author supplied a placeholder.
                token = content.strip()
                if token in _SHEET_ERROR_TOKENS:
                    kind = "sheet_error"
                else:
                    kind = "placeholder" if token else "blank"
        return EvidenceRow(*source, "conflict" if hits.conflict else "incomplete",
                           conflict_lines=(hits.first.line, hits.second.line) if hits.conflict else None,
                           incomplete_line=incomplete.line if incomplete else None, incomplete_kind=kind)
    hit = hits.first
    if raw[hit.left:hit.right] != hit.original.encode("utf-8"):
        raise ValueError(f"附件 {position} 引用范围与原件不符，请重新核对原文件。")
    return EvidenceRow(*source, "verified", witness=hit, occurrences=hits.count)


class EvidencePacket:
    @classmethod
    def parse(cls, instruction):
        text = instruction.strip()
        coverage = _coverage_question(text)
        if coverage:
            return FieldCoverage(*coverage)
        exact = _match_question(text)
        if exact:
            return cls(*exact)
        try:
            parsed = _question(text)
        except ValueError:
            raise ValueError(_HELP) from None
        return cls(*parsed) if parsed else None

    def __init__(self, field, source_count, target=None):
        if (type(field) is not str or field != field.strip() or not _KEY.fullmatch(field)
                or source_count is not None and (
                    type(source_count) is not int or not 2 <= source_count <= MAX_FILES)):
            raise ValueError(_HELP)
        if target is not None and (
                type(target) is not str or not 1 <= len(target) <= 120 or target != target.strip()
                or _unsafe(target) or _unresolved(target) or not any(c.isalnum() for c in target)
                or any(x in target for x in ("\t", "<", ">", "|", "```", "~~~"))):
            raise ValueError(_MATCH_HELP)
        self.field, self.source_count, self.target = field, source_count, target
        self.admitted = []

    def admit(self, filename, raw, digest, position):
        if type(position) is not int or position != len(self.admitted) + 1 or position > MAX_FILES:
            raise ValueError("附件顺序与任务清单不符。")
        self.admitted.append((filename, raw, digest))

    def rows(self, *, expected):
        # Fail the entire packet on a bad manifest or integrity error. A
        # missing/ambiguous field, however, affects only that file's answer.
        if type(expected) is not int or not 1 <= expected <= MAX_FILES or len(self.admitted) != expected:
            raise ValueError("附件数量与任务清单不符，请先核对全部原件。")
        if self.source_count is not None and self.source_count != expected:
            raise ValueError(f"问题指定 {self.source_count} 份附件，任务收齐了 {expected} 份。请核对附件范围。")
        return tuple(_row(self.field, entry, i) for i, entry in enumerate(self.admitted, 1))

    def report(self, *, expected):
        try:
            rows = self.rows(expected=expected)
        except ValueError as exc:
            return f"未给出已核对的值：{exc} 未调用模型。"
        if self.target is not None:
            return self._match_report(rows)
        found = sum(row.witness is not None for row in rows)
        intro = f"逐份核对「{self.field}」：{expected} 份中 {found} 份有可核对的值。"
        summary = "\n".join([intro, *(row.summary() for row in rows)])
        boundary = ("核对依据 · 未调用模型\n"
                    "仅核对 UTF-8 TXT、LOG 或 MD 中逐行书写的“字段：值”，区分大小写。"
                    "按原文列出，不判断含义或版本。")
        return "\n\n".join([summary, boundary, *(row.render(self.field) for row in rows)])

    def _match_report(self, rows):
        # Classify *after* validating all originals. An absent/ambiguous key
        # is never a negative result. Quote only verified positive values.
        matches, negatives, unknowns = [], [], []
        for row in rows:
            if row.witness is None:
                unknowns.append("无法判定 · " + row.render(self.field))
            elif row.witness.value == self.target:
                matches.append(row)
            else:
                negatives.append(f"不匹配 · {row.witness.reference()}\nSHA-256：{row.sha256}")
        if matches:
            answer = "精确匹配：" + "、".join(f"附件 {r.attachment}" for r in matches) + "。"
        elif negatives:
            answer = "能核对的附件里没有精确匹配。"
        else:
            answer = "没有可判定的附件。"
        summary = (f"{answer}\n核对「{self.field}」：{len(rows)} 份中 {len(matches)} 份匹配，"
                   f"{len(negatives)} 份不匹配，{len(unknowns)} 份无法判定。")
        boundary = ("核对依据 · 未调用模型\n"
                    "仅核对 UTF-8 TXT、LOG 或 MD 中逐行书写的“字段：值”。"
                    "忽略字段和值两端的空格和制表符，区分大小写，按完整值匹配，不推断含义。")
        return "\n\n".join([summary, boundary, *(r.render(self.field) for r in matches),
                              *negatives, *unknowns])


class FieldCoverage(EvidencePacket):
    """Negative evidence is a full-file scan, not an imaginary source line."""
    def report(self, *, expected):
        try:
            rows = self.rows(expected=expected)
        except ValueError as exc:
            return f"未给出缺项结论：{exc} 未调用模型。"
        missing, present, bad_values, unresolved, details = [], [], [], [], []
        for row, (_, raw, _) in zip(rows, self.admitted):
            if row.witness is not None:
                present.append(row)
                # This question only asks about absence. Omit private values
                # that need not be included in a readout or its export.
                details.append(f"字段存在 · {row.witness.reference()}\nSHA-256：{row.sha256}")
            elif row.reason == "empty_source":
                unresolved.append(row)
                details.append("无法判定 · " + row.render(self.field))
            elif row.reason == "missing":
                title = f"附件 {row.attachment} · {row.filename}"
                missing.append(row)
                details.append(f"缺少字段 · {title} · 已核对全文 UTF-8 字节 [0,{len(raw)})"
                               f"\nSHA-256：{row.sha256}")
            elif row.reason in ("conflict", "incomplete"):
                bad_values.append(row)
                details.append("字段存在，值需核对 · " + row.render(self.field))
            else:
                unresolved.append(row)
                details.append("无法判定 · " + row.render(self.field))

        if missing:
            answer = f"缺少「{self.field}」字段：" + "、".join(f"附件 {r.attachment}" for r in missing) + "。"
        elif present or bad_values:
            answer = f"能判定的附件中，没有缺少「{self.field}」字段的。"
        else:
            answer = f"没有能判定「{self.field}」是否缺少的附件。"
        summary = (f"{answer}\n{expected} 份中 {len(missing)} 份缺少，"
                   f"{len(present)} 份有可核对的值，{len(bad_values)} 份有字段但值需核对，"
                   f"{len(unresolved)} 份无法判定。")
        boundary = ("核对依据 · 未调用模型\n仅核对逐行“字段：值”的 UTF-8 TXT、LOG 或 MD，"
                    "字段名区分大小写。原件无正文、值无效或有冲突、格式不支持，不算缺少字段。")
        return "\n\n".join([summary, boundary, *details])

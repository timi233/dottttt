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
    _CN_PLAIN_FIELDS, _EN_PLAIN_FIELDS, _Hit, _KEY, _NAT_EN_ASK, _NAT_EN_COUNT,
    _NAT_EN_FILES, _NAT_EN_HEAD, _NAT_EN_SUMMARY, _NAT_QUOTED, _NAT_ZH_START,
    _NAT_ZH_SUMMARY, _natural_label, _source_count, _unsafe,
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

    def summary(self):
        if self.witness is not None:
            value = self.witness.value
            # Never present a clipped identifier, amount or other partial
            # literal as an answer. The full evidence always follows.
            label = value if len(value) <= 64 else "值较长，见下方原文"
        else:
            label = {"unsupported": "格式不支持", "missing": "缺少精确字段",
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
    if hits is None:
        return EvidenceRow(*source, "unsupported")
    if not hits.count:
        return EvidenceRow(*source, "missing")
    if hits.conflict or hits.incomplete:
        return EvidenceRow(*source, "conflict" if hits.conflict else "incomplete",
                           conflict_lines=(hits.first.line, hits.second.line) if hits.conflict else None,
                           incomplete_line=hits.incomplete.line if hits.incomplete else None)
    hit = hits.first
    if raw[hit.left:hit.right] != hit.original.encode("utf-8"):
        raise ValueError(f"附件 {position} 引用范围与原件不符，请重新核对原文件。")
    return EvidenceRow(*source, "verified", witness=hit, occurrences=hits.count)


class EvidencePacket:
    @classmethod
    def parse(cls, instruction):
        try:
            parsed = _question(instruction.strip())
        except ValueError:
            raise ValueError(_HELP) from None
        return cls(*parsed) if parsed else None

    def __init__(self, field, source_count):
        if (type(field) is not str or field != field.strip() or not _KEY.fullmatch(field)
                or source_count is not None and (
                    type(source_count) is not int or not 2 <= source_count <= MAX_FILES)):
            raise ValueError(_HELP)
        self.field, self.source_count = field, source_count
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
        found = sum(row.witness is not None for row in rows)
        intro = f"逐份核对「{self.field}」：{expected} 份中 {found} 份有可核对的值。"
        summary = "\n".join([intro, *(row.summary() for row in rows)])
        boundary = ("核对依据 · 未调用模型\n"
                    "仅核对 UTF-8 TXT、LOG 或 MD 中逐行书写的“字段：值”，区分大小写。"
                    "按原文列出，不判断含义或版本。")
        return "\n\n".join([summary, boundary, *(row.render(self.field) for row in rows)])

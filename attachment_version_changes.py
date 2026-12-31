"""Compare one literal desktop attachment field in explicit numeric version order.

Every conclusion covers the same sealed batch; these are comparisons between
available originals, not a publication history or selection of a valid file.
No generated text, inferred version, current-state claim or follow-up action.
"""
from dataclasses import dataclass
from hashlib import sha256
from itertools import groupby, pairwise
from pathlib import PurePath
import re

from attachment_answer_verifier import _FILE_LIMIT
from attachment_chronology import _EN_FILES, _LABELS, _RULES, _Record, _ZH_FILES, _repeat_note
from docx_evidence import read_docx
from inbox import MAX_FILES, _filename
from literal_fields import (Lookup, _Hit, _KEY, _LIMIT, _Matches, _literal_value, _record_parts,
                            _source_count, _unsafe)


_HELP = ("请用“按版本比较这些附件的「负责人」”指定一个精确的原文字段；"
         "不要选版本字段本身。需核对完整的 2–32 份附件。")
_FIELD = r'(?:「(?P<cn>[^」]*)」|“(?P<curl>[^”]*)”|"(?P<dq>[^"]*)")'
_ZH = re.compile(rf"(?:请)?按版本号?(?:比较|对比){_ZH_FILES}的{_FIELD}(?:变化)?[。？?.]?")
_EN = re.compile(
    rf'(?:please )?compare (?:the )?changes to {_FIELD} by version across {_EN_FILES}[?.]?',
    re.I | re.ASCII,
)
_VERSION_FIELDS = _LABELS["version"]
_TEXT_FORMATS = {".txt", ".log", ".md"}
_MIXED_REPORT_LIMIT = 24 * 1024
_RULE = (
    _RULES["version"]
    + "指定字段区分大小写，比较时只去掉值首尾空格和制表符。"
    "仅对照这批原件，不推断缺档、不判断哪份有效或应以哪份为准。未调用模型。"
)


@dataclass(frozen=True)
class _WordHit:
    position: int
    filename: str
    paragraph: int
    digest: str
    original: str | None
    value: str | None

    @property
    def line(self):
        # Shared conflict collectors use a one-based physical ordinal.
        # A Word citation itself is always a paragraph, never a byte range.
        return self.paragraph

    def reference(self):
        return (f"附件 {self.position} · {self.filename}"
                f" · word/document.xml · 正文第 {self.paragraph} 段")


@dataclass(frozen=True)
class _Original:
    order: tuple[int, ...]
    version: _Hit | _WordHit
    field: _Hit | _WordHit
    version_count: int
    field_count: int
    different_version_spelling: _Hit | _WordHit | None

    def render(self):
        items = []
        for title, hit, count, alternate in (
                ("版本依据", self.version, self.version_count, self.different_version_spelling),
                ("字段依据", self.field, self.field_count, None)):
            repeats = _repeat_note(count, alternate)
            items.append(f"{title}：{hit.reference()}\n原文：{hit.original}\nSHA-256：{hit.digest}{repeats}")
        return "\n".join(items)


def _field_problem(found, *, unit):
    if not found.count:
        return "精确字段缺失"
    notes = []
    if found.incomplete:
        notes.append(f"第 {found.incomplete.line} {unit}的值为空、占位或过长")
    if found.conflict:
        notes.append(f"第 {found.first.line} {unit}和第 {found.second.line} {unit}的值冲突")
    return "；".join(notes)


def _read_word(name, raw, digest, position, hits):
    if _unsafe(name) or "\t" in name:
        raise ValueError()
    paragraphs = read_docx(raw)
    for n, paragraph in enumerate(paragraphs, 1):
        field, content = _record_parts(paragraph, question=True)
        if content is not None and field in hits:
            complete = len(paragraph.encode("utf-8")) <= _LIMIT
            value = _literal_value(content, complete, comparison=True)
            hits[field].record(_WordHit(position, name, n, digest, paragraph if complete else None, value))
    return paragraphs


def _read(field, entry, position, *, mixed):
    name, raw, digest = entry
    try:
        if (type(name) is not str or type(raw) is not bytes or len(raw) > _FILE_LIMIT
                or type(digest) is not str or digest != sha256(raw).hexdigest()):
            raise ValueError()
        _filename(name)
    except ValueError:
        raise ValueError(f"附件 {position} 原件或校验值无效，请重新核对原文件。") from None

    # Admit all physical records before any claim. In particular, later
    # malformed sections or duplicate/conflicting keys cannot disappear.
    word = mixed and PurePath(name).suffix.lower() == ".docx"
    version, named = _Record("version"), _Matches()
    hits = {**dict.fromkeys(_VERSION_FIELDS, version), field: named}
    if word:
        try:
            paragraphs = _read_word(name, raw, digest, position, hits)
        except ValueError:
            title = f"附件 {position}" if _unsafe(name) else f"附件 {position} · {name}"
            return None, (f"{title}：Word 正文无法核对，需为逐段「字段：值」的普通 DOCX。"
                          f"\nSHA-256：{digest}")
        unsupported = False
    else:
        lookup = Lookup(hits, desktop=True, question=True)
        lookup.hits = hits
        try:
            lookup.admit(name, raw, digest, position, comparison=True)
        except UnicodeDecodeError:
            lookup.unsupported = True
        unsupported = lookup.unsupported

    if unsupported:
        notes = "格式不支持，请使用逐行「字段：值」的 UTF-8 TXT、LOG 或 MD"
    else:
        unit = "段" if word else "行"
        version_problem, field_problem = version.problem(unit=unit), _field_problem(named, unit=unit)
        notes = "；".join(part for part in (
            f"版本字段：{version_problem}" if version_problem else "",
            f"「{field}」：{field_problem}" if field_problem else "",
        ) if part)
    if notes:
        title = f"附件 {position}" if _unsafe(name) else f"附件 {position} · {name}"
        return None, f"{title}：{notes}\nSHA-256：{digest}"

    for hit in (version.first, named.first, version.different_spelling):
        if hit is None:
            continue
        matches = (paragraphs[hit.paragraph - 1] == hit.original if word
                   else raw[hit.left:hit.right] == hit.original.encode("utf-8"))
        if not matches:
            raise ValueError(f"附件 {position} 引用范围与原件不符。")
    return _Original(version.key, version.first, named.first, version.count, named.count,
                     version.different_spelling), None


def _same_version_problem(group, *, compact=False):
    # All originals of a disputed version need review, including copies that
    # agree. Do not reveal any candidate value or rank the conflicting files.
    parts = ["同一版本的原文字段值冲突，不代选。", f"请核对该版本的全部 {len(group)} 份原件。"]
    if compact:
        parts.append("文件名见附件清单，以下按清单序号定位。")
    for row in group:
        for title, hit in (("版本依据", row.version), ("字段依据", row.field)):
            ref = hit.reference()
            if compact:
                ref = ref.replace(f" · {hit.filename} · ", " · ", 1)
            parts.append(f"{title}：{ref}")
        parts.append(f"SHA-256：{row.field.digest}")
    return "\n".join(parts)


class VersionChanges:
    @classmethod
    def parse(cls, instruction):
        if type(instruction) is not str:
            return None
        text = instruction.strip(" \t\r\n\u3000")
        if len(text) > 256 or _unsafe(text):
            return None
        match = _ZH.fullmatch(text) or _EN.fullmatch(text)
        if match:
            try:
                return cls(match["cn"] or match["curl"] or match["dq"], _source_count(match["count"]))
            except ValueError:
                raise ValueError(_HELP) from None
        return None

    def __init__(self, field, source_count=None):
        if (type(field) is not str or not _KEY.fullmatch(field) or field != field.strip() or _unsafe(field)
                or field in _VERSION_FIELDS
                or source_count is not None and (
                    type(source_count) is not int or not 2 <= source_count <= MAX_FILES)):
            raise ValueError(_HELP)
        self.field, self.source_count = field, source_count
        self.admitted = []

    @staticmethod
    def mixed_formats(names):
        # Require a genuine Word + flat-text batch. An unrecognized format
        # cannot be skipped, and a Word-only version request stays disabled.
        formats = {PurePath(name).suffix.lower() if type(name) is str else "" for name in names}
        return ".docx" in formats and len(formats) > 1 and formats <= (_TEXT_FORMATS | {".docx"})

    def admit(self, filename, raw, digest, position):
        if type(position) is not int or position != len(self.admitted) + 1 or position > MAX_FILES:
            raise ValueError("附件顺序与任务清单不符。")
        self.admitted.append((filename, raw, digest))

    def report(self, *, expected):
        if type(expected) is not int or not 2 <= expected <= MAX_FILES or len(self.admitted) != expected:
            return "未给出版本变化：至少需要 2 份附件，且数量须与完整任务清单相符。未调用模型。"
        if self.source_count is not None and self.source_count != expected:
            return (f"未给出版本变化：问题指定 {self.source_count} 份附件，任务收齐了 {expected} 份。"
                    "请核对附件范围。未调用模型。")
        mixed = self.mixed_formats(name for name, _, _ in self.admitted)
        originals, problems = [], []
        try:
            for i, entry in enumerate(self.admitted, 1):
                original, problem = _read(self.field, entry, i, mixed=mixed)
                if problem:
                    problems.append(problem)
                else:
                    originals.append(original)
        except ValueError as exc:
            return f"未给出版本变化：{exc} 未调用模型。"
        if len({len(original.order) for original in originals}) > 1:
            counts = "、".join(f"附件 {original.version.position} 为 {len(original.order)} 段"
                             for original in originals)
            problems.append(f"版本格式的段数不一致，不自动补零：{counts}。")
        ordered = sorted(originals, key=lambda original: original.order)
        groups = [list(group) for _, group in groupby(ordered, key=lambda original: original.order)]
        disputed = [group for group in groups
                    if any(row.field.value != group[0].field.value for row in group[1:])]
        if problems or disputed:
            header = "未给出版本变化：请先核对以下原件，不对部分附件比较。"

            def refusal(*, compact):
                return "\n\n".join([header, *problems,
                                    *(_same_version_problem(group, compact=compact) for group in disputed),
                                    _RULE])

            result = refusal(compact=False)
            if disputed and len(result.encode("utf-8")) > _MIXED_REPORT_LIMIT:
                return refusal(compact=True)
            return result

        snapshots = [f"字段版本对照 · 「{self.field}」 · 已核对全部 {expected} 份附件"]
        for group in groups:
            first = group[0]
            names = "、".join(f"附件 {row.version.position}" for row in group)
            peers = "（同版同值）" if len(group) > 1 else ""
            value = first.field.value if len(first.field.value) <= 64 else "值较长，见下方原文"
            snapshots.append(f"版本 {first.version.value} · {names}{peers}：{value}")
        steps = []
        for (first, *_), (second, *_) in pairwise(groups):
            change = "未变" if first.field.value == second.field.value else "变化"
            steps.append(f"{first.version.value} → {second.version.value}：{change}")
        transitions = "\n".join(["相邻可核对版本", *steps]) if steps else "只有一个不同版本，没有跨版本变化可比。"
        citations = originals if mixed else ordered
        report = "\n\n".join(["\n".join(snapshots), transitions, _RULE, *(row.render() for row in citations)])
        if mixed and len(report.encode("utf-8")) > _MIXED_REPORT_LIMIT:
            return "未给出版本变化：完整的跨格式引文超过结果核对上限，不截断或给部分结果。未调用模型。"
        return report

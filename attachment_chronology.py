"""Order a sealed desktop batch by one literal field, never by inferred recency.

No selection of an authoritative file. An invalid or ambiguous original blocks
the whole order. Never use upload time, local clocks, other fields or a model.
"""
from dataclasses import dataclass
from datetime import date
from enum import Enum
from hashlib import sha256
from itertools import groupby
import re

from attachment_answer_verifier import _FILE_LIMIT
from inbox import MAX_FILES, _filename
from literal_fields import Lookup, _CN_NUMBER, _EN_NUMBERS, _Hit, _source_count, _unsafe


_HELP = "请用「按日期排序」或「按版本号排序」核对完整的 2–32 份附件。"
_ZH_FILES = rf"(?:(?:这)? *(?P<count>{_CN_NUMBER}) *[份个]|这些|这批|全部|所有)?(?:附件|文件)"
_EN_FILES = (rf"(?:all )?(?:(?:the|these) )?(?:(?P<count>[0-9]{{1,6}}|{'|'.join(_EN_NUMBERS)}) )?"
             r"(?:attachments|(?:attached )?files)")
# Full questions only. Keep unrelated requests, filters and compound tasks out.
_QUESTIONS = []
for _kind, _zh, _en, _zh_edge, _en_edge in (
        ("date", "日期", "date", "最早|最晚|最新", "earliest|latest"),
        ("version", "版本号?", "version", "最低|最高", "lowest|highest")):
    for _pattern in (
            rf"按{_zh}(?:排序|排列)(?:{_ZH_FILES})?",
            rf"(?:把|将)?{_ZH_FILES}按{_zh}(?:排序|排列)",
            rf"(?:比较|对比){_ZH_FILES}的?{_zh}",
            rf"(?:{_ZH_FILES}[中里][，, ]*)?哪(?:一)?[份个](?:附件|文件)的?{_zh}(?P<edge>{_zh_edge})"):
        _QUESTIONS.append((_kind, re.compile(rf"(?:请问[，, ]*|请)?{_pattern}[？?。.]?")))
    for _pattern in (
            rf"(?:sort|order) {_EN_FILES} by {_en}",
            rf"compare (?:the )?(?:file|attachment) {_en}s",
            rf"compare (?:the )?{_en}s (?:of|in|across) {_EN_FILES}",
            rf"which (?:attachment|file) has (?:the )?(?P<edge>{_en_edge}) {_en}"):
        _QUESTIONS.append((_kind, re.compile(rf"(?:please )?{_pattern}[?.]?", re.I | re.ASCII)))

# Reverse only a named, supported field; do not infer chronology from
# filenames, from upload time, or from words such as “latest file”.
for _kind, _field, _directions in (
        ("date", "日期", "从新到旧|从晚到早|从旧到新|从早到晚"),
        ("version", "版本号?", "从高到低|从低到高")):
    _QUESTIONS.append((_kind, re.compile(
        rf"(?:请)?(?:把|将)?{_ZH_FILES}按{_field}(?P<direction>{_directions})排序[。.]?"
    )))


_LABELS = {
    "date": ("日期", "Date", "date", "DATE"),
    "version": ("版本号", "版本", "Version", "version", "VERSION"),
}
_RULES = {
    "date": "仅比较「日期 / Date / date / DATE」的 YYYY-MM-DD 日历日期，不推断时刻或时区。",
    "version": ("仅比较「版本号 / 版本 / Version / version / VERSION」。"
                "按 2–4 段等段数的数字逐段比较，每段 1–9 位且无前导零；忽略可选的 v/V 前缀。"),
}
_ISO_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_PART = r"(?:0|[1-9][0-9]{0,8})"
_VERSION = re.compile(rf"[vV]?({_PART}(?:\.{_PART}){{1,3}})")


def _key(kind, value):
    if kind == "date":
        if _ISO_DATE.fullmatch(value):
            return date.fromisoformat(value)
    elif parsed := _VERSION.fullmatch(value):
        return tuple(int(part) for part in parsed[1].split("."))
    raise ValueError()


@dataclass
class _Record:
    """One first witness and bounded problems, even with many repeated keys."""
    kind: str
    count: int = 0
    first: _Hit | None = None
    key: date | tuple | None = None
    invalid: int | None = None
    conflict: int | None = None
    # Same numerical version can be printed as e.g. V2.4, v2.4 or 2.4.
    # Keep only the first differing source spelling; never change the sort key.
    different_spelling: _Hit | None = None

    def record(self, hit):
        self.count += 1
        try:
            key = _key(self.kind, hit.value or "")
        except ValueError:
            self.invalid = self.invalid or hit.line
            return
        if self.first is None:
            self.first, self.key = hit, key
        elif key != self.key:
            self.conflict = self.conflict or hit.line
        elif self.kind == "version" and hit.value != self.first.value and self.different_spelling is None:
            self.different_spelling = hit

    def problem(self, *, unit="行"):
        if not self.count:
            return "字段缺失"
        notes = []
        if self.invalid:
            notes.append(f"第 {self.invalid} {unit}的值为空或格式无效")
        if self.conflict:
            notes.append(f"第 {self.first.line} {unit}和第 {self.conflict} {unit}的值冲突")
        return "；".join(notes)

    def render(self):
        hit = self.first
        repeat = _repeat_note(self.count, self.different_spelling)
        return f"{hit.reference()}\n原文：{hit.original}\nSHA-256：{hit.digest}{repeat}"


def _repeat_note(count, different_spelling=None):
    if different_spelling is not None:
        return (f"\n共 {count} 处排序版本相同，但原文写法不同；列首处及第一处异写。"
                f"\n异写示例：{different_spelling.reference()}\n原文：{different_spelling.original}")
    return f"\n共 {count} 处同值，列首处。" if count > 1 else ""


def _read(kind, entry, position):
    name, raw, digest = entry
    try:
        if (type(name) is not str or type(raw) is not bytes or len(raw) > _FILE_LIMIT
                or type(digest) is not str or digest != sha256(raw).hexdigest()):
            raise ValueError()
        _filename(name)
    except ValueError:
        raise ValueError(f"附件 {position} 原件或校验值无效，请重新核对原文件。") from None

    # Reuse strict flat-record parsing and original byte coordinates. Route
    # every alias to the same collector: a later 版本 cannot hide a 版本号.
    record = _Record(kind)
    lookup = Lookup(_LABELS[kind], desktop=True, question=True)
    lookup.hits = dict.fromkeys(_LABELS[kind], record)
    try:
        lookup.admit(name, raw, digest, position, comparison=True)
    except UnicodeDecodeError:
        lookup.unsupported = True
    unsupported = lookup.unsupported
    problem = "格式不支持，请使用逐行「字段：值」的 UTF-8 TXT、LOG 或 MD" if unsupported else record.problem()
    if problem:
        title = f"附件 {position}" if _unsafe(name) else f"附件 {position} · {name}"
        return None, f"{title}：{problem}\nSHA-256：{digest}", unsupported
    for hit in (record.first, record.different_spelling):
        if hit is not None and raw[hit.left:hit.right] != hit.original.encode("utf-8"):
            raise ValueError(f"附件 {position} 引用范围与原件不符。")
    return record, None, False


class ChronologyFormatCue(Enum):
    """Internal UI cue only, never part of the saved or exported report."""
    DATE = "date"
    VERSION = "version"


class Chronology:
    @classmethod
    def parse(cls, instruction):
        if type(instruction) is not str:
            return None
        # Pasted commands can end in CRLF. Never join multiple lines or
        # normalize internal punctuation, scope modifiers or hidden controls.
        text = instruction.strip(" \t\r\n\u3000")
        if len(text) > 256 or _unsafe(text):
            return None
        for kind, pattern in _QUESTIONS:
            match = pattern.fullmatch(text)
            if match:
                try:
                    fields = match.groupdict()
                    minimum = (fields.get("edge") or "").casefold() in {"最早", "最低", "earliest", "lowest"}
                    return cls(kind, _source_count(fields.get("count")), minimum=minimum,
                               descending=fields.get("direction") in ("从新到旧", "从晚到早", "从高到低"))
                except ValueError:
                    raise ValueError(_HELP) from None
        return None

    def __init__(self, kind, source_count=None, *, minimum=False, descending=False):
        if (type(minimum) is not bool or type(descending) is not bool
                or type(kind) is not str or kind not in _LABELS
                or source_count is not None and (
                    type(source_count) is not int or not 2 <= source_count <= MAX_FILES)):
            raise ValueError(_HELP)
        self.kind, self.source_count, self.minimum = kind, source_count, minimum
        self.descending = descending
        self.admitted = []

    def admit(self, filename, raw, digest, position):
        if type(position) is not int or position != len(self.admitted) + 1 or position > MAX_FILES:
            raise ValueError("附件顺序与任务清单不符。")
        self.admitted.append((filename, raw, digest))

    def report(self, *, expected):
        return self.output(expected=expected)[0]

    def output(self, *, expected):
        if type(expected) is not int or not 2 <= expected <= MAX_FILES or len(self.admitted) != expected:
            return "未排序：至少需要 2 份附件，且数量须与完整任务清单相符。未调用模型。", None
        if self.source_count is not None and self.source_count != expected:
            return f"未排序：问题指定 {self.source_count} 份附件，任务收齐了 {expected} 份。请核对附件范围。未调用模型。", None
        records, problems = [], []
        cue = None
        try:
            for i, entry in enumerate(self.admitted, 1):
                record, problem, unsupported = _read(self.kind, entry, i)
                if unsupported:
                    cue = ChronologyFormatCue(self.kind)
                if problem:
                    problems.append(problem)
                else:
                    records.append(record)
        except ValueError as exc:
            return f"未排序：{exc} 未调用模型。", None
        rule = _RULES[self.kind] + "未调用模型。"
        if self.kind == "version" and len({len(r.key) for r in records}) > 1:
            counts = "、".join(f"附件 {r.first.position} 为 {len(r.key)} 段" for r in records)
            problems.append(f"版本格式的段数不一致，不自动补零：{counts}。")
        if problems:
            return "\n\n".join(["未排序：请先核对以下原件，不对部分附件排序。", *problems, rule]), cue

        heading, lower, upper = (("日期顺序（从早到晚）", "最早日期", "最晚日期") if self.kind == "date"
                                 else ("版本顺序（从低到高）", "最低版本", "最高版本"))
        # Python's stable sort preserves manifest order within an equal group.
        if self.descending:
            heading = "日期顺序（从晚到早）" if self.kind == "date" else "版本顺序（从高到低）"
        records.sort(key=lambda r: r.key, reverse=self.descending)
        summary = [f"{heading} · 已核对全部 {expected} 份附件"]
        for _, group in groupby(records, key=lambda r: r.key):
            hits = [record.first for record in group]
            names = "、".join(f"附件 {hit.position}" for hit in hits)
            tie = "（并列）" if len(hits) > 1 else ""
            line = f"{hits[0].value}：{names}{tie}"
            summary.append(line)
        low_index, high_index = (-1, 1) if self.descending else (1, -1)
        edge = f"{lower} · {summary[low_index]}" if self.minimum else f"{upper} · {summary[high_index]}"
        summary.append(edge)
        boundary = rule + "仅按原文字段排序，不判断哪份有效或应以哪份为准。"
        return "\n\n".join(["\n".join(summary), boundary, *(r.render() for r in records)]), None

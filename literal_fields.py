"""Local, explicit physical-line field lookup. No semantic inference."""
from dataclasses import dataclass
import re
import unicodedata
from pathlib import PurePath

FIELD_LABEL = "原文字段核对 · 未调用模型"
_PREFIX = re.compile(r"^查原文字段[：:]")
# Delimiters are never part of keys, and a query cannot act as a pattern.
_KEY = re.compile(r"[\w][\w \-./]{0,63}\Z")
_HELP = "请用「查原文字段：负责人、截止日期」；填写 1–8 个不同的精确字段名。"
_LIMIT = 2048


def requested(instruction):
    command = _PREFIX.match(instruction)
    if not command:
        return None
    keys = [s.strip() for s in re.split(r"[、,，]", instruction[command.end():])]
    if (not 1 <= len(keys) <= 8 or any(not _KEY.fullmatch(k) for k in keys)
            or len(set(keys)) != len(keys)):
        raise ValueError(_HELP)
    return keys


def _unsafe(s):
    return any(unicodedata.category(c) in {"Cc", "Cf", "Cs", "Zl", "Zp"} and c != "\t" for c in s)


# An owner can release this deliberately narrow literal projection to the
# exact paired session, not the richer desktop excerpt (or a file preview).
# Keep values exact and short. Reject, rather than trim/redact, arbitrary
# punctuation, paths, markup, URLs, escapes, line breaks and controls.
MOBILE_LITERAL_BYTES = 192
_MOBILE_LITERAL_PUNCTUATION = frozenset(" -–—，,、%％")
_MOBILE_ROW_FIELDS = frozenset({"label", "state", "value", "source"})
_MOBILE_STATES = frozenset({"found", "missing", "ambiguous", "not-shared"})


def mobile_literal(value):
    if (type(value) is not str or not value or len(value) > MOBILE_LITERAL_BYTES
            or value != value.strip()):
        return False
    for index, char in enumerate(value):
        if char == ".":
            if not (0 < index < len(value) - 1 and value[index - 1].isdecimal()
                    and value[index + 1].isdecimal()):
                return False
        elif char not in _MOBILE_LITERAL_PUNCTUATION and unicodedata.category(char)[0] not in "LMN":
            return False
    return len(value.encode("utf-8")) <= MOBILE_LITERAL_BYTES and any(
        unicodedata.category(char)[0] in "LN" for char in value)


def _mobile_label(key, index):
    return key if mobile_literal(key) else f"字段 {index}"


def validate_mobile_rows(rows, keys, expected, *, max_line):
    if type(rows) is not list or not 1 <= len(rows) == len(keys) <= 8:
        return False
    for index, (row, key) in enumerate(zip(rows, keys), 1):
        if (type(row) is not dict or row.keys() != _MOBILE_ROW_FIELDS
                or row["label"] != _mobile_label(key, index)
                or type(row["state"]) is not str or row["state"] not in _MOBILE_STATES):
            return False
        if row["state"] != "found":
            if (row["value"] is not None or row["source"] is not None
                    or (not mobile_literal(key) and row["state"] != "not-shared")):
                return False
        else:
            source = row["source"]
            if (not mobile_literal(key) or not mobile_literal(row["value"]) or type(source) is not dict
                    or source.keys() != {"attachment", "line"}
                    or type(source["attachment"]) is not int or not 1 <= source["attachment"] <= expected
                    or type(source["line"]) is not int or not 1 <= source["line"] <= max_line):
                return False
    return True


@dataclass(frozen=True)
class _Hit:
    position: int
    filename: str
    line: int
    left: int
    right: int
    digest: str
    original: str | None
    value: str | None

    def reference(self):
        return (f"附件 {self.position} · {self.filename} · 第 {self.line} 行"
                f" · UTF-8 字节 [{self.left},{self.right})")


@dataclass
class _Matches:
    """Keep bounded witnesses, but compare EVERY hit before declaring agreement."""
    count: int = 0
    first: _Hit | None = None
    second: _Hit | None = None
    incomplete: bool = False
    conflict: bool = False

    def record(self, hit):
        self.count += 1
        if self.first is None:
            self.first = hit
        elif (not self.conflict and self.first.value is not None and hit.value is not None
              and hit.value != self.first.value):
            self.conflict = True
            self.second = hit
        elif self.second is None or (not self.incomplete and not self.conflict and hit.value is None):
            self.second = hit
        if hit.value is None:
            self.incomplete = True


class Lookup:
    """Only accepts the selected task's already digest-checked original bytes."""
    def __init__(self, keys, *, desktop=False):
        self.keys = tuple(keys)
        self.hits = {k: _Matches() for k in self.keys}
        self.unsupported = False
        self.desktop = desktop

    def admit(self, filename, raw, digest, position):
        markdown = PurePath(filename).suffix.lower() == ".md" and self.desktop
        if ((not markdown and PurePath(filename).suffix.lower() not in {".txt", ".log"})
                or _unsafe(filename) or "\t" in filename):
            self.unsupported = True
            return
        # Coordinates refer to original bytes, not newline-normalized text.
        start = 3 if raw.startswith(b"\xef\xbb\xbf") else 0
        for n, chunk in enumerate(raw[start:].split(b"\n"), 1):
            end = start + len(chunk)
            final = end == len(raw)
            data = chunk[:-1] if not final and chunk.endswith(b"\r") else chunk
            line = data.decode("utf-8")
            if _unsafe(line):
                self.unsupported = True
                return
            parts = re.split(r"[:：]", line, maxsplit=1)
            field = parts[0].strip(" \t")
            # This is not a Markdown parser. Reject markup that could hide or
            # change the scope of a competing field, rather than silently using
            # a value in a quoted block, example, table, comment or list.
            if markdown and (
                    re.match(r"^(?: {4}| {0,3}(?:\t|[-*+]\s|[0-9]+[.)]\s))", line)
                    or any(x in line for x in ("<", ">", "|", "```", "~~~"))
                    or (len(parts) == 2 and not _KEY.fullmatch(field))):
                self.unsupported = True
                return
            if len(parts) == 2 and field in self.hits:
                complete = len(data) <= _LIMIT
                value = (parts[1].strip(" \t") or None) if complete else None
                self.hits[field].record(_Hit(position, filename, n, start, start + len(data), digest,
                                             line if complete else None, value))
            start = end + 1

    def mobile_rows(self):
        """No filenames/paths/digests/raw lines or unsupported value snippets."""
        rows = []
        for index, key in enumerate(self.keys, 1):
            row = dict(label=_mobile_label(key, index), state="not-shared", value=None, source=None)
            found = self.hits[key]
            if not self.unsupported and not self.desktop and mobile_literal(key):
                if not found.count:
                    row["state"] = "missing"
                elif found.count > 1:
                    row["state"] = "ambiguous"
                elif mobile_literal(found.first.value):
                    row.update(state="found", value=found.first.value,
                               source={"attachment": found.first.position, "line": found.first.line})
            rows.append(row)
        return rows

    def report(self):
        if self.unsupported:
            accepted = ("TXT、LOG 或仅含普通字段行的 MD（不含引用、代码块、表格或列表字段）"
                        if self.desktop else "TXT 或 LOG")
            return (f"这批附件未做字段核对：仅支持 UTF-8 的 {accepted}。"
                    "请只选这类文本；未改用模型或猜测其他文件的内容。")
        sections = ["按原文字面匹配；字段区分大小写，不判断语义或事实真伪。"]
        for field in self.keys:
            found = self.hits[field]
            first = found.first
            if not found.count:
                sections.append(f"{field}：未找到精确匹配的「字段：值」行。")
            elif found.count > 1 and not self.desktop:
                sections.append(f"{field}：有多处匹配，无法唯一确定。请缩小附件范围或细化字段名。")
            elif found.count > 1 and (found.conflict or found.incomplete):
                why = "原文值不一致" if found.conflict else "含空值或过长行"
                second = found.second
                sections.append(f"{field}：有多处匹配（共 {found.count} 处），{why}，无法唯一确定。"
                                f"\n请核对以下两处：\n{first.reference()}\n{second.reference()}")
            elif found.incomplete:
                sections.append(f"{field}：匹配行为空值或过长，不能给出完整引文。")
            else:
                repeat = f"（共 {found.count} 处同值，列首处）" if found.count > 1 else ""
                sections.append(f"{field}：{first.value}{repeat}\n来源：{first.reference()}"
                                f"\n原文：{first.original}\nSHA-256：{first.digest}")
        return "\n\n".join(sections)

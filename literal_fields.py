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


# Only the desktop Workbench, not the mobile authorization parser above.
# Question words may vary; labels keep their original spelling and case.
_QUESTION_HELP = ("暂不支持这种字段问法。请把 1–8 个不同的原文字段名分别加上引号，例如："
                  "附件里的「负责人」和「截止日期」分别是什么？不筛选版本，不调用模型。")
_ZH_START = re.compile(r"(?:请问[，, ]*)?(?:这批|这些)?附件(?:里|中)的? *")
_ZH_END = re.compile(r"(?:分别)?(?:是什么|是多少|是谁|在哪一行)[？?]?"
                     r"(?P<proof>[，, ]*(?:请)?(?:注明|标明|给出)(?:出处|来源|文件名和行号)[。.]?)?\Z")
_EN_START = re.compile(r"what (?:is|are) (?:the (?:values? of )?)?", re.I | re.ASCII)
_EN_END = re.compile(r"in (?:the )?(?:attachments|attached files)\?"
                     r"(?: (?:please )?cite (?:the )?sources?\.?)?", re.I | re.ASCII)
_JOIN = re.compile(r"(?:[、，,] *(?:and )?|和|及|与|and ) *", re.I | re.ASCII)
_QUOTES = {"「": "」", "“": "”", '"': '"', "'": "'"}
_ZH_TIME = re.compile(r"当前|目前|现在|现任|现时|最新|最近|当下|此前|上(?:一|个)版本|旧版本|新版本")
_ZH_FILTER = re.compile(r"(?:只(?:查|看|读|考虑|参考|用)|仅(?:查|看|参考|用|限)|"
                        r"优先(?:查|看|参考|用)|以.{1,24}为准).{0,24}"
                        r"(?:版本|记录|附件|文件|第[一二三四五六七八九十0-9]{1,4}份|最后|最新|最早)")
_ZH_QUOTED_SCOPE = re.compile(
    r"(?:(?:当前|目前|最新|最近|最早|旧|新)(?:的)?(?:版本|记录|文件|附件)"
    r"|第[一二三四五六七八九十0-9]{1,4}份(?:附件|文件)?)"
    r"(?:里|中)?的? *(?=[「“\"'])")
_EN_QUALIFIED_LABEL = re.compile(
    r"(?:the )?(?:current|latest|most recent|newest|previous|earliest|oldest|prior) "
    r"(?:values? of )?(?=[「“\"'])", re.I | re.ASCII)
_EN_ATTACHMENT = re.compile(r"\b(?:attachments?|files?)\b", re.I | re.ASCII)


def desktop_question(instruction):
    """Recognize a bounded local lookup, never a new grant or a semantic answer."""
    text = instruction.strip()
    start = _ZH_START.match(text)
    if start:
        rest, end = text[start.end():], _ZH_END
        # A spoken question may omit the quotes if it explicitly names
        # fields or asks for provenance. Don't split conjunctions: they
        # might be part of a name. Ordinary summaries are not field queries.
        explicit = rest.startswith("字段")
        if explicit:
            rest = rest[2:].lstrip(" ")
        if rest[:1] not in _QUOTES:
            tail = end.search(rest)
            # Don't treat a version filter as part of an inferred label or
            # silently send a scoped field question down the generic path.
            if (_ZH_QUOTED_SCOPE.match(rest)
                    or ((tail or "？" in rest or "?" in rest) and _ZH_FILTER.search(rest))):
                raise ValueError(_QUESTION_HELP)
            if not (tail and tail["proof"]) and not (explicit and ("？" in rest or "?" in rest or tail)):
                return None
            if tail and len(rest) <= 1024:
                keys = [k.strip(" ") for k in re.split(r"[，,、]", rest[:tail.start()])]
                if (1 <= len(keys) <= 8 and len(keys) == len(set(keys))
                        and all(_KEY.fullmatch(k) and not re.search(r"[和及与或的 ]", k)
                                and not _ZH_TIME.search(k) for k in keys)):
                    return keys
            raise ValueError(_QUESTION_HELP)
    else:
        start = _EN_START.match(text)
        if not start or not _EN_ATTACHMENT.search(text):
            return None
        rest, end = text[start.end():], _EN_END
        if _EN_QUALIFIED_LABEL.match(rest):
            raise ValueError(_QUESTION_HELP)
    if rest[:1] not in _QUOTES:
        return None
    # Consume the whole question, including paired delimiters and an optional
    # request for provenance. Never drop an extra filter or a second request.
    keys = []
    while rest and rest[0] in _QUOTES and len(rest) <= 1024 and len(keys) < 8:
        last = rest.find(_QUOTES[rest[0]], 1)
        key = rest[1:last]
        if last < 0 or not _KEY.fullmatch(key) or key != key.strip() or key in keys:
            break
        keys.append(key)
        rest = rest[last + 1:].lstrip(" ")
        if end.fullmatch(rest):
            return keys
        separator = _JOIN.match(rest)
        if not separator:
            break
        rest = rest[separator.end():]
    raise ValueError(_QUESTION_HELP)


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
    def __init__(self, keys, *, desktop=False, question=False):
        if question and not desktop:
            raise ValueError("此问法仅用于本机附件任务。")
        self.question = question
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
            # For a question, require flat records in *every* file, even TXT.
            # Don't ignore headings, examples, table rows or prose that could
            # change the scope of a hit, or mistake them for absent fields.
            if self.question and line.strip(" \t") and len(parts) != 2:
                self.unsupported = True
                return
            if (markdown or self.question) and (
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
        if self.unsupported and self.question:
            return ("这批附件未做字段核对：这种问法仅支持每行一个“字段：值”的 UTF-8 TXT、LOG 或 MD。"
                    "存在不支持的文件或行格式，不能判定字段是否缺失；未调用模型。")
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

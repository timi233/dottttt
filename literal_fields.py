"""Local, explicit physical-line field lookup. No semantic inference."""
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


class Lookup:
    """Only accepts the selected task's already digest-checked original bytes."""
    def __init__(self, keys):
        self.keys = tuple(keys)
        self.hits = {k: [] for k in self.keys}
        self.unsupported = False

    def admit(self, filename, raw, digest, position):
        if (PurePath(filename).suffix.lower() not in {".txt", ".log"}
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
            if len(parts) == 2:
                field = parts[0].strip(" \t")
                if field in self.hits and len(self.hits[field]) < 2:
                    value = parts[1].strip(" \t")
                    citation = (position, filename, n, start, start + len(data), digest, line)
                    # An empty/overlong matching line still counts as a hit:
                    # never substitute a different occurrence because it's easier to display.
                    self.hits[field].append((value, citation) if value and len(data) <= _LIMIT else None)
            start = end + 1

    def report(self):
        if self.unsupported:
            return ("这批附件未做字段核对：仅支持 UTF-8 的 .txt / .log 常规文本行。"
                    "请只选这类文本；未改用模型或猜测其他文件的内容。")
        sections = ["按原文字面匹配；字段区分大小写，不判断语义或事实真伪。"]
        for field in self.keys:
            found = self.hits[field]
            if not found:
                sections.append(f"{field}：未找到精确匹配的「字段：值」行。")
            elif len(found) > 1:
                sections.append(f"{field}：有多处匹配，无法唯一确定。请缩小附件范围或细化字段名。")
            elif found[0] is None:
                sections.append(f"{field}：匹配行为空值或过长，不能给出完整引文。")
            else:
                value, (position, filename, n, left, right, digest, line) = found[0]
                sections.append(f"{field}：{value}\n来源：附件 {position} · {filename} · 第 {n} 行"
                                f" · UTF-8 字节 [{left},{right})\n原文：{line}\nSHA-256：{digest}")
        return "\n\n".join(sections)

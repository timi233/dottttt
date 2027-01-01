"""Find a single quoted phrase in admitted desktop attachments, not an answer.

Only physical text is searched, including negations, examples, markup and
comments. The result never goes to a model or the paired-phone projection.
"""
import re
import unicodedata


_HELP = ("请一次查一个原文片段，例如：哪些附件提到了「延期」？请给出原文。"
         "片段限 1–80 个字符，不筛选版本或执行其他任务。")
_ZH = re.compile(
    r"(?:请问[，, ]*)?(?:有)?(?:哪(?:些|一?份|几份|个|几个)|(?P<file_count>(?:多少|几)份))(?:附件|文件)(?:里|中)?"
    r"有?(?:提到|提及|写到|包含|出现)(?:了|过)? *")
_ZH_END = re.compile(
    r"[？?]?(?:[，, ]*(?:请)?(?:给出|附上|列出|引用|标明|注明)(?:原文|出处|来源|文件名和行号)[。.]?)?")
_EN = re.compile(
    r"which (?:of the )?(?:attachments?|(?:attached )?files?) (?:mentions?|contains?) +",
    re.I | re.ASCII)
_EN_END = re.compile(
    r"\?(?: (?:please )?(?:quote (?:the )?(?:original |matching )?lines?|cite (?:the )?sources?)\.?)?",
    re.I | re.ASCII)
_QUOTES = {"「": "」", "“": "”", "‘": "’", '"': '"', "'": "'"}


def _phrase(rest, end):
    if rest[:1] in _QUOTES:
        stop = rest.find(_QUOTES[rest[0]], 1)
        if stop < 0:
            raise ValueError(_HELP)
        term, tail = rest[1:stop], rest[stop + 1:]
    else:
        # Only a short single token may be spoken without quoting. Never
        # split a compound term or treat a filter as a piece of evidence.
        match = re.match(r"[\w-]{1,24}", rest)
        if (not match or match[0].endswith(("吗", "呢", "么"))
                or re.search("[和或及与且并]|只看|仅看|最新版本", match[0])):
            raise ValueError(_HELP)
        term, tail = match[0], rest[match.end():]
    if (not 1 <= len(term) <= 80 or term.strip() != term
            or not any(c.isalnum() for c in term)
            or any(unicodedata.category(c) in {"Cc", "Cf", "Cs", "Zl", "Zp"} for c in term)
            or not end.fullmatch(tail.lstrip(" "))):
        raise ValueError(_HELP)
    return term


def _quote(term, number, start, data):
    line = data.decode("utf-8")
    label = "原文"
    if len(line) > 240:
        # Attribute the excerpt, not its parent line. Slice by code point
        # before deriving byte positions so UTF-8 characters stay intact.
        pos = line.index(term)
        left = max(0, pos - 80)
        start += len(line[:left].encode("utf-8"))
        line = line[left:pos + len(term) + 80]
        label = "原文节选"
    stop = start + len(line.encode("utf-8"))
    return f"第 {number} 行 · UTF-8 字节 [{start},{stop})\n{label}：{line}"


class MentionSearch:
    @classmethod
    def parse(cls, instruction):
        text = instruction.strip()
        for prefix, end in ((_ZH, _ZH_END), (_EN, _EN_END)):
            match = prefix.match(text)
            if match:
                return cls(_phrase(text[match.end():], end), file_count=bool(match.groupdict().get("file_count")))
        return None

    def __init__(self, term, *, file_count=False):
        self.file_count = file_count
        self.term = term
        self.reports = []
        self.matches = self.skipped = 0

    def admit(self, filename, raw, digest, position):
        """The Workbench has already verified UTF-8, type, size and hash."""
        name = f"附件 {position}"
        if any(unicodedata.category(c) in {"Cc", "Cf", "Cs", "Zl", "Zp"} for c in filename):
            self.skipped += 1
            self.reports.append(f"{name}：无法核对，文件名含不可见控制字符。\nSHA-256：{digest}")
            return
        name += f" · {filename}"
        if any(c not in "\n\r\t" and unicodedata.category(c) in {"Cc", "Cf", "Cs", "Zl", "Zp"}
               for c in raw.decode("utf-8-sig")):
            self.skipped += 1
            self.reports.append(f"{name}：无法核对，正文含不可见控制字符。\nSHA-256：{digest}")
            return
        start = 3 if raw.startswith(b"\xef\xbb\xbf") else 0
        needle = self.term.encode("utf-8")
        count, samples = 0, []
        for number, chunk in enumerate(raw[start:].splitlines(keepends=True), 1):
            if needle in chunk:
                count += 1
                if len(samples) == 3:
                    samples.pop()
                samples.append((number, start, chunk.rstrip(b"\r\n")))
            start += len(chunk)
        if count:
            self.matches += 1
        status = f"命中 {count} 行" if count else "未找到原文片段"
        if count > len(samples):
            status += "（仅列前两行和最后一行）"
        rows = [f"{name}：{status}"]
        rows.extend(_quote(self.term, *sample) for sample in samples)
        rows.append(f"SHA-256：{digest}")
        self.reports.append("\n".join(rows))

    def report(self):
        header = f"{len(self.reports)} 份附件中，{self.matches} 份原文含「{self.term}」"
        if self.skipped and self.file_count:
            header = (f"{len(self.reports)} 份附件中，至少 {self.matches} 份原文含「{self.term}」，"
                      f"另有 {self.skipped} 份无法核对，整批确数未知")
        elif self.skipped:
            header += f"，另有 {self.skipped} 份无法核对"
        note = ("逐行查找相同文字，区分大小写，不查文件名。否定句和示例也会命中；"
                "未命中不代表没有相关内容。仅列原文，不作事实判断，未调用模型。")
        return "\n\n".join([header + "。\n" + note, *self.reports])

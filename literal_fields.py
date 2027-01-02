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
                return _plain_fields(rest[:tail.start()])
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
    return _quoted_fields(rest, end)


def _plain_fields(text):
    keys = [k.strip(" ") for k in re.split(r"[，,、]", text)]
    if (1 <= len(keys) <= 8 and len(keys) == len(set(keys))
            and all(_KEY.fullmatch(k) and not re.search(r"[和及与或的 ]", k)
                    and not _ZH_TIME.search(k) for k in keys)):
        return keys
    raise ValueError(_QUESTION_HELP)


def _quoted_fields(rest, end, *, quotes=_QUOTES):
    # Consume the whole question, including paired delimiters and an optional
    # request for provenance. Never drop an extra filter or a second request.
    keys = []
    while rest and rest[0] in quotes and len(rest) <= 1024 and len(keys) < 8:
        last = rest.find(quotes[rest[0]], 1)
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


_COMPARE_HELP = ("请按原文字段提问，例如：这几份附件里的「负责人」和「截止日期」一致吗？哪份缺了？"
                 "一次核对 1–8 个不同字段的全部附件，不筛选文件或版本。")
_COMPARE_ZH = re.compile(r"(?:请问[，, ]*)?(?:这几份|这批|这些|各份|所有)?附件(?:里|中)?的? *")
_COMPARE_ZH_SIGNAL = re.compile(r"一致|相同|一样|有冲突|有差异|有缺失|哪份缺了")
_SPOKEN_FIELD = re.compile(r"(?:负责人|联系人|姓名|名称|地址|电话|日期|时间|编号|单号|金额|数量|状态)\Z")
_COMPARE_ZH_END = re.compile(
    r"(?:(?:分别|都)?(?:是否|是不是)?(?:一致|相同|一样|有冲突|有差异|有缺失)(?:吗|么)?"
    r"(?:[？?，, ]+哪份缺了)?|哪份缺了)[？?]?"
    r"(?:[，, ]*(?:请)?(?:注明|标明|给出)(?:出处|来源|文件名和行号)[。.]?)?\Z")
_COMPARE_EN = re.compile(r"(?:is|are) (?:the (?:values? of )?)?", re.I | re.ASCII)
_COMPARE_EN_END = re.compile(
    r"(?:consistent|the same|identical) (?:across|in) (?:all |the )?(?:attachments|attached files)\?"
    r"(?: (?:please )?cite (?:the )?sources?\.?)?", re.I | re.ASCII)


def _comparison_fields(text):
    start = _COMPARE_ZH.match(text)
    if start:
        rest = text[start.end():]
        explicit = rest.startswith("字段")
        if explicit:
            rest = rest[2:].lstrip(" ")
        tail = _COMPARE_ZH_END.search(rest)
        if not tail:
            if ((explicit or rest[:1] in _QUOTES or _ZH_FILTER.search(rest))
                    and _COMPARE_ZH_SIGNAL.search(rest) and not _ZH_END.search(rest)):
                raise ValueError(_COMPARE_HELP)
            return None
        if len(rest) > 1024:
            raise ValueError(_COMPARE_HELP)
        if rest[:1] in _QUOTES:
            return _quoted_fields(rest, _COMPARE_ZH_END)
        labels = rest[:tail.start()].rstrip(" ")
        if (_ZH_FILTER.search(rest) or _ZH_QUOTED_SCOPE.match(rest)
                or re.search(r"不|只|仅|每份|第[一二三四五六七八九十0-9]|版本", labels)):
            raise ValueError(_COMPARE_HELP)
        if not explicit and not _SPOKEN_FIELD.search(labels) and not any(c in labels for c in _QUOTES):
            return None
        fields = _plain_fields(labels)
        # Do not turn e.g. "附件里的观点一致吗？" into a literal lookup, or
        # split a label such as 首都 at the optional adverb 都.
        if not all(_SPOKEN_FIELD.search(k) for k in fields):
            if not explicit:
                return None
            if rest[tail.start():].startswith(("都", "分别", "是否", "是不是")):
                raise ValueError(_COMPARE_HELP)
        return fields
    start = _COMPARE_EN.match(text)
    if (start and _EN_ATTACHMENT.search(text)
            and re.search(r"\b(?:consistent|the same|identical)\b", text, re.I | re.ASCII)):
        rest = text[start.end():]
        if _EN_QUALIFIED_LABEL.match(rest):
            raise ValueError(_COMPARE_HELP)
        if rest[:1] in _QUOTES:
            return _quoted_fields(rest, _COMPARE_EN_END)
    return None


def desktop_lookup(instruction, *, expected=None):
    """Choose a local desktop operation without extending the native grant grammar."""
    try:
        fields = _comparison_fields(instruction.strip())
    except ValueError:
        raise ValueError(_COMPARE_HELP) from None
    if fields is not None:
        if expected == 1:
            raise ValueError("跨文件比对需要至少两份附件。")
        return _Comparison(fields)
    fields = desktop_question(instruction)
    return Lookup(fields, desktop=True, question=True) if fields is not None else None



@dataclass(frozen=True)
class NaturalFieldIntent:
    """One exact field applied to all admitted sources. Count is never inferred."""
    field: str
    source_count: int | None


_NATURAL_HELP = ("只能核对一个原文字段在全部附件中的共同值，例如：这三份附件的「负责人」都是谁？"
                 "字段名按原文填写，不筛选时间、版本或部分附件。")
_CN_DIGITS = dict(zip("一二三四五六七八九", range(1, 10), strict=True))
_CN_DIGITS["两"] = 2
_CN_NUMBER = r"[一二两三四五六七八九十百零〇0-9]{1,6}"
_NAT_ZH_START = re.compile(
    rf"(?:请问[，, ]*)?在?(?:(?:这|这[里边]的)? *(?P<count>{_CN_NUMBER}) *份|所有|全部|(?P<each>每份|各份))"
    r"(?:附件|文件)(?:里|中)?的?[，, ]*")
# Only conventional requests for summaries stay on the existing draft route.
# These are entire, unquoted intents, not shortcuts for mixed factual requests.
_NAT_ZH_SUMMARY = re.compile(
    r"(?:(?:分别|各自|都)?(?:说|讲|写|提|介绍)了(?:些)?什么"
    r"|(?:主要|关键|核心)?(?:观点|主题|内容|要点|结论|发现|建议)(?:是(?:什么|哪些)|有(?:什么|哪些)))"
    r"[？?]?(?:[，, ]*(?:请)?(?:注明|列出|给出|标明)(?:出处|来源|文件名和行号)[。.]?)?")
_NAT_ZH_AGREEMENT = re.compile(r" *(?:都)?(?:是否|是不是)?(?:一致|相同|一样)")
_NAT_ZH_PREFIX = re.compile(
    r"(?:都)?(?:记录|写|填写|列出|标注)(?:的|了)?(?:是)?(?:哪个|哪位|什么)? *")
_NAT_ZH_TAIL = re.compile(
    r" *(?:(?:都)?(?:是(?:什么|多少|谁|哪位|哪个)|(?:是否|是不是)?(?:一致|相同|一样)(?:吗|么)?))?"
    r"[？?]?(?:[，, ]*(?:请)?(?:注明|列出|给出|标明)(?:出处|来源|文件名和行号)[。.]?)?\Z")
_CN_PLAIN_FIELDS = frozenset(
    "负责人 联系人 姓名 名称 项目名称 地址 电话 联系电话 日期 时间 编号 登记号 单号 工单号 "
    "金额 数量 状态 总额 截止日期 到期日期 结束日期 开始日期".split())
_EN_PLAIN_FIELDS = frozenset((
    "owner", "manager", "lead", "contact", "name", "project", "project name",
    "address", "phone", "phone number", "date", "time", "due date", "deadline",
    "start date", "end date", "amount", "total", "quantity", "status",
    "case id", "ticket id", "reference number", "registration number",
))
_EN_NUMBERS = {name: i for i, name in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve".split())}
_NAT_EN_FILES = r"(?:attachments|(?:attached )?files)"
_NAT_EN_COUNT = r"(?P<count>[a-z]+(?:-[a-z]+)?|[0-9]{1,6})"
_NAT_EN_SCOPE = rf"all(?: the| {_NAT_EN_COUNT})? {_NAT_EN_FILES}"
_NAT_EN_ASK = re.compile(r"(?:what|who|when|where) (?:is|are|was|were) ", re.I | re.ASCII)
_NAT_EN_HEAD = re.compile(
    r"(?:what|who) is (?:the )?(?:(?:recorded )?value of (?:the )?)?", re.I | re.ASCII)
_NAT_EN_SUMMARY = re.compile(
    r"what (?:is|are) (?:the )?(?:(?:main|overall|key|primary|central) )?"
    r"(?:themes?|ideas?|points?|messages?|takeaways?|summar(?:y|ies)|recommendations?|"
    r"conclusions?|findings?)", re.I | re.ASCII)
_NAT_EN_ALL_OR_EACH = rf"(?:{_NAT_EN_SCOPE}|(?P<each>each) (?:attachment|(?:attached )?file))"
_NAT_EN_SCOPE_END = re.compile(rf" (?:across|in) {_NAT_EN_ALL_OR_EACH}(?=\W|\Z)", re.I | re.ASCII)
_NAT_EN_FRONT = re.compile(rf"(?:across|in) {_NAT_EN_ALL_OR_EACH}, +", re.I | re.ASCII)
_NAT_EN_SAME = re.compile(rf"do {_NAT_EN_SCOPE} ", re.I | re.ASCII)
_NAT_EN_REPORT = re.compile(
    r"(?:list|record|report|give|show|have) the same (?:value (?:for|of) )?", re.I | re.ASCII)
_NAT_EN_TAIL = re.compile(
    r"\?(?: (?:please )?(?:cite (?:the )?(?:sources|original lines)|"
    r"(?:show|quote) (?:the )?original lines)\.?)?\Z", re.I | re.ASCII)
_NAT_QUOTES = {**_QUOTES, "‘": "’"}
_NAT_QUOTED = re.compile("|".join(re.escape(left) + "[^" + re.escape(right) + "]*" + re.escape(right)
                                 for left, right in _NAT_QUOTES.items()))


def _source_count(token):
    if token is None:
        return None
    if token.isascii() and token.isdigit():
        number = int(token)
    elif token in _CN_DIGITS:
        number = _CN_DIGITS[token]
    elif re.fullmatch(r"[二三]?十[一二三四五六七八九]?", token):
        tens, ones = token.split("十")
        number = 10 * _CN_DIGITS.get(tens, 1) + _CN_DIGITS.get(ones, 0)
    else:
        number = _EN_NUMBERS.get(token.casefold(), 0)
    if not 2 <= number <= 32:
        raise ValueError(_NATURAL_HELP)
    return number


def _natural_label(text, plain_fields):
    label = text.strip(" ")
    if label[:1] in _NAT_QUOTES:
        closing = _NAT_QUOTES[label[0]]
        if not label.endswith(closing) or closing in label[1:-1]:
            raise ValueError(_NATURAL_HELP)
        label = label[1:-1]
    elif label.casefold() not in plain_fields:
        raise ValueError(_NATURAL_HELP)
    if label != label.strip() or not _KEY.fullmatch(label):
        raise ValueError(_NATURAL_HELP)
    return label


def natural_field_intent(instruction):
    """Bound exact labels selected by desktop question wording, not by a model.

    None leaves unrelated tasks unchanged. ValueError is explicit clarification,
    not a reason to fall through to model publication. This function must never
    be used to determine phone grants; requested() remains their only grammar.
    """
    text = instruction.strip()
    zh = _NAT_ZH_START.match(text)
    if zh:
        rest = text[zh.end():]
        # Preserve the existing uncounted literal comparison syntax; its output
        # intentionally allows more than one field and a per-file comparison.
        if not zh["count"] and _COMPARE_ZH.match(text) and _COMPARE_ZH_END.search(rest):
            return None
        if _NAT_ZH_SUMMARY.fullmatch(rest):
            return None
        lead = _NAT_ZH_PREFIX.match(rest)
        if lead:
            rest = rest[lead.end():]
        # Search after the entire quoted label so suffix-like words inside it
        # cannot act as grammatical markers. Never drop a preceding qualifier.
        quoted = _NAT_QUOTED.match(rest)
        start = quoted.end() if quoted else 0
        tail = _NAT_ZH_TAIL.search(rest, start)
        if (tail is None or tail.end() != len(rest) or not (tail.group() or lead)
                or (zh["each"] and not _NAT_ZH_AGREEMENT.match(tail.group()))):
            raise ValueError(_NATURAL_HELP)
        return NaturalFieldIntent(_natural_label(rest[:tail.start()], _CN_PLAIN_FIELDS),
                                  _source_count(zh["count"]))

    front = _NAT_EN_FRONT.match(text)
    if front:
        if not _NAT_EN_ASK.match(text, front.end()):
            return None
        tail = _NAT_EN_TAIL.search(text, front.end())
        if tail and _NAT_EN_SUMMARY.fullmatch(text[front.end():tail.start()]):
            return None
        phrase = _NAT_EN_HEAD.match(text, front.end())
        if tail is None or not phrase or front["each"]:
            raise ValueError(_NATURAL_HELP)
        return NaturalFieldIntent(_natural_label(text[phrase.end():tail.start()], _EN_PLAIN_FIELDS),
                                  _source_count(front["count"]))

    same = _NAT_EN_SAME.match(text)
    if same:
        phrase = _NAT_EN_REPORT.match(text, same.end())
        tail = _NAT_EN_TAIL.search(text, phrase.end()) if phrase else None
        if tail is None or tail.end() != len(text):
            raise ValueError(_NATURAL_HELP)
        return NaturalFieldIntent(_natural_label(text[phrase.end():tail.start()], _EN_PLAIN_FIELDS),
                                  _source_count(same["count"]))
    if not _NAT_EN_ASK.match(text):
        return None
    # Scope words inside quotes are literal label text. Mask those spans
    # without changing the indices used to extract the label.
    masked = _NAT_QUOTED.sub(lambda m: "_" * len(m[0]), text)
    scope = _NAT_EN_SCOPE_END.search(masked)
    if not scope:
        return None
    tail = _NAT_EN_TAIL.fullmatch(text[scope.end():])
    if tail and _NAT_EN_SUMMARY.fullmatch(text[:scope.start()]):
        return None
    phrase = _NAT_EN_HEAD.match(text)
    if not phrase or not tail or scope["each"]:
        raise ValueError(_NATURAL_HELP)
    return NaturalFieldIntent(_natural_label(text[phrase.end():scope.start()], _EN_PLAIN_FIELDS),
                              _source_count(scope["count"]))


def model_common_field_scope(question):
    # Reuse the desktop's complete-question grammars, never a label proposed
    # by a model or inferred from an original. Preserve any stated batch size.
    # No new mobile grants, filtered questions, or TAB-based promotion.
    if "\t" in question:
        return None
    try:
        natural = natural_field_intent(question)
    except ValueError:
        natural = None
    if natural is not None:
        return natural
    try:
        fields = requested(question) or desktop_question(question)
    except ValueError:
        return None
    return NaturalFieldIntent(fields[0], None) if fields and len(fields) == 1 else None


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
    incomplete: _Hit | None = None
    conflict: bool = False

    def record(self, hit):
        self.count += 1
        if self.first is None:
            self.first = hit
        elif self.first.value is None and hit.value is not None:
            # After an initial empty row, compare every *complete* row with
            # the first complete value. Keep the empty witness separately.
            self.second, self.first = self.first, hit
        elif (not self.conflict and self.first.value is not None and hit.value is not None
              and hit.value != self.first.value):
            self.conflict = True
            self.second = hit
        elif self.second is None or (not self.incomplete and not self.conflict and hit.value is None):
            self.second = hit
        if hit.value is None and self.incomplete is None:
            self.incomplete = hit


def blank_field_original(name, raw):
    """Only classify supported, named flat text (after the caller checks integrity)."""
    if _unsafe(name) or "\t" in name or PurePath(name).suffix.lower() not in {".txt", ".log", ".md"}:
        return False
    body = raw.removeprefix(b"\xef\xbb\xbf").strip(b" \t\r\n")
    if not body:
        return True
    # Exported blank cells may contain typographic spaces, not just ASCII.
    # Do not strip any of these from a real value, treat other controls as
    # whitespace, or decode a whole ordinary nonblank original a second time.
    first = body[:4].decode("utf-8", errors="replace")[0]
    if unicodedata.category(first) != "Zs":
        return False
    try:
        return all(c in "\t\r\n" or unicodedata.category(c) == "Zs" for c in body.decode("utf-8"))
    except UnicodeDecodeError:
        return False


def _record_parts(line, *, question, markdown=False):
    if _unsafe(line):
        raise ValueError()
    parts = re.split(r"[:：]", line, maxsplit=1)
    field = parts[0].strip(" \t")
    # Reject markup or prose which could change the scope of a competing
    # field. A strict question must scan every physical line or paragraph.
    if (question and line.strip(" \t") and len(parts) != 2
            or (markdown or question) and (
                re.match(r"^(?: {4}| {0,3}(?:\t|[-*+]\s|[0-9]+[.)]\s))", line)
                or any(x in line for x in ("<", ">", "|", "```", "~~~"))
                or (len(parts) == 2 and not _KEY.fullmatch(field)))):
        raise ValueError()
    return field, parts[1] if len(parts) == 2 else None


def _literal_value(text, complete, *, comparison):
    value = (text.strip(" \t") or None) if complete else None
    return None if comparison and value and _unresolved(value) else value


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

    def admit(self, filename, raw, digest, position, *, comparison=False):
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
            try:
                field, content = _record_parts(line, question=self.question, markdown=markdown)
            except ValueError:
                self.unsupported = True
                return
            if content is not None and field in self.hits:
                complete = len(data) <= _LIMIT
                value = _literal_value(content, complete, comparison=comparison)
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


# Never call a set of empty/placeholder records a confirmed common value.
_SHEET_ERROR_TOKENS = frozenset(("#NULL!", "#DIV/0!", "#VALUE!", "#REF!", "#NAME?", "#NUM!", "#N/A",
                                 "#GETTING_DATA", "#SPILL!", "#CALC!", "#CONNECT!", "#BLOCKED!"))
_PLACEHOLDERS = {"", "-", "--", "—", "/", "?", "？", "n/a", "na", "none", "null", "unknown",
                 "tbd", "未填写", "未填", "未知", "未提供", "暂无", "待定", "缺失", "待补"}
_UNRESOLVED = _PLACEHOLDERS | {
    "ambiguous", "unverified", "not provided", "not available", "missing",
    "not specified", "unspecified", "not applicable", "no data",
    "to be confirmed", "to be determined", "n / a", "n/ a", "n /a",
    "待确认", "不明确", "未确认", "无法确定", "有冲突", "未确定",
    "待核实", "暂无数据", "未说明", "未注明", "未指定", "未披露",
}


def _unresolved(value):
    # Both classic and dynamic-array spreadsheet errors survive text exports.
    # Require an exact whole token; a label like "#REF!-2027" is evidence.
    # Exports can surround a whole error with layout spaces (NBSP, for
    # example). Ignore those only for this withholding check, not for a
    # published value, internal characters, or comparison of real values.
    if value.strip() in _SHEET_ERROR_TOKENS:
        return True
    # This normalization is used only to withhold placeholders. It may not
    # make two non-placeholder values agree or rewrite what gets published.
    text = " ".join(unicodedata.normalize("NFKC", value).casefold().split())
    # Form templates may decorate a whole placeholder with ordinary or
    # Chinese square brackets. Never strip them from a published literal.
    if (text[:1], text[-1:]) in (("(", ")"), ("[", "]"), ("【", "】")):
        text = text[1:-1].strip()
    if text in _UNRESOLVED:
        return True
    # A Chinese placeholder can end with one ideographic full stop. Match
    # only an established whole placeholder, never strip punctuation from
    # a value that will be returned or accept a normalized halfwidth stop.
    base = text[:-1]
    return ("。" in value and text.endswith("。") and base in _UNRESOLVED
            and any("\u4e00" <= char <= "\u9fff" for char in base))


class _Comparison:
    """Keep each file separate; one bad file must neither vote nor disappear."""
    def __init__(self, fields):
        self.keys = tuple(fields)
        self.sources = []

    def admit(self, filename, raw, digest, position):
        part = Lookup(self.keys, desktop=True, question=True)
        part.admit(filename, raw, digest, position, comparison=True)
        name = f"附件 {position}" if _unsafe(filename) else f"附件 {position} · {filename}"
        # The parser can reject a late line; discard any earlier partial hits.
        if blank_field_original(filename, raw):
            fields = "没有正文，请补传有正文的原件"
        elif part.unsupported:
            fields = "格式不支持，无法核对"
        else:
            fields = part.hits
        self.sources.append((name, digest, fields))

    def _field(self, key):
        groups, rows = {}, []
        incomplete = conflict = False
        for name, _, fields in self.sources:
            if isinstance(fields, str):
                incomplete = True
                rows.append(f"{name}：{fields}")
                continue
            hits = fields[key]
            if not hits.count:
                incomplete = True
                rows.append(f"{name}：缺少精确字段")
                continue
            if hits.incomplete:
                incomplete = True
                rows.append(f"{hits.incomplete.reference()}：空值、占位符或过长行，无法核对")
            if hits.conflict:
                conflict = True
                rows.append(f"{name}：文件内有冲突，举两处：\n{hits.first.reference()}\n{hits.second.reference()}")
            elif hits.first.value is not None:
                group = groups.setdefault(hits.first.value, len(groups) + 1)
                note = f"（共 {hits.count} 处同值，列首处）" if hits.count > 1 and not hits.incomplete else ""
                rows.append(f"{hits.first.reference()}：值组 {group}{note}")
        if conflict or len(groups) > 1:
            answer = "原文值有冲突，不代选。" + ("另有缺项或无法核对的记录。" if incomplete else "")
        elif incomplete:
            answer = "证据不全，不能判定一致。"
        else:
            answer = f"{len(self.sources)} 份附件均有值且一致：{next(iter(groups))}"
        return f"{key}：{answer}", f"「{key}」\n" + "\n".join(rows)

    def report(self):
        if len(self.sources) < 2:
            return "只有一份附件，不能跨文件比对。请至少添加两份附件；未调用模型。"
        answers, evidence = zip(*(self._field(key) for key in self.keys))
        sections = ["按原文字段逐份比对 · 未调用模型\n" + "\n".join(answers),
                    "仅核对普通字段行的 UTF-8 TXT、LOG 或 MD，区分大小写，忽略两端空格和制表符。"
                    "同一字段的组号相同表示原文值相同；不判断语义或版本。", *evidence]
        sections.append("\n".join(f"{name} · SHA-256：{digest}" for name, digest, _ in self.sources))
        return "\n\n".join(sections)


class CountedComparison(_Comparison):
    """Desktop only: compare several quoted fields across an explicit file count."""

    @classmethod
    def parse(cls, instruction):
        text = instruction.strip()
        scope = _NAT_ZH_START.match(text)
        if not scope or not scope["count"]:
            return None
        rest = text[scope.end():]
        first = _NAT_QUOTED.match(rest)
        # A lone label still belongs to the stricter common-value verifier.
        # Never split conjunctions inside a label, or infer an unquoted field.
        if not first or not _JOIN.match(rest[first.end():].lstrip(" ")) or not _COMPARE_ZH_END.search(rest):
            return None
        try:
            # The prefix recognizer above accepts ‘…’ too. Use exactly its
            # paired delimiters throughout the list; never normalize the names.
            fields = _quoted_fields(rest, _COMPARE_ZH_END, quotes=_NAT_QUOTES)
            count = _source_count(scope["count"])
        except ValueError:
            raise ValueError("请指定 2–32 份附件和 2–8 个不同的原文字段，例如："
                             "这三份附件的「负责人」和「截止日期」一致吗？") from None
        return cls(fields, count)

    def __init__(self, fields, count):
        super().__init__(fields)
        self.source_count = count

    def admit(self, filename, raw, digest, position):
        if type(position) is not int or position != len(self.sources) + 1:
            raise ValueError("附件顺序与任务清单不符。")
        super().admit(filename, raw, digest, position)

    def report(self, *, expected):
        if type(expected) is not int or self.source_count != expected or len(self.sources) != expected:
            return f"问题指定 {self.source_count} 份附件，与任务清单不符，未做比对；未调用模型。"
        return super().report()

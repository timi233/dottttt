"""Verify one proposed *common literal field value* against an entire batch.

This is a publication gate, not a retriever, prompt, or authorization check.
The Workbench must supply the trusted exact field, sealed expected count and
ordered (basename, original bytes, stored SHA-256 hex) from the same authorized
task. Never take that scope from a model, its cited subset, or a search result.

Source contents are data. The untrusted proposal must use this exact shape:
    {"value": "17", "citations": [{"attachment": 1, "line": 3}, ...]}
Both indices start at one. Decode JSON with duplicate keys rejected.
Never render the proposal or fall back to free text. Render only returned
fields as plain text. "verified" only asserts literal agreement, not that
the field answers a natural language question.
"""
from dataclasses import replace
from hashlib import sha256
import unicodedata

from inbox import MAX_FILES, _filename
from literal_fields import Lookup, _KEY, _Matches, _PLACEHOLDERS


_FILE_LIMIT = 256 * 1024
_UNRESOLVED = _PLACEHOLDERS | {
    "ambiguous", "unverified", "not provided", "not available", "missing",
    "not specified", "unspecified", "not applicable", "no data",
    "to be confirmed", "to be determined", "n / a", "n/ a", "n /a",
    "待确认", "不明确", "未确认", "无法确定", "有冲突", "未确定",
    "待核实", "暂无数据", "未说明", "未注明", "未指定", "未披露",
}


def _unresolved(value):
    # This normalization is used only to withhold placeholders. It may not
    # make two non-placeholder values agree or rewrite what gets published.
    text = " ".join(unicodedata.normalize("NFKC", value).casefold().split())
    if text.startswith("(") and text.endswith(")"):
        text = text[1:-1].strip()
    return text in _UNRESOLVED


def _withhold(reason, explanation):
    return {"status": "withheld", "reason": reason, "explanation": explanation,
            "value": None, "citations": []}


def _proposal_lines(proposal, expected):
    if (type(proposal) is not dict or proposal.keys() != {"value", "citations"}
            or type(proposal["value"]) is not str or not proposal["value"]
            or type(proposal["citations"]) is not list or len(proposal["citations"]) != expected):
        return None
    lines = {}
    for row in proposal["citations"]:
        if type(row) is not dict or row.keys() != {"attachment", "line"}:
            return None
        index, line = row["attachment"], row["line"]
        if (type(index) is not int or not 1 <= index <= expected or index in lines
                or type(line) is not int or not 1 <= line <= _FILE_LIMIT + 1):
            return None
        lines[index] = line
    return lines


class _Witnesses(_Matches):
    """Use the desktop parser's all-hit accounting, retaining one extra line."""
    def __init__(self, line):
        super().__init__()
        self.line = line
        self.cited = None

    def record(self, hit):
        if hit.value is not None and _unresolved(hit.value):
            hit = replace(hit, value=None)
        super().record(hit)
        if hit.line == self.line:
            self.cited = hit


def _where(hit):
    return f"附件 {hit.position} 第 {hit.line} 行"


def _read(field, entry, position, line):
    if type(entry) not in (list, tuple) or len(entry) != 3:
        raise ValueError()
    name, raw, digest = entry
    if (type(name) is not str or type(raw) is not bytes or len(raw) > _FILE_LIMIT
            or type(digest) is not str or digest != sha256(raw).hexdigest()):
        raise ValueError()
    _filename(name)
    lookup = Lookup([field], desktop=True, question=True)
    hits = lookup.hits[field] = _Witnesses(line)
    lookup.admit(name, raw, digest, position, comparison=True)
    return None if lookup.unsupported else hits


def verify_answer(field, admitted, proposal, *, expected):
    """Reject partial, conflicting, unverifiable or uncited batches without guessing."""
    if type(field) is not str or not _KEY.fullmatch(field) or field != field.strip():
        return _withhold("invalid_field", "请指定一个完整、准确的原文字段名。")
    if (type(expected) is not int or not 1 <= expected <= MAX_FILES
            or type(admitted) not in (list, tuple) or len(admitted) != expected):
        return _withhold("incomplete_batch", "附件数量与任务清单不符，请先核对全部原件。")
    lines = _proposal_lines(proposal, expected)
    candidate = proposal["value"] if lines else None
    first = conflict = incomplete = bad_line = None
    citations = []
    # Never reduce the source group to the cited rows, even if the proposal
    # looks incomplete. A source conflict is more useful than a syntax error.
    for index, entry in enumerate(admitted, 1):
        try:
            hits = _read(field, entry, index, lines[index] if lines else None)
        except ValueError:
            return _withhold("invalid_source", f"附件 {index} 原件或校验值无效，请重新核对原文件。")
        if hits is None:
            return _withhold("unsupported", f"附件 {index} 无法核对。请用每行一个“字段：值”的 UTF-8 TXT、LOG 或 MD。")
        if not hits.count:
            incomplete = incomplete or f"附件 {index} 缺少该字段"
            continue
        if hits.incomplete:
            incomplete = incomplete or f"{_where(hits.incomplete)} 为空、占位或过长"
        if hits.conflict:
            conflict = conflict or (hits.first, hits.second)
        if hits.first.value is not None:
            if first is None:
                first = hits.first
            elif first.value != hits.first.value:
                conflict = conflict or (first, hits.first)
        hit = hits.cited
        if hit is None:
            bad_line = bad_line or index
        else:
            citations.append({"attachment": index, "filename": hit.filename, "line": hit.line,
                              "byte_start": hit.left, "byte_end": hit.right,
                              "sha256": hit.digest, "quote": hit.original})
    if conflict:
        a, b = conflict
        other = f"另有缺项：{incomplete}。" if incomplete else ""
        return _withhold("conflict", f"{_where(a)} 和 {_where(b)} 的值不同。{other}请核对原件，不代选。")
    if incomplete or first is None:
        return _withhold("incomplete", f"{incomplete or '无有效记录'}，请补齐后再核对。")
    if not lines:
        return _withhold("invalid_proposal", "候选答复格式或引用不完整，请为每份附件各指定一行原文。")
    if bad_line:
        return _withhold("invalid_citation", f"附件 {bad_line} 的引用行未对应所问字段，请核对行号。")
    if first.value != candidate:
        return _withhold("wrong_value", "候选值与该字段完整原文不符，请核对原件。")
    return {"status": "verified", "reason": "literal_agreement",
            "explanation": f"{expected} 份原件的指定字段均与候选值逐字相符，仅核对字段，不判断含义。",
            "value": first.value, "citations": citations}


def _first_row(field, raw):
    """Propose a narrow witness, without deciding if the file is complete."""
    label = field.encode("utf-8")
    separators = b":", "：".encode("utf-8")
    for line, row in enumerate(raw.removeprefix(b"\xef\xbb\xbf").split(b"\n"), 1):
        row = row.rstrip(b"\r")
        for separator in separators:
            key, found, value = row.partition(separator)
            if found and key.strip(b" \t") == label:
                return line, value.strip(b" \t").decode("utf-8")
    return None


def _candidate(field, admitted):
    # Independent of the verifier's full-source scan and exact-literal parser.
    # Even if this sees a valid first row, later rows can disqualify it.
    citations, value = [], None
    for index, (_, raw, _) in enumerate(admitted, 1):
        match = _first_row(field, raw)
        if match is None:
            return None
        line, row_value = match
        citations.append({"attachment": index, "line": line})
        if value is None:
            value = row_value
    return {"value": value, "citations": citations}


class GroundedFieldAnswer:
    """Desktop Workbench operation. All returned facts come from verify_answer."""
    def __init__(self, field, source_count):
        self.field, self.source_count = field, source_count
        self.admitted = []

    def admit(self, filename, raw, digest, position):
        if position != len(self.admitted) + 1:
            raise ValueError("附件顺序与任务清单不符。")
        self.admitted.append((filename, raw, digest))

    def report(self, *, expected):
        # The caller supplies the explicit expected count or the sealed queue
        # count. A quantity stated in the question is another constraint.
        if self.source_count is not None and self.source_count != expected:
            return (f"未给出已核对的值：问题指定 {self.source_count} 份附件，"
                    f"任务收齐了 {expected} 份。请核对附件范围。未调用模型。")
        parsed = verify_answer(self.field, self.admitted, _candidate(self.field, self.admitted),
                               expected=expected)
        if parsed["status"] != "verified":
            return f"未给出已核对的值：{parsed['explanation']} 未调用模型。"
        rows = []
        for ref in parsed["citations"]:
            rows.append(f"附件 {ref['attachment']} · {ref['filename']} · 第 {ref['line']} 行"
                        f" · UTF-8 字节 [{ref['byte_start']},{ref['byte_end']})"
                        f"\n原文：{ref['quote']}\nSHA-256：{ref['sha256']}")
        return (f"{self.field}：{parsed['value']}\n{parsed['explanation']} 未调用模型。\n\n"
                + "\n\n".join(rows))

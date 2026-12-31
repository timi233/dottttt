"""Exact projection of one visible local worksheet, without model or Excel execution."""
from hashlib import sha256
import json
from pathlib import PurePath
import re

from literal_fields import _unsafe
from xlsx_intake import XlsxError, read_workbook


EXAMPLE = "在工作表「项目」中筛选 B 列等于「通过」，列出 A 列"
GUIDE = f"本机 Excel 目前只支持一份 .xlsx 的精确列筛选。例如：{EXAMPLE}。"
_ZH = re.compile(
    r"(?:请)?在工作表「(?P<sheet>[^」]{1,31})」中筛选[ \t]*(?P<where>[A-Za-z]{1,3})"
    r"[ \t]*列(?P<kind>文本|数值|布尔|日期)?等于「(?P<value>[^」]{1,120})」[，,][ \t]*列出[ \t]*(?P<show>[A-Za-z]{1,3})[ \t]*列[。？?]?"
)
_TYPES = {"文本": "text", "数值": "number", "布尔": "boolean", "日期": "date"}
_BOOL = {"真": "1", "假": "0", "true": "1", "false": "0", "1": "1", "0": "0"}
_CELL = re.compile(r"([A-Z]{1,3})([1-9][0-9]{0,6})\Z")
_SHEET_SIMPLE = re.compile(r"[\w -]+\Z")
_MAX_MATCHES = 64
MAX_CITATION_CELLS = 2 * _MAX_MATCHES
_MAX_RESULT_BYTES = 24 * 1024


def _column_number(column):
    n = 0
    for char in column:
        n = n * 26 + ord(char) - ord("A") + 1
    return n


def valid_address(value):
    if type(value) is not str:
        return False
    match = _CELL.fullmatch(value)
    return bool(match and _column_number(match[1]) <= 16384 and int(match[2]) <= 1048576)


def _quoted(value):
    # The desktop renders plain text, and exported Markdown fences all text.
    # Keep embedded whitespace/controls intelligible without changing matching.
    return json.dumps(value, ensure_ascii=_unsafe(value))


def _projected(value, kind, mixed):
    # Preserve the original byte budget even for old receipts near the cap.
    # Parser-validated booleans have exactly the two raw lexemes below.
    if kind == "boolean":
        return {"1": "布尔真(1)", "0": "布尔假(0)"}[value]
    label = {"number": "数值", "date": "日期", "text": "文本" if mixed else "原值"}[kind]
    return f"{label}：{_quoted(value)}"


def _stop(why):
    return f"未给出 Excel 筛选结果：{why}。未调用模型。"


class XlsxQuery:
    source_count = None  # Mixed tasks may be saved but cannot yield a partial result.

    @classmethod
    def parse(cls, instruction):
        if type(instruction) is not str or len(instruction) > 256 or _unsafe(instruction):
            return None
        match = _ZH.fullmatch(instruction.strip(" \t\u3000"))
        if match is None:
            return None
        where, show = (match[k].upper() for k in ("where", "show"))
        if any(_column_number(col) > 16384 for col in (where, show)):
            raise ValueError(f"Excel 列须在 A 至 XFD 之间。{GUIDE}")
        if match["kind"] == "布尔" and match["value"].lower() not in _BOOL:
            raise ValueError("布尔筛选值请写「真」或「假」，不猜测其他值。")
        return cls(match["sheet"], where, match["value"], show, kind=match["kind"])

    def __init__(self, sheet, where, value, show, *, kind=None):
        self.sheet, self.where, self.value, self.show = sheet, where, value, show
        self.kind = kind
        self.sources = []

    def admit(self, name, raw, digest, position):
        self.sources.append((name, raw, digest, position))

    def report(self, *, expected):
        return self.output(expected=expected)[1]

    def output(self, *, expected):
        """Return only the literal cells that are actually cited in the report."""
        if expected != 1 or len(self.sources) != 1:
            return {}, _stop("需核对一份完整的 .xlsx；多份或混合格式不会只取其中一份")
        name, raw, digest, position = self.sources[0]
        if type(name) is not str or PurePath(name).suffix.lower() != ".xlsx":
            return {}, _stop("此筛选只支持一份 .xlsx 原工作簿")
        if position != 1 or type(raw) is not bytes or sha256(raw).hexdigest() != digest:
            return {}, _stop("原工作簿未通过完整性检查")
        try:
            workbook = read_workbook(raw)
        except XlsxError:
            return {}, _stop("原工作簿格式不支持或超出安全范围")
        if self.sheet not in workbook:
            return {}, _stop(f"未找到精确名称为 {_quoted(self.sheet)} 的可见工作表")
        cells = workbook[self.sheet]
        cite_sheet = self.sheet if _SHEET_SIMPLE.fullmatch(self.sheet) else _quoted(self.sheet)
        formula = workbook.formula_cells.get(self.sheet, ())
        errors = workbook.error_cells.get(self.sheet, ())
        nonliteral = set(formula).union(errors)

        def address_order(addr):
            col, row = _CELL.fullmatch(addr).groups()
            return (int(row), _column_number(col))

        unresolved = sorted((a for a in nonliteral if _CELL.fullmatch(a)[1] == self.where),
                            key=address_order)
        if unresolved:
            return {}, _stop(f"筛选列含公式或错误，不能判断是否匹配：{cite_sheet}!{unresolved[0]}")
        # The workbook stores Boolean TRUE/FALSE as XML 1/0. A label or
        # count spelled "1" is not the same evidence as a checked box.
        types = workbook.cell_types[self.sheet]
        wanted_type = _TYPES.get(self.kind)
        boolean = _BOOL.get(self.value.lower())
        where_cells = [a for a in cells if _CELL.fullmatch(a)[1] == self.where]
        if wanted_type is None:
            raw_types = {types[a] for a in where_cells if cells[a] == self.value}
            boolean_candidate = boolean is not None and any(
                types[a] == "boolean" and cells[a] == boolean for a in where_cells)
            if len(raw_types) > 1 or boolean_candidate:
                return {}, _stop("需先明确筛选值的类型，请将「列等于」改为「列文本等于」、"
                                 "「列数值等于」、「列日期等于」或「列布尔等于」（真 / 假）")
        literal = boolean if wanted_type == "boolean" else self.value
        matches = sorted((a for a in where_cells if cells[a] == literal
                          and (wanted_type is None or types[a] == wanted_type)), key=address_order)
        if len(matches) > _MAX_MATCHES:
            return {}, _stop(f"符合条件的行超过 {_MAX_MATCHES} 行，未截取发布部分结果")
        records, cited = [], {}
        outputs = [self.show + _CELL.fullmatch(addr)[2] for addr in matches]
        mixed = len({types[a] for a in outputs if a in cells}) > 1
        for index, (where_cell, show_cell) in enumerate(zip(matches, outputs), 1):
            if show_cell not in cells:
                reason = "含公式或错误" if show_cell in nonliteral else "没有可核对的常量值"
                return {}, _stop(f"匹配行的输出单元格{reason}：{cite_sheet}!{show_cell}")
            cited[show_cell] = cells[show_cell]
            cited[where_cell] = cells[where_cell]
            records.append(
                f"{index}. {cite_sheet}!{show_cell} {_projected(cells[show_cell], types[show_cell], mixed)}"
                f"；筛选依据 {cite_sheet}!{where_cell} 原值：{_quoted(cells[where_cell])}"
            )
        lines = [
            f"Excel 筛选：找到 {len(matches)} 行（{cite_sheet}，{self.where} 列{self.kind or ''}等于 {_quoted(self.value)}）。",
            f"原工作簿：{_quoted(name)}",
            f"SHA-256：{digest}", *records,
        ]
        lines.append("只按可见工作表中的常量原文精确匹配，不计算公式、不填充合并单元格。未调用模型。")
        report = "\n".join(lines)
        if len(report.encode("utf-8")) > _MAX_RESULT_BYTES:
            return {}, _stop("结果超出可核对的大小，未截取发布部分结果")
        return cited, report

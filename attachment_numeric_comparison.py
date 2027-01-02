"""Compare exact source numbers, or add one explicit count from each original."""
from decimal import Decimal
import re

from attachment_chronology import _LABELS, _ZH_FILES, _EN_FILES
from attachment_evidence_packet import EvidencePacket, _EN_END, _MATCH_ZH_END
from literal_fields import _NAT_QUOTED, _natural_label, _source_count, _unsafe


# These labels are fractions of an observed population, unlike growth or
# performance against a target, which may legitimately exceed 100%.
_SAMPLE_RATIOS = frozenset(("合格率", "不合格率", "良品率", "不良率", "通过率"))
# Unlike population fractions these rates may be signed or exceed 100%.
# Bare numbers remain comparable only with other bare numbers and are never
# converted to percentages. An explicitly dimensional unit is contradictory.
_CHANGE_RATIOS = frozenset(("增长率", "同比增长率", "环比增长率", "目标完成率"))
_RATIO_SCALES = {"%": 100, "％": 100, "‰": 1000, "‱": 10000}
_DURATION_FIELDS = ("交货周期", "交付周期", "交货时长", "交付时长", "工期")
_AMOUNT_ALIASES = ("总额", "金额")
_PLAIN = _SAMPLE_RATIOS | frozenset((*_DURATION_FIELDS, "报价", "总价", "单价", *_AMOUNT_ALIASES, "数量", "设备数量", "库存", "库存量", "人数"))
_RESERVED = frozenset(label.casefold() for labels in _LABELS.values() for label in labels)
_FIELD = rf"(?:{_NAT_QUOTED.pattern}|{'|'.join(sorted(_PLAIN))})"
_ZH = re.compile(
    rf"(?:请问[，, ]*)?(?:{_ZH_FILES}(?:里|中)[，, ]*)?"
    rf"哪(?:一)?份(?:(?:附件|文件)的? *)?(?P<field>{_FIELD}) *(?P<edge>最低|最高) *",
)
_EN = re.compile(
    rf"(?:in {_EN_FILES}, +)?which (?:attachment|file) has (?:the )?"
    rf"(?P<edge>lowest|highest) (?:(?:numeric )?value (?:for|of) )?(?P<field>{_NAT_QUOTED.pattern})",
    re.I | re.ASCII,
)
# Most/fewest is meaningful here only for a named cardinality. Do not
# turn an unqualified "最多" into a guess about money, stock or quality.
_CARDINAL_FIELD = "件数|人数|设备数量"
_CARDINAL_QUESTION = re.compile(
    rf"(?:请问[，, ]*)?(?:{_ZH_FILES}[里中][，, ]*)?哪(?:一)?份(?:附件|文件)的"
    rf"(?:「(?P<quoted>{_CARDINAL_FIELD})」|(?P<plain>{_CARDINAL_FIELD}))"
    r"(?P<edge>最多|最少)[？?]?",
)
# Cheap/expensive describes the one printed price, not a recommendation or
# the total cost of ownership. No implied discount, tax, or exchange rate.
_PRICE_FIELDS = ("报价", "单价", "总价")
# A named tax basis belongs to the literal source label, not a request to
# infer tax from a different field. Reuse the same exact monetary vocabulary.
_TAX_PRICES = {tax + price for tax in ("含税", "未税", "不含税") for price in _PRICE_FIELDS}
_PRICE_FIELD = "|".join((*_PRICE_FIELDS, *sorted(_TAX_PRICES)))
_PRICE_QUESTION = re.compile(
    rf"(?:请问[，, ]*)?(?:{_ZH_FILES}[里中][，, ]*)?哪(?:一)?份(?:附件|文件)的"
    rf"(?:「(?P<quoted>{_PRICE_FIELD})」|(?P<plain>{_PRICE_FIELD}))"
    r"(?P<edge>最便宜|最贵)[？?]?",
)
# Shortest/longest applies only to an explicitly named duration, not a date,
# a deadline, a best supplier, or a period inferred from two dates.
_DURATION_FIELD = "|".join(_DURATION_FIELDS)
_DURATION_QUESTION = re.compile(
    rf"(?:请问[，, ]*)?(?:{_ZH_FILES}[里中][，, ]*)?哪(?:一)?份(?:附件|文件)的"
    rf"(?:「(?P<quoted>{_DURATION_FIELD})」|(?P<plain>{_DURATION_FIELD}))"
    r"(?P<edge>最短|最长)[？?]?",
)
_DURATION_RULE = ("仅按各原件明确标注的同单位时长排序，不换算时长，不推算到货日期，也不选择供应商。"
                  "“天”只作原文单位，不推断是否工作日。未调用模型。")

# An explicit ordering is the same complete comparison, not a new source
# selection. Require a count and one quoted field; do not drop qualifiers.
_ORDER_QUERIES = (
    re.compile(rf"(?:请)?(?:把|将)这(?P<count>[两二三四五六七八2-8])份附件按"
               rf"(?P<field>{_NAT_QUOTED.pattern})(?P<edge>从低到高|从高到低|升序|降序)排序[。.]?"),
    re.compile(rf"(?:please )?sort these (?P<count>two|three|four|five|six|seven|eight|[2-8]) "
               rf'attachments by (?P<field>{_NAT_QUOTED.pattern}) from '
               r"(?P<edge>lowest to highest|highest to lowest)[.]?", re.I | re.ASCII),
)
_HELP = ("请找原文字段的最高或最低数值，例如：哪份附件的「报价」最低？"
         "一次只比一个字段，不筛版本、范围或其他条件。")
_RULES = ("仅对照平铺 TXT、LOG 或 MD 中逐行书写的“字段：值”，区分字段名大小写。"
          "只接受十进制数值，比较时忽略合法的千位逗号；单位须完全相同或全部未标注。"
          "不推断或换算单位、币种、税费和口径，不判断哪份有效或更值得选。未调用模型。")
_INTEGER = r"(?:0|[1-9][0-9]{0,14}|[1-9][0-9]{0,2}(?:,[0-9]{3}){1,4})"
_DURATION_VALUE = re.compile(
    rf"(?P<number>{_INTEGER}(?:\.[0-9]{{1,8}})?) *(?:个 *(?=工作日|自然日|日历天|小时))?"
    r"(?P<unit>工作日|自然日|日历天|小时|天)"
)
# Only explicit uppercase currency codes used by the existing suffix grammar.
_ISO_CODES = ("CNY", "USD", "EUR", "GBP")
_ISO = "|".join(_ISO_CODES)
# Keep each rate scale literal: no percent/per-mille/basis-point conversion.
_NUMBER = re.compile(
    rf"(?:(?P<code>{_ISO}) +|(?P<prefix>[¥￥€$])? *)(?P<number>[+−-]?{_INTEGER}(?:\.[0-9]{{1,8}})?)"
    rf"(?: *(?P<suffix>万元|元|人|台|件|个|份|{_ISO}|RMB|kg|g|mm|cm|m|[%％‰‱]))?",
)


# Only a printed price per one item. Keep the currency AND denominator in
# its comparison key; "CNY/台" is not comparable with "CNY/件" or "CNY".
_PER_ITEM_FIELDS = frozenset(("单价", "含税单价", "未税单价", "不含税单价"))
_PER_ITEM_BASES = frozenset(("件", "台", "份"))
_PER_ITEM_CODES = {f"{code}/{basis}": code for code in _ISO_CODES for basis in _PER_ITEM_BASES}


def _quantity(value):
    matched = _NUMBER.fullmatch(value)
    if not matched or ((matched["prefix"] or matched["code"]) and matched["suffix"]):
        return None
    units = matched["prefix"] or matched["code"], matched["suffix"]
    # U+2212 is a minus sign, unlike an en dash or a range separator.
    # Normalize only the bounded comparison key, never the source witness.
    number = matched["number"].replace("−", "-").replace(",", "")
    return Decimal(number), units


# Use one set of dimensions for ranking AND summing a named cardinality.
# Identical units across all originals do not make an incompatible unit valid.
_PEOPLE_UNITS = (None, "人", "个")
_CARDINAL_UNITS = {"人数": _PEOPLE_UNITS, "headcount": _PEOPLE_UNITS,
                   "设备数量": (None, "台", "件", "个"),
                   "件数": (None, "件", "个", "份", "台")}


# Exact field names only. Do not mistake a rate/weight derived from a
# monetary value (e.g. 金额增长率) for a monetary value itself.
_MONEY_FIELDS = frozenset((*_PRICE_FIELDS, *_TAX_PRICES, *_AMOUNT_ALIASES, "总金额", "合同金额", "发票金额", "含税金额",
                           "未税金额", "付款金额", "应付金额", "实付金额"))
# Only exact mass field names. Fields such as 重量增长率 and 重量费用
# describe different quantities; the presence of 重量 alone proves nothing.
_MASS_FIELDS = frozenset(("重量", "净重", "毛重", "装载重量"))
_MONEY_SUFFIXES = frozenset((None, "元", "万元", "RMB", *_ISO_CODES))
_PRICE_CURRENCIES = frozenset((*_ISO_CODES, "RMB", "€"))


def _rank_dimension_problem(field, number, units):
    # The parser already accepts only supported currency prefixes. Preserve
    # bare values as bare; never infer a currency or exchange rate.
    if field in _SAMPLE_RATIOS:
        prefix, suffix = units
        if prefix is not None or suffix not in _RATIO_SCALES:
            return "此样本占比须标明百分比、千分比或万分比，不推断无单位小数或其他量纲。"
        if not 0 <= number <= _RATIO_SCALES[suffix]:
            return "此样本占比超出原单位的零至全量范围，不能据此排名。"
    if field in _CHANGE_RATIOS and units != (None, None):
        prefix, suffix = units
        if prefix is not None or suffix not in _RATIO_SCALES:
            return "原文单位不是比例单位，不能据此比较增长率或目标完成率。"
    if field in _MASS_FIELDS:
        prefix, suffix = units
        if prefix is not None or suffix not in (None, "g", "kg"):
            return "原文标注的单位不是重量单位，不能据此排名。"
    if field in _MONEY_FIELDS and units[1] not in _MONEY_SUFFIXES:
        return "原文标注的单位不是金额单位，不能据此排名。"

    # Only these exact labels denote cardinalities. Generic 数量, 库存 and
    # fields such as 人数变化率 may be fractional, signed or measured by weight.
    allowed = _CARDINAL_UNITS.get(field.casefold())
    if allowed is None:
        return None
    prefix, suffix = units
    if prefix is not None or suffix not in allowed:
        return "原文单位不适用于这个计数字段，不能据此排名。"
    if number < 0 or number != number.to_integral_value():
        return "这个计数字段需要非负整数，不能据此排名。"
    return None


def _unit_key(units):
    # Position is not a different currency. Keep actual notation on the
    # record for citations/diagnostics; never equate a symbol, alias or FX.
    prefix, suffix = units
    return (None, prefix) if prefix in _ISO_CODES else units


_COUNT_FIELDS = frozenset(("数量", "设备数量", "人数", "件数", "count", "quantity", "headcount"))
_COUNT_FIELD = rf"(?:{_NAT_QUOTED.pattern}|{'|'.join(sorted(_COUNT_FIELDS))})"
_TOTAL_HELP = ("请一次合计所有原件中的一个计数字段，例如：这三份附件的「设备数量」合计是多少？"
               "不筛选、不推算金额或其他条件。")
_TOTAL_QUESTIONS = (
    (re.compile(rf"(?:请问[，, ]*)?{_ZH_FILES}(?:[里中]的?|的)[，, ]*(?P<field>{_COUNT_FIELD})"
                r" *(?:合计|加起来|一共|总共)(?:是多少|有多少|多少)?"), _MATCH_ZH_END),
    (re.compile(rf"(?:请)?(?:把|将){_ZH_FILES}(?:里|中)?的 *(?P<field>{_COUNT_FIELD})"
                r" *(?:加起来|加在一起|相加|加一下)"), _MATCH_ZH_END),
    (re.compile(rf"what is (?:the )?total(?: for)? (?P<field>{_NAT_QUOTED.pattern})"
                rf" across {_EN_FILES}", re.I | re.ASCII), _EN_END),
    (re.compile(rf"(?:please )?sum (?P<field>{_NAT_QUOTED.pattern}) across {_EN_FILES}",
                re.I | re.ASCII), re.compile(r"[.]?")),
)
_COUNT = re.compile(rf"(?P<count>{_INTEGER})(?: *(?P<unit>台|件|人|个|份))?")


def _count_unit_conflict(field, unit):
    folded = field.casefold()
    allowed = _CARDINAL_UNITS.get(folded)
    if allowed is not None and unit not in allowed:
        label = "人数" if folded == "headcount" else field
        return f"原文单位「{unit}」与字段含义不符，不能作为{label}合计。"
    return None


class CountTotal(EvidencePacket):
    """No cost/percentage/unit conversion, no partial subtotal or silent deduplication."""

    @classmethod
    def parse(cls, text):
        for head, end in _TOTAL_QUESTIONS:
            if matched := head.match(text):
                if not end.fullmatch(text, matched.end()):
                    raise ValueError(_TOTAL_HELP)
                try:
                    label = _natural_label(matched["field"], _COUNT_FIELDS)
                    if label.casefold() not in _COUNT_FIELDS:
                        raise ValueError()
                    return cls(label, _source_count(matched["count"]))
                except ValueError:
                    raise ValueError(_TOTAL_HELP) from None
        return None

    def report(self, *, expected):
        try:
            rows = self.rows(expected=expected)
        except ValueError as exc:
            return f"未合计：{exc} 未调用模型。"
        if expected < 2:
            return "未合计：至少需要两份不同的原件。未调用模型。"

        values, problems, seen = [], [], {}
        for row, (_, raw, _) in zip(rows, self.admitted):
            # Index exact bytes (not filenames). Two distinct files might still
            # cover the same people/items: never claim real-world uniqueness.
            first = seen.setdefault(raw, row.attachment)
            if first != row.attachment:
                problems.append(f"附件 {first} 和附件 {row.attachment} 原件内容完全相同，"
                                f"请核对是否重复提交。\nSHA-256：{row.sha256}")
            if row.witness is None:
                problems.append(row.render(self.field))
            elif row.occurrences != 1:
                problems.append(f"{row.witness.reference()} · 同一字段出现 {row.occurrences} 次，"
                                f"不能确定应计几次。\nSHA-256：{row.sha256}")
            elif not (value := _COUNT.fullmatch(row.witness.value)):
                problems.append(f"{row.witness.reference()} · 不是支持的非负整数计数。\nSHA-256：{row.sha256}")
            else:
                if conflict := _count_unit_conflict(self.field, value["unit"]):
                    problems.append(f"{row.witness.reference()} · {conflict}\nSHA-256：{row.sha256}")
                values.append((row, int(value["count"].replace(",", "")), value["unit"]))
        if len({unit for _, _, unit in values}) > 1:
            problems.append("单位不一致，不自动换算或补全：" +
                            "；".join(f"附件 {r.attachment}（{unit or '未标注'}）" for r, _, unit in values))
        if problems:
            return "\n\n".join(["未合计：请先核对以下原件，不给出部分合计。", *problems, "未调用模型。"])
        unit = values[0][2]
        amount = f"{sum(n for _, n, _ in values):,}" + (f" {unit}" if unit else "（原文均未标单位）")
        return "\n\n".join([f"「{self.field}」合计：{amount}。已核对 {expected} 份附件，每份计一次。",
                             "只合计原文数字，不判断不同文件是否涵盖同一批对象。未调用模型。",
                             *(row.render(self.field) for row, _, _ in values)])


class NumericComparison(EvidencePacket):
    @classmethod
    def parse(cls, instruction):
        if type(instruction) is not str:
            return None
        text = instruction.strip(" \t\r\n\u3000")
        if len(text) > 256 or _unsafe(text):
            return None
        if match := _CARDINAL_QUESTION.fullmatch(text):
            return cls(match["plain"] or match["quoted"], _source_count(match["count"]),
                       match["edge"] == "最多")
        if match := _PRICE_QUESTION.fullmatch(text):
            return cls(match["plain"] or match["quoted"], _source_count(match["count"]),
                       match["edge"] == "最贵", explicit_price=True)
        if match := _DURATION_QUESTION.fullmatch(text):
            return cls(match["plain"] or match["quoted"], _source_count(match["count"]),
                       match["edge"] == "最长")
        total = CountTotal.parse(text)
        if total is not None:
            return total
        for pattern in _ORDER_QUERIES:
            if matched := pattern.fullmatch(text):
                return cls(_natural_label(matched["field"], frozenset()),
                           _source_count(matched["count"]),
                           matched["edge"].casefold() in ("从高到低", "降序", "highest to lowest"))
        for head, end in ((_ZH, _MATCH_ZH_END), (_EN, _EN_END)):
            matched = head.match(text)
            if not matched:
                continue
            if not end.fullmatch(text, matched.end()):
                raise ValueError(_HELP)
            try:
                field = _natural_label(matched["field"], _PLAIN)
                count = _source_count(matched["count"])
                return cls(field, count, matched["edge"].casefold() in ("最高", "highest"))
            except ValueError:
                raise ValueError(_HELP) from None
        return None

    def __init__(self, field, source_count, highest, *, explicit_price=False):
        super().__init__(field, source_count)
        folded = field.casefold()
        if (folded in _RESERVED or "版本" in field or "日期" in field
                or re.search(r"\b(?:versions?|revisions?|dates?)\b", folded)):
            raise ValueError(_HELP)
        self.highest = highest
        # Sorting or asking for a numeric extreme must not turn a delivery
        # duration into a generic number (e.g. accept kg, reject workdays).
        self.duration = field in _DURATION_FIELDS
        self.explicit_price = explicit_price

    def dimension_problem(self, number, units):
        # Validate the explicit currency, without discarding the denominator
        # from the comparison key used across files.
        if self.field in _PER_ITEM_FIELDS and units[0] is None and units[1] in _PER_ITEM_CODES:
            units = (None, _PER_ITEM_CODES[units[1]])
        if problem := _rank_dimension_problem(self.field, number, units):
            return problem
        if self.explicit_price and not _PRICE_CURRENCIES.intersection(units):
            return "比价需要原件标明明确币种；不根据符号、文件名或未标注的数字猜测。"
        return None

    def quantity(self, value):
        if not self.duration:
            if self.field in _PER_ITEM_FIELDS and "/" in value:
                amount, _, basis = value.rpartition("/")
                parsed = _quantity(amount)
                if parsed is None or basis not in _PER_ITEM_BASES:
                    return None
                number, units = parsed
                _, code = _unit_key(units)
                if code not in _ISO_CODES:
                    return None
                return number, (None, f"{code}/{basis}")
            return _quantity(value)
        # Never infer a missing unit or convert business days to calendar days.
        # 个 is a classifier, not a change of unit; the original is retained.
        if match := _DURATION_VALUE.fullmatch(value):
            return Decimal(match["number"].replace(",", "")), (None, match["unit"])
        return None

    def invalid_quantity(self):
        if self.duration:
            return "时长须有单一非负数值和明确时间单位；不采用约数、区间或日期。"
        return "数值或单位格式不支持。"

    def order_label(self):
        if self.duration:
            return "从长到短" if self.highest else "从短到长"
        return "从高到低" if self.highest else "从低到高"

    def edge_label(self):
        if self.duration:
            return "最长" if self.highest else "最短"
        return "最高" if self.highest else "最低"

    def report(self, *, expected):
        try:
            rows = self.rows(expected=expected)
        except ValueError as exc:
            return f"未比较数值：{exc} 未调用模型。"
        if expected < 2:
            return "未比较数值：至少需要两份附件。未调用模型。"
        records, problems = [], []
        for row in rows:
            hit = row.witness
            if hit is None:
                problems.append(row.render(self.field))
                continue
            parsed = self.quantity(hit.value)
            if parsed is None:
                why = self.invalid_quantity().rstrip("。")
                problems.append(f"{why} · {hit.reference()}\nSHA-256：{hit.digest}")
                continue
            number, units = parsed
            if reason := self.dimension_problem(number, units):
                problems.append(f"{hit.reference()}：{reason}\nSHA-256：{row.sha256}")
            records.append((row, number, units))

        if len({_unit_key(units) for _, _, units in records}) > 1:
            for row, _, units in records:
                prefix, suffix = units
                label = f"单位前缀 {prefix}" if prefix else f"单位后缀 {suffix}" if suffix else "未标注单位"
                problems.append(f"单位不一致 · {label} · {row.witness.reference()}\nSHA-256：{row.sha256}")
        rules = _DURATION_RULE if self.duration else _RULES
        if problems:
            return "\n\n".join(["未比较数值：部分原件不满足条件，不对部分附件排名。", *problems, rules])

        # Compare Decimal values exactly. Stable ties keep the original
        # manifest order and never manufacture a single best document.
        records.sort(key=lambda record: record[1], reverse=self.highest)
        top = records[0][1]
        winners = [row for row, number, _ in records if number == top]
        best = "、".join(f"附件 {r.attachment}" for r in winners)
        edge = self.edge_label()
        noun = "时长" if self.duration else "数值"
        tie = "（并列）" if len(winners) > 1 else ""
        summary = f"「{self.field}」{edge}{noun}{tie}：{best} · {winners[0].witness.value}（首份原文写法）"
        order = self.order_label()
        scope = "（全部原文均未标注单位）" if records[0][2] == (None, None) else ""
        summary += f"\n已核对 {expected} 份附件，按{order}列出原文。{scope}"
        return "\n\n".join([summary, rules, *(row.render(self.field) for row, _, _ in records)])

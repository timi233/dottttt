"""Compare exact numbers written by the originals, never a quote's merits."""
from decimal import Decimal
import re

from attachment_chronology import _LABELS, _ZH_FILES, _EN_FILES
from attachment_evidence_packet import EvidencePacket, _EN_END, _MATCH_ZH_END
from literal_fields import _NAT_QUOTED, _natural_label, _source_count, _unsafe


_PLAIN = frozenset(("报价", "总价", "单价", "总额", "金额", "数量", "设备数量", "库存", "库存量", "人数"))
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
_HELP = ("请找原文字段的最高或最低数值，例如：哪份附件的「报价」最低？"
         "一次只比一个字段，不筛版本、范围或其他条件。")
_RULES = ("仅对照平铺 TXT、LOG 或 MD 中逐行书写的“字段：值”，区分字段名大小写。"
          "只接受十进制数值，比较时忽略合法的千位逗号；单位须完全相同或全部未标注。"
          "不推断或换算单位、币种、税费和口径，不判断哪份有效或更值得选。未调用模型。")
_INTEGER = r"(?:0|[1-9][0-9]{0,14}|[1-9][0-9]{0,2}(?:,[0-9]{3}){1,4})"
_NUMBER = re.compile(
    rf"(?P<prefix>[¥￥€$])? *(?P<number>[+-]?{_INTEGER}(?:\.[0-9]{{1,8}})?)"
    r"(?: *(?P<suffix>万元|元|人|台|件|个|份|CNY|RMB|USD|EUR|GBP|kg|g|mm|cm|m|%|％))?",
)


def _quantity(value):
    matched = _NUMBER.fullmatch(value)
    if not matched or (matched["prefix"] and matched["suffix"]):
        return None
    units = matched["prefix"], matched["suffix"]
    return Decimal(matched["number"].replace(",", "")), units


class NumericComparison(EvidencePacket):
    @classmethod
    def parse(cls, instruction):
        if type(instruction) is not str:
            return None
        text = instruction.strip(" \t\r\n\u3000")
        if len(text) > 256 or _unsafe(text):
            return None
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

    def __init__(self, field, source_count, highest):
        super().__init__(field, source_count)
        folded = field.casefold()
        if (folded in _RESERVED or "版本" in field or "日期" in field
                or re.search(r"\b(?:versions?|revisions?|dates?)\b", folded)):
            raise ValueError(_HELP)
        self.highest = highest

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
            parsed = _quantity(hit.value)
            if parsed is None:
                problems.append(f"数值或单位格式不支持 · {hit.reference()}\nSHA-256：{hit.digest}")
                continue
            number, units = parsed
            records.append((row, number, units))

        if len({units for _, _, units in records}) > 1:
            for row, _, units in records:
                prefix, suffix = units
                label = f"单位前缀 {prefix}" if prefix else f"单位后缀 {suffix}" if suffix else "未标注单位"
                problems.append(f"单位不一致 · {label} · {row.witness.reference()}\nSHA-256：{row.sha256}")
        if problems:
            return "\n\n".join(["未比较数值：部分原件不满足条件，不对部分附件排名。", *problems, _RULES])

        # Compare Decimal values exactly. Stable ties keep the original
        # manifest order and never manufacture a single best document.
        records.sort(key=lambda record: record[1], reverse=self.highest)
        top = records[0][1]
        winners = [row for row, number, _ in records if number == top]
        best = "、".join(f"附件 {r.attachment}" for r in winners)
        edge = "最高" if self.highest else "最低"
        tie = "（并列）" if len(winners) > 1 else ""
        summary = f"「{self.field}」{edge}数值{tie}：{best} · {winners[0].witness.value}（首份原文写法）"
        order = "从高到低" if self.highest else "从低到高"
        scope = "（全部原文均未标注单位）" if records[0][2] == (None, None) else ""
        summary += f"\n已核对 {expected} 份附件，按{order}列出原文。{scope}"
        return "\n\n".join([summary, _RULES, *(row.render(self.field) for row, _, _ in records)])

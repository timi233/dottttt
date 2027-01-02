"""One explicit desktop-only request for two independent, verified reports."""
from dataclasses import dataclass
from hashlib import sha256
import re

from attachment_evidence_packet import EvidencePacket
from literal_fields import _NAT_QUOTED
from paired_docx import WORD_PAIR_MAX_BYTES, WordSection, _render_literal_review_pair

WORD_PAIR_EXAMPLE = "生成两份 Word：核对「负责人」"
# Match the explicit two-document request, optionally phrased politely.
# Do not search within prose or normalize the sealed instruction or field.
_POLITE = r"(?:请帮我|帮我|请)?"
_GENERATE = r"生成[ \u3000]*[两2２][ \u3000]*份[ \u3000]*(?ai:word)"
_DOC = r"(?:[ \u3000]*(?:文档|文件))?"
_PREFIX = re.compile(_POLITE + _GENERATE)
# “字段” is an optional noun outside the quoted key, never part of a
# substitution. Accept the noun on either side of the quotes, not both.
_CHECK_FIELD = (rf"核对[ \u3000]*(?:(?P<prefix>字段)[ \u3000]*)?(?P<key>{_NAT_QUOTED.pattern})"
                r"(?:[ \u3000]*(?P<suffix>字段))?")
# An imperative can separate its document and field clauses with either
# a colon or comma. Vary only the surrounding horizontal typography.
_COMMAND = re.compile(_PREFIX.pattern + _DOC + r"[ \u3000]*[：:,，][ \u3000]*" + _CHECK_FIELD + r"[。]?")
# Swapping the two explicit clauses does not change the requested deliverable.
# Require a comma or an explicit conjunction. Spoken requests often omit
# punctuation; never infer a second action from two adjacent fragments.
_FIELD_JOIN = r"[ \u3000]*(?:[,，][ \u3000]*并?|并)[ \u3000]*"
_FIELD_FIRST = re.compile(_POLITE + _CHECK_FIELD + _FIELD_JOIN + _GENERATE)
# The paired “先…再…” or “先…然后…” states the same two steps. Do not
# accept a conditional or a second unspecified action between them.
_FIRST_THEN = re.compile(_POLITE + "先" + _CHECK_FIELD + r"[ \u3000]*[,，]?[ \u3000]*(?:再|然后)[ \u3000]*" + _GENERATE)
_FIELD_FIRST_END = re.compile(_DOC + r"[。]?")
WORD_PAIR_TITLES = ("原文核对报告", "待复核清单")
_INCOMPLETE = {
    "blank": "第 {line} 行的字段值为空",
    "placeholder": "第 {line} 行仍是占位内容，未作为实值",
    "sheet_error": "第 {line} 行是电子表格错误标记，未作为实值；若来自表格导出，请核对源表再导出",
    "oversize": "第 {line} 行超过单行核对上限，未截取作答",
}
_ACTION = {
    "missing": "请补齐原件中的字段。",
    "incomplete": "请回到原件核对。",
    "conflict": "请复核原件内冲突；本次未代选。",
    "empty_source": "请补交有正文的原件。",
    "unsupported": "请提供普通正文 UTF-8 TXT、LOG 或 MD，再核对。",
}


def _public_pair_code(task_id):
    if type(task_id) is not str or not re.fullmatch(r"[0-9a-f]{32}", task_id):
        raise ValueError("invalid task id")
    digest = sha256(b"workbench-word-pair:v1:" + task_id.encode("ascii")).hexdigest()
    return " ".join(digest[i:i + 8] for i in range(0, len(digest), 8))


def word_pair_save_name(task_id, slot):
    """Local chooser suggestion only, not a path or a download credential."""
    if type(slot) is not int or slot not in (1, 2):
        raise ValueError("invalid document slot")
    # Use two groups already printed in the documents to match a detached
    # pair; never use a source name, user text, thread ID, or raw task ID.
    # A collision or repeat must still go through the no-replacement writer.
    short_code = "-".join(_public_pair_code(task_id).split()[:2])
    return f"{WORD_PAIR_TITLES[slot - 1]}-{short_code}.docx"


@dataclass(frozen=True)
class RecordedWordPair:
    # The writer rechecks that the original thread + sealed request still own
    # this task before the terminal transaction; this is not a public grant.
    source: tuple
    files: tuple


class WordPairRequest(EvidencePacket):
    @classmethod
    def parse(cls, instruction, expected=None):
        text = instruction.strip()
        field_first = _FIELD_FIRST.match(text) or _FIRST_THEN.match(text)
        if not field_first and not _PREFIX.match(text):
            return None
        if expected is not None and (type(expected) is not int or not 2 <= expected <= 8):
            raise ValueError("请添加 2–8 份文本附件，再核对原文字段。")
        guide = f"请用一对匹配的引号指定一个完整原文字段，例如：{WORD_PAIR_EXAMPLE}。"
        if field_first:
            match = field_first if _FIELD_FIRST_END.fullmatch(text, field_first.end()) else None
        else:
            match = _COMMAND.fullmatch(text)
        if match is None or (match["prefix"] and match["suffix"]) or not 1 <= len(match["key"]) - 2 <= 48:
            raise ValueError(guide)
        try:
            # Strip only the delimiters; never trim or normalize the key.
            return cls(match["key"][1:-1], expected)
        except ValueError:
            raise ValueError(guide) from None

    def outputs(self, task_id, *, expected):
        rows = self.rows(expected=expected)
        # A detached all-clear checklist otherwise looks identical across tasks.
        # This public comparison label is not a task handle or a source proof.
        pair_code = _public_pair_code(task_id)
        identity = f"原件 {len(rows)} 份；文档配对码：{pair_code}"
        report = [f"逐份核对字段「{self.field}」。仅报告原文，不推断事实。{identity}"]
        followup = [f"以下仅列「{self.field}」待人工复核的项，不是新建待办。{identity}"]
        keep_with_next = []
        followup_keep = []
        for row in rows:
            # Structured witnesses, not a split or duplicate of rendered chat prose.
            # Unexpected characters fail closed in the bounded Word renderer.
            # The finding and its separate digest are one visual record, even at a page boundary.
            keep_with_next.append(len(report))
            label = f"附件 {row.attachment} · {row.filename or '文件名未显示'}"
            if row.witness is None:
                action = _ACTION[row.reason]
                report.append(f"{label}：无法确认可引用的值。")
                # This checklist can be downloaded and used independently of
                # the report. Bind each action to the original bytes, not just
                # a filename or its position in a list the reader may not have.
                where = []
                if row.conflict_lines:
                    a, b = row.conflict_lines
                    where.append(f"冲突位于第 {a} 行和第 {b} 行")
                if row.incomplete_line:
                    where.append(_INCOMPLETE[row.incomplete_kind].format(line=row.incomplete_line))
                locator = ("（" + "；".join(where) + "）") if where else ""
                followup_keep.append(len(followup))
                followup.append(f"{label}：{action}{locator}")
                followup.append(f"原件 SHA-256：{row.sha256}")
            else:
                hit = row.witness
                value = hit.value
                value_label = "原文字段值"
                if "\t" in value:
                    # Strict text witnesses exclude '|'. Use that otherwise impossible
                    # ASCII marker so adjacent tabs remain countable without expanding a
                    # near-limit field, and never feed control bytes to the Word renderer.
                    if "|" in value:
                        raise ValueError("ambiguous tab notation")
                    value = value.replace("\t", "|")
                    value_label += "（| 表示原文中的一个制表符 U+0009）"
                location = f"第 {hit.line} 行"
                if row.occurrences > 1:
                    location = f"共 {row.occurrences} 处同值，首处{location}"
                report.append(f"{label} · {location} · {value_label}：{value}")
            report.append(f"原件 SHA-256：{row.sha256}")
        if len(followup) == 1:
            followup.append("本次没有发现需复核的项；这不代表已核实原文所述事实。")
        sections = (WordSection(task_id, WORD_PAIR_TITLES[0], tuple(report), tuple(keep_with_next)),
                    WordSection(task_id, WORD_PAIR_TITLES[1], tuple(followup), tuple(followup_keep)))
        return _render_literal_review_pair(task_id, sections), sum(row.witness is None for row in rows)

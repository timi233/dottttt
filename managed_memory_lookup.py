"""Exact current reads for the explicit owner-managed memory lookup, not chat.

Only authored single-line notes in the form `记忆[标签]：原值` (or `:`)
participate. `absent` means no matching explicit tag, not that a similar or
untagged note does not exist. Values are inert text, never a prompt or action.
"""
import unicodedata

from assistant_store import AssistantStore


MAX_MANAGED_SCAN = 512
MAX_LABEL_CHARS = 48
MAX_VALUE_CHARS = 2048


def _validate_label(label):
    if (type(label) is not str or not 1 <= len(label) <= MAX_LABEL_CHARS
            or not label[0].isalnum() or not label[-1].isalnum()
            or unicodedata.normalize("NFC", label) != label
            or any(not (char.isalnum() or char in " _-") for char in label)):
        raise ValueError("请输入完整的记忆标签（最多 48 字，可用字母、数字、空格、下划线或短横线）。")
    return label


def lookup_managed_memory(store, label):
    """Read a bounded snapshot from the same owner store; never infer a value."""
    if type(store) is not AssistantStore:
        raise ValueError("只能查看当前本机工作区的记忆。")
    label = _validate_label(label)
    prefix = f"记忆[{label}]"
    base = {"label": label}
    with store._tx():
        db = store._db
        # If a bounded scan cannot answer reliably, do not report absence or
        # select a value from a truncated list. No unrelated note contents
        # cross into this helper, and both reads share the same transaction.
        if db.execute("SELECT 1 FROM assistant_memory LIMIT 1 OFFSET ?", (MAX_MANAGED_SCAN,)).fetchone():
            return {**base, "state": "unchecked", "reason": "memory_limit"}
        rows = db.execute("""SELECT CASE WHEN length(CAST(text AS BLOB)) <= ? THEN text END AS text
            FROM assistant_memory WHERE substr(text, 1, ?) = ? COLLATE BINARY LIMIT 2""",
            (4 * (len(prefix) + 1 + MAX_VALUE_CHARS), len(prefix), prefix)).fetchall()
    if not rows:
        return {**base, "state": "absent"}
    if len(rows) != 1:
        return {**base, "state": "ambiguous"}
    note = rows[0]["text"]
    sep = note[len(prefix):len(prefix) + 1] if type(note) is str else ""
    value = note[len(prefix) + 1:] if sep in (":", "：") else ""
    if (not 1 <= len(value) <= MAX_VALUE_CHARS or not value.strip() or not value.isprintable()):
        return {**base, "state": "unchecked", "reason": "invalid_tagged_note"}
    return {**base, "state": "known", "value": value}

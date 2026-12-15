"""Render one immutable local Workbench result as a portable UTF-8 artifact."""
from pathlib import PureWindowsPath
import re

from literal_fields import FIELD_LABEL
from openqa_publication import (ATTACHMENT_WITHHELD_LABEL, ATTACHMENT_WITHHELD_MODE,
                                ATTACHMENT_WITHHELD_NOTE, project_attachment_result)


_SHA256 = re.compile(r"[a-f0-9]{64}\Z")
_MODE = {"offline": "离线核对（未调用模型）", "local-model": "本机模型结果", "literal-fields": FIELD_LABEL,
         ATTACHMENT_WITHHELD_MODE: ATTACHMENT_WITHHELD_LABEL}
MODEL_ATTACHMENT_LABEL = "本机模型生成 · 事实和引用未核验"
MODEL_ATTACHMENT_NOTE = "这是一份模型草稿。附件清单只说明使用了哪些文件，不代表草稿中的说法有原文支持。"
OFFLINE_ATTACHMENT_LABEL = "离线核对与原文节选 · 未调用模型"
SOURCE_RECORD_TITLE = "原始附件（留存 SHA-256）"
SOURCE_RECORD_NOTE = "任务处理时按附件字节核对 SHA-256。此处展示留存值，未重新校验文件。"


class InvalidExport(ValueError):
    """The saved result and its exact source manifest cannot be exported."""


def _fenced(text):
    """Preserve verbatim content without allowing active Markdown or HTML."""
    choices = []
    for character in ("`", "~"):
        longest = max((len(run[0]) for run in re.finditer(re.escape(character) + "+", text)), default=0)
        choices.append((max(3, longest + 1), character))
    size, character = min(choices)
    fence = character * size
    return fence + "text\n" + text + "\n" + fence


def _basename(name):
    return (isinstance(name, str) and 0 < len(name) <= 255 and bool(name.strip()) and
            name not in {".", ".."} and "/" not in name and "\\" not in name and
            not PureWindowsPath(name).drive and all(ord(c) >= 32 and ord(c) != 127 for c in name))


def render_markdown(result, sources):
    """Return result + provenance only; no paths, event IDs, or app bookkeeping."""
    if not isinstance(result, dict):
        raise InvalidExport()
    try:
        result = project_attachment_result(result)
    except ValueError:
        raise InvalidExport() from None
    mode, text, manifest = result.get("mode"), result.get("text"), result.get("files")
    if (not isinstance(mode, str) or mode not in _MODE or not isinstance(text, str) or
            not text.strip() or not isinstance(manifest, list) or len(manifest) != len(sources)):
        raise InvalidExport()
    if mode in ("literal-fields", ATTACHMENT_WITHHELD_MODE) and not sources:
        raise InvalidExport()
    lines = ["原始文件名\t字节数\tSHA-256"]
    for saved, source in zip(manifest, sources):
        name, digest, size = source["filename"], source["sha256"], source["size"]
        if (not _basename(name) or not isinstance(digest, str) or not _SHA256.fullmatch(digest) or
                type(size) is not int or size < 0 or not isinstance(saved, dict) or
                (saved.get("filename"), saved.get("sha256")) != (name, digest)):
            raise InvalidExport()
        lines.append(f"{name}\t{size}\t{digest}")
    if sources:
        label = OFFLINE_ATTACHMENT_LABEL if mode == "offline" else _MODE[mode]
        provenance = f"## {SOURCE_RECORD_TITLE}\n\n{SOURCE_RECORD_NOTE}\n\n" + _fenced("\n".join(lines))
    else:
        label = _MODE[mode]
        provenance = "## 原始附件与校验值\n\n无附件：这是一项纯文本任务。"
    withheld = mode == ATTACHMENT_WITHHELD_MODE
    note = f"{ATTACHMENT_WITHHELD_NOTE}\n\n" if withheld else ""
    heading = "处理说明" if withheld else "已保存的结果"
    return (
        "# 任务处理结果\n\n"
        f"处理方式：{label}\n\n{note}"
        f"## {heading}\n\n"
        f"{_fenced(text)}\n\n"
        f"{provenance}\n"
    ).encode("utf-8")

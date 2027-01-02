"""Dottttt local personal assistant: native Tk shell, no external services."""
import argparse
import base64
import http.client
import json
import os
import queue
import re
import stat
import subprocess
import sys
import tempfile
import threading
import unicodedata
import webbrowser
from collections import Counter
from dataclasses import dataclass
from hashlib import sha256
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Lock
from urllib.parse import quote
from uuid import uuid4
from assistant_store import OFFLINE, MEMORY_CHANGED, MEMORY_SERVICE_CHANGED, PROPOSAL_ID, memory_create_id, memory_match
from approved_action import (KIND as _MARKDOWN_KIND, _binding as _markdown_binding,
                             _receipt_state as _markdown_receipt_state, _text as _markdown_text, markdown_title)
from desktop import (EXTENSIONS, LIMIT, ClientError, LocalAPI, _WordTableCitation, _word_table_citations, _word_table_source_text,
                     incomplete_field_listing_label, _positive_mixed_rank_report)
from docx_evidence import read_docx
from inbox import _filename
from literal_fields import _unsafe
from record_word_pair import WORD_PAIR_MAX_BYTES, WORD_PAIR_TITLES, word_pair_save_name

BASE = "/api/assistant"
TEXT_SEND_PENDING = "正在等待本机助手回复，可切换标签查看其他内容…"
TURN_LABELS = {"pending": "消息已保存，尚未开始回复。", "running": "本机正在生成回复。",
               "failed": "消息已保存，但没有生成回复。", "unknown": "没有收到可确认的回复。",
               "expired": "已过恢复期限。", "superseded": "之后已有新消息，不会补插旧回复。"}


ATTACHMENT_LIMIT = 8
ATTACHMENT_DRAFT_LIMIT = 8
_ATTACH_EXTENSIONS = (*EXTENSIONS, ".xlsx", ".docx")
_TASK_ID = re.compile(r"[a-f0-9]{32}")
_ATTACH_STATES = {"collecting": "收件中", "queued": "等待处理", "running": "处理中",
                  "complete": "已有结果", "failed": "处理未完成"}


@dataclass(frozen=True, repr=False)
class ChatAttachment:
    source_key: str
    filename: str
    data: bytes
    sha256: str
    field_table: bool = False  # local-only selection capability, not a transport flag
    relation_table: bool = False  # named Word table usable only for explicit relation comparison

    @property
    def manifest(self):
        return {"filename": self.filename, "sha256": self.sha256}


@dataclass(frozen=True, repr=False)
class ChatAttachmentBatch:
    thread_id: str
    instruction: str
    request_id: str
    files: tuple[ChatAttachment, ...]
    # Durable task registration is owned by the local service. Unsent bytes
    # and unresolved retry context are deliberately only in this window.


@dataclass(frozen=True, repr=False)
class _ChatUploadProgress:
    thread: str
    request_id: str
    attempt_id: str
    epoch: str | None
    task_id: str
    received: int
    expected: int


@dataclass(frozen=True, repr=False)
class ChatAttachmentResume:
    thread_id: str
    task_id: str
    request_id: str
    instruction: str
    files: tuple[tuple[str, str], ...]
    received: int

    @property
    def missing(self):
        return self.files[self.received:]

    @property
    def manifest(self):
        return [{"filename": name, "sha256": digest} for name, digest in self.files]


def chat_attachment_resumes(api, thread_id):
    """Read bounded immutable original manifests, never paths or source bytes."""
    doc = api.request(thread_path(thread_id) + "/attachment-batches")
    rows = doc.get("batches")
    issue = "未能核对待续传任务的原件清单。"
    if type(rows) is not list or len(rows) > ATTACHMENT_LIMIT:
        raise ClientError(issue)
    out, task_ids, request_ids = [], set(), set()
    for row in rows:
        if (type(row) is not dict or set(row) != {"request_id", "task_id", "instruction", "files", "received"}):
            raise ClientError(issue)
        request_id, task_id, instruction, files, received = (
            row[k] for k in ("request_id", "task_id", "instruction", "files", "received")
        )
        if (type(request_id) is not str or not _TASK_ID.fullmatch(request_id) or request_id in request_ids
                or type(task_id) is not str or not _TASK_ID.fullmatch(task_id) or task_id in task_ids
                or type(instruction) is not str or not instruction.strip() or len(instruction) > 8192
                or type(files) is not list or not 1 <= len(files) <= ATTACHMENT_LIMIT
                or type(received) is not int or not 0 <= received < len(files)):
            raise ClientError(issue)
        manifest = []
        for file in files:
            if type(file) is not dict or file.keys() != {"filename", "sha256"}:
                raise ClientError(issue)
            name, digest = file["filename"], file["sha256"]
            try:
                _filename(name)
                if (_unsafe(name) or Path(name).suffix.lower() not in _ATTACH_EXTENSIONS
                        or type(digest) is not str or not re.fullmatch(r"[a-f0-9]{64}", digest)):
                    raise ValueError()
            except ValueError:
                raise ClientError(issue) from None
            manifest.append((name, digest))
        out.append(ChatAttachmentResume(thread_id, task_id, request_id, instruction, tuple(manifest), received))
        task_ids.add(task_id)
        request_ids.add(request_id)
    return tuple(out)


def verified_missing_prefix(candidate, before, selected):
    picked = tuple((item.filename, item.sha256) for item in before + selected)
    if not selected or len(picked) > len(candidate.missing):
        raise ClientError("所选文件的名称、顺序或内容与原件不符。没有上传文件。")
    for offset, (chosen, expected) in enumerate(zip(picked, candidate.missing)):
        if chosen == expected:
            continue
        slot = candidate.received + offset + 1
        # The recorded name + digest can identify a manifest slot but not a
        # local path. Never guess among byte-identical repeated originals.
        matches = [i for i, original in enumerate(candidate.files, 1) if original == chosen]
        cue = ""
        if len(matches) == 1:
            i = matches[0]
            which = "已收到的" if i <= candidate.received else ""
            cue = f"所选文件与{which}第 {i} 份相符。"
        raise ClientError(f"第 {slot} 份原件不符。{cue}请从第 {candidate.received + 1} 份重新选择；没有上传文件。")
    return before + selected


def resume_chat_attachments(api, candidate, selected):
    if not selected or verified_missing_prefix(candidate, (), selected) != selected or len(selected) != len(candidate.missing):
        raise ClientError("缺少已核对的待续传原件。没有上传文件。")
    if candidate not in chat_attachment_resumes(api, candidate.thread_id):
        raise ClientError("原任务收件进度已变化。没有上传文件，请重新核对缺少的原件。")
    return _upload_chat_attachments(api, candidate.task_id, candidate.instruction, candidate.request_id,
                                    candidate.manifest, selected, thread_id=candidate.thread_id, first=candidate.received)



class _ChatFileReadError(ClientError):
    """A specific local picker item, not a durable manifest slot or a stored path."""
    def __init__(self, position, message):
        super().__init__(message)
        self.position = position


def read_chat_attachments(paths, existing, *, field_tables=False):
    """Snapshot only explicitly selected regular files, never send a path."""
    new = []
    seen = {item.source_key for item in existing}
    for position, path in enumerate(paths, 1):
        p = Path(path)
        source_key = os.path.normcase(os.path.abspath(p))
        if source_key in seen:
            continue
        if len(existing) + len(new) >= ATTACHMENT_LIMIT:
            raise ClientError(f"一条附件任务最多 {ATTACHMENT_LIMIT} 份文件；未加入这次选择。")
        name, suffix = p.name, p.suffix.lower()
        try:
            _filename(name)
            if _unsafe(name) or suffix not in _ATTACH_EXTENSIONS:
                raise ValueError()
        except ValueError:
            raise _ChatFileReadError(position, "请选择文件名有效的 UTF-8 文本、XLSX 或普通正文 DOCX；未加入这次选择。") from None
        try:
            if p.is_symlink():
                raise OSError()
            flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
            flags |= getattr(os, "O_NOFOLLOW", 0)
            with os.fdopen(os.open(p, flags), "rb") as handle:
                info = os.fstat(handle.fileno())
                if not stat.S_ISREG(info.st_mode):
                    raise OSError()
                if info.st_size > LIMIT:
                    raise _ChatFileReadError(position, f"「{name}」超过 256 KiB；未加入这次选择。")
                raw = handle.read(LIMIT + 1)
                latest = os.fstat(handle.fileno())
                if (latest.st_size, latest.st_mtime_ns) != (info.st_size, info.st_mtime_ns):
                    raise OSError()
        except OSError:
            raise _ChatFileReadError(position, f"无法完整读取「{name}」，请选择未在修改的普通文件；未加入这次选择。") from None
        if len(raw) > LIMIT:
            raise _ChatFileReadError(position, f"「{name}」超过 256 KiB；未加入这次选择。")
        field_table = relation_table = False
        try:
            if suffix == ".xlsx":
                from xlsx_intake import read_workbook
                read_workbook(raw)
            elif suffix == ".docx":
                from docx_evidence import DocxLimitError, read_docx
                try:
                    read_docx(raw)
                except DocxLimitError as exc:
                    raise _ChatFileReadError(position, f"「{name}」超出 Word 正文核对范围：{exc}未加入这次选择。") from None
                except ValueError:
                    if field_tables is not True:
                        raise _ChatFileReadError(position, f"「{name}」不是当前客户端支持的普通 Word 正文，未加入这次选择。") from None
                    from attachment_typed_field import is_field_table
                    if not is_field_table(name,raw):
                        from attachment_row_witness import is_relation_word_table
                        if not is_relation_word_table(name, raw):
                            raise _ChatFileReadError(position, f"无法核对「{name}」的 Word 内容。仅支持普通正文或严格两列原文表；"
                                              "不支持修订、隐藏文本和外链，未加入这次选择。") from None
                        relation_table = True
                    field_table = True
            else:
                text = raw.decode("utf-8-sig")
                if any(ord(c) < 32 and c not in "\r\n\t" for c in text):
                    raise ValueError()
        except ValueError:
            raise _ChatFileReadError(position, f"无法核对「{name}」的文本或 XLSX 内容；未加入这次选择。") from None
        new.append(ChatAttachment(source_key, name, raw, sha256(raw).hexdigest(), field_table, relation_table))
        seen.add(source_key)
    return tuple(new)


def _comparison_names(names):
    from attachment_row_witness import row_comparison_batch
    return row_comparison_batch(names)


def _text_filter_example(items):
    # Extension-only hint, not a claim about contents or verifiability.
    return (2 <= len(items) <= ATTACHMENT_LIMIT and
            all(Path(item.filename).suffix.lower() in {".txt", ".md", ".log"} for item in items))


def _comparison_draft(items):
    return (_comparison_names(tuple(item.filename for item in items))
            and all(Path(item.filename).suffix.lower() != ".docx" or item.field_table for item in items))


def _relation_word_intent_matches(instruction, names):
    from attachment_row_witness import RowComparisonPlan
    plan = RowComparisonPlan.parse(instruction)
    return plan is not None and plan.expected_count == len(names) and _comparison_names(names)


def submit_chat_attachments(api, batch, verified_receipt, *, on_progress=None):
    """Retry against the same origin with the same manifest, bytes and IDs."""
    expected = len(batch.files)
    manifest = [item.manifest for item in batch.files]
    if verified_receipt:
        # Once we know the task, a retry is a read first, not another create
        # or replay of all source bytes. The native recovery route checks the
        # immutable ordered manifest and the SQLite prefix under one snapshot.
        task_id, = verified_receipt
        rows = chat_attachment_resumes(api, batch.thread_id)
        for row in rows:
            if row.task_id == task_id or row.request_id == batch.request_id:
                if (row.task_id != task_id or row.request_id != batch.request_id
                        or row.instruction != batch.instruction or row.manifest != manifest):
                    raise ClientError("原任务的附件清单不符。没有继续发送文件。")
                doc = api.task(task_id)
                if (not isinstance(doc, dict) or doc.get("inline_collecting") is not True
                        or "source" in doc or doc.get("state") != "collecting"
                        or _confirmed_chat_prefix(doc, task_id, batch.instruction, batch.request_id,
                                                  manifest) != row.received):
                    raise ClientError("未能核对原任务的已收附件。没有继续发送文件。")
                _notify_chat_upload(on_progress,doc,task_id,row.received,expected)
                return _upload_chat_attachments(api, task_id, batch.instruction, batch.request_id, manifest,
                                                batch.files[row.received:], thread_id=batch.thread_id,
                                                first=row.received,on_progress=on_progress)
        # A previously uncertain final receipt may already have sealed the
        # batch. Accept only a read from the correct thread and a full proof.
        doc = _read_final_chat_receipt(api, batch.thread_id, task_id)
        if (_confirmed_chat_prefix(doc, task_id, batch.instruction, batch.request_id, manifest) == expected
                and type(doc.get("state")) is str and doc["state"] in _ATTACH_STATES and doc["state"] != "collecting"):
            _notify_chat_upload(on_progress,doc,task_id,expected,expected)
            return task_id, doc["state"]
        raise ClientError("找不到可核对的原任务收件记录。没有重建任务或重发文件。")
    doc = api.request(thread_path(batch.thread_id) + "/attachment-batches", {
        "request_id": batch.request_id, "instruction": batch.instruction,
        "expected": expected, "files": manifest,
    }, source_preview=True)
    task_id = doc.get("batch_id")
    if (type(task_id) is not str or not _TASK_ID.fullmatch(task_id)
            or doc.get("thread_id") != batch.thread_id or doc.get("request_id") != batch.request_id):
        raise ClientError("未能核对附件任务与原会话的关系。没有继续发送文件。")
    verified_receipt[:] = [task_id]
    return _upload_chat_attachments(api, task_id, batch.instruction, batch.request_id, manifest, batch.files,
                                    thread_id=batch.thread_id,on_progress=on_progress)


def attachment_history_rows(payload):
    """Bounded service order, only registrations whose original thread owns the batch."""
    rows = payload.get("tasks") if isinstance(payload, dict) else None
    problem = "未能核对本会话的附件任务。"
    if type(rows) is not list or len(rows) > 20:
        raise ClientError(problem)
    seen, out = set(), []
    for row in rows:
        if type(row) is not dict:
            raise ClientError(problem)
        task, state = row.get("task_id"), row.get("state")
        if (type(task) is not str or not _TASK_ID.fullmatch(task) or task in seen
                or type(state) is not str or state not in _ATTACH_STATES):
            raise ClientError(problem)
        seen.add(task)
        if row.get("inline") is True:
            out.append((task, state))
    return tuple(out)


@dataclass(frozen=True, repr=False)
class _MixedXlsxCitation:
    slot: int
    filename: str
    digest: str
    sheet: str
    address: str
    value: str
    field: str | None = None
    cell_type: str | None = None
    type_label: str | None = None


def _mixed_numeric_xlsx_citations(answer, manifest, instruction):
    """Discover a positive report's exact cell, not an authority to read it."""
    from attachment_numeric_comparison import CountTotal, NumericComparison
    suffixes = {Path(row["filename"]).suffix.lower() for row in manifest}
    if (not 2 <= len(manifest) <= 8 or ".xlsx" not in suffixes or len(suffixes) < 2
            or not suffixes <= {".txt", ".docx", ".xlsx"} or type(instruction) is not str):
        return ()
    head, *lines = answer.split("\n")
    try:
        intent = NumericComparison.parse(instruction)
    except ValueError:
        return ()
    if type(intent) is CountTotal:
        if (not head.startswith(f"「{intent.field}」合计：")
                or not answer.endswith("只合计原文数字，不判断不同原件是否涵盖同一批对象。未调用模型。")):
            return ()
    elif type(intent) is NumericComparison:
        if not _positive_mixed_rank_report(answer, head, intent):
            return ()
    else:
        return ()
    if intent.source_count not in (None, len(manifest)):
        return ()
    out = []
    for slot, item in enumerate(manifest, 1):
        name = item["filename"]
        if Path(name).suffix.lower() != ".xlsx":
            continue
        prefix = f"附件 {slot} · {json.dumps(name, ensure_ascii=False)} · 工作表 "
        matches = [line[len(prefix):] for line in lines if line.startswith(prefix)]
        if len(matches) != 1:
            continue
        token = r'"(?:[^"\\]|\\.)*"'
        pattern = "(" + token + r")，字段 A([1-9][0-9]{0,6}) / 值 B\2：「" + re.escape(intent.field) + r"」 = (" + token + ")"
        match = re.fullmatch(pattern, matches[0])
        if match is None or int(match[2]) > 1048576:
            continue
        sheet_literal, row, value_literal = match.groups()
        try:
            sheet, value = json.loads(sheet_literal), json.loads(value_literal)
        except (ValueError, RecursionError):
            continue
        if (type(sheet) is not str or not 1 <= len(sheet) <= 62 or not sheet.isprintable()
                or _unsafe(sheet) or type(value) is not str or not value or not value.isprintable()
                or _unsafe(value) or value != value.strip() or len(value.encode("utf-8")) > 256
                or json.dumps(sheet, ensure_ascii=False) != sheet_literal
                or json.dumps(value, ensure_ascii=False) != value_literal):
            continue
        out.append(_MixedXlsxCitation(slot, name, item["sha256"], sheet, "B" + row, value))
    return tuple(out)


@dataclass(frozen=True, repr=False)
class _MixedWordFieldCitation(_WordTableCitation):
    """An explicit field/table/row choice, distinct from legacy one-row preview."""


def _mixed_complete_field_citations(answer, manifest, instruction, *, word):
    """Discover exact complete-field citations; never an entitlement to inspect."""
    sections = answer.split("\n\n")
    head = sections.pop(0).split("\n")
    summary = re.fullmatch(r"([2-8]) 份附件 · (全部字段已核对|部分核对（未完成全部字段请求）) · 完整字段 ([1-8])/([1-8])。", head[0])
    if (summary is None or len(head) != 2 or head[1] !=
            "仅逐份列出原文字面及原始类型（平铺文本字段两端空格视为分隔填充）；不判断同值、单位、口径或实际情况；未调用模型。"):
        return ()
    from attachment_typed_field import MixedFieldValues, _typed_label
    try:
        intent = MixedFieldValues.parse(instruction)
    except (ValueError, AttributeError):
        return ()
    suffixes = {Path(row["filename"]).suffix.lower() for row in manifest}
    if (type(intent) is not MixedFieldValues or intent.source_count != len(manifest)
            or int(summary[1]) != len(manifest) or int(summary[4]) != len(sections)
            or len(intent.keys) != len(sections) or int(summary[3]) > len(sections)
            or (summary[2] == "全部字段已核对") != (int(summary[3]) == len(sections))
            or not (2 <= len(manifest) <= 8 and (".docx" if word else ".xlsx") in suffixes and len(suffixes) > 1
                    and suffixes <= {".txt", ".docx", ".xlsx"})):
        return ()
    citations, completed = [], 0
    token = r'"(?:[^"\\]|\\.)*"'
    pattern = r"工作表 (" + token + r")，字段 A([1-9][0-9]{0,6}) / 值 B\2：(" + token + r")〔原文类型：([^〕]+)〕"
    for number, (field, section) in enumerate(zip(intent.keys, sections), 1):
        rows = section.split("\n")
        if len(rows) < 2 or rows[0] != f"字段 {number} · 「{field}」":
            return ()
        if rows[1] == "未完成：该字段证据不全，不显示任何部分值。":
            continue  # A partial field never creates a selectable source.
        if (rows[1] != f"已核对 {len(manifest)} / {len(manifest)} 份原件的原文值。"
                or len(rows) != 2 + len(manifest)):
            return ()
        completed += 1
        for slot, (original, line) in enumerate(zip(manifest, rows[2:]), 1):
            name, digest = original["filename"], original["sha256"]
            prefix = f"附件 {slot} · {json.dumps(name, ensure_ascii=False)} · "
            if not line.startswith(prefix):
                return ()
            if word:
                if Path(name).suffix.lower() != ".docx":
                    continue
                location = line[len(prefix):]
                if re.fullmatch(r"正文第 [1-9][0-9]* 段：" + token + r"〔原文类型：文本〕", location):
                    continue  # Plain paragraphs use a different source operation.
                match = re.fullmatch(r"正文第 ([1-9][0-9]{0,2}) 张表，第 ([1-9][0-9]{0,2}) 行（字段第 1 列 / 值第 2 列）：("
                                     + token + r")〔原文类型：文本〕", location)
                if match is None or not 1 <= int(match[1]) <= 128 or not 2 <= int(match[2]) <= 128:
                    return ()
                try:
                    value = json.loads(match[3])
                except (ValueError, RecursionError):
                    return ()
                if (type(value) is not str or not value or not value.isprintable() or _unsafe(value)
                        or value != value.strip() or len(value.encode("utf-8")) > 256
                        or json.dumps(value, ensure_ascii=False) != match[3]):
                    return ()
                citations.append(_MixedWordFieldCitation(slot, name, digest, int(match[1]), int(match[2]), field, value))
                continue
            if Path(name).suffix.lower() != ".xlsx":
                continue
            match = re.fullmatch(pattern, line[len(prefix):])
            if match is None or int(match[2]) > 1048576:
                return ()
            sheet_literal, row, value_literal, type_label = match.groups()
            try:
                sheet, value = json.loads(sheet_literal), json.loads(value_literal)
            except (ValueError, RecursionError):
                return ()
            if (type(sheet) is not str or not 1 <= len(sheet) <= 62 or not sheet.isprintable()
                    or _unsafe(sheet) or type(value) is not str or not value or not value.isprintable()
                    or _unsafe(value) or value != value.strip() or len(value.encode("utf-8")) > 256
                    or json.dumps(sheet, ensure_ascii=False) != sheet_literal
                    or json.dumps(value, ensure_ascii=False) != value_literal):
                return ()
            kinds = [kind for kind in ("text", "number", "date", "boolean")
                     if (kind != "boolean" or value in ("0", "1")) and _typed_label(kind, value) == type_label]
            if len(kinds) != 1:
                return ()
            citations.append(_MixedXlsxCitation(slot, name, digest, sheet, "B" + row, value,
                                                field, kinds[0], type_label))
    return tuple(citations) if completed == int(summary[3]) else ()


def _mixed_complete_field_xlsx_citations(answer, manifest, instruction):
    return _mixed_complete_field_citations(answer, manifest, instruction, word=False)


def _mixed_complete_field_word_citations(answer, manifest, instruction):
    return _mixed_complete_field_citations(answer, manifest, instruction, word=True)


@dataclass(frozen=True, repr=False)
class _RelationComparisonCitation:
    slot: int
    filename: str
    digest: str
    scope_sha256: str
    format: str
    region: str | int | None
    row: int
    entity_field: str
    entity: str
    target_field: str
    value: str
    cell_type: str
    type_label: str

    @property
    def location(self):
        if self.format == "txt":
            return f"TXT 第 {self.row} 行"
        if self.format == "docx":
            return f"Word 第 {self.region} 表 / 第 {self.row} 行"
        return f"{self.region}!B{self.row}"


def _comparison_citations(answer, manifest, instruction):
    """Strictly discover the comparison report's complete, ordered source choices.

    These metadata strings confer no source authority. The exact selected
    operation has its own explicit read, with full proof and current-card
    validation, before displaying a source excerpt.
    """
    from attachment_row_witness import RowComparisonPlan
    from attachment_typed_field import _typed_label
    plan = RowComparisonPlan.parse(instruction)
    names = tuple(r["filename"] for r in manifest)
    if (plan is None or plan.expected_count != len(manifest) or not _comparison_names(names)):
        return ()
    lines = answer.split("\n")
    if (len(lines) != len(manifest) + 4 or lines[0] != f"已逐份比较原文关系 · {len(manifest)} 份附件"
            or lines[1] != f"「{plan.entity_field}」为「{plan.entity}」时，逐份核对「{plan.target_field}」原文字面及原始类型。"
            or lines[-1] != "只比较原文字面及原始类型，不判断实际情况、单位或哪个版本有效。未调用模型。"):
        return ()
    pins = tuple((r["filename"], r["sha256"]) for r in manifest)
    scope = sha256(json.dumps(["row-witness-compare-v1", sha256(instruction.encode("utf-8")).hexdigest(), pins],
                              ensure_ascii=True, separators=(",", ":")).encode("ascii")).hexdigest()
    token = r'"(?:[^"\\]|\\.)*"'
    def checked_literal(raw, limit):
        value = json.loads(raw)
        if (type(value) is not str or not value or not value.isprintable() or _unsafe(value)
                or value != value.strip() or len(value.encode("utf-8")) > limit
                or json.dumps(value, ensure_ascii=False) != raw):
            raise ValueError()
        return value
    out = []
    try:
        for slot, (entry, line) in enumerate(zip(manifest, lines[3:-1]), 1):
            name, digest = entry["filename"], entry["sha256"]
            prefix = f"附件 {slot} · {json.dumps(name, ensure_ascii=False)} · "
            if not line.startswith(prefix):
                return ()
            body = line[len(prefix):]
            fmt = Path(name).suffix.lower()[1:]
            region = None
            if fmt == "txt":
                m = re.fullmatch(r"TXT 第 ([1-9][0-9]{0,6}) 行（表头第 1 行，实体第 1 列 / 值第 2 列）：("
                                 + token + r")〔原文类型：([^〕]+)〕", body)
                if m is None:
                    return ()
                row, literal, label = m.groups()
                kinds = ("text",)
            elif fmt == "docx":
                m = re.fullmatch(r"正文第 ([1-9][0-9]{0,2}) 张表 · 表头第 1 行 · 实体第 "
                                 r"([1-9][0-9]{0,2}) 行第 1 列 / 值第 \2 行第 2 列：("
                                 + token + r")〔原文类型：([^〕]+)〕", body)
                if m is None:
                    return ()
                table, row, literal, label = m.groups()
                region = int(table)
                if not 1 <= region <= 128 or not 2 <= int(row) <= 128:
                    return ()
                kinds = ("text",)
            else:
                m = re.fullmatch(r"工作表 (" + token + r") · 表头 A1/B1 · 实体 A([1-9][0-9]{0,6}) / 值 B\2：("
                                 + token + r")〔原文类型：([^〕]+)〕", body)
                if m is None:
                    return ()
                sheet, row, literal, label = m.groups()
                region = checked_literal(sheet, 248)
                if len(region) > 62:
                    return ()
                kinds = ("text", "number", "boolean", "date")
            value = checked_literal(literal, 256)
            matching = [kind for kind in kinds if (kind != "boolean" or value in ("0", "1"))
                        and _typed_label(kind, value) == label]
            if len(matching) != 1 or not 2 <= int(row) <= 1048576:
                return ()
            out.append(_RelationComparisonCitation(slot, name, digest, scope, fmt, region, int(row),
                plan.entity_field, plan.entity, plan.target_field, value, matching[0], label))
    except (ValueError, RecursionError, UnicodeError, TypeError):
        return ()
    values = "一致" if len({c.value for c in out}) == 1 else "不一致"
    kinds = "一致" if len({c.cell_type for c in out}) == 1 else "不一致"
    return tuple(out) if lines[2] == f"字面值：{values}；原始类型：{kinds}。" else ()


def _same_relation_json(left, right):
    # bool/integer and float/integer equality cannot pass a physical
    # row, column or attachment ordinal proof.
    if type(left) is not type(right):
        return False
    if type(left) is dict:
        return left.keys() == right.keys() and all(_same_relation_json(left[key], right[key]) for key in left)
    if type(left) is list:
        return len(left) == len(right) and all(_same_relation_json(a,b) for a,b in zip(left,right))
    return left == right


def _read_relation_comparison_source(api, thread, task, detail, citation):
    issue = "未能核对当前关系比较的原值与类型，未显示原文。"
    if citation not in detail.comparisons or _read_attachment_detail(api, thread, task) != detail:
        raise ClientError(issue)
    selection = {"format": citation.format, "region": citation.region, "row": citation.row,
                 "entity_field": citation.entity_field, "entity": citation.entity,
                 "target_field": citation.target_field, "cell_type": citation.cell_type}
    ref = lambda row, col: {"format": citation.format, "region": citation.region,
                            "row": row, "column": col}
    expected = {"kind": "row-witness-compare", "task_id": task, "attachment": citation.slot,
                "filename": citation.filename, "sha256": citation.digest, "scope_sha256": citation.scope_sha256,
                "entity_field": citation.entity_field, "entity": citation.entity,
                "target_field": citation.target_field, "cell_type": citation.cell_type, "value": citation.value,
                "context_refs": [ref(1,1), ref(1,2), ref(citation.row,1)], "value_anchor": ref(citation.row,2)}
    record = api.request(api.path(task) + f"/sources/{citation.slot - 1}/relation-compare",
                         selection, source_preview=True)
    if not _same_relation_json(expected, record) or _read_attachment_detail(api, thread, task) != detail:
        raise ClientError(issue)
    position = (f"表头第 1 行 · 实体第 {citation.row} 行第 1 列 / 值第 2 列" if citation.format == "txt"
                else f"正文第 {citation.region} 张表 · 表头第 1 行 · 实体第 {citation.row} 行第 1 列 / 值第 {citation.row} 行第 2 列"
                if citation.format == "docx"
                else f"工作表 {citation.region} · 表头 A1/B1 · 实体 A{citation.row} / 值 B{citation.row}")
    return (f"附件 {citation.slot} · {citation.filename}\n"
            "已核对全批原件关系；仅显示所选原件的原文字面和原始类型，不判断哪份正确。\n"
            f"{position}\n「{citation.entity_field}」为「{citation.entity}」时，"
            f"「{citation.target_field}」：{citation.value}〔{citation.type_label}〕\n\n"
            f"SHA-256：{citation.digest}")


@dataclass(frozen=True, repr=False)
class _AttachmentDetail:
    text: str
    word_pair: bool
    tables: tuple = ()
    manifest: tuple = ()
    cells: tuple = ()
    comparisons: tuple = ()
    comparison_instruction: str | None = None

    @property
    def citations(self):
        return tuple(sorted(self.tables + self.cells + self.comparisons, key=lambda c: c.slot))


def _read_attachment_receipt(api,thread,task,state,epoch):
    """Read the selected sealed task's ordered registration metadata only.

    A ready receipt is not an independent reread of file contents, nor does
    it prove any particular file completed analysis. Keep every existing
    result and source gate separate, including terminal failures.
    """
    issue="未能核对原会话及所选批次的登记收件记录，未显示原件收件清单。"
    if (state not in ("complete","failed") or not _history_identity(thread)
            or not _history_identity(task) or not _history_identity(epoch)):
        raise ClientError(issue)
    route=thread_path(thread)
    def linked():
        return (task,state) in attachment_history_rows(api.request(route+"/task-links"))
    if not linked():
        raise ClientError(issue)
    doc=api.task(task)
    if (type(doc) is not dict or doc.get("batch_id")!=task or doc.get("state")!=state
            or "source" in doc or "inline_collecting" in doc):
        raise ClientError(issue)
    files,expected,result=doc.get("files"),doc.get("expected"),doc.get("result")
    if (type(expected) is not int or not 1<=expected<=ATTACHMENT_LIMIT
            or type(doc.get("ready")) is not int or doc["ready"]!=expected
            or type(files) is not list or len(files)!=expected):
        raise ClientError(issue)
    manifest=[]
    rid=None
    for i,item in enumerate(files):
        if (type(item) is not dict or item.keys()!={"event_id","filename","sha256","status"}
                or item["status"]!="ready"):
            raise ClientError(issue)
        event,name,digest=item["event_id"],item["filename"],item["sha256"]
        if (type(event) is not str or not re.fullmatch(r"[a-f0-9]{32}:[0-7]",event)
                or event[33:]!=str(i) or rid is not None and event[:32]!=rid
                or type(name) is not str or not 1<=len(name)<=255 or _unsafe(name) or "\t" in name
                or type(digest) is not str or not re.fullmatch(r"[a-f0-9]{64}",digest)):
            raise ClientError(issue)
        try:
            _filename(name)
        except ValueError:
            raise ClientError(issue) from None
        rid=event[:32]
        manifest.append({"filename":name,"sha256":digest})
    if state=="failed":
        if result is not None:
            raise ClientError(issue)
        disposition="任务未完成，未发布可核对结果；不能从收件记录推断逐份处理是否完成。"
        slot_report="无已发布结论"
    else:
        if (doc.get("error") is not None or type(result) is not dict
                or not _same_relation_json(manifest,result.get("files"))
                or result.get("mode") not in ("attachment-withheld","offline","literal-fields")
                or type(result.get("text")) is not str or not result["text"]
                or len(result["text"])>64000):
            raise ClientError(issue)
        mode,answer=result["mode"],result["text"]
        if mode=="attachment-withheld":
            disposition="任务未发布可核对结论；不能从收件记录推断逐份分析是否完成。"
            slot_report="无已发布结论"
        elif mode=="offline":
            prefix=(f"离线核对（非模型分析）：已读取并校验全部 {expected} 个附件。"
                    "以下是逐份摘要信息与原文节选，不是对任务指令的推理回答。")
            if (answer.startswith(prefix+"\n\n")
                    and all(Path(f["filename"]).suffix.lower() in EXTENSIONS for f in manifest)):
                disposition="原处理报告为逐份原文节选（不是任务推理回答）；不是本次重新读取原件。"
                slot_report="原报告有逐份节选"
            elif answer.startswith(f"{expected} 份附件均无可供分析的正文，无法据此回答。"):
                disposition="原处理报告标明无可供分析的正文，未给出结论。"
                slot_report="原报告无可分析正文"
            else:
                disposition="已有离线核对报告；逐份是否命中以原结果为准，不从收件状态推断处理。"
                slot_report="逐份范围见原报告"
        else:
            field_status=incomplete_field_listing_label(result)
            disposition={
                "未完成字段核对":"没有字段完成全批核对，原因见原结果。",
                "部分核对":"仅部分字段完成全批核对，具体字段见原结果。",
                "未能合计":"未能合计：原报告没有给出整批合计或部分小计，原因见原结果。",
                "未能排名":"未能排名：原报告没有给出数值排名，原因见原结果。",
            }.get(field_status,"已有原文核对报告；逐项完成范围以原结果为准，不从收件状态推断处理。")
            slot_report="逐份范围见原报告"
    # A service restart (even onto a copy with the same task IDs) or a
    # moved/removed link cannot publish the earlier registration snapshot.
    head=api.request(route+"/history-head")
    if (type(head) is not dict or head.get("thread_id")!=thread or head.get("epoch")!=epoch
            or not linked()):
        raise ClientError(issue)
    return (f"登记收件 {expected}/{expected} · 收件不等于已分析。\n"
            f"{disposition}\n"
            f"原任务 {task} · 本次读取登记清单，未重新读取原件。\n\n"+
            "\n\n".join(f"附件 {i} · {row['filename']}\n登记状态：已收件 · 报告：{slot_report}\nSHA-256：{row['sha256']}"
                         for i,row in enumerate(manifest,1)))


def _read_attachment_detail(api, thread, task):
    """Two metadata GETs; never read document bytes merely to show a card."""
    issue = "未能核对原会话、已完成结果和有序原件清单，未显示结果。"
    links = api.request(thread_path(thread) + "/task-links")
    if (task, "complete") not in attachment_history_rows(links):
        raise ClientError(issue)
    doc = api.task(task)
    if (type(doc) is not dict or doc.get("batch_id") != task or doc.get("state") != "complete"
            or "source" in doc or "inline_collecting" in doc):
        raise ClientError(issue)
    files, expected, result = doc.get("files"), doc.get("expected"), doc.get("result")
    if (type(files) is not list or type(expected) is not int or not 1 <= expected <= ATTACHMENT_LIMIT
            or len(files) != expected or type(doc.get("ready")) is not int or doc["ready"] != expected
            or type(result) is not dict or result.get("mode") not in ("literal-fields", "offline", "attachment-withheld")):
        raise ClientError(issue)
    manifest = []
    for item in files:
        if type(item) is not dict or item.get("status") != "ready":
            raise ClientError(issue)
        name, digest = item.get("filename"), item.get("sha256")
        if (type(name) is not str or not 1 <= len(name) <= 255 or _unsafe(name) or "\t" in name
                or type(digest) is not str or not re.fullmatch("[a-f0-9]{64}", digest)):
            raise ClientError(issue)
        try:
            _filename(name)
        except ValueError:
            raise ClientError(issue) from None
        manifest.append({"filename": name, "sha256": digest})
    answer = result.get("text")
    if (result.get("files") != manifest or type(answer) is not str or not answer.strip()
            or len(answer) > 64000):
        raise ClientError(issue)
    # Display standard Windows newlines as one Tk line break. Keep source
    # bytes, digests, result/export bytes and the pre-normalization cap intact.
    # In particular do not use splitlines(): a bare CR or Unicode separator
    # is not an authorized line break, even next to a valid CRLF.
    answer = answer.replace("\r\n", "\n")
    if _unsafe(answer.replace("\n", "")):
        raise ClientError(issue)
    # The compact native card shows only 2–4 lines. Lead with the actual
    # outcome, not a wall of same-name digests. Keep the complete ordered
    # manifest available below; the stored result and export are unchanged.
    label = incomplete_field_listing_label(result) or {"literal-fields": "原文核对", "offline": "离线核对",
             "attachment-withheld": "未给出结论"}[result["mode"]]
    text = f"{label} · {expected} 份附件\n{answer}\n\n原件清单（{expected} 份）\n" + "\n".join(
        f"附件 {i} · {row['filename']} · {row['sha256'][:12]}" for i, row in enumerate(manifest, 1))
    word_pair = any(row["task_id"] == task and row.get("word_pair") is True for row in links["tasks"])
    tables = ((_word_table_citations(answer, manifest, doc.get("instruction")) +
               _mixed_complete_field_word_citations(answer, manifest, doc.get("instruction")))
              if result["mode"] == "literal-fields" else ())
    cells = ((_mixed_numeric_xlsx_citations(answer, manifest, doc.get("instruction")) +
              _mixed_complete_field_xlsx_citations(answer, manifest, doc.get("instruction")))
             if result["mode"] == "literal-fields" else ())
    from attachment_row_witness import RowComparisonPlan
    instruction = doc.get("instruction")
    comparisons = _comparison_citations(answer, manifest, instruction) if result["mode"] == "literal-fields" else ()
    if (RowComparisonPlan.parse(instruction) is not None or answer.startswith("已逐份比较原文关系")
            ) and len(comparisons) != expected:
        raise ClientError(issue)
    return _AttachmentDetail(text, word_pair, tables,
                             tuple((item["filename"], item["sha256"]) for item in manifest), cells, comparisons,
                             instruction if comparisons else None)


def _relation_followup_query(detail, entity):
    """A local question only: do not extract new labels or inspect any file."""
    from attachment_row_witness import RowComparisonPlan
    plan = RowComparisonPlan.parse(detail.comparison_instruction) if detail.comparisons else None
    if (plan is None or plan.expected_count != len(detail.manifest)
            or type(entity) is not str or not 1 <= len(entity) <= 64 or entity == plan.entity):
        return None
    # Exact prior headers already passed the authoritative grammar. They
    # may contain slash/dot or other valid literals outside the narrower
    # natural-language proposal helper. Preserve them without inventing,
    # trimming or interpreting any user-supplied value.
    text = (f"逐份比较这{plan.expected_count}份附件中「{plan.entity_field}」为「{entity}」"
            f"的「{plan.target_field}」原文字面及原始类型")
    return text if RowComparisonPlan.parse(text) == RowComparisonPlan(
        plan.expected_count, plan.entity_field, entity, plan.target_field) else None


def _read_relation_followup(api, thread, task, detail, epoch, instruction):
    """Explicitly read one new entity from the same proved comparison batch.

    Only transient verified literal report rows are returned to the native
    modal; they are never a chat turn, old-source permission, or task result.
    """
    issue = "未能核对这一批原件的完整续问结果，未显示部分值。"
    from attachment_row_witness import RowComparisonPlan
    plan = RowComparisonPlan.parse(instruction)
    if (plan is None or _relation_followup_query(detail, plan.entity) != instruction
            or not _history_identity(epoch) or _read_attachment_detail(api, thread, task) != detail):
        raise ClientError(issue)
    files = [{"filename":name, "sha256":digest} for name,digest in detail.manifest]
    prior_scope = detail.comparisons[0].scope_sha256
    request = {"epoch":epoch, "source_scope_sha256":prior_scope, "instruction":instruction, "files":files}
    payload = api.request(thread_path(thread) + f"/tasks/{task}/relation-followup", request, source_preview=True)
    if (type(payload) is not dict or payload.keys() != {"kind","epoch","thread_id","task_id",
            "source_scope_sha256","instruction","scope_sha256","result","sources"}
            or any(payload[key] != value or type(payload[key]) is not str
                   for key,value in (("kind","relation-followup"),("epoch",epoch),("thread_id",thread),
                       ("task_id",task),("source_scope_sha256",prior_scope),("instruction",instruction)))):
        raise ClientError(issue)
    result = payload["result"]
    if (type(result) is not dict or result.keys() != {"mode","text","files"}
            or result["mode"] != "literal-fields" or not _same_relation_json(files, result["files"])
            or type(result["text"]) is not str or not 1 <= len(result["text"]) <= 64000
            or _unsafe(result["text"].replace("\n",""))):
        raise ClientError(issue)
    citations = _comparison_citations(result["text"], files, instruction)
    if (len(citations) != len(files) or payload["scope_sha256"] != citations[0].scope_sha256
            or payload["scope_sha256"] == prior_scope or type(payload["scope_sha256"]) is not str):
        raise ClientError(issue)
    expected = []
    for cite in citations:
        ref = lambda row, col: {"format":cite.format,"region":cite.region,"row":row,"column":col}
        expected.append({"attachment":cite.slot,"filename":cite.filename,"sha256":cite.digest,
            "entity_field":cite.entity_field,"entity":cite.entity,"target_field":cite.target_field,
            "value":cite.value,"cell_type":cite.cell_type,
            "context_refs":[ref(1,1),ref(1,2),ref(cite.row,1)],"value_anchor":ref(cite.row,2)})
    if not _same_relation_json(expected,payload["sources"]) or _read_attachment_detail(api,thread,task) != detail:
        raise ClientError(issue)
    return ("同一批原件 · 本次只读续问\n" + result["text"] +
            "\n\n本次已核对原件 SHA-256：\n" +
            "\n".join(f"附件 {c.slot} · {c.filename} · {c.digest}" for c in citations))


def _read_word_table_source(api, thread, task, detail, citation):
    """Current same-thread card + exact bounded source proof, before and after."""
    issue = "未能核对当前 Word 表格引用，未显示原文。"
    if citation not in detail.tables or _read_attachment_detail(api, thread, task) != detail:
        raise ClientError(issue)
    path = api.path(task) + f"/sources/{citation.slot - 1}"
    payload = {}
    if isinstance(citation, _MixedWordFieldCitation):
        path += "/row"
        payload = {"field": citation.field, "table": citation.table, "row": citation.row}
    record = api.request(path, payload, source_preview=True)
    text = _word_table_source_text(task, citation, record)
    if _read_attachment_detail(api, thread, task) != detail:
        raise ClientError(issue)
    return text


def _read_mixed_xlsx_source(api, thread, task, detail, citation):
    issue = "未能核对当前 Excel 引用值，未显示原文。"
    if citation not in detail.cells or _read_attachment_detail(api, thread, task) != detail:
        raise ClientError(issue)
    path = api.path(task) + f"/sources/{citation.slot - 1}/cell"
    payload = {"sheet": citation.sheet, "cell": citation.address}
    if citation.field is not None:
        payload.update(field=citation.field, cell_type=citation.cell_type)
    record = api.request(path, payload, source_preview=True)
    expected = {"kind": "xlsx-cell", "task_id": task, "attachment": citation.slot,
                "filename": citation.filename, "sha256": citation.digest, "sheet": citation.sheet,
                "cell": citation.address, "value": citation.value}
    if citation.field is not None:
        expected.update(kind="xlsx-field-cell", field=citation.field, cell_type=citation.cell_type)
    if (type(record) is not dict or type(record.get("attachment")) is not int or record != expected
            or _read_attachment_detail(api, thread, task) != detail):
        raise ClientError(issue)
    location = f"{citation.sheet}!{citation.address}"
    if citation.field is not None:
        return (f"附件 {citation.slot} · {citation.filename}\n"
                f"已核对原始文件 SHA-256；仅显示已核对字段「{citation.field}」 {location} 的原值"
                f"〔{citation.type_label}〕，不是 Excel 排版，不计算公式。\n"
                f"{location}：{citation.value}\n\nSHA-256：{citation.digest}")
    return (f"附件 {citation.slot} · {citation.filename}\n"
            f"已核对原始文件 SHA-256；仅显示 {location} 的常量原值，不是 Excel 排版，不计算公式。\n"
            f"{location}：{citation.value}\n\nSHA-256：{citation.digest}")


def read_attachment_card(api, thread, task):
    return _read_attachment_detail(api, thread, task).text


def _word_save_destination(path):
    """Check only the chosen name, without opening or inspecting the destination."""
    destination = Path(path)
    if not destination.is_absolute():
        raise ClientError("未保存。请在保存窗口选择文件夹和新文件名。")
    if destination.suffix.lower() != ".docx":
        raise ClientError("未保存。请重新选择以 .docx 结尾的文件名。")
    if ":" in destination.name or _unsafe(destination.name):
        raise ClientError("未保存。文件名含不支持的字符，请更换文件名。")
    return destination


def _check_new_word_name(destination):
    """Inspect only the chosen entry, not any existing document contents.

    This is an early refusal, not a reservation: the writer must still
    publish without replacement if the name becomes occupied after this.
    """
    try:
        destination.lstat()  # An occupied directory or dangling link also counts.
    except FileNotFoundError:
        return
    except OSError:
        raise ClientError("未保存。无法检查所选文件名，请更换文件夹或文件名。") from None
    raise ClientError("该文件名已存在，没有覆盖。请换一个新文件名。")


def _save_word_without_replacing(path, body):
    """Publish a closed, complete file at the user-picked name or leave it unchanged."""
    destination = _word_save_destination(path)
    stage = staged = None
    cleanup_warning = False
    try:
        directory = destination.parent.resolve(strict=True)
        parent = directory.stat()
        fd, stage = tempfile.mkstemp(prefix=".dot-word-", suffix=".tmp", dir=directory)
        with os.fdopen(fd, "wb") as stream:
            staged = os.fstat(stream.fileno())
            stream.write(body)
            stream.flush()
            os.fsync(stream.fileno())
        if not os.path.samestat(staged, os.lstat(stage)) or not os.path.samestat(parent, directory.stat()):
            raise OSError("save location changed")
        # Unlike rename on Unix, link refuses ALL occupied paths,
        # regardless of a race, a different case or a dangling symlink.
        os.link(stage, directory / destination.name, follow_symlinks=False)
    except FileExistsError:
        raise ClientError("该文件名已存在，没有覆盖。请换一个新文件名。") from None
    except (OSError, ValueError, NotImplementedError):
        raise ClientError("未能安全保存。请更换文件夹，或在原会话网页中下载。") from None
    finally:
        if stage is not None:
            try:
                if staged is None or not os.path.samestat(staged, os.lstat(stage)):
                    cleanup_warning = True
                else:
                    os.unlink(stage)
            except FileNotFoundError:
                pass
            except OSError:
                cleanup_warning = True
    return cleanup_warning


def _read_final_chat_receipt(api, thread_id, task_id):
    """Read only a sealed inline task belonging to this exact conversation."""
    try:
        links = api.request(thread_path(thread_id) + "/task-links")
        items = links.get("tasks") if isinstance(links, dict) else None
        if not isinstance(items, list):
            return None
        matches = [row for row in items if isinstance(row, dict) and row.get("task_id") == task_id]
        if len(matches) != 1 or matches[0].get("inline") is not True:
            return None
        state = matches[0].get("state")
        if type(state) is not str or state not in _ATTACH_STATES or state == "collecting":
            return None
        doc = api.request(api.path(task_id))
        if isinstance(doc, dict) and "source" not in doc and "inline_collecting" not in doc:
            return doc
    except ClientError:
        pass
    return None


def _confirmed_chat_prefix(doc, task_id, instruction, request_id, manifest):
    """Bind every received slot to the frozen request; a count alone is not evidence."""
    if not isinstance(doc, dict):
        return None
    ready = doc.get("ready")
    if (doc.get("batch_id") != task_id or type(doc.get("expected")) is not int
            or doc["expected"] != len(manifest) or doc.get("instruction") != instruction
            or type(ready) is not int or not 0 <= ready <= len(manifest) or type(doc.get("files")) is not list
            or doc["files"] != [dict(record, event_id=f"{request_id}:{i}", status="ready")
                                 for i, record in enumerate(manifest[:ready])]):
        return None
    return ready


def _notify_chat_upload(callback,doc,task_id,ready,expected):
    # Called only after the existing exact ordered-prefix validation.
    # A progress observation is neither a new read nor permission to skip,
    # replay or change a write. Invalid status must not paint a receipt.
    if callback is None or "source" in doc:
        return
    state=doc.get("state")
    if (ready<expected and state=="collecting" and doc.get("inline_collecting") is True
            or ready==expected and state in ("queued","running","complete","failed")
            and "inline_collecting" not in doc):
        try:
            callback(task_id,ready)
        except Exception:
            # A view observation must never interrupt the underlying upload.
            pass


def _upload_chat_attachments(api, task_id, instruction, request_id, manifest, files, *, thread_id, first=0,
                             on_progress=None):
    expected = len(manifest)
    for index, item in enumerate(files, first):
        try:
            doc = api.request(api.path(task_id) + "/files", {
                "event_id": f"{request_id}:{index}",
                "filename": item.filename, "data": base64.b64encode(item.data).decode("ascii"),
            }, source_preview=True)
        except ClientError:
            # The last write may have sealed the task before its reply was lost.
            # Never replay bytes; require the same full ordered receipt below.
            if index + 1 != expected:
                raise
            doc = _read_final_chat_receipt(api, thread_id, task_id)
            if doc is None:
                raise
        ready = _confirmed_chat_prefix(doc, task_id, instruction, request_id, manifest)
        if ready is None or ready < index + 1:
            raise ClientError("附件接收回执与原任务不符。没有继续发送文件。")
        _notify_chat_upload(on_progress,doc,task_id,ready,expected)
    state = doc.get("state")
    if type(state) is not str or state not in _ATTACH_STATES or state == "collecting":
        raise ClientError("已收到附件，但未核对到任务开始状态。")
    return task_id, state


def local_model_status(configured):
    if configured is True:
        return "本机模型已配置（未检查连通性）"
    if configured is False:
        return "离线模式（未启用模型）"
    return "本机模型状态未确认"


def thread_path(identifier):
    if not isinstance(identifier, str) or not identifier or identifier in (".", ".."):
        raise ClientError("会话编号无效。")
    return BASE + "/threads/" + quote(identifier, safe="")


@dataclass(frozen=True, repr=False)
class _PendingChatTurn:
    thread: str
    text: str
    operation: str
    raw: str
    separate: bool = False
    draft_claim: object = None


@dataclass(frozen=True, repr=False)
class _FirstOfflineSend:
    epoch: str
    operation: str
    thread: str
    title: str
    text: str
    raw: str
    visit: int


def _first_offline_matches(doc, req):
    """The fixed offline pair, not a plausible latest conversation or reply."""
    if (not isinstance(doc, dict) or set(doc) != {"status", "operation_id", "epoch", "thread", "turn", "messages"}
            or doc.get("status") != "complete"
            or doc.get("epoch") != req.epoch or doc.get("operation_id") != req.operation):
        return False
    row, turn, messages = doc.get("thread"), doc.get("turn"), doc.get("messages")
    if not isinstance(row, dict) or not isinstance(turn, dict):
        return False
    stamp = row.get("created_at")
    try:
        if (not isinstance(stamp, str) or not stamp.endswith("+00:00")
                or datetime.fromisoformat(stamp).isoformat(timespec="microseconds") != stamp):
            return False
    except ValueError:
        return False
    user, reply = turn.get("user_message"), turn.get("assistant_message")
    return (set(row) == {"id", "title", "created_at"} and row.get("id") == req.thread and row.get("title") == req.title
            and turn.get("id") == req.operation and turn.get("thread_id") == req.thread
            and turn.get("created_at") == turn.get("updated_at") == stamp
            and turn.get("state") == "complete" and type(turn.get("attempts")) is int and turn["attempts"] == 1
            and turn.get("retryable") is False and "origin" not in turn
            and isinstance(user, dict) and isinstance(reply, dict)
            and messages == [user, reply] and user.get("role") == "user" and reply.get("role") == "assistant"
            and user.get("text") == req.text and reply.get("text") == OFFLINE
            and user.get("created_at") == reply.get("created_at") == stamp
            and user.get("thread_id") == reply.get("thread_id") == req.thread
            and _history_identity(user.get("id")) and _history_identity(reply.get("id")) and user["id"] != reply["id"])


def _matches_chat_turn_receipt(doc, thread, operation, text):
    """Only an exact user message in the requested operation confirms a send."""
    turn = doc.get("turn") if isinstance(doc, dict) else None
    row = turn.get("user_message") if isinstance(turn, dict) else None
    return (isinstance(row, dict) and turn.get("id") == operation
            and turn.get("thread_id") == row.get("thread_id") == thread
            and row.get("role") == "user" and row.get("text") == text
            and isinstance(row.get("id"), str) and _TASK_ID.fullmatch(row["id"]) is not None)


def local_to_utc(text):
    try:
        local = datetime.strptime(text.strip(), "%Y-%m-%d %H:%M")
    except ValueError:
        raise ValueError("时间格式应为 2026-12-18 14:30（本机时间）。") from None
    # astimezone() interprets a naive datetime in the host's zone for that
    # date. Both folds must map back to the actual requested wall time: a
    # clock gap has no valid instant and a repeated time has two. Never
    # silently shift the user's plan or pick a side of a DST transition.
    try:
        candidates = {local.replace(fold=fold).astimezone(timezone.utc) for fold in (0, 1)}
        valid = {value for value in candidates if value.astimezone().replace(tzinfo=None) == local}
    except (ValueError, OverflowError, OSError):
        raise ValueError("无法核对这个本机时间，请选择另一个明确时刻。") from None
    if len(valid) != 1:
        raise ValueError("这个本机时间不存在或重复（例如切换夏令时），请选择另一个明确时刻。")
    value = valid.pop()
    if value <= datetime.now(timezone.utc):
        raise ValueError("请选择将来的提醒时间。")
    return value.isoformat(timespec="seconds")


def local_stamp(raw):
    if not raw:
        return ""
    try:
        return datetime.fromisoformat(str(raw).replace("Z", "+00:00")).astimezone().strftime("%m-%d %H:%M")
    except (ValueError, TypeError, OverflowError):
        return str(raw)


def reminder_plan_clock(raw):
    """A plan's full instant, not the abbreviated timestamp used in conversation history."""
    try:
        stamp = datetime.fromisoformat(raw.replace("Z", "+00:00")) if isinstance(raw, str) else None
        if stamp is None or stamp.utcoffset() is None:
            raise ValueError("unverified plan time")
        return (stamp.astimezone().isoformat(sep=" "),
                stamp.astimezone(timezone.utc).isoformat(sep=" "))
    except (ValueError, TypeError, OverflowError, OSError):
        # Do not guess a year, a timezone, or a daylight-saving offset.
        return ("时间无法核对", "时间无法核对")


class AssistantAPI(LocalAPI):
    def get_chat_word(self, thread, task, slot):
        issue = "未能核对原会话的完整 Word，未保存文件。请刷新附件结果。"
        if not (type(thread) is str and _TASK_ID.fullmatch(thread)
                and type(task) is str and _TASK_ID.fullmatch(task) and type(slot) is int and slot in (1, 2)):
            raise ClientError(issue)
        mime = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        path = thread_path(thread) + f"/tasks/{task}/word-results/{slot}.docx"
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=12)
        try:
            conn.request("GET", path, headers={"Accept": mime})
            response = conn.getresponse()
            sizes = response.headers.get_all("Content-Length", [])
            if (response.status != 200 or response.headers.get_all("Content-Type", []) != [mime]
                    or response.headers.get_all("Content-Disposition", []) != [f"attachment; filename=document-{slot}.docx"]
                    or response.headers.get_all("Transfer-Encoding", [])
                    or len(sizes) != 1 or re.fullmatch(r"[0-9]{1,6}", sizes[0]) is None
                    or not 0 < int(sizes[0]) <= WORD_PAIR_MAX_BYTES):
                raise ClientError(issue)
            content = response.read(WORD_PAIR_MAX_BYTES + 1)
            if len(content) != int(sizes[0]) or read_docx(content)[:1] != (WORD_PAIR_TITLES[slot - 1],):
                raise ClientError(issue)
            return content
        except (OSError, http.client.HTTPException, ValueError):
            raise ClientError(issue) from None
        finally:
            conn.close()

    def chat(self, identifier, text):
        """Give long chat turns a separate local read timeout."""
        return self.chat_post(thread_path(identifier), {"text": text})

    def chat_post(self, path, payload):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=135)
        try:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            conn.request("POST", path, body, {"Accept": "application/json", "Content-Type": "application/json"})
            response = conn.getresponse()
            limit = 8 * 1024 * 1024
            raw = response.read(limit + 1)
            if len(raw) > limit:
                raise ClientError("回复过大，未显示。请刷新会话记录。")
            try:
                doc = json.loads(raw)
            except (ValueError, UnicodeError):
                raise ClientError(f"未收到有效回复（HTTP {response.status}）。") from None
            if not isinstance(doc, dict):
                raise ClientError("回复格式异常，请刷新会话。")
            if not 200 <= response.status < 300:
                raise ClientError(str(doc.get("error") or f"HTTP {response.status}")[:400])
            return doc
        except (OSError, http.client.HTTPException) as exc:
            raise ClientError("未收到完整回复。请刷新会话核对是否已保存，再决定是否重发。") from exc
        finally:
            conn.close()


def brief(text, limit=56):
    return " ".join(str(text or "").split())[:limit] or "（空）"


def _distinct_list_captions(bodies, limit=56, *, with_prefix=True):
    """For clipped lookalikes, show real words around their first distinguishing character."""
    flat = {body: " ".join(body.split()) for body in bodies}
    groups = {}
    for line in flat.values():
        groups.setdefault(line[:limit], set()).add(line)
    labels = {}
    for prefix, lines in groups.items():
        if len(lines) == 1:
            labels[next(iter(lines))] = prefix or "（空）"
            continue
        ordered = sorted(lines)
        # The longest shared prefix with any distinct line is shared with
        # one of the two lexical neighbors. Exact copies retain their separate
        # existing ordinals; the snippet itself is not a record identity.
        overlap = [0, *(len(os.path.commonprefix((left, right)))
                        for left, right in zip(ordered, ordered[1:])), 0]
        for i, line in enumerate(ordered):
            point = max(overlap[i:i + 2])
            start, end = max(0, point - 6), point + 23
            excerpt = ("…" if start else "") + line[start:end] + ("…" if end < len(line) else "")
            labels[line] = f"{excerpt}    ·    {prefix[:16]}…" if with_prefix else excerpt
    return {body: labels[line] for body, line in flat.items()}


def row_id(row):
    return str(row.get("id") or row.get("thread_id") or "")


def row_text(row):
    return str(row.get("text") or row.get("content") or row.get("message") or row.get("title") or "")


def _history_identity(value):
    return isinstance(value, str) and _TASK_ID.fullmatch(value) is not None


def _reminder_twin_ids(rows):
    """Visual cue only: distinct records sharing the same full body and stored due instant."""
    by_plan = {}
    for row in rows:
        ident, body, due = row.get("id"), row.get("text"), row.get("due_at")
        if _history_identity(ident) and isinstance(body, str) and isinstance(due, str):
            by_plan.setdefault((body, due), set()).add(ident)
    return {ident for ids in by_plan.values() if len(ids) > 1 for ident in ids}


def _reminder_clipped_captions(rows):
    """Only same-time plans with distinct words hidden by the normal caption."""
    groups = {}
    for row in rows:
        if isinstance(row.get("due_at"), str):
            groups.setdefault(row["due_at"], []).append(row)
    result = {}
    for group in groups.values():
        if len(group) > 1:
            captions = _distinct_list_captions(row_text(row) for row in group)
            for row in group:
                text = row_text(row)
                if captions[text] != brief(text):
                    result[row_id(row)] = captions[text]
    return result


def _followup_clipped_cues(rows):
    """Differentiate only rows whose ordinary title and next-step previews coincide."""
    groups = {}
    for row in rows:
        fields = row_text(row), str(row.get("next_step") or "")
        groups.setdefault((brief(fields[0]), brief(fields[1], 24)), []).append((row_id(row), *fields))
    cues = {}
    for (short_title, short_step), group in groups.items():
        if len(group) < 2:
            continue
        titles = _distinct_list_captions((title for _, title, _ in group), with_prefix=False)
        steps = _distinct_list_captions((step for _, _, step in group), 24, with_prefix=False)
        for ident, title, step in group:
            # Human-readable excerpts are not identities. Selection, keyboard
            # navigation and the full detail still use the exact existing ID.
            parts = []
            if titles[title] != short_title:
                parts.append("事项：" + titles[title])
            if steps[step] != short_step:
                parts.append("下一步：" + steps[step])
            if parts:
                cues[ident] = " · ".join(parts)
    return cues


def _followup_review_labels(target, rows):
    """If equal-time open reviews look identical, show the differing words, not just IDs."""
    fields = ("text", "next_step")
    labels = tuple(brief(target[k], 100) for k in fields)
    peers = [r for r in rows if r.get("state") == "open" and r.get("due_at") == target.get("due_at")
             and tuple(brief(r.get(k), 100) for k in fields) == labels]
    if len(peers) < 2:
        return labels
    result = []
    for field, label in zip(fields, labels):
        value = target[field]
        captions = _distinct_list_captions([value, *(str(r.get(field) or "") for r in peers)])
        result.append(captions[value] if captions[value] != brief(value) else label)
    return tuple(result)


def _history_rows(messages, thread):
    """Exact raw message identity, only for append-only passive history sync."""
    if not isinstance(messages, list) or not _history_identity(thread):
        return None
    rows = []
    identifiers = set()
    for row in messages:
        if (not isinstance(row, dict) or row.get("thread_id") != thread
                or not _history_identity(row.get("id")) or row["id"] in identifiers
                or row.get("role") not in ("user", "assistant")
                or not isinstance(row.get("text"), str) or not isinstance(row.get("created_at"), str)):
            return None
        identifiers.add(row["id"])
        rows.append(tuple(row[key] for key in ("id", "thread_id", "role", "text", "created_at")))
    return tuple(rows)


def _proposal_record(row, thread, original=None):
    """Only render a local proposal from this thread; verify any settled receipt."""
    def match(rx, value):
        return isinstance(value, str) and rx.fullmatch(value) is not None

    def timestamp(value):
        try:
            stamp = datetime.fromisoformat(value)
            return stamp.utcoffset() is not None
        except (TypeError, ValueError):
            return False

    if (not isinstance(row, dict) or not match(_TASK_ID, thread) or row.get("thread_id") != thread
            or not match(PROPOSAL_ID, row.get("id")) or not match(_TASK_ID, row.get("message_id"))
            or row.get("kind") not in ("reminder", "followup")):
        return False
    data = row.get("payload")
    if (not isinstance(data, dict) or not isinstance(data.get("text"), str) or not data["text"].strip()
            or not timestamp(row.get("created_at")) or not timestamp(row.get("expires_at"))):
        return False
    timed = row["kind"] == "reminder" or "due_at" in data
    keys = {"text"} | ({"next_step"} if row["kind"] == "followup" else set()) | ({"due_at"} if timed else set())
    if set(data) != keys or ("next_step" in data and not (isinstance(data["next_step"], str) and data["next_step"].strip())):
        return False
    if timed:
        if (not timestamp(data["due_at"]) or not timestamp(row.get("preview_local_time"))
                or datetime.fromisoformat(data["due_at"]) != datetime.fromisoformat(row["preview_local_time"])):
            return False
    elif row.get("preview_local_time") is not None:
        return False
    if original is not None and any(row.get(k) != original.get(k) for k in
            ("id", "thread_id", "message_id", "kind", "created_at", "expires_at", "payload", "preview_local_time")):
        return False
    state, rec = row.get("state"), row.get("receipt")
    if state == "pending" or (state == "expired" and rec is None):
        return rec is None
    if (state not in ("approved", "rejected", "expired") or not isinstance(rec, dict)
            or rec.get("state") != state or not match(PROPOSAL_ID, rec.get("id")) or not timestamp(rec.get("decided_at"))):
        return False
    if state != "approved":
        return all(k in rec and rec[k] is None for k in ("target_id", "target_kind", "reminder_id"))
    if rec.get("target_kind") != row["kind"] or not match(_TASK_ID, rec.get("target_id")) or "reminder_id" not in rec:
        return False
    if row["kind"] == "reminder":
        return rec["reminder_id"] == rec["target_id"]
    return match(_TASK_ID, rec["reminder_id"]) if timed else rec["reminder_id"] is None


def _chat_alert_key(row):
    if (not isinstance(row, dict) or row.get("state") != "unread"
            or any(k in row for k in ("task_id", "kind", "rule_id"))):
        return None
    ids = tuple(row.get(k) for k in ("id", "reminder_id", "thread_id", "message_id"))
    return ids if all(isinstance(v, str) and _TASK_ID.fullmatch(v) for v in ids) else None


def _watch_alert_key(row):
    if (not isinstance(row, dict) or row.get("kind") != "file-watch" or row.get("state") != "unread"
            or any(k in row for k in ("task_id", "thread_id", "message_id", "reminder_id"))):
        return None
    rid = row.get("id")
    rule = row.get("rule_id")
    if (isinstance(rid, str) and re.fullmatch(r"watch:[0-9a-f]{32}", rid)
            and isinstance(rule, str) and _TASK_ID.fullmatch(rule)):
        return rid[6:], rule
    return None


def _read_watch_alert_source(api, target):
    receipt, rule = target
    doc = api.request(BASE + "/file-watch", {"action": "inspect", "receipt_id": receipt, "rule_id": rule})
    row = doc.get("receipt") if isinstance(doc, dict) else None
    if (not isinstance(row, dict) or set(row) != {"receipt_id", "rule_id", "filename", "revision"}
            or (row["receipt_id"], row["rule_id"]) != target or type(row["revision"]) is not int
            or row["revision"] < 1):
        return None
    # The file is never opened here. Only a confirmed snapshot basename may be displayed.
    from file_watch import _filename as watch_filename
    try:
        name = watch_filename(row["filename"])
    except ValueError:
        return None
    return f"{name} · 第 {row['revision']} 次确认变更。仅为当时的记录，未打开当前文件。"


def _read_chat_alert_source(api, target):
    """Explicit, local-owner read only; never resolve a reminder by title or text."""
    _, _, thread, message = target
    path = thread_path(thread)

    def still_bound():
        doc = api.request(path + "/alerts")
        rows = doc.get("alerts") if isinstance(doc, dict) else None
        return isinstance(rows, list) and sum(_chat_alert_key(row) == target for row in rows) == 1

    if not still_bound():
        return None
    doc = api.request(path)
    rows = doc.get("messages") if isinstance(doc, dict) else None
    if not isinstance(rows, list) or not all(isinstance(row, dict) and row.get("thread_id") == thread
                                              for row in rows):
        return None
    hits = [row for row in rows if row.get("id") == message]
    if (len(hits) != 1 or hits[0].get("role") != "user"
            or not isinstance(hits[0].get("text"), str) or not hits[0]["text"] or not still_bound()):
        return None
    return hits[0]["text"]


_FOLLOWUP_UNCONFIRMED = "跟进完成未确认，请刷新核对。"
_REMINDER_UNCONFIRMED = "提醒撤回未确认，请先核对状态。"


def _same_reminder(target, row):
    return isinstance(row, dict) and all(k in target and k in row and row[k] == target[k]
                                        for k in ("id", "text", "due_at", "created_at"))


def _same_followup(target, row):
    fields = ("id", "created_at", "text", "next_step", "due_at", "reminder_id")
    return isinstance(row, dict) and all(k in target and k in row and target[k] == row[k] for k in fields)


def _completed_followup_receipt(target, receipt):
    if not _same_followup(target, receipt) or receipt.get("state") != "done":
        return False
    stamp = receipt.get("completed_at")
    try:
        return (isinstance(stamp, str) and stamp.endswith("+00:00")
                and datetime.fromisoformat(stamp).isoformat(timespec="microseconds") == stamp)
    except ValueError:
        return False


def _reminder_notice_candidate(row):
    # Ordinary one-time, recurring occurrence and conversation/follow-up
    # reminder notices share this local row. Task/other notices do not.
    return (isinstance(row, dict) and "reminder_id" in row
            and not any(key in row for key in ("task_id", "kind", "rule_id")))


def _verified_notice_times(snapshot):
    """Read-only clock presentation from exact existing notification/plan rows."""
    if not _history_identity(snapshot.get("memory_create_epoch")):
        return {}
    alerts, reminders = (snapshot.get(key) for key in ("alerts", "reminders"))
    if not all(isinstance(rows, list) and all(isinstance(row, dict) for row in rows)
               for rows in (alerts, reminders)):
        return {}
    def unique(rows, key):
        result = {}
        for row in rows:
            ident = row.get(key)
            if _history_identity(ident):
                result[ident] = None if ident in result else row
        return result
    by_id, by_reminder, plans = unique(alerts, "id"), unique(alerts, "reminder_id"), unique(reminders, "id")

    def canonical(value):
        try:
            if isinstance(value, str) and value.endswith("+00:00"):
                stamp = datetime.fromisoformat(value)
                if stamp.isoformat(timespec="microseconds") == value:
                    return stamp
        except ValueError:
            pass
        return None

    clocks = {}
    base = {"id", "reminder_id", "text", "due_at", "created_at", "state"}
    for ident, row in by_id.items():
        if (not _reminder_notice_candidate(row) or row.get("state") != "unread"
                or (set(row) != base and set(row) != base | {"thread_id", "message_id"})
                or any(not _history_identity(row[key]) for key in ("thread_id", "message_id") if key in row)):
            continue
        rid = row["reminder_id"]
        if not _history_identity(rid) or by_reminder.get(rid) is not row:
            continue
        plan = plans.get(rid)
        if (plan is None or set(plan) != {"id", "text", "due_at", "created_at", "state", "cancelled_at"}
                or plan["state"] != "fired" or plan["cancelled_at"] is not None
                or not isinstance(row["text"], str) or plan["text"] != row["text"]
                or plan["due_at"] != row["due_at"]):
            continue
        planned, recorded, created = (canonical(value) for value in
                                      (row["due_at"], row["created_at"], plan["created_at"]))
        if planned is None or recorded is None or created is None or recorded < max(planned, created):
            continue
        due_local, due_utc = reminder_plan_clock(row["due_at"])
        notice_local, notice_utc = reminder_plan_clock(row["created_at"])
        if "时间无法核对" in (due_local, due_utc, notice_local, notice_utc):
            continue
        clocks[ident] = ("晚于原计划" if recorded > planned else "与原计划同一时刻",
                         due_local, notice_local, due_utc, notice_utc)
    return clocks


def _alert_source(row, followups, reminders=()):
    """Only link existing local records, never guess by caption or list order."""
    if not row or row.get("state") != "unread":
        return None
    if row.get("kind") == "file-watch":
        target = _watch_alert_key(row)
        return ("file-watch", target) if target else None
    if "task_id" in row:
        task = row["task_id"]
        if isinstance(task, str) and re.fullmatch(r"[a-f0-9]{32}", task) and "reminder_id" not in row:
            return "task", task
        return None
    reminder = row.get("reminder_id")
    if not isinstance(reminder, str) or not re.fullmatch(r"[a-f0-9]{32}", reminder):
        return None
    matches = [i for i, item in enumerate(followups) if item.get("reminder_id") == reminder]
    if len(matches) == 1:
        item = followups[matches[0]]
        if item.get("state") == "open" and row.get("due_at") and item.get("due_at") == row["due_at"]:
            return "followup", matches[0]
    if not matches and (target := _chat_alert_key(row)) is not None:
        return "chat", target
    # A plain reminder has no conversation or follow-up to open. Show its
    # original plan only when the durable ID *and* fired contents agree.
    if (not matches and "thread_id" not in row and "message_id" not in row
            and isinstance(row.get("id"), str) and _TASK_ID.fullmatch(row["id"])
            and row.get("due_at") and isinstance(row.get("text"), str)):
        plans = [(i, plan) for i, plan in enumerate(reminders) if plan.get("id") == reminder]
        if len(plans) == 1:
            index, plan = plans[0]
            if plan.get("state") == "fired" and plan.get("due_at") == row["due_at"] and plan.get("text") == row["text"]:
                return "reminder", index
    return None


def _notice_plan_binding(snapshot, ident):
    """Current read-only binding for an unread notice and its exact plan."""
    if not isinstance(snapshot, dict) or not isinstance(ident, str) or not _TASK_ID.fullmatch(ident):
        return None
    epoch = snapshot.get("memory_create_epoch")
    if not isinstance(epoch, str) or not _TASK_ID.fullmatch(epoch):
        return None
    alerts, followups, reminders = (snapshot.get(k) for k in ("alerts", "followups", "reminders"))
    if any(not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows)
           for rows in (alerts, followups, reminders)):
        return None
    hits = [row for row in alerts if row.get("id") == ident]
    if len(hits) != 1:
        return None
    source = _alert_source(hits[0], followups, reminders)
    if source is None or source[0] not in ("followup", "reminder"):
        return None
    kind, index = source
    rows = followups if kind == "followup" else reminders
    item = rows[index]
    item_id = item.get("id")
    if (not isinstance(item_id, str) or not _TASK_ID.fullmatch(item_id)
            or sum(r.get("id") == item_id for r in rows) != 1
            or (kind == "followup" and ("completed_at" not in item or item["completed_at"] is not None))):
        return None
    return epoch, kind, hits[0].copy(), item.copy()


def _style_native_workspace(app, outer, top, side, conv, connection, status):
    """Style the ordinary light X11 shell only. Never replace a system theme.

    Aqua/Windows render their native controls; custom/dark/high-contrast X11
    palettes are left alone. Named ttk styles are scoped to this window's
    widgets, not all buttons or dialogs in the Tcl interpreter.
    """
    root, tk, ttk = app.root, app.tk, app.ttk
    style = ttk.Style(root)
    if (root.tk.call("tk", "windowingsystem") != "x11" or style.theme_use() != "default"
            or "contrast" in os.environ.get("GTK_THEME", "").lower()):
        return False
    try:
        stock = root.winfo_rgb("#d9d9d9")
        if (root.winfo_rgb(root["background"]) != stock or root.winfo_rgb(style.lookup("TFrame", "background")) != stock
                or root.winfo_rgb(style.lookup("TLabel", "foreground")) != (0, 0, 0)):
            return False
    except tk.TclError:
        return False  # custom or platform color name: don't guess an accessible replacement

    # Use the same forest, warm paper and ink as the first-party mobile view.
    forest, leaf, ink, muted = "#16382b", "#205b43", "#193529", "#506459"
    paper, canvas, rail, line = "#fffdfa", "#f4f7f2", "#edf3ec", "#d0dcd1"
    focus, active, selected = "#216b4c", "#d7e7d8", "#d7e9d7"
    disabled, disabled_bg = "#526158", "#e4e9e2"
    style.configure("Work.TNotebook", background=canvas, borderwidth=0, tabmargins=0)
    style.configure("Work.TNotebook.Tab", padding=(8, 4), borderwidth=0, relief="flat", focuscolor=focus)
    style.configure("Compact.Work.TNotebook.Tab", padding=(0, 4))
    style.map("Work.TNotebook.Tab", background=[("selected", forest), ("active", active), ("!selected", canvas)],
              foreground=[("selected", paper), ("!selected", muted)],
              focuscolor=[("selected", paper), ("!selected", focus)])
    style.configure("Work.TPanedwindow", background=line)
    for key, bg, fg in (("Outer",canvas,muted), ("Head",forest,paper), ("Side",rail,ink), ("Page",paper,ink)):
        for cl in ("TFrame", "TLabel", "TLabelframe", "TLabelframe.Label"):
            style.configure("Work" + key + "." + cl, background=bg, foreground=fg)
    for key, bg, fg, hover, down, ring in (
        ("Quiet",rail,ink,active,selected,focus), ("Result",rail,ink,active,selected,focus),
        ("SideAction","#dae8dc",ink,"#d0e3d4",selected,focus), ("Head","#28503e",paper,"#365e4c",forest,"#eef7df"),
        ("Primary",leaf,paper,"#174b36",forest,"#f8f5dd")):
        name = "Work" + key + ".TButton"
        style.configure(name, background=bg, foreground=fg, padding=(8, 2 if key == "Result" else 4), borderwidth=0,
                        relief="flat", focuscolor=ring, focusthickness=2, anchor="center")
        style.map(name, foreground=[("disabled",disabled)], background=[("disabled",disabled_bg),
                  ("pressed",down), ("active",hover)], relief=[("pressed","flat")])

    from weakref import ref
    originals = []
    def set_native(w, **opts):
        # Tcl may preserve the internal representation when formatting just
        # "%s". On Tk 9, padding can be a Python tuple rather than a string;
        # its Python repr is not a valid Tcl screen distance. Materialize
        # the canonical Tcl text, including lists and pixel units, without
        # retaining Tk objects in the restoration callback.
        def option_text(key):
            return root.tk.call("string", "range",
                                root.tk.call("format", "_%s", w.cget(key)), 1, "end")
        originals.append((ref(w), {key: option_text(key) for key in opts}))
        w.configure(**opts)

    # Do not use a recursive closure: it could retain the Tk application
    # until a background HTTP worker's GC after a launcher restart.
    pending = [(outer, "Outer")]
    while pending:
        w, zone = pending.pop()
        if w is top: zone = "Head"
        elif w is side: zone = "Side"
        elif w is app.tabs: zone = "Page"
        bg = {"Outer":canvas,"Head":forest,"Side":rail,"Page":paper}[zone]
        cl = w.winfo_class()
        if cl in ("TFrame", "TLabel", "TLabelframe"):
            set_native(w, style="Work" + zone + "." + cl)
        elif cl == "TButton":
            button = "Result" if w.cget("style") == "AttachmentResult.TButton" else ("Head" if zone == "Head" else "Quiet")
            set_native(w, style="Work" + button + ".TButton")
        elif cl == "TNotebook":
            set_native(w, style="Work.TNotebook")
        elif cl == "TPanedwindow":
            set_native(w, style="Work.TPanedwindow")
        elif cl in ("Text", "Listbox"):
            set_native(w, background=bg, foreground=ink, relief="flat", borderwidth=0,
                        highlightthickness=1, highlightbackground=bg, highlightcolor=focus,
                        selectbackground=selected, selectforeground=ink)
            if cl == "Text":
                set_native(w, insertbackground=ink)
            else:
                set_native(w, activestyle="dotbox")
        elif cl == "Frame":
            set_native(w, background=bg)
        elif cl == "Scrollbar":
            set_native(w, background=line, troughcolor=bg, activebackground="#a6bfab",
                        highlightthickness=0, borderwidth=0, elementborderwidth=0, width=11)
        pending.extend((child, zone) for child in w.winfo_children())

    set_native(root, background=canvas)
    set_native(top, padding=(14, 7))
    set_native(side, padding=(9, 6, 9, 8))
    set_native(conv, padding=(14, 5, 4, 0))
    split = side.master
    # Keep the manually draggable sash, but let extra wide-screen space go to
    # reading/writing instead of stretching empty conversation-list rows.
    split.pane(side, weight=0)
    set_native(app.threads, width=19, selectborderwidth=0)
    set_native(app.chat_tab, padding=(8, 7))
    set_native(app.new_button, style="WorkSideAction.TButton")
    rail_label = ttk.Label(side, text="最近会话", style="WorkSide.TLabel", font="TkHeadingFont")
    rail_label.pack(anchor="w", before=app.threads, pady=(6, 5))
    # A native vector mark scales with the user's text metrics, with no icon font or asset load.
    unit = max(2, int(float(root.tk.call("tk", "scaling"))) * 3)
    mark = tk.Canvas(top, width=unit * 8, height=unit * 8, background=forest,
                     borderwidth=0, highlightthickness=0, takefocus=False)
    for i,(h,color) in enumerate(((4,"#bbd7b0"), (6,"#f4e3ae"), (3,"#bbd7b0"))):
        x = (2*i+1)*unit
        mark.create_line(x,(8-h)*unit/2,x,(8+h)*unit/2,fill=color,width=unit,capstyle="round")
    mark.pack(side="left", before=top.pack_slaves()[0], padx=(0, 8))
    set_native(app.send_button, style="WorkPrimary.TButton")
    set_native(app.compose, background="#f7faf6", highlightbackground=line,
                          highlightthickness=2, padx=9, insertbackground=ink, font="TkDefaultFont")
    set_native(app.history, background=paper, font="TkDefaultFont")
    tag_opts = {"speaker": ("foreground","font","spacing1","spacing3"), "intro-title": ("foreground",), "intro-body": ("foreground",)}
    old_tags = {tag: {key: app.history.tag_cget(tag, key) for key in opts} for tag,opts in tag_opts.items()}
    app.history.tag_configure("speaker", foreground=leaf, font="TkHeadingFont", spacing1=10, spacing3=3)
    app.history.tag_configure("intro-title", foreground=forest)
    app.history.tag_configure("intro-body", foreground=muted)
    # Keep an error's actionable address; a healthy port is telemetry rather
    # than a user's next action. The underlying diagnostic value is unchanged.
    connection.configure(textvariable="", text=app.connection.get())
    set_native(status, foreground=muted)

    owner, extras, rail_pane, service_label = ref(app), (ref(mark),ref(rail_label)), ref(side), ref(connection)
    def restore_system_theme(event):
        view = owner()
        if (view is None or event.widget is not getattr(view, "root", None)
                or not getattr(view, "_workspace_style", False) or view.ttk.Style(event.widget).theme_use() == "default"):
            return
        # If the owner opts into another system theme at runtime, let it win.
        # Retain no strong reference to a Tk widget in this callback's closure.
        view._workspace_style = False
        for widget_ref, options in reversed(originals):
            widget = widget_ref()
            if widget is not None and widget.winfo_exists():
                widget.configure(**options)
        for widget_ref in extras:
            if (widget := widget_ref()) is not None:
                widget.destroy()
        rail = rail_pane()
        if rail is not None:
            rail.master.pane(rail, weight=1)
        for tag, options in old_tags.items():
            view.history.tag_configure(tag, **options)
        if view._intro_button is not None:
            view._intro_button.configure(style="TButton")
        if (label := service_label()) is not None:
            label.configure(textvariable=view.connection)
    root.bind("<<ThemeChanged>>", restore_system_theme, add="+")
    return True


class _NativeRecurringRules:
    """Ordinary local rule editor. Only an explicit click may issue one POST."""
    route = BASE + "/recurring"
    days = ("每天", "每周一", "每周二", "每周三", "每周四", "每周五", "每周六", "每周日")
    spec = ("text", "zone", "minute", "weekday")

    def __init__(self, owner):
        from weakref import proxy
        self.owner = proxy(owner)
        tk, ttk = owner.tk, owner.ttk
        self.window = w = tk.Toplevel(owner.root)
        w.withdraw()
        w.title("周期提醒")
        # Choose a starting viewport; do not let a reflowed action bar change
        # the outer window's natural width and oscillate around a breakpoint.
        w.geometry(f"{min(640, max(240, w.winfo_screenwidth() - 48))}x"
                   f"{min(560, max(320, w.winfo_screenheight() - 80))}")
        w.transient(owner.root)
        w.protocol("WM_DELETE_WINDOW", w.withdraw)
        outer = ttk.Frame(w, padding=(6, 4))
        outer.pack(fill="both", expand=True)
        outer.columnconfigure(0, weight=1)
        # Only the list absorbs free or missing height; even a lost receipt
        # must leave a real native heading and a selectable rule underneath.
        outer.rowconfigure(2, weight=1)
        intro = ttk.Label(outer, text="仅本机服务运行时提醒；重启须手动启用，不补发。",
                          wraplength=510, justify="left")
        intro.grid(row=0, sticky="w")
        form = ttk.Frame(outer)
        form.grid(row=1, sticky="ew")
        form.columnconfigure(1, weight=1)
        ttk.Label(form, text="提醒内容").grid(row=0, column=0, sticky="w")
        self.text = ttk.Entry(form)
        self.text.grid(row=0, column=1, columnspan=3, sticky="ew")
        ttk.Label(form, text="重复").grid(row=1, column=0, sticky="w")
        self.day = ttk.Combobox(form, values=self.days, state="readonly", width=6)
        self.day.current(0)
        self.day.grid(row=1, column=1, sticky="w")
        ttk.Label(form, text="时间(24h)").grid(row=1, column=2, sticky="e")
        self.minute = ttk.Entry(form, width=5)
        self.minute.insert(0, "09:00")
        self.minute.grid(row=1, column=3, sticky="e")
        ttk.Label(form, text="时区").grid(row=2, column=0, sticky="w")
        self.zone = ttk.Combobox(form, values=("UTC", "Asia/Shanghai", "UTC+08:00"), width=8)
        self.zone.set("UTC")
        self.zone.grid(row=2, column=1, sticky="ew")
        self.create_button = ttk.Button(form, text="创建并启用", command=self.create, width=0)
        self.create_button.grid(row=2, column=2, columnspan=2, sticky="e")
        list_frame = ttk.Frame(outer)
        list_frame.grid(row=2, sticky="nsew")
        self.list = ttk.Treeview(list_frame, show="headings", selectmode="browse",
                                 columns=("state", "when", "text"), height=1)
        # The table is for choosing a rule; its second column is a compact wall
        # time, not a clipped time zone. Exact zone and history are in the
        # wrapping selection detail. Size the clock column in this Tk's font.
        from tkinter import font
        table_font = font.Font(root=w, font=ttk.Style(w).lookup("Treeview", "font") or "TkDefaultFont")
        outer.rowconfigure(2, minsize=self.list.winfo_reqheight())
        clock_width = max(table_font.measure(day + " 88:88") for day in self.days) + 18
        for name, title, width in (("state", "状态", max(55, table_font.measure("待核对") + 8)), ("when", "计划时刻", clock_width), ("text", "提醒内容", 230)):
            self.list.heading(name, text=title)
            self.list.column(name, width=width, minwidth=45 if name == "text" else width, stretch=name == "text")
        scroll = ttk.Scrollbar(list_frame, orient="vertical", command=self.list.yview)
        scroll.pack(side="right", fill="y")
        self.list.pack(fill="both", expand=True)
        self.list.configure(yscrollcommand=scroll.set)
        self.detail = ttk.Label(outer, wraplength=510, justify="left")
        self.detail.grid(row=3, sticky="ew", pady=(1, 0))
        # A valid rule may be 160 CJK characters. Keep the native reader at
        # one text row rather than letting it push the plan/actions offscreen.
        # The long form is read-only/copyable, reachable by tab, Home/End and
        # an actual scrollbar. It shows the stored text, not an ellipsis.
        detail_font = font.Font(root=w, font=ttk.Style(w).lookup("TLabel", "font") or "TkDefaultFont")
        reader = ttk.Frame(outer)
        reader.columnconfigure(1, weight=1)
        ttk.Label(reader, text="提醒全文").grid(row=0, column=0, sticky="w")
        full_text = tk.StringVar(master=w)
        self.detail_reader = ttk.Entry(reader, textvariable=full_text, state="readonly", width=1)
        self.detail_reader.grid(row=0, column=1, sticky="ew")
        scroll_text = ttk.Scrollbar(reader, orient="horizontal", command=self.detail_reader.xview)
        scroll_text.grid(row=1, column=1, sticky="ew")
        self.detail_reader.configure(xscrollcommand=scroll_text.set)
        def show_detail():
            text = self.detail.cget("text")
            if detail_font.measure(text) + 4 > max(1, outer.winfo_width() - 12):
                if full_text.get() != text:
                    full_text.set(text)
                    self.detail_reader.xview_moveto(0)
                self.detail.grid_remove()
                reader.grid(row=3, sticky="ew", pady=(1, 0))
            else:
                reader.grid_remove()
                self.detail.grid()
        self._fit_detail = show_detail
        self.plan = ttk.Label(outer, wraplength=510, justify="left")
        self.plan.grid(row=4, sticky="ew")
        bar = ttk.Frame(outer)
        bar.grid(row=5, sticky="ew", pady=1)
        self.buttons = {}
        for op, name in (("start", "启用"), ("stop", "停用"), ("delete", "删除…")):
            self.buttons[op] = ttk.Button(bar, text=name, command=lambda action=op: self.change(action))
        self.refresh_button = ttk.Button(bar, text="刷新 / 核对", command=self.refresh)
        self.forget_button = ttk.Button(bar, text="结束核对…", command=self.forget)
        self.notice = ttk.Label(outer, wraplength=510, justify="left")
        self.notice.grid(row=6, sticky="ew")

        controls = (*self.buttons.values(), self.refresh_button, self.forget_button)
        for index, button in enumerate(controls):
            button.configure(width=0)  # use the native caption's actual request
            button.grid(row=0, column=index, sticky="ew", padx=(0, 4))
        last_width = None
        def fit_controls(event):
            nonlocal last_width
            if event.width == last_width:
                return
            last_width = event.width
            # Reposition the existing buttons, never recreate handlers or touch
            # selection, form variables, pending receipts or the local service.
            available = max(1, event.width)
            widths = [button.winfo_reqwidth() + 4 for button in controls]
            # Grid shares each column's natural width across its rows. A
            # long caption need not reserve that width in every column.
            count = next((n for n in range(len(widths), 1, -1)
                          if sum(max(widths[i::n]) for i in range(n)) <= available), 1)
            for index, button in enumerate(controls):
                row, col = divmod(index, count)
                button.grid_configure(row=row, column=col, pady=(0, 2))
            for label in (intro, self.detail, self.plan, self.notice):
                label.configure(wraplength=max(1, min(510, available - 4)))
            self._fit_detail()
        bar.bind("<Configure>", fit_controls)
        self.rows, self.epoch, self.pending, self.busy = {}, None, None, False
        # All input edits, including paste/space, combobox changes, and
        # editing away and back to the original value, invalidate a receipt's
        # right to clear the original form. Keep this generation window-local.
        self._form_revision = 0
        view = proxy(self)
        def form_changed(*_):
            view._form_revision += 1
        self._form_variables = tuple(tk.StringVar(master=w, value=field.get())
                                     for field in (self.text, self.day, self.minute, self.zone))
        for field, variable in zip((self.text, self.day, self.minute, self.zone), self._form_variables):
            field.configure(textvariable=variable)
            variable.trace_add("write", form_changed)
        self.list.bind("<<TreeviewSelect>>", lambda _: self.sync())
        self.sync()

    def open(self):
        self.window.deiconify()
        self.window.lift()
        self.refresh()  # reopening (including after a lost receipt) is read-only

    def selected(self):
        selection = self.list.selection()
        return self.rows.get(selection[0]) if len(selection) == 1 else None

    def sync(self):
        # A pending operation can have committed before its reply is lost.
        # Keep its exact row for readback, but never assert the old active
        # status (or the opposite). Other rows retain their last-read status.
        uncertain = (self.pending[0]["id"] if self.pending
                     and self.pending[0]["epoch"] == self.epoch else None)
        for ident, item in self.rows.items():
            status = "待核对" if ident == uncertain else ("启用" if item["active"] else "停用")
            if self.list.exists(ident) and self.list.set(ident, "state") != status:
                self.list.set(ident, "state", status)
        row = self.selected()
        self.detail.configure(text=row["text"] if row else "选择一条规则后可查看完整内容。")
        self._fit_detail()
        if row:
            day = self.days[0 if row["weekday"] is None else row["weekday"] + 1]
            zone = row["zone"]
            fixed = zone == "UTC" or re.fullmatch(r"UTC[+-][0-9]{2}:[0-9]{2}", zone) is not None
            self.plan.configure(text="\n".join((
                f"计划时刻：{day} {row['minute']}",
                f"{zone} · " + ("固定偏移" if fixed else "地区时区"),
                "最近触发日（规则时区）：" + (row["last_day"] or "尚无记录"),
                ("状态待核对；下次实际触发时刻未核对" if row["id"] == uncertain else
                 "上次读取：已启用 · 下次实际触发时刻未核对" if row["active"] else
                 "上次读取：未启用时不会触发。"),
            )))
        else:
            self.plan.configure(text="")
        write_ok = bool(self.epoch and not self.busy and not self.pending)
        self.create_button.configure(state="normal" if write_ok else "disabled")
        for op, button in self.buttons.items():
            allowed = write_ok and row and (row["active"] if op == "stop" else not row["active"])
            button.configure(state="normal" if allowed else "disabled")
        self.refresh_button.configure(state="disabled" if self.busy else "normal")
        self.forget_button.configure(state="normal" if self.pending and not self.busy else "disabled")

    @staticmethod
    def valid_id(value):
        return isinstance(value, str) and bool(_TASK_ID.fullmatch(value))

    @classmethod
    def valid_row(cls, row):
        return (type(row) is dict and set(row) == {"id", *cls.spec, "revision", "last_day", "active"}
                and cls.valid_id(row["id"]) and type(row["active"]) is bool
                and type(row["revision"]) is int and 1 <= row["revision"] < 2**53
                and type(row["text"]) is str and 0 < len(row["text"]) <= 160 and row["text"].strip()==row["text"]
                and row["text"].isprintable() and type(row["zone"]) is str
                and 1 <= len(row["zone"]) <= 64 and re.fullmatch(r"[A-Za-z0-9_+:\-/]+", row["zone"])
                and type(row["minute"]) is str and re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", row["minute"])
                and (row["weekday"] is None or (type(row["weekday"]) is int and 0 <= row["weekday"] <= 6))
                and (row["last_day"] is None or (type(row["last_day"]) is str
                     and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", row["last_day"]))))

    @classmethod
    def matches(cls, payload, expected, row):
        """Never match on display label alone or accept a different revision/active state."""
        if payload["op"] == "delete":
            return row is None
        return (cls.valid_row(row) and row["id"] == payload["id"]
                and all(row[k] == expected[k] for k in cls.spec)
                and row["revision"] == payload.get("revision", 0) + 1
                and row["active"] is (payload["op"] != "stop"))

    def refresh(self):
        if self.busy:
            return
        self.busy = True
        self.notice.configure(text="正在读取本机规则…")
        self.sync()
        request, route = self.owner.api.request, self.route
        self.owner.run("recurring-read", lambda: request(route), self.loaded, on_error=self.read_failed)

    def read_failed(self, _):
        self.busy, self.epoch, self.rows = False, None, {}
        self.list.delete(*self.list.get_children())
        self.notice.configure(text="未能读取可靠的规则列表。可再次刷新；不会自动启用或重发。")
        self.sync()

    def loaded(self, reply):
        if not (type(reply) is dict and set(reply) == {"epoch", "rules"} and self.valid_id(reply["epoch"])
                and type(reply["rules"]) is list and len(reply["rules"]) <= 128
                and all(self.valid_row(r) for r in reply["rules"])):
            return self.read_failed(None)
        rows = {r["id"]: r for r in reply["rules"]}
        if len(rows) != len(reply["rules"]):
            return self.read_failed(None)
        selected = self.list.selection()
        same_service = self.epoch == reply["epoch"]
        self.busy, self.epoch, self.rows = False, reply["epoch"], rows
        self.list.delete(*self.list.get_children())
        chosen = selected[0] if selected and same_service else None
        note = f"共 {len(rows)} 条规则。" if rows else "还没有周期提醒。"
        if self.pending:
            p, expected = self.pending
            if self.epoch != p["epoch"]:
                note = "本机服务已重启。不能用新服务确认上次操作；结束核对后再选择规则。"
            elif self.matches(p, expected, rows.get(p["id"])):
                note = ("已核对当前列表：该规则已不在列表。" if p["op"] == "delete"
                        else "已核对当前规则的内容、状态和版本。")
                if selected == self.pending_selection:
                    chosen = p["id"]
                if p["op"] == "create":
                    if self._form_revision == self._pending_form_revision and self.form() == expected:
                        self.text.delete(0, "end")
                    else:
                        note += " 输入有变化，保留的草稿尚未提交。"
                self.pending = None
                self.owner.refresh()  # Obtain the current count from the ordinary overview.
            else:
                note = "当前列表与上次操作的预期状态不同，无法确认结果。不会重发；可结束核对。"
        for r in rows.values():
            day = self.days[0 if r["weekday"] is None else r["weekday"]+1]
            self.list.insert("", "end", iid=r["id"], values=(
                "启用" if r["active"] else "停用", f'{day} {r["minute"]}', r["text"]))
        if chosen in rows:
            self.list.selection_set(chosen)
            # Rebuilding a Treeview also clears its internal keyboard cursor.
            # Restore the row, not widget focus: typing elsewhere stays put.
            self.list.focus(chosen)
            self.list.see(chosen)
        self.notice.configure(text=note)
        self.sync()

    def form(self):
        idx = self.day.current()
        return dict(text=self.text.get().strip(), zone=self.zone.get().strip(),
                    minute=self.minute.get().strip(), weekday=None if idx == 0 else idx - 1)

    def create(self):
        if self.busy or self.pending or not self.epoch:
            return
        expected = self.form()
        if not self.valid_row(dict(expected, id="0"*32, revision=1, active=True, last_day=None)):
            self.notice.configure(text="请填写 1–160 字单行内容、有效的时区、24 小时时间和重复日期。")
            return
        self.submit(dict(expected, op="create", id=uuid4().hex, epoch=self.epoch), expected)

    def change(self, op):
        from tkinter.messagebox import askyesno
        row = self.selected()
        if (self.busy or self.pending or not self.epoch or not row
                or op not in self.buttons or row["active"] != (op == "stop")):
            return
        payload = dict(op=op, epoch=self.epoch, id=row["id"], revision=row["revision"])
        if op == "delete":
            day = self.days[0 if row["weekday"] is None else row["weekday"] + 1]
            review = (f"{row['text']}\n计划：{day} {row['minute']}（{row['zone']}）"
                      f"\n规则 ID：{row['id']}\n删除规则不会删除已经收到的提醒。")
            if not askyesno("删除这条周期提醒？", review, parent=self.window, default="no"):
                return
            # A modal runs a nested Tk loop. Bind the approval to the captured row and owner.
            if self.busy or self.pending or self.epoch != payload["epoch"] or self.selected() != row:
                return
        self.submit(payload, row)

    def submit(self, payload, expected):
        self.pending, self.busy = (payload, expected), True
        self._pending_form_revision = self._form_revision
        self.pending_selection = self.list.selection()
        self.notice.configure(text="正在等待本机回执；不会自动重试。")
        self.sync()
        request, route = self.owner.api.request, self.route
        def sent(reply):
            valid = type(reply) is dict and reply.get("epoch") == payload["epoch"]
            if payload["op"] == "delete":
                valid = valid and set(reply) == {"epoch","deleted"} and reply["deleted"] == payload["id"]
            else:
                valid = valid and set(reply) == {"epoch","rule"} and self.matches(payload, expected, reply["rule"])
            if not valid:
                self.uncertain("回执与所选规则不符。")
                return
            self.busy = False
            self.refresh()  # receipt alone is not a current list snapshot
        self.owner.run("recurring-write", lambda: request(route, payload), sent, on_error=self.uncertain)

    def uncertain(self, reason):
        self.busy = False
        self.notice.configure(text=f"{str(reason)[:160]} · 未确认，刷新核对，不重发。")
        self.sync()

    def forget(self):
        from tkinter.messagebox import askyesno
        pending = self.pending
        if self.busy or not pending:
            return
        if not askyesno("结束上次核对？", "不会撤销、重发或新建规则。将重新读取当前列表。",
                        parent=self.window, default="no"):
            return
        if self.pending is pending and not self.busy:
            self.pending = self.epoch = None
            self.refresh()


class _NativeViewInbox:
    """One window's plain I/O results; Tk callbacks stay on the UI thread."""
    def __init__(self):
        self._results = queue.Queue()
        self._gate = Lock()
        self._retired = False

    @property
    def retired(self):
        with self._gate:
            return self._retired

    def put(self, result):
        with self._gate:
            if not self._retired:
                self._results.put_nowait(result)

    def get_nowait(self):
        return self._results.get_nowait()

    def qsize(self):
        return self._results.qsize()

    def retire(self):
        # Serialise retirement with late worker publication. No wait for
        # the underlying service work, cancellation, retry or Tk calls here.
        with self._gate:
            self._retired = True
            try:
                while True:
                    self._results.get_nowait()
            except queue.Empty:
                pass


class AssistantWindow:
    def __init__(self, root, api, *, mobile_pairing=None, mobile_thread_access=None):
        import tkinter as tk
        from tkinter import ttk
        from tkinter.scrolledtext import ScrolledText
        self.tk, self.ttk, self.root, self.api = tk, ttk, root, api
        if mobile_thread_access is not None:
            from mobile_native_thread_access import NativeThreadAccess
            if (type(mobile_thread_access) is not NativeThreadAccess
                    or (mobile_pairing is not None and mobile_thread_access.pairing is not mobile_pairing)):
                raise ValueError("mobile chooser and pairing must have the same native owner")
            mobile_pairing = mobile_thread_access.pairing
        self._mobile_thread_access = mobile_thread_access
        self._mobile_pairing = mobile_pairing
        self._mobile_dialog = None
        self.inbox = _NativeViewInbox()
        self._result_callbacks = {}
        self.active = set()
        self.chat_id, self.history_number = None, 0
        self.snapshot = {}
        self._memory_revision = 0
        self._memory_view_serial = 0  # advances only on an applied, non-stale overview
        self._pending_memory_create = None  # exact row ID, original text; current window only
        self._memory_create_observed = False
        self._unverified_memory_changes = {}  # (review scope, ID) -> original row + submitted edit
        self._retained_memory_edits = {}  # (review scope, ID) -> retained input, window only
        self._reminder_revision = 0
        self._pending_reminder_create = None
        self._pending_reminder_scope = None
        self._pending_reminder_terminal = None
        self._confirmed_reminder_creates = {}
        self._unverified_reminders = {}  # (service scope, reminder ID) -> original plan
        self._followup_revision = 0
        self._followup_plan_overview = None  # Original, unmerged atomic overview for display only.
        self._followup_time_correction = None  # unsent form; this window/service only
        self._unverified_followups = {}
        self._unverified_followup_scopes = {}
        self._pending_followup_create = None
        self._pending_followup_scope = None
        self._pending_followup_link = None
        self._pending_followup_terminal = None
        self._confirmed_followup_creates = {}
        self.thread_rows = []
        self.typed = {}
        self._draft_positions = {}  # window-local Tk indices only, no additional draft text
        self.panels = {}
        self.last_alerts = None
        self._alert_revision = 0
        self._alert_epoch = None
        self._alert_epoch_generation = 0
        self._alert_reader = None  # (intent token, exact binding, original text or None)
        self._notice_plan_jump = None  # (intent token, current notice/plan binding)
        self._draft_create_revision = 0
        self._pending_draft_create = None  # (request ID, canonical original text), process memory only
        self._pending_draft_scope = None
        self._pending_draft_absent = False
        self._confirmed_draft_creates = {}  # exact receipts awaiting a matching overview
        self._unverified_draft_decisions = {}  # (review scope, ID) -> original row; exact read only
        self._write_revision = 0
        self._pending_preview_create = None  # (request ID, canonical title, canonical body), memory only
        self._pending_preview_scope = None
        self._pending_preview_absent = False
        self._confirmed_preview_creates = {}  # exact creation receipts awaiting a matching overview
        self._sending_write = None
        self._sending_write_scope = None
        self._unverified_writes = {}
        self._unverified_write_scopes = {}
        self.labels = {"written": "已写入", "pending": "待确认", "approved": "已批准", "rejected": "已拒绝",
                       "scheduled": "待提醒", "fired": "已提醒", "cancelled": "已取消",
                       "open": "待跟进", "done": "已完成"}
        root.title("Dottttt · 个人助手")
        root.geometry("990x710")
        root.minsize(700, 500)
        outer = ttk.Frame(root, padding=14)
        outer.pack(fill="both", expand=True)
        top = ttk.Frame(outer)
        top.pack(fill="x")
        title_label = ttk.Label(top, text="Dottttt   个人助手", font=("TkDefaultFont", 16, "bold"))
        # Native font fallback can return unbounded metrics for the decorative
        # diagonal-arrow glyph in some Tk/Xft builds. Plain text keeps the
        # actual workbench and refresh hit targets within the same toolbar.
        file_button = ttk.Button(top, text="多文件工作台", command=self.open_files)
        file_button.pack(side="right")
        refresh_button = ttk.Button(top, text="刷新", command=lambda: self.refresh(True))
        refresh_button.pack(side="right", padx=8)
        self.mobile_button = ttk.Button(top, text="手机与设备", command=self.open_mobile_devices)
        self.mobile_button.pack(side="right")
        # Reserve each action's real requested width before allocating the
        # status title. A long status must wrap, never push an action offscreen.
        title_label.pack(side="left", fill="x", expand=True)
        self.connection = tk.StringVar(value=f"连接本机服务 127.0.0.1:{api.port}…")
        connection_label = ttk.Label(outer, textvariable=self.connection)
        connection_label.pack(anchor="w", pady=(3, 9))
        # A collapsed rule editor must not be the only place an owner learns
        # that durable recurring templates are inert after a service restart.
        self._recurring_resume_button = ttk.Button(outer, command=self.open_recurring_rules)
        self.tabs = ttk.Notebook(outer)
        self.tabs.enable_traversal()
        self.tabs.pack(fill="both", expand=True)
        self.chat_tab = ttk.Frame(self.tabs, padding=8)
        self.tabs.add(self.chat_tab, text=" 对话 ")
        split = ttk.Panedwindow(self.chat_tab, orient="horizontal")
        split.pack(fill="both", expand=True)
        side = ttk.Frame(split, padding=(0, 0, 8, 0))
        conv = ttk.Frame(split, padding=(8, 0, 0, 0))
        split.add(side, weight=1)
        split.add(conv, weight=4)
        self.new_button = ttk.Button(side, text="＋ 新会话", width=0, command=self.new_thread)
        self.new_button.pack(fill="x", pady=(0, 5))
        self._finder_window = None
        ttk.Button(side, text="查找会话…", width=0, command=self.find_thread).pack(fill="x")
        self.threads = tk.Listbox(side, width=22, height=9, exportselection=False)
        self.threads.pack(fill="both", expand=True)
        self.threads.bind("<<ListboxSelect>>", self.select_thread)
        self.threads.bind("<Control-f>", self.find_thread)
        # A long chat title can be clipped in both the rail and the heading.
        # Keep the existing heading/authority string intact, and expose the
        # selected full caption and identity in a bounded read-only reader.
        current_thread = ttk.LabelFrame(side, text="当前会话 · 只读", padding=3)
        current_thread.pack(side="bottom", fill="x", before=self.threads, pady=(4, 0))
        self._current_thread_text = tk.StringVar(value="未选择已保存会话")
        self._current_thread_reader = ttk.Entry(current_thread, width=1,
                                                textvariable=self._current_thread_text,
                                                state="readonly", takefocus=True, exportselection=False)
        self._current_thread_reader.pack(fill="x")
        title_scroll = ttk.Scrollbar(current_thread, orient="horizontal",
                                     command=self._current_thread_reader.xview, takefocus=False)
        self._current_thread_reader.configure(xscrollcommand=title_scroll.set)
        title_scroll.pack(fill="x")
        # Create after the existing list to preserve its earlier keyboard
        # order; the separate entry itself is also reachable by Tab.
        self.new_draft_button = ttk.Button(side, text="＋ 新草稿", width=0, command=self.start_new_draft)
        if root.tk.call("tk", "windowingsystem") == "aqua":
            self.threads.bind("<Command-f>", self.find_thread)
        self.chat_title = tk.StringVar(value="开始与本地助手对话")
        chat_heading = ttk.Frame(conv)
        chat_heading.pack(fill="x")
        chat_title_label = ttk.Label(chat_heading, textvariable=self.chat_title, font=("TkDefaultFont", 12, "bold"))
        chat_title_label.pack(side="left", fill="x", expand=True)
        # Pack interactive controls from the bottom before giving the
        # transcript the remaining height, even with larger toolkit fonts.
        # A disabled Tk Text is skipped by normal focus traversal. Keep the
        # transcript read-only, but let a keyboard reader reach the text,
        # page through it, select/copy it, then continue in either direction.
        self.history = ScrolledText(conv, wrap="word", padx=12, pady=10, width=35, height=1,
                                    state="disabled", takefocus=True)
        # Desktop Ctrl+A (Command+A on Aqua) is a conversation-local read
        # action. Tk on X11 otherwise treats Ctrl+A as start-of-line. The two
        # display newlines after the last row are not part of the message.
        def select_history(_event):
            if not self._transcript_rows or self._transcript_thread != self.chat_id:
                return
            end = self.history.index("end-3c")
            self.history.tag_remove("sel", "1.0", "end")
            self.history.tag_add("sel", "1.0", end)
            self.history.mark_set("insert", end)
            if self.history.tk.call("info", "commands", "::tk::TextAnchor"):
                self.history.mark_set(self.history.tk.call("::tk::TextAnchor", self.history._w), "1.0")
            return "break"
        self.history.bind("<Command-a>" if root.tk.call("tk", "windowingsystem") == "aqua"
                          else "<Control-a>", select_history)
        self.history.bind("<Tab>", self._traverse_history)
        self.history.bind("<Shift-Tab>", lambda event: self.traverse_composer(event, reverse=True))
        if root.tk.call("tk", "windowingsystem") == "x11":
            self.history.bind("<ISO_Left_Tab>", lambda event: self.traverse_composer(event, reverse=True))
        self.history.pack(fill="both", expand=True, pady=7)
        self._transcript_thread, self._transcript_rows = None, ()
        self._live_history = None
        self._latest_pack = {"side": "right", "before": chat_title_label}
        def show_latest():
            # Match the explicit visual jump with a keyboard destination.
            # Each ordinary row ends with two display newlines, before Tk's
            # mandatory final newline. Select from the message, not padding.
            self.history.mark_set("insert", "end-3c")
            self.history.tag_remove("sel", "1.0", "end")
            self.history.see("end")
            self.history.focus_set()
        self._latest_button = ttk.Button(chat_heading, text="查看新消息", width=0, command=show_latest)
        def scroll_history(first, last):
            self.history.vbar.set(first, last)
            if float(last) >= 1.0 and self._latest_button.winfo_manager():
                self._latest_button.pack_forget()
        self.history.configure(yscrollcommand=scroll_history)
        self.proposal_frame = ttk.LabelFrame(conv, text="待确认 · 仅本机", padding=10)
        self.proposal_text = tk.StringVar()
        # A valid follow-up can contain over two thousand characters. A
        # wrapping Label requests the entire height and can clip both the
        # review content and the confirm/reject controls off the pane.
        self.proposal_body = ScrolledText(self.proposal_frame, width=1, height=4, wrap="word",
                                          state="disabled", padx=4, pady=2,
                                          takefocus=True, exportselection=False)
        self.proposal_body.vbar.configure(takefocus=False)
        self.proposal_body.bind("<Tab>", self.traverse_composer)
        self.proposal_body.bind("<Shift-Tab>", lambda event: self.traverse_composer(event, reverse=True))
        if root.tk.call("tk", "windowingsystem") == "x11":
            self.proposal_body.bind("<ISO_Left_Tab>", lambda event: self.traverse_composer(event, reverse=True))
        # Reserve the action row before allocating the bounded scroll area.
        # Natural button widths leave room for a receipt check at small widths.
        actionbar = ttk.Frame(self.proposal_frame)
        actionbar.pack(side="bottom", anchor="w", pady=(6, 0))
        self.proposal_body.pack(fill="both", expand=True)
        self.proposal_approve = ttk.Button(actionbar, text="确认创建", width=0,
                                           command=lambda: self.decide_chat_proposal("approve"))
        self.proposal_approve.pack(side="left")
        self.proposal_reject = ttk.Button(actionbar, text="不创建", width=0,
                                          command=lambda: self.decide_chat_proposal("reject"))
        self.proposal_reject.pack(side="left", padx=(6, 0))
        self.proposal_check = ttk.Button(actionbar, text="核对本机记录", width=0, command=self.check_chat_proposal)
        self.uncertain_proposals = {}
        self.proposal_next = ttk.Button(actionbar, text="下一项", width=0, command=self.cycle_chat_proposal)
        self.proposal_next.pack(side="left", padx=6)
        self.chat_proposals = []
        self.proposal_index = 0
        self.proposal_version = 0
        self.tracked_turn_version = 0
        self.tracked_turn = None
        self.unacknowledged_turns = {}
        self._ordinary_draft_claims = {}  # ephemeral, only outstanding submissions
        self.tracked_frame = ttk.LabelFrame(conv, text="未完成的回复", padding=8)
        self.tracked_text = tk.StringVar()
        ttk.Label(self.tracked_frame, textvariable=self.tracked_text, wraplength=460).pack(anchor="w")
        self.retry_button = ttk.Button(self.tracked_frame, text="继续这条回复", command=self.retry_turn)
        self.retry_button.pack(anchor="w", pady=(4, 0))
        # Use the user's native text metrics/colors, including high-contrast themes.
        # These tags only render an empty transcript; stored messages are untouched.
        from tkinter import font as tkfont
        base_font = tkfont.nametofont("TkDefaultFont", root=root)
        size = int(base_font.cget("size"))
        heading_size = size + (1 if size >= 0 else -1) * max(3, abs(size) // 2)
        margin = max(8, base_font.measure("M"))
        self.history.tag_configure("intro-title", font=(base_font.actual("family"), heading_size, "bold"),
                                   spacing1=margin, spacing3=margin, lmargin1=margin, lmargin2=margin)
        self.history.tag_configure("intro-body", font="TkDefaultFont", spacing3=margin,
                                   lmargin1=margin, lmargin2=margin, rmargin=margin)
        self._intro_snapshot_ok = False
        # A lost/unverified automatically created destination is not a safe
        # reason to create another chat. Only an explicit destination choice
        # can retire this page-memory gate.
        self._explicit_unbound_draft = False
        self._first_offline_pending = None  # in-memory exact owner action, never auto-replayed
        self._first_offline_draft_edited = False
        self._restoring_chat_draft = False
        self._first_offline_epoch_retired = False
        self._first_offline_abandoned = False
        self._auto_create_unconfirmed = False
        self._intro_key = self._intro_owner = self._intro_button = None
        self.history.tag_configure("speaker", foreground="#24588f", spacing1=8)
        self._init_chat_attachments(conv, history_before=chat_title_label)
        # A selection in another pane/window must not erase a pending draft edit.
        self.compose = tk.Text(conv, height=4, width=22, wrap="word", padx=6, pady=4,
                               undo=True, exportselection=False)
        self.attachment_area.pack_configure(side="bottom", before=self.history.frame)
        self.compose.pack(side="bottom", fill="x", before=self.attachment_area)

        # Chat text is multiline on Enter, but Tab must reach the other controls.
        self.compose.bind("<Tab>", self.traverse_composer)
        self.compose.bind("<Shift-Tab>", lambda event: self.traverse_composer(event, reverse=True))
        if root.tk.call("tk", "windowingsystem") == "x11":
            self.compose.bind("<ISO_Left_Tab>", lambda event: self.traverse_composer(event, reverse=True))
            # On X11 the Text class maps Ctrl+A to beginning-of-line. A
            # desktop select-all followed by typing should replace the draft,
            # not leave its earlier instructions in the composer.
            self.compose.bind("<Control-a>", self._select_all_chat_text)
        self.compose.bind("<Control-Return>", lambda e: self.send_key())
        self.compose.bind("<KeyRelease>", lambda _: self._sync_mixed_field_example(), add="+")
        # Repaint callbacks alone cannot fence edit-then-undo or a late
        # input-method commit in the reused composer.
        self._relation_edit_trace = root.register(self._relation_editor_changed)
        root.tk.call("trace", "add", "execution", str(self.compose), "enter", self._relation_edit_trace)
        self.tabs.bind("<<NotebookTabChanged>>", lambda _event: self._relation_tab_changed(), add="+")
        root.bind("<Unmap>", self._relation_unmapped, add="+")
        for gesture in ("<<Paste>>", "<<Cut>>", "<<Undo>>", "<<Redo>>"):
            self.compose.bind(gesture, lambda _: self.root.after_idle(self._sync_mixed_field_example), add="+")
        if root.tk.call("tk", "windowingsystem") == "x11":
            self.compose.bind("<<Paste>>", self._replace_selected_chat_paste, add="+")
        if sys.platform == "darwin":
            self.compose.bind("<Command-Return>", lambda e: self.send_key())
        self.turn_receipt_button = ttk.Button(conv, text="核对上一条消息是否已保存",
                                              command=self.check_turn_receipt)
        footer = ttk.Frame(conv)
        footer.pack(side="bottom", fill="x", pady=(5, 0), before=self.compose)
        self.proposal_timezone = tk.StringVar(value=os.environ.get("TZ", ""))
        self.tz_row = ttk.Frame(footer)
        ttk.Label(self.tz_row, text="提醒时区").pack(side="left", padx=(0, 4))
        ttk.Entry(self.tz_row, width=16, textvariable=self.proposal_timezone).pack(side="left")
        # On compact HiDPI desktops the theme's default button width can be
        # much wider than these Chinese labels. Give actions their natural
        # width and allocate them before the optional keyboard hint.
        self._chat_shortcut = ttk.Label(footer, text="Ctrl + Enter 发送")
        self.send_button = ttk.Button(footer, text="发送", width=0, command=self.send)
        self.send_button.pack(side="right")
        self.chat_only_button = ttk.Button(footer, text="仅聊天", width=0, command=self.chat_only)
        self.chat_only_button.pack(side="right", padx=(0, 8))
        self._chat_shortcut.pack(side="left")
        # Tk's tab traversal follows widget creation, not pack order. Keep
        # compose -> timezone -> Send -> Only Chat before the separate route.
        self.first_offline_button = ttk.Button(conv, text="离线发送普通文字", command=self.first_offline_send)
        self.first_offline_abandon_button = ttk.Button(
            conv, text="放下核对，不重发…", command=self._abandon_first_offline)
        self.first_offline_expired_label = ttk.Label(
            conv, text="本机服务已变化，旧首发无法核对，可能已保存。", wraplength=300)

        compact = False
        paired_word_preview = False
        heading_status = None
        layout_pending = False
        last_sash_budget = None

        def linespace(widget):
            return int(root.tk.call("font", "metrics", widget["font"], "-linespace"))

        def fit_chat():
            nonlocal compact, paired_word_preview, heading_status, layout_pending, last_sash_budget
            layout_pending = False
            word_open = bool(self.attachment_word_actions.winfo_manager())
            table_open = bool(self.attachment_table_actions.winfo_manager())
            receipt_open = bool(self._attachment_read_actions.winfo_manager())

            # Give a compact chat room for the visible result actions and
            # their pickers. Adjust only for a new width or metric budget,
            # not a user's drag.
            width = split.winfo_width()
            if 1 < width < 800:
                word_width = (sum(b.winfo_reqwidth() for b in self.attachment_word_buttons) + 4
                              if word_open else 0)
                source_width = (self.attachment_table_choice.winfo_reqwidth()
                                + self.attachment_table_read.winfo_reqwidth() + 4
                                if table_open and self.attachment_table_choice.winfo_manager() else 0)
                read_buttons = [b for b in (self.attachment_receipt, self.attachment_relation_followup)
                                if b.winfo_manager()]
                read_width = sum(b.winfo_reqwidth() for b in read_buttons) + (4 if len(read_buttons) == 2 else 0)
                left_min = max(132, self.new_button.winfo_reqwidth() + 8)
                limit = max(left_min, width - max(self.compose.winfo_reqwidth(), word_width,
                                                  source_width, read_width) - 38)
                budget = (width, limit)
                if budget != last_sash_budget and split.sashpos(0) > limit:
                    split.sashpos(0, limit)
                last_sash_budget = budget
            else:
                last_sash_budget = None

            # Reconstruct the normal and compact requests from the actual
            # font metrics and padding deltas, not a fixed height breakpoint.
            extra_wide = 2 * ((10 - 2) + (7 - 2) + (4 - 1) + linespace(self.compose)) + 8
            if self.attachment_tray.winfo_manager():
                extra_wide += 3 + 2 * linespace(self.attachment_card) + (2 if word_open else 0)
            toolbar_height = self.attachment_bar.winfo_reqheight()
            full_needed = conv.winfo_reqheight() + (toolbar_height - 1 if self._attachment_results_only else 0)
            picker, preview = self.attachment_picker_bar, self.attachment_card.frame
            if paired_word_preview and word_open:
                # The natural vertical height is the decision baseline whether
                # the selector and the preview currently share a row or not.
                full_needed += min(picker.winfo_reqheight(), preview.winfo_reqheight())
            if heading_status is not None:
                full_needed += status_label.winfo_reqheight() + (2 if tight_chrome else 7)
            short_needed = full_needed if compact else full_needed - extra_wide
            short = conv.winfo_height() < short_needed + extra_wide

            # In a short results view, defer attachment management to the
            # visible Return to attachments action. Never hide a draft,
            # repair controls, or a toolbar that currently has keyboard focus.
            focused = root.focus_get()
            while focused is not None and focused is not self.attachment_bar:
                focused = focused.master
            has_draft = (bool(self.attachment_drafts.get(self.chat_id)) or self.chat_id in self.attachment_pending
                         or bool(self.attachment_resume_rows.get(self.chat_id)))
            result_view = ((word_open or receipt_open) and conv.winfo_height() < short_needed
                           and not has_draft and focused is not self.attachment_bar)
            if result_view != self._attachment_results_only:
                self._attachment_results_only = result_view
                self._label_attachment_history()
                self.attachment_toolbar.pack_propagate(not result_view)
                if result_view:
                    self.attachment_toolbar.configure(height=1)
                    self.attachment_bar.pack_forget()
                else:
                    self.attachment_bar.pack(fill="x")
            elif result_view:
                self._label_attachment_history()
            # The Tk geometry request already includes the native
            # scrollbar, borders and text-field minimum. A fixed width
            # percentage here would reject perfectly usable peer columns:
            # TkTextFont (used by the picker) may come from the initial
            # display DPI even after the owner changes the current scale.
            # Only use stacked content when the native minima cannot fit.
            tray_width = self.attachment_tray.winfo_width()
            beside = bool(root.tk.call("tk", "windowingsystem") == "x11"
                          and word_open and result_view and picker.winfo_manager()
                          and tray_width >= picker.winfo_reqwidth() + preview.winfo_reqwidth() + 8)
            if beside != paired_word_preview:
                paired_word_preview = beside
                if beside:
                    # Keep the same picker, evidence reader and actions; GTK/Tk
                    # fonts can make stacking all three taller than the viewport.
                    # Pack the two original save actions across the full bottom
                    # first, then let the preview use the remaining row width.
                    self.attachment_word_actions.pack_configure(side="bottom", before=picker)
                    picker.pack_configure(side="left", fill="y")
                    preview.pack_configure(side="left", fill="both", expand=True, padx=(8, 0))
                else:
                    preview.pack_configure(side="top", fill="x", expand=False, padx=0)
                    if picker.winfo_manager():
                        picker.pack_configure(side="top", fill="x", before=preview)
                    if word_open:
                        self.attachment_word_actions.pack_configure(side="top", after=preview)
            # Share the chat heading instead of taking a whole line from the
            # preview. Long statuses stay accessible in a selectable native
            # field; the full chat name remains in the existing thread reader.
            # Other tabs always retain their ordinary global status.
            dock = None
            if beside and self.tabs.select() == str(self.chat_tab):
                natural = sum(w.winfo_reqwidth() for w in chat_heading.pack_slaves()
                              if w not in (status_label, status_reader))
                dock = (status_label if chat_heading.winfo_width() >= natural + status_label.winfo_reqwidth() + 6
                        else status_reader)
            if dock is not heading_status:
                heading_status = dock
                if dock is status_reader:
                    status_label.pack_forget()
                    status_reader.pack(side="right", before=chat_title_label, padx=(0, 6))
                else:
                    status_reader.pack_forget()
                    if dock is status_label:
                        status_label.pack(in_=chat_heading, side="right", before=chat_title_label, padx=(0, 6), pady=0)
                    else:
                        status_label.pack(in_=outer, side="bottom", before=self.tabs, anchor="w",
                                          padx=0, pady=(2 if tight_chrome else 7, 0))
            if short == compact:
                return
            compact = short
            self.history.configure(pady=2 if compact else 10)
            self.history.pack_configure(pady=2 if compact else 7)
            self.attachment_area.pack_configure(pady=(0, 0 if compact else 4))
            self.attachment_card.pack_configure(pady=(0 if compact else 3, 0))
            footer.pack_configure(pady=(1 if compact else 5, 0))
            self.compose.configure(height=2 if compact else 4, pady=1 if compact else 4)
            self.attachment_card.configure(height=2 if compact else 4)
            for button in self.attachment_word_buttons:
                button.grid_configure(pady=(0 if compact else 2, 0))
                if root.tk.call("tk", "windowingsystem") == "x11":
                    # Keep both full titles on one row at large text sizes
                    # before spending a second row on horizontal padding.
                    button.configure(padding=(1, 2) if compact else "")

        def schedule_chat_layout(_event):
            nonlocal layout_pending
            if not layout_pending:
                layout_pending = True
                root.after_idle(fit_chat)

        for widget in (split, conv, chat_heading, self.history.frame, self.attachment_area, self.attachment_card,
                       self.attachment_word_actions, *self.attachment_word_buttons, self.attachment_picker_bar,
                       self._attachment_read_actions, self.attachment_table_actions, self.attachment_table_choice,
                       self.attachment_table_read, self.compose, footer):
            widget.bind("<Configure>", schedule_chat_layout, add="+")

        self.make_panel("memory", "记忆", "查找你主动保存的本机记忆，多个词用空格隔开。修改或删除不影响已有聊天。", [("新增记忆", self.add_memory), ("编辑所选", self.edit_memory), ("删除所选", self.del_memory)])
        self.make_panel("reminders", "提醒", "按本机时间添加提醒。本地服务须保持运行。", [("新建提醒", self.add_reminder), ("撤回所选", self.cancel_reminder),
                ("周期提醒…", self.open_recurring_rules)])
        self.make_panel("followups", "跟进", "选中事项，按回车或双击读下一步；Esc 返回列表。",
                        [("新建跟进", self.add_followup), ("查看关联提醒", self._open_followup_reminder),
                         ("完成所选", self.complete_followup)])
        self.make_panel("alerts", "通知", "提醒、任务结果和本机文件变更显示在这里。",
                        [("查看来源", self.open_alert_source), ("标为已读", self.dismiss_alert),
                         ("准备监视目录", self.prepare_file_watch), ("监视文件", self.arm_file_watch),
                         ("停止监视", self.stop_file_watch)])
        self.make_panel("actions", "文件写入", "先核对完整正文与绝对路径。仅在本机交付目录新建文件，不覆盖、不发送。",
                        [("批准并写入 / 重试", lambda: self.decide_write(True)),
                         ("拒绝写入", lambda: self.decide_write(False)),
                         ("核对本机记录", self.refresh)])
        self.make_panel("drafts", "待确认草稿", "核对草稿全文后再决定是否批准。", [("新建草稿", self.add_draft), ("生成写入预览", self.preview_write), ("批准所选", lambda: self.approve(True)), ("拒绝所选", lambda: self.approve(False))])
        self.status = tk.StringVar(value="正在读取工作台…")
        status_label = ttk.Label(outer, textvariable=self.status, wraplength=860)
        status_label.pack(side="bottom", anchor="w", pady=(7, 0), before=self.tabs)

        status_reader = ttk.Entry(chat_heading, width=12, state="readonly", takefocus=True,
                                  exportselection=False, textvariable=self.status)
        status_label.bind("<Configure>", schedule_chat_layout, add="+")
        self.tabs.bind("<<NotebookTabChanged>>", schedule_chat_layout, add="+")
        self._workspace_style = _style_native_workspace(self, outer, top, side, conv, connection_label, status_label)
        self.tabs.bind("<Configure>", self._fit_native_tab_labels, add="+")
        tight_chrome = False

        def wrap_compact_title(event):
            # Use Tk's actual remaining width (including native DPI and
            # button padding), not a character count or fixed pixel cutoff.
            if tight_chrome and event.width > 4:
                available = event.width - 4
                if int(title_label.cget("wraplength")) != available:
                    title_label.configure(wraplength=available)

        title_label.bind("<Configure>", wrap_compact_title, add="+")

        def show_connection(*_):
            # Collapse the address, not the model status. An existing thread's
            # transcript has no onboarding hint; configured is not connected.
            connected = self.connection.get().startswith("127.0.0.1:")
            if self._workspace_style:
                display = self.connection.get()
                connection_label.configure(text=("本机服务已连接  ·  " + display.partition("  ·  ")[2]
                                                 if connected else display))
            if tight_chrome and connected:
                model = self.snapshot.get("model_enabled")
                title_label.configure(font="TkHeadingFont",
                                      wraplength=max(0, title_label.winfo_width() - 4),
                                      text=("模型已配置 · 未检查连通性" if model is True else
                                          "本机已连 · 模型未启用" if model is False else
                                          "本机已连 · 模型状态未确认"))
                connection_label.pack_forget()
            else:
                title_label.configure(text="Dottttt   个人助手", wraplength=0,
                                      font=("TkDefaultFont", 16, "bold"))
                if not connection_label.winfo_manager():
                    connection_label.pack(anchor="w", before=self.tabs if heading_status is not None else status_label,
                                          pady=(3, 3 if tight_chrome else 9))

        connection_var = self.connection
        connection_trace = connection_var.trace_add("write", show_connection)

        def release_connection_trace(event):
            if event.widget is root:
                connection_var.trace_remove("write", connection_trace)

        root.bind("<Destroy>", release_connection_trace, add="+")
        # The launcher may release a stopped view's fields before the native
        # root is destroyed. Bind its exact mailbox/registry here without
        # depending on those fields, or holding the root/view in a new cycle.
        from weakref import ref
        root_owner = ref(root)
        result_inbox, result_callbacks = self.inbox, self._result_callbacks

        def retire_result_delivery(event):
            owner = root_owner()
            if owner is not None and event.widget is owner:
                # Descendant dialogs also generate Destroy events. Only
                # actual root teardown retires this UI delivery, on Tk's thread.
                result_inbox.retire()
                result_callbacks.clear()

        root.bind("<Destroy>", retire_result_delivery, add="+")

        def fit_window_chrome(event):
            nonlocal tight_chrome
            if event.widget is not root:
                return
            short_window = event.height < 570
            if short_window == tight_chrome:
                return
            tight_chrome = short_window
            # Reserve one row for the toolbar, never a second row taken from
            # the actual conversation. Stock ttk widths resume on taller views.
            for button in (file_button, refresh_button, self.mobile_button):
                button.configure(width=0 if tight_chrome else "")
            if self._workspace_style:
                top.configure(padding=(10 if tight_chrome else 14, 2 if tight_chrome else 7))
            outer.configure(padding=(14, 3 if tight_chrome else 14))
            self.chat_tab.configure(padding=(8, 4 if tight_chrome else 8))
            if connection_label.winfo_manager():
                connection_label.pack_configure(pady=(3, 3 if tight_chrome else 9))
            if heading_status is None:
                status_label.pack_configure(pady=(2 if tight_chrome else 7, 0))
            show_connection()

        root.bind("<Configure>", fit_window_chrome, add="+")
        if sys.platform == "win32" and root.tk.call("tk", "windowingsystem") == "win32":
            from windows_tk_startup_geometry import schedule_startup_fit
            schedule_startup_fit(root)
        self.write_history([])
        self.update_controls()
        # Set the initial target inside this window; never force the OS to focus it
        # or change focus on refresh, when a dialog or another tab may be active.
        if root.focus_get() in (None, root):
            self.compose.focus_set()
        self.root.after(50, self.pump)
        self.root.after(0, lambda: self.refresh(True))
        self.root.after(7000, self.tick)

    def _fit_native_tab_labels(self, _event=None):
        """Trade horizontal padding for full labels, not for a smaller font."""
        if not getattr(self, "_workspace_style", False):
            return  # Keep system themes native.
        tabs = self.tabs
        if str(tabs.cget("style")) not in ("Work.TNotebook", "Compact.Work.TNotebook"):
            return
        pages = tabs.tabs()
        font = self.ttk.Style(tabs).lookup("Work.TNotebook.Tab", "font") or "TkDefaultFont"
        # Work tabs have 8px of padding and a 1px focus ring on either side.
        needed = sum(tabs.tk.getint(tabs.tk.call("font", "measure", font, tabs.tab(page, "text"))) + 18
                     for page in pages)
        wanted = "Compact.Work.TNotebook" if tabs.winfo_width() < needed else "Work.TNotebook"
        if str(tabs.cget("style")) != wanted:
            tabs.configure(style=wanted)

    def open_mobile_devices(self):
        from mobile_pairing_dialog import MobilePairingDialog

        if self._mobile_dialog is not None and self._mobile_dialog.winfo_exists():
            self._mobile_dialog.deiconify()
            self._mobile_dialog.lift()
            return
        access = self._mobile_thread_access
        self._mobile_dialog = MobilePairingDialog(
            self.root, self._mobile_pairing,
            select_thread=None if access is None else lambda phone: access.select(phone, self.chat_id),
        )

    def make_panel(self, key, title, hint, actions):
        from tkinter.scrolledtext import ScrolledText
        frame = self.ttk.Frame(self.tabs, padding=12)
        self.tabs.add(frame, text=f" {title} ")
        if key == "reminders":
            self._reminder_summary = self.ttk.Label(frame, text="提醒状态待核对 · 本机服务须保持运行", justify="left")
            self._reminder_summary.configure(anchor="w")
            self._reminder_summary.pack(fill="x")
            self._reminder_overview_text = str(self._reminder_summary.cget("text"))
            self._reminder_summary.bind("<Configure>", self._fit_reminder_summary)
        else:
            self.ttk.Label(frame, text=hint).pack(anchor="w")
        if key == "memory":
            search_bar = self.ttk.Frame(frame)
            search_bar.pack(fill="x", pady=(8, 0))
            self.ttk.Label(search_bar, text="查找记忆").pack(side="left", padx=(0, 6))
            self._memory_query = self.tk.StringVar(master=frame)
            self._memory_search_entry = self.ttk.Entry(search_bar, textvariable=self._memory_query, width=20)
            self._memory_search_entry.pack(side="left", fill="x", expand=True)
            self.ttk.Button(search_bar, text="清除查找", command=lambda: self._memory_query.set("")).pack(side="left", padx=4)
            self._memory_count = self.ttk.Label(search_bar)
            self._memory_count.pack(side="left")
            self._memory_rows = []
            from weakref import ref
            query, owner = self._memory_query, ref(self)
            def redraw(*_):
                view = owner()
                if view is not None:
                    view.fill_panel("memory")
            trace = query.trace_add("write", redraw)
            def stop_search():
                # The host may release the view before destroying its widgets,
                # or destroy the widgets first. Unregister exactly once on Tk.
                nonlocal query
                if query is not None:
                    query.trace_remove("write", trace)
                    query = None
            self._stop_memory_search = stop_search
            path = str(frame)
            frame.bind("<Destroy>", lambda event: stop_search() if str(event.widget) == path else None)
        bar = self.ttk.Frame(frame)
        bar.pack(fill="x", pady=8)
        buttons = []
        for text, fn in actions:
            button = self.ttk.Button(bar, text=text, command=fn)
            button.pack(side="left", padx=(0, 6))
            buttons.append(button)
        if key == "memory":
            self._memory_new_button = buttons[0]
            self._memory_create_notice = self.ttk.Label(frame, wraplength=600, justify="left")
            self._memory_buttons = buttons[1:]
            self._memory_change_notice = self.ttk.Button(frame, command=self._review_memory_changes)
            for button in self._memory_buttons:
                button.configure(state="disabled")
        if key == "reminders":
            self._reminder_new_button, self._cancel_plan_button, self._recurring_button = buttons
            for button in buttons:
                button.configure(width=0)
            self._earliest_reminder_id = None
            self._earliest_reminder_button = self.ttk.Button(
                bar, text="查看最早", width=0, state="disabled", command=self._view_earliest_reminder)
            self._earliest_reminder_button.pack(side="left")
            self._reminder_create_notice = self.ttk.Label(frame, wraplength=600, justify="left")
            self._cancel_plan_button.configure(state="disabled")
        if key == "followups":
            self._followup_new_button, self._followup_plan_button, self._followup_complete_button = buttons
            self._followup_complete_button.configure(state="disabled")
            self._followup_plan_button.configure(state="disabled")
            self._followup_create_notice = self.ttk.Label(frame, wraplength=600, justify="left")
        if key == "alerts":
            self._open_alert_button, self._dismiss_alert_button = buttons[:2]
            self._open_alert_button.configure(state="disabled")
            self._dismiss_alert_button.configure(state="disabled")
        if key == "actions":
            self._write_buttons = buttons
            for button in buttons:
                button.configure(state="disabled")
        if key == "drafts":
            self._draft_new_button, self._preview_create_button = buttons[:2]
            self._draft_decision_buttons = buttons[2:]
            for button in self._draft_decision_buttons:
                button.configure(state="disabled")
            self._draft_create_notice = self.ttk.Label(frame, wraplength=600, justify="left")
            self._preview_create_notice = self.ttk.Label(frame, wraplength=600, justify="left")
        box = self.tk.Listbox(frame, height=7, exportselection=False)
        box.pack(fill="x")
        detail = ScrolledText(frame, wrap="word", height=4, width=40, state="disabled", padx=8, pady=8)
        detail.pack(fill="both", expand=True, pady=(8, 0))
        if key in ("followups", "alerts"):
            for control in buttons:
                control.configure(width=0)
        if key in ("followups", "alerts", "memory", "drafts"):
            # The compact screen needs space for both windows: a seven-row
            # list at large DPI can leave less than four visible lines of
            # detail. Size the list against the actual allocated reading area,
            # preserving current content, font, and keyboard selection.
            pinned = None
            def fit_record_list(event):
                nonlocal pinned
                if not box.winfo_ismapped() or not detail.winfo_ismapped():
                    return
                if event.widget is box and pinned is not None:
                    index, ident = pinned
                    pinned = None
                    if box.curselection() == (index,) and box._row_ids[index] == ident:
                        box.see(index)
                current = max(1, int(box.cget("height")))
                edges = 2 * (int(box.cget("highlightthickness")) + int(box.cget("borderwidth")))
                row = max(1, (box.winfo_reqheight() - edges) // current)
                line = max(1, int(detail.tk.call("font", "metrics", detail.cget("font"), "-linespace")))
                inset = 2 * sum(int(detail.cget(k)) for k in ("pady", "borderwidth", "highlightthickness"))
                available = box.winfo_height() + detail.winfo_height() - edges - inset
                count = max(2, min(7, (available - 6 * line) // row))
                if current != count:
                    chosen = box.curselection()
                    if key in ("memory", "drafts") and count < current and chosen and box.bbox(chosen[0]):
                        # Tk still uses the old viewport until the next geometry event.
                        # Restore only the same previously visible, still-selected ID.
                        pinned = (chosen[0], box._row_ids[chosen[0]])
                    box.configure(height=count)
            for widget in (box, detail):
                widget.bind("<Configure>", fit_record_list, add="+")
                widget.bind("<Map>", fit_record_list, add="+")
        if key in ("memory", "reminders", "followups", "alerts", "drafts", "actions"):
            # Navigate from the chosen record to its read-only text, not the
            # scrollbar. Tab must also leave a Text widget without editing it.
            detail.configure(takefocus=True, exportselection=False)
            detail.vbar.configure(takefocus=False)
            detail.bind("<Tab>", self.traverse_composer)
            detail.bind("<Shift-Tab>", lambda event: self.traverse_composer(event, reverse=True))
            if self.root.tk.call("tk", "windowingsystem") == "x11":
                detail.bind("<ISO_Left_Tab>", lambda event: self.traverse_composer(event, reverse=True))
        if key in ("memory", "reminders", "followups", "drafts") and self.root.tk.call("tk", "windowingsystem") == "x11":
            # Stock X11 Text uses Ctrl+A for line motion. Copy from this reader
            # only; leave Tk's ordinary Ctrl+C and read-only state intact.
            detail.bind("<Control-a>", self._select_all_chat_text)
        if key == "followups":
            def read_step(event, pointer=False):
                chosen = box.curselection()
                row = self.selected_record("followups")
                target = getattr(detail, "_step_entry", None)
                if not chosen or not row or not target or target[0] != row_id(row):
                    return "break"
                if pointer:
                    bounds = box.bbox(chosen[0])
                    if not bounds or not bounds[1] <= event.y < bounds[1] + bounds[3]:
                        return "break"
                detail.tag_remove("sel", "1.0", "end")
                detail.mark_set("insert", target[1])
                detail.see("insert")
                detail.focus_set()
                return "break"

            def back_to_steps(_event):
                box.focus_set()
                return "break"

            box.bind("<Return>", read_step)
            box.bind("<KP_Enter>", read_step)
            box.bind("<Double-Button-1>", lambda event: read_step(event, pointer=True))
            detail.bind("<Escape>", back_to_steps)
        self.panels[key] = (frame, title, box, detail)
        box.bind("<<ListboxSelect>>", lambda _event: self.panel_detail(key))
        if key == "memory":
            # Make the query and its local matches a keyboard round trip,
            # without traversing the intervening create/edit/delete buttons.
            def visit_matches(_event):
                if box.size():
                    selected = box.curselection()
                    pos = selected[0] if selected else 0
                    if not selected:
                        box.selection_set(pos)
                        self.panel_detail("memory")
                    box.activate(pos)
                    box.selection_anchor(pos)
                    box.see(pos)
                    box.focus_set()
                return "break"

            def return_to_query(_event):
                self._memory_search_entry.focus_set()
                return "break"

            self._memory_search_entry.bind("<Down>", visit_matches)
            box.bind("<Escape>", return_to_query)
        if key == "alerts":
            # This contextual action never replaces the ordinary task workbench link.
            self._notice_attachment_button = self.ttk.Button(
                frame, text="回到本会话查看附件结果", command=self._open_notice_attachment)
            self._notice_attachment_visit = None
            frame.bind("<Unmap>", lambda _event: self._close_alert_reader())

    def _init_chat_attachments(self, conversation, *, history_before=None):
        tk, ttk = self.tk, self.ttk
        self.attachment_drafts = {}
        self.attachment_pending = {}
        self._attachment_upload_runs = {}  # Tk-only current frozen request + last exact prefix
        self._attachment_exit_prompt_open = False
        self.attachment_links = {}
        self._attachment_task_link_target = None
        self.attachment_link_version = 0
        self.attachment_history_rows = ()
        self.attachment_history_phase = "hidden"
        self.attachment_history_open = False
        self._attachment_results_only = False
        self.attachment_card_revision = 0
        self._attachment_card_context = None
        self._attachment_receipt_context = None
        self.attachment_word_context = None
        self.attachment_word_dialog = False
        self.attachment_table_context = None
        self._attachment_table_revision = 0
        self._attachment_table_selected = -1
        self._attachment_table_visible = False
        self._attachment_selection_revision = 0
        self.attachment_notices = {}
        self._attachment_picker_issue = None  # visible visit only; never retain failed paths
        self.attachment_resume_rows = {}
        self._attachment_resume_refresh = set()
        self._painted_resume_target = None
        self._attachment_resume_dialog = False
        self._attachment_painted_thread = None
        self._attachment_painted_keys = ()
        result_button_style = "TButton"
        if self.root.tk.call("tk", "windowingsystem") == "x11":
            # Fit the text, not the theme's large toolbar padding, into a
            # desktop result row. Inherit native states, font and colors.
            result_button_style = "AttachmentResult.TButton"
            style = ttk.Style(conversation)

            def set_result_padding(_event=None):
                padding = self.root.tk.splitlist(style.lookup(result_button_style, "padding"))
                if tuple(map(str, padding)) != ("8", "2"):
                    style.configure(result_button_style, padding=(8, 2))

            set_result_padding()
            conversation.bind("<<ThemeChanged>>", set_result_padding, add="+")

        area = self.attachment_area = ttk.Frame(conversation)
        area.pack(fill="x", pady=(0, 4))
        toolbar = self.attachment_toolbar = ttk.Frame(area)
        toolbar.pack(fill="x")
        bar = self.attachment_bar = ttk.Frame(toolbar)
        bar.pack(fill="x")
        self.attach_button = ttk.Button(bar, text="＋ 附件", command=self.choose_chat_attachments, state="disabled")
        self.attach_button.pack(side="left")
        self.attachment_summary = tk.StringVar(value="新建会话后可加入附件")
        summary_label = ttk.Label(bar, textvariable=self.attachment_summary, justify="left")
        summary_label.pack(side="left", padx=(7, 0))

        def fit_first_attachment_hint(_event):
            # A first-time owner must be able to read the sequence before
            # clicking: the new conversation is confirmed before picking files.
            # Keep the action fixed and wrap only its first-run explanation.
            available = bar.winfo_width() - self.attach_button.winfo_reqwidth() - 7
            wrap = max(1, available - 4) if self.chat_id is None and available > 0 else 0
            if summary_label.winfo_pixels(str(summary_label["wraplength"]) or "0") != wrap:
                summary_label.configure(wraplength=wrap)

        bar.bind("<Configure>", fit_first_attachment_hint, add="+")
        self.attach_button.bind("<Configure>", fit_first_attachment_hint, add="+")
        # Match the plain-text workbench caption; no glyph-only affordance.
        self.attachment_link = ttk.Button(bar, text="查看附件任务", command=self.open_chat_attachment_task)
        self.attachment_history_button = ttk.Button(history_before.master if history_before is not None else area,
                                                    text="本会话的附件记录", style=result_button_style,
                                                    command=self.toggle_attachment_history)
        # The chat heading already occupies a row. Share it with the
        # per-conversation history toggle instead of spending another row.
        self._attachment_history_placement = (
            {"side": "right", "before": history_before} if history_before is not None
            else {"anchor": "w", "after": toolbar})
        self._attachment_tray_anchor = toolbar if history_before is not None else self.attachment_history_button
        self.attachment_tray = ttk.Frame(area)
        tray_bar = self.attachment_picker_bar = ttk.Frame(self.attachment_tray)
        tray_bar.columnconfigure(0, weight=1)
        self.attachment_choice = ttk.Combobox(tray_bar, state="readonly", width=17)
        self.attachment_choice.grid(row=0, column=0, sticky="ew")
        self.attachment_choice.bind("<<ComboboxSelected>>", lambda _: self.reset_attachment_card())
        self.attachment_read = ttk.Button(tray_bar, text="查看结果", width=0, style=result_button_style,
                                          command=self.open_attachment_card)
        self.attachment_read.grid(row=0, column=1, padx=(4, 0))
        # The optional native attachment entries own picker rows 2/3.
        # Keep receipt and same-batch review in their own adaptive row so
        # neither stock action can cover an existing local setup/field control.
        self._attachment_read_actions = ttk.Frame(tray_bar)
        self.attachment_receipt = ttk.Button(self._attachment_read_actions,text="查看收件清单",width=0,
                                             style=result_button_style,command=self.open_attachment_receipt)
        self.attachment_relation_followup = ttk.Button(self._attachment_read_actions, text="同批原件再核对…", width=0,
                                                        style=result_button_style, command=self.open_relation_followup)
        self._relation_followup_window = self._relation_followup_scope = None
        for widget in (self._attachment_read_actions, self.attachment_receipt, self.attachment_relation_followup):
            widget.bind("<Configure>", self._fit_attachment_read_actions, add="+")

        def fit_picker(event):
            stacked = event.width < self.attachment_choice.winfo_reqwidth() + self.attachment_read.winfo_reqwidth() + 4
            self.attachment_read.grid_configure(row=int(stacked), column=0 if stacked else 1,
                                               sticky="w", padx=(0, 0) if stacked else (4, 0))

        tray_bar.bind("<Configure>", fit_picker)
        from tkinter.scrolledtext import ScrolledText
        self.attachment_card = ScrolledText(self.attachment_tray, width=1, height=4, wrap="word", state="disabled",
                                           takefocus=True, exportselection=False)
        # One keyboard stop for the read-only text; arrow keys scroll it directly.
        self.attachment_card.vbar.configure(takefocus=False)
        self.attachment_card.bind("<Tab>", self.traverse_composer)
        self.attachment_card.bind("<Shift-Tab>", lambda event: self.traverse_composer(event, reverse=True))
        if self.root.tk.call("tk", "windowingsystem") == "x11":
            self.attachment_card.bind("<ISO_Left_Tab>", lambda event: self.traverse_composer(event, reverse=True))
        self.attachment_card.pack(fill="x", pady=(3, 0))
        self.attachment_word_actions = ttk.Frame(self.attachment_tray)
        self.attachment_word_buttons = tuple(
            ttk.Button(self.attachment_word_actions, text=f"保存{title}…", width=0, style=result_button_style,
                       command=lambda slot=i: self.save_attachment_word(slot))
            for i, title in enumerate(WORD_PAIR_TITLES, 1))
        first, second = self.attachment_word_buttons
        first.grid(row=0, column=0, sticky="w", pady=(2, 0))
        second.grid(row=0, column=1, sticky="w", padx=(4, 0), pady=(2, 0))

        def fit_word_buttons(_event):
            width = self.attachment_word_actions.winfo_width()
            stacked = width < first.winfo_reqwidth() + second.winfo_reqwidth() + 4
            if int(second.grid_info()["row"]) != int(stacked):
                second.grid_configure(row=int(stacked), column=0 if stacked else 1,
                                      padx=(0, 0) if stacked else (4, 0))

        # Font and theme changes can alter button widths without resizing
        # the bar itself. Check both the available and requested widths.
        for widget in (self.attachment_word_actions, first, second):
            widget.bind("<Configure>", fit_word_buttons)
        self.attachment_table_actions = ttk.Frame(self.attachment_tray)
        self.attachment_table_choice = ttk.Combobox(self.attachment_table_actions, state="readonly", width=17)
        self.attachment_table_choice.bind("<<ComboboxSelected>>", self.select_attachment_table)
        self.attachment_table_read = ttk.Button(self.attachment_table_actions, text="核对 Word 表格原文",
                                                width=0, style=result_button_style,
                                                command=self.open_attachment_table)
        self.attachment_table_actions.columnconfigure(0, weight=1)
        self.attachment_table_read.grid(row=0, column=1, padx=(4, 0))

        def fit_table_buttons(_event):
            choice, button = self.attachment_table_choice, self.attachment_table_read
            if not choice.winfo_manager():
                return
            stacked = self.attachment_table_actions.winfo_width() < choice.winfo_reqwidth() + button.winfo_reqwidth() + 4
            if int(button.grid_info()["row"]) != int(stacked):
                button.grid_configure(row=int(stacked), column=0 if stacked else 1,
                                      sticky="w", padx=(0, 0) if stacked else (4, 0))

        for widget in (self.attachment_table_actions, self.attachment_table_choice, self.attachment_table_read):
            widget.bind("<Configure>", fit_table_buttons)
        self.attachment_edit = ttk.Button(bar, text="解锁草稿…", command=self.edit_attachment_draft)
        self.attachment_resume = ttk.Button(bar, text="继续未收齐的附件…", command=self.choose_chat_attachment_resume)
        self.attachment_list_row = ttk.Frame(area)
        self.attachment_list = tk.Listbox(self.attachment_list_row, height=2, width=30, exportselection=False)
        self.attachment_list_row.columnconfigure(0, weight=1)
        self.attachment_list.grid(row=0, column=0, sticky="ew")
        self.attachment_list.bind("<<ListboxSelect>>", lambda _: self.update_controls())
        self.attachment_list.bind("<Delete>", lambda _: self.remove_chat_attachment())
        scroll = ttk.Scrollbar(self.attachment_list_row, command=self.attachment_list.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        across = ttk.Scrollbar(self.attachment_list_row, orient="horizontal", command=self.attachment_list.xview)

        def sync_draft_width(first, last):
            # Distinct originals can share an entire visible prefix. Expose
            # the rest of their existing labels without reading any file.
            across.set(first, last)
            if float(first) > 0 or float(last) < 1:
                if not across.winfo_manager():
                    across.grid(row=1, column=0, sticky="ew")
            elif across.winfo_manager():
                across.grid_remove()

        self.attachment_list.configure(yscrollcommand=scroll.set, xscrollcommand=sync_draft_width)
        edit_actions = ttk.Frame(self.attachment_list_row)
        edit_actions.grid(row=0, column=2, padx=(6, 0))
        self.attachment_remove = ttk.Button(edit_actions, text="移除所选", width=0, command=self.remove_chat_attachment)
        self.attachment_remove.grid(row=0, column=0, columnspan=2, sticky="ew")
        self._attachment_move_buttons = []
        for column, (label, step) in enumerate((("上移", -1), ("下移", 1))):
            button = ttk.Button(edit_actions, text=label, width=0, command=lambda d=step: self._move_chat_attachment(d))
            button.grid(row=1, column=column, sticky="ew", pady=(2, 0))
            self._attachment_move_buttons.append(button)
        self.attachment_examples = ttk.Frame(area)
        self.attachment_field_example = ttk.Button(self.attachment_examples, text="填入字段核对示例", width=0,
                                                   command=self._insert_mixed_field_example)
        self.attachment_relation_plan = ttk.Button(self.attachment_examples, text="按行核对问法…", width=0,
                                                    command=self.open_relation_plan)
        self._painted_field_example = self._painted_relation_plan = None
        self._relation_plan_window = self._relation_plan_scope = None
        self.attachment_notice = tk.StringVar()
        self.attachment_notice_label = ttk.Label(area, textvariable=self.attachment_notice,
                                                   wraplength=490, justify="left")

        def fit_notice(event):
            # ttk includes its style border/padding in the requested width.
            # Use the allocated pane, not a fixed 490px text width that is
            # wider than the pane on some actual CJK/native fonts.
            if event.width > 12:
                width = min(490, event.width - 8)
                if int(self.attachment_notice_label.cget("wraplength")) != width:
                    self.attachment_notice_label.configure(wraplength=width)

        area.bind("<Configure>", fit_notice, add="+")

    @staticmethod
    def _show_attachment_widget(widget, show, **placement):
        if show and not widget.winfo_manager():
            widget.pack(**placement)
        elif not show and widget.winfo_manager():
            widget.pack_forget()

    def _selected_attachment_key(self):
        selection = self.attachment_list.curselection()
        if (self.chat_id == self._attachment_painted_thread and selection
                and 0 <= selection[0] < len(self._attachment_painted_keys)):
            return self._attachment_painted_keys[selection[0]]
        return None

    def _visible_chat_upload_prefix(self,identifier,items):
        view=self._attachment_upload_runs.get(identifier)
        frozen=self.attachment_pending.get(identifier)
        if (view is None or frozen is None or view[0] is not frozen
                or frozen[0].files is not items or not _history_identity(view[2])
                or self.snapshot.get("memory_create_epoch")!=view[2]):
            return None
        return view[3]

    def _apply_chat_upload_progress(self,event):
        view=self._attachment_upload_runs.get(event.thread)
        frozen=self.attachment_pending.get(event.thread)
        if (view is None or frozen is None or view[0] is not frozen
                or view[1]!=event.attempt_id or view[2]!=event.epoch
                or not _history_identity(event.epoch) or self.snapshot.get("memory_create_epoch")!=event.epoch
                or "send" not in self.active or frozen[0].request_id!=event.request_id
                or frozen[0].thread_id!=event.thread or frozen[1]!=[event.task_id]
                or type(event.received) is not int or type(event.expected) is not int
                or not 0<=event.received<=event.expected==len(frozen[0].files)):
            return
        old=view[3]
        if old is not None and (old.task_id!=event.task_id or old.received>=event.received):
            return
        self._attachment_upload_runs[event.thread]=(*view[:3],event)
        if self._thread_visit_current(event.thread,self._attachment_selection_revision):
            self._paint_chat_attachments()

    def _retire_stale_chat_upload_progress(self):
        epoch=self.snapshot.get("memory_create_epoch")
        repaint=False
        for thread,view in tuple(self._attachment_upload_runs.items()):
            if view[2]!=epoch:
                self._attachment_upload_runs.pop(thread,None)
                repaint=repaint or self.chat_id==thread
        return repaint

    def _paint_chat_attachments(self):
        items = self.attachment_drafts.get(self.chat_id, ())
        frozen=self.attachment_pending.get(self.chat_id)
        progress=self._visible_chat_upload_prefix(self.chat_id,items)
        selected = self._selected_attachment_key()
        self._attachment_painted_thread = self.chat_id
        self._attachment_painted_keys = tuple(item.source_key for item in items)
        self.attachment_list.delete(0, "end")
        # Duplicates keep their position in the actual upload order. Only the
        # immediate folder name may help distinguish them; never render a path.
        # This local display projection does not read the filesystem or change a manifest.
        names = tuple(item.filename.casefold() for item in items)
        parents = tuple(Path(item.source_key).parent.name for item in items)
        source_labels = tuple((name, parent.casefold()) for name, parent in zip(names, parents))
        for index, item in enumerate(items):
            size = f"{len(item.data):,} B"
            label = f"{item.filename}  ·  {size}"
            if names.count(names[index]) > 1:
                # Put the disambiguating facts before an arbitrarily long
                # basename; the native list can clip text at its right edge.
                label = item.filename
                parent = parents[index]
                if (parent and parent not in (".", "..") and parent == parent.strip()
                        and len(parent) <= 24 and parent.isprintable() and not any(c in parent for c in "/\\:")
                        and source_labels.count(source_labels[index]) == 1):
                    label = f"{parent} · {label}"
                label = f"第 {index + 1} 份 · {size} · {label}"
            if frozen is not None:
                prefix="已确认收件" if progress is not None and index<progress.received else "待收件确认"
                label=f"{prefix} · {label}"
            self.attachment_list.insert("end", label)
            if item.source_key == selected:
                self.attachment_list.selection_set(index)
                # Tk's Up/Down starts from the active row, not the painted
                # selection. Rebuilding the list resets that cursor/anchor;
                # restore both to the original's exact source key so the next
                # keyboard movement (and Delete) cannot start on another file.
                self.attachment_list.activate(index)
                self.attachment_list.selection_anchor(index)
                self.attachment_list.see(index)
        self.attachment_list.configure(height=max(1, min(3, len(items))))
        self._show_attachment_widget(self.attachment_list_row, bool(items), fill="x",
                                     after=self.attachment_toolbar, pady=(3, 0))
        self._update_attachment_summary()
        self.update_controls()

    def _selected_attachment_task_link(self):
        if not self.attachment_history_open:
            return self.attachment_links.get(self.chat_id)
        # Once the history is visible, no fallback to the last upload receipt.
        # The live combobox selection (not a stale card or a display caption)
        # identifies the chosen batch; an unready list has no chosen target.
        if self.attachment_history_phase != "ready":
            return None
        index = self.attachment_choice.current()
        return self.attachment_history_rows[index] if 0 <= index < len(self.attachment_history_rows) else None

    def _resume_rows_after_known_links(self, identifier, rows):
        # Current task links and resume manifests are independently fetched.
        # An older collecting receipt can arrive after a newer terminal link
        # from another client. Never offer recovery for a known sealed task;
        # omission from the bounded history is NOT proof it has been sealed.
        if self.chat_id != identifier or self.attachment_history_phase != "ready":
            return rows
        states = dict(self.attachment_history_rows)
        return tuple(row for row in rows if states.get(row.task_id, "collecting") == "collecting")

    def _store_resume_rows(self, identifier, rows):
        rows = self._resume_rows_after_known_links(identifier, rows)
        if rows:
            self.attachment_resume_rows[identifier] = rows
        else:
            self.attachment_resume_rows.pop(identifier, None)

    def _visible_resume_rows(self):
        rows = self._resume_rows_after_known_links(self.chat_id, self.attachment_resume_rows.get(self.chat_id, ()))
        if not self.attachment_history_open:
            return rows
        link = self._selected_attachment_task_link()
        if not link or link[1] != "collecting":
            return ()
        return tuple(row for row in rows if row.task_id == link[0])

    def _attachment_task_target(self):
        link = self._selected_attachment_task_link()
        if (not self.chat_id or self.snapshot.get("inline_attachments_enabled") is not True
                or not link or type(link[0]) is not str or not _TASK_ID.fullmatch(link[0])
                or link[1] not in _ATTACH_STATES or link[1] == "collecting"):
            return None
        return self.chat_id, self._attachment_selection_revision, self.attachment_history_open, link[0], link[1]

    def _sync_attachment_task_link(self):
        target = self._attachment_task_target()
        self._attachment_task_link_target = target
        self.attachment_link.configure(text="查看所选任务" if self.attachment_history_open else "查看附件任务")
        self._show_attachment_widget(self.attachment_link, target is not None, side="right", padx=(5, 0))

    def _update_attachment_summary(self):
        identifier = self.chat_id
        items = self.attachment_drafts.get(identifier, ())
        frozen = identifier in self.attachment_pending
        link = self._selected_attachment_task_link()
        if items:
            if frozen:
                progress=self._visible_chat_upload_prefix(identifier,items)
                summary=(f"收件确认 · {progress.received}/{len(items)}" if progress is not None
                         else f"等待收件回执 · {len(items)} 份")
            else:
                summary=f"附件草稿 · {len(items)} / {ATTACHMENT_LIMIT} 份"
        elif link:
            summary = ("所选批次 · " if self.attachment_history_open else "附件任务 · ") + _ATTACH_STATES[link[1]]
        elif self.attachment_history_open:
            summary = "附件记录 · 尚未核对"
        else:
            summary = ("当前服务不支持直接附文件" if self.snapshot.get("inline_attachments_enabled") is not True
                       else ("合为一条任务" if identifier else "先确认新会话，再选择文件"))
        self.attachment_summary.set(summary)
        self._sync_attachment_task_link()
        self._sync_attachment_receipt()
        self._show_attachment_widget(self.attachment_edit, frozen, side="right")
        resume_rows = self._visible_resume_rows()
        # The combobox can already point elsewhere before its selection event.
        # Never let a click on the previously painted button choose a new task.
        self._painted_resume_target = (self.attachment_history_open, tuple(r.task_id for r in resume_rows))
        self.attachment_resume.configure(text=("续传所选批次…" if self.attachment_history_open
                                               else "继续未收齐的附件…"))
        recoverable = not frozen and self.snapshot.get("inline_attachments_enabled") is True and bool(resume_rows)
        self._show_attachment_widget(self.attachment_resume, recoverable, side="right", padx=(5, 0))
        note = self.attachment_notices.get(identifier, "")
        issue = self._attachment_picker_issue
        if (not note and not frozen and issue is not None
                and issue[:2] == (identifier, self._attachment_selection_revision)):
            note = issue[2]
        if not note and items and not frozen:
            note = "尚未提交。草稿只留在当前会话，退出程序后需重选文件。"
            # Relation queries are explicit and only for this two-format
            # intake. The example neither reads field names nor edits a draft.
            if _text_filter_example(items):
                note += "\n若每份都是 UTF-8 纯文本、按行写有“字段：值”，可按完整值精确筛选。"
            elif (2 <= len(items) <= ATTACHMENT_LIMIT
                    and {Path(item.filename).suffix.lower() for item in items} == {".txt", ".xlsx"}):
                note += ("\n按行核对：TXT 用 Tab 分两列、Excel 用 A/B 两列，表头须一致。"
                         f"\n示例（请改写）：逐份核对这{len(items)}份附件中「设备代码」为「X7」的「库位」原文值")
            elif _comparison_draft(items) and any(item.field_table for item in items):
                note += (("\n具名 Word 表只能按行比较：" if any(item.relation_table for item in items)
                          else "\n也可按行比较：") +
                         "Word 用两列表、TXT 用 Tab 两列、Excel 用 A/B 两列（如有），表头须一致。"
                         f"\n示例：逐份比较这{len(items)}份附件中「设备代码」为「X7」的「库位」原文字面及原始类型")
            elif any(item.relation_table for item in items):
                note += "\n具名 Word 表须和 TXT 或 Excel 一起按行比较。请补选另一种格式的原件。"
        elif not note and recoverable:
            note = "只需重选尚未收到的原件，核对后再续传；不会改动新草稿。"
        elif not note and link and link[1] == "collecting" and not frozen:
            note = "此任务仍在收件；还未确认可续传的清单。"
        if frozen and items:
            note=(note+"\n" if note else "")+"收件不等于分析；待确认不表示未送达。"
        self.attachment_notice.set(note)
        self._show_attachment_widget(self.attachment_notice_label, bool(note), fill="x", pady=(3, 0))

    def _mixed_field_example_target(self):
        identifier = self.chat_id
        revision = self._attachment_selection_revision
        items = self.attachment_drafts.get(identifier, ())
        suffixes = {Path(item.filename).suffix.lower() for item in items}
        text_filter = _text_filter_example(items)
        epoch = self.snapshot.get("memory_create_epoch")
        if text_filter and (not self._intro_snapshot_ok or not _history_identity(epoch)
                            or identifier in self.unacknowledged_turns or self.attachment_resume_rows.get(identifier)
                            or self.compose.cget("state") != "normal"):
            return None
        # This is just a draft shortcut into the existing bounded, offline
        # field grammar. Do not examine source bytes, infer a field or send.
        if (not identifier or self.tabs.select() != str(self.chat_tab)
                or not self._thread_visit_current(identifier, revision)
                or self._attachment_painted_thread != identifier
                or tuple(item.source_key for item in items) != self._attachment_painted_keys
                or self.snapshot.get("inline_attachments_enabled") is not True
                or identifier in self.attachment_pending or self._attachment_resume_dialog
                or {"create", "send", "attach-read", "retry-turn"} & self.active
                or not 2 <= len(items) <= ATTACHMENT_LIMIT
                or not (text_filter or (len(suffixes) >= 2 and suffixes <= {".txt", ".docx", ".xlsx"}))
                or any(item.relation_table for item in items)
                or self.compose.get("1.0", "end-1c") != ""):
            return None
        return identifier, revision, epoch, tuple(items), "filter" if text_filter else "field"

    def _relation_plan_target(self):
        identifier, visit = self.chat_id, self._attachment_selection_revision
        items = self.attachment_drafts.get(identifier, ())
        if (not identifier or not self.root.winfo_viewable()
                or self.tabs.select() != str(self.chat_tab)
                or not self._thread_visit_current(identifier, visit)
                or self._attachment_painted_thread != identifier
                or tuple(item.source_key for item in items) != self._attachment_painted_keys
                or not self._intro_snapshot_ok or self.snapshot.get("inline_attachments_enabled") is not True
                or not _history_identity(self.snapshot.get("memory_create_epoch"))
                or identifier in self.attachment_pending or identifier in self.unacknowledged_turns
                or self._attachment_resume_dialog or self.attachment_resume_rows.get(identifier)
                or {"create", "send", "attach-read", "retry-turn"} & self.active
                or self.compose.cget("state") != "normal"
                or not _comparison_draft(items)
                or (any(item.field_table for item in items) and not self._field_table_picker_ready())):
            return None
        return (identifier, visit, self.snapshot["memory_create_epoch"], tuple(items),
                self.compose.get("1.0", "end-1c"))

    @staticmethod
    def _same_relation_plan(left, right, *, draft=True):
        # Keep the actual selected file objects alive until the preview is
        # retired. A repeated filename/digest or same-looking new file is
        # not the selection that opened this review.
        return bool(left is not None and right is not None and left[:3] == right[:3]
                    and len(left[3]) == len(right[3])
                    and all(a is b for a, b in zip(left[3], right[3]))
                    and (not draft or left[4] == right[4]))

    @staticmethod
    def _select_all_chat_text(event):
        editor = event.widget
        end = editor.index("end-1c")
        editor.tag_remove("sel", "1.0", "end")
        editor.tag_add("sel", "1.0", end)
        editor.mark_set("insert", end)
        if editor.tk.call("info", "commands", "::tk::TextAnchor"):
            editor.mark_set(editor.tk.call("::tk::TextAnchor", editor), "1.0")
        return "break"

    def _replace_selected_chat_paste(self, event):
        return self._replace_selected_text_paste(
            event, lambda: (self.chat_id, self._attachment_selection_revision))

    def _replace_selected_text_paste(self, event, context):
        # Stock X11 Text inserts CLIPBOARD beside the selected old instruction.
        # Keep native behavior for no selection and for middle-button PRIMARY.
        editor = event.widget
        def target():
            return (context(), editor.index("insert"),
                    tuple(map(str, editor.tag_ranges("sel"))), editor.get("1.0", "end-1c"))
        if not editor.tag_ranges("sel"):
            return
        before = target()
        try:
            value = editor.clipboard_get()
        except self.tk.TclError:
            return "break"
        # A clipboard owner can take time to answer; do not apply a reply to a
        # different conversation, draft, or selection. Empty data is not Cut.
        if not value or not editor.winfo_exists() or target() != before:
            return "break"
        first, last = before[2]
        editor.edit_separator()
        editor.mark_set("insert", first)
        editor.replace(first, last, value)
        editor.tag_remove("sel", "1.0", "end")
        editor.see("insert")
        editor.edit_separator()
        return "break"

    def _sync_mixed_field_example(self):
        target = self._mixed_field_example_target()
        relation = self._relation_plan_target()
        self._painted_field_example, self._painted_relation_plan = target, relation
        if self._relation_plan_scope is not None and not self._same_relation_plan(self._relation_plan_scope, relation):
            self._dismiss_relation_plan()
        self._show_attachment_widget(self.attachment_examples, target is not None or relation is not None,
                                     fill="x", after=self.attachment_list_row, pady=(2, 0))
        if target is not None:
            label = "填入精确筛选示例" if target[4] == "filter" else "填入字段核对示例"
            if self.attachment_field_example.cget("text") != label:
                self.attachment_field_example.configure(text=label)
        self._show_attachment_widget(self.attachment_field_example, target is not None, side="left")
        if target is not None and self.attachment_relation_plan.winfo_manager():
            self.attachment_field_example.pack_configure(before=self.attachment_relation_plan)
        self._show_attachment_widget(self.attachment_relation_plan, relation is not None, side="left", padx=(4, 0))

    def _relation_editor_changed(self, invocation, _op):
        pending_unbound = (self._first_offline_pending is not None and self.chat_id is None
                           and not self._restoring_chat_draft)
        claimed = not self._restoring_chat_draft and self.chat_id in self._ordinary_draft_claims
        if self._relation_plan_window is None and not pending_unbound and not claimed:
            return
        command = self.root.tk.call("lindex", invocation, 1)
        if command in ("insert", "delete", "replace") or (
                command == "edit" and self.root.tk.call("lindex", invocation, 2) in ("undo", "redo")):
            if claimed:
                self._ordinary_draft_claims.pop(self.chat_id, None)
            if pending_unbound:
                self._first_offline_draft_edited = True
            if self._relation_plan_window is not None:
                self._dismiss_relation_plan()

    def _relation_tab_changed(self):
        # Two queued tab events may both observe the final chat tab.
        # Every actual tab transition retires the earlier review.
        self._dismiss_relation_plan()
        self._dismiss_relation_followup()
        self._retire_attachment_receipt()
        self._sync_mixed_field_example()
        self._sync_relation_followup()
        self._sync_attachment_receipt()

    def _relation_unmapped(self, event):
        if event.widget is self.root:
            self._dismiss_relation_plan()
            self._dismiss_relation_followup()
            self._retire_attachment_receipt()

    def _dismiss_relation_plan(self):
        win, self._relation_plan_window = self._relation_plan_window, None
        self._relation_plan_scope = None
        if win is not None and win.winfo_exists():
            win.destroy()

    def open_relation_plan(self):
        if self._relation_plan_window is not None:
            return
        scope = self._relation_plan_target()
        if (not self._same_relation_plan(scope, self._painted_relation_plan, draft=False)
                or not self.attachment_relation_plan.winfo_viewable()):
            self._sync_mixed_field_example()
            return
        from attachment_row_witness import (propose_row_relation, build_row_relation_query,
                                            build_row_relation_comparison_query)
        count = len(scope[3])
        proposal = propose_row_relation(scope[4], count)
        # A natural sentence is only used to suggest editable values. A
        # missing/ambiguous sentence must never invent or extract labels.
        tk, ttk = self.tk, self.ttk
        win = self._relation_plan_window = tk.Toplevel(self.root)
        self._relation_plan_scope = scope
        win.title("按行核对 · 核对问法")
        win.transient(self.root)
        win.protocol("WM_DELETE_WINDOW", self._dismiss_relation_plan)
        win.bind("<Escape>", lambda _event: self._dismiss_relation_plan())
        def lost(event):
            if event.widget is win and self._relation_plan_window is win:
                self._relation_plan_window = self._relation_plan_scope = None
        win.bind("<Destroy>", lost)
        win.bind("<Unmap>", lambda event: self._dismiss_relation_plan()
                 if event.widget is win and self._relation_plan_window is win else None)
        form = ttk.Frame(win, padding=12)
        form.pack(fill="both", expand=True)
        intro = ttk.Label(form, text=f"本次 {count} 份原件 · 只整理问法，未读取或提交附件。"
                          "\n" + ("已从原稿识别三项，请核对修改。" if proposal is not None else
                                   "未能从原稿识别唯一问法，请填写三项。"),
                          wraplength=365, justify="left")
        intro.pack(anchor="w", fill="x")
        # Equality remains the default only for its original TXT/XLSX
        # combination. Word must not auto-switch to a different operation.
        equality = {Path(item.filename).suffix.lower() for item in scope[3]} == {".txt", ".xlsx"}
        operation = tk.StringVar(win, value="equal" if equality else "")
        choice = ttk.Frame(form)
        choice.pack(fill="x", pady=(4, 0))
        equal_button = ttk.Radiobutton(choice, text=("核对：字面值和原始类型全一致才给值" if equality
                                                     else "核对：当前含 Word，不支持旧等值问法"),
                                       variable=operation, value="equal",
                                       state="normal" if equality else "disabled")
        equal_button.pack(anchor="w")
        ttk.Radiobutton(choice, text="比较：逐份列出字面值和原始类型",
                        variable=operation, value="compare").pack(anchor="w")
        limits = ttk.Label(form, text="两种问法均需每份原件中实体唯一、表头明确；不判断哪份正确或有效。",
                           wraplength=365, justify="left")
        limits.pack(fill="x", pady=(3, 0))
        grid = ttk.Frame(form)
        grid.pack(fill="x", pady=(6, 0))
        grid.columnconfigure(1, weight=1)
        keys = ("entity_field", "entity", "target_field")
        slots = {k: tk.StringVar(win, value=(proposal or {}).get(k, "")) for k in keys}
        edits = []
        for row, (key, title) in enumerate(zip(keys, ("实体列表头", "实体原文值", "目标列表头"))):
            ttk.Label(grid, text=title).grid(row=row, column=0, sticky="w", padx=(0, 5), pady=2)
            edit = ttk.Entry(grid, textvariable=slots[key], width=30)
            edit.grid(row=row, column=1, sticky="ew", pady=2)
            edits.append(edit)
        actions = ttk.Frame(form)
        actions.pack(side="bottom", fill="x", pady=(7, 0))
        preview = ttk.Label(form, wraplength=365, justify="left")
        preview.pack(fill="x", pady=(7, 0))
        explain = ttk.Label(form, text="采用将替换本次输入框的原稿，不会发送。核对后仍须另点发送附件任务。",
                            wraplength=365, justify="left")
        explain.pack(fill="x", pady=(3, 0))

        def fit_plan(event):
            if event.width > 40:
                width = min(365, event.width - 32)
                for label in (intro, limits, preview, explain):
                    if int(label.cget("wraplength")) != width:
                        label.configure(wraplength=width)
        form.bind("<Configure>", fit_plan, add="+")
        def query():
            builder = {"equal": build_row_relation_query if equality else None,
                       "compare": build_row_relation_comparison_query}.get(operation.get())
            return builder({"schema": "relation-plan-proposal/1",
                            **{k: slots[k].get() for k in keys}}, count) if builder else None
        def repaint(*_args):
            text = query()
            preview.configure(text=text or ("包含 Word：请明确选择比较。" if not equality and not operation.get()
                                            else "请填入三个完整原文字面，两个表头不得相同。"))
            adopt.configure(state="normal" if text is not None else "disabled")
        def apply():
            if (self._relation_plan_window is not win or self._relation_plan_scope is not scope
                    or not win.winfo_viewable()
                    or not self._same_relation_plan(scope, self._relation_plan_target())):
                if self._relation_plan_window is win:
                    self._dismiss_relation_plan()
                return
            text = query()
            if text is None or preview.cget("text") != text:
                return
            self._dismiss_relation_plan()
            # A single explicit edit of the still-current draft, never a
            # task start, file read, automatic send, or model approval.
            self.compose.edit_separator()
            self.compose.replace("1.0", "end-1c", text)
            self.compose.edit_separator()
            self.compose.focus_set()
            self.status.set("已采用核对问法。尚未提交附件；请核对后再发送。")
            self._sync_mixed_field_example()
        adopt = ttk.Button(actions, text="采用此问法", command=apply, width=0)
        adopt.pack(side="right")
        ttk.Button(actions, text="取消", width=0, command=self._dismiss_relation_plan).pack(side="right", padx=(0, 6))
        traces = tuple((v, v.trace_add("write", repaint)) for v in (*slots.values(), operation))
        def cleanup(event):
            if event.widget is win:
                for v, token in traces:
                    v.trace_remove("write", token)
        win.bind("<Destroy>", cleanup, add="+")
        repaint()
        win.grab_set()
        edits[0].focus_set()

    def _insert_mixed_field_example(self):
        target = self._mixed_field_example_target()
        if (not self._same_relation_plan(target, self._painted_field_example)
                or not self.attachment_field_example.winfo_viewable()):
            self._sync_mixed_field_example()
            return
        count = "两三四五六七八"[len(target[3]) - 2]
        if target[4] == "filter":
            field = "验收状态"
            example = f"这{count}份附件中，「{field}」等于「通过」的是哪些？"
            status = "已填入筛选示例。请把两处引号中的字段和值改为所需内容；尚未提交附件。"
        else:
            field = "负责人"
            example = f"这{count}份附件的「{field}」是什么？"
            status = "已填入离线字段核对示例。修改字段名后再发送；尚未提交附件。"
        self.compose.insert("1.0", example)
        start = example.index(field)
        end = start + len(field)
        self.compose.tag_remove("sel", "1.0", "end")
        self.compose.tag_add("sel", f"1.{start}", f"1.{end}")
        self.compose.mark_set("insert", f"1.{end}")
        self.compose.focus_set()
        self.status.set(status)
        self._sync_mixed_field_example()

    def _field_table_picker_ready(self):
        entry = getattr(self, "_product_attachment_entry", None)
        if entry is None:
            return False
        # Only a genuinely mounted local owner entry can opt this picker in,
        # never a platform name, HTTP capability flag, or model configuration.
        from ordinary_attachment_model_entry import ProductEntry
        return type(entry) is ProductEntry and entry.local_field_intake_ready(self)

    def _can_start_attachment_thread(self):
        # No file picker or preselected file may exist before a confirmed
        # conversation. This is only an explicit shortcut to the title form.
        return (self.chat_id is None and self._first_offline_pending is None and self._intro_snapshot_ok
                and self.snapshot.get("inline_attachments_enabled") is True
                and isinstance(self.snapshot.get("threads"), list)
                and not self.threads.curselection()
                and not ({"create", "send", "attach-read", "retry-turn"} & self.active)
                and not self.attachment_drafts.get(None) and None not in self.attachment_pending
                and not self.attachment_resume_rows.get(None)
                and None not in self.unacknowledged_turns and not self._attachment_resume_dialog)

    def _confirmed_first_picker_current(self, first):
        identifier, visit, draft = first
        return (self._thread_visit_current(identifier, visit)
                and self.tabs.select() == str(self.chat_tab) and self.root.winfo_viewable()
                and self.compose.get("1.0", "end-1c") == draft
                and self.snapshot.get("inline_attachments_enabled") is True
                and not ({"create", "send", "attach-read", "retry-turn"} & self.active)
                and not self.attachment_drafts.get(identifier)
                and identifier not in self.attachment_pending
                and identifier not in self.unacknowledged_turns and not self._attachment_resume_dialog)

    def choose_chat_attachments(self, *, _first_confirmed=None):
        from tkinter import filedialog
        identifier = self.chat_id
        if identifier is None:
            if (_first_confirmed is None and self._can_start_attachment_thread()
                    and self.tabs.select() == str(self.chat_tab) and self.root.winfo_viewable()):
                self.new_thread(attach_after=True)
            return
        if (self.snapshot.get("inline_attachments_enabled") is not True
                or identifier in self.attachment_pending or {"send", "attach-read"} & self.active):
            return
        if _first_confirmed is not None and not self._confirmed_first_picker_current(_first_confirmed):
            return
        if identifier not in self.attachment_drafts and len(self.attachment_drafts) >= ATTACHMENT_DRAFT_LIMIT:
            self.status.set("已有 8 个会话保留附件草稿，请先在原会话移除或提交。")
            return
        selection = self._attachment_selection_revision
        paths = filedialog.askopenfilenames(
            parent=self.root, title="加入这条消息的原始文件",
            filetypes=[("本机工作台支持的文件", tuple("*" + ext for ext in _ATTACH_EXTENSIONS))])
        if not paths or self.chat_id != identifier:
            return
        if _first_confirmed is not None and not self._confirmed_first_picker_current(_first_confirmed):
            self.status.set("新会话的输入或选择已变化，请重新打开附件选择器。没有读取文件。")
            return
        # A native chooser runs nested Tk callbacks. Returning to the same
        # conversation does not make an earlier picker selection current.
        if selection != self._attachment_selection_revision:
            self.status.set("打开文件选择器后切换过会话，请重新选择附件。")
            return
        existing = self.attachment_drafts.get(identifier, ())
        if isinstance(paths, str):
            paths = self.root.tk.splitlist(paths)
        paths = tuple(paths)
        field_tables = self._field_table_picker_ready()

        def ready(new):
            if any(f.field_table for f in new) and not self._field_table_picker_ready():
                self.status.set("本机字段核对入口不可用，未加入这次选择。")
                return
            if new:
                self.attachment_drafts[identifier] = existing + new
            if self._thread_visit_current(identifier, selection):
                self._attachment_picker_issue = None
            self.attachment_notices.pop(identifier, None)
            if self.chat_id == identifier:
                self._paint_chat_attachments()
                self.status.set("文件已加入草稿，尚未提交。" if new else "所选文件已在当前草稿中。")

        def read_selection():
            try:
                return read_chat_attachments(paths, existing, field_tables=field_tables)
            except _ChatFileReadError as exc:
                raise ClientError(f"本次选择第 {exc.position} / {len(paths)} 个：{exc}"
                                  " 修正后点「＋ 附件」，重新选择本次整组文件。") from None

        def failed(message):
            if self._thread_visit_current(identifier, selection):
                self._attachment_picker_issue = (identifier, selection, message)
                self._update_attachment_summary()
                self.status.set(message)

        self.run("attach-read", read_selection, ready,
                 on_error=failed, notice="正在读取你选择的文件；尚未提交…")

    def _move_chat_attachment(self, step):
        # Reorder only existing, unsubmitted objects in this visible draft. Never
        # reopen a source or reinterpret an already frozen manifest/retry.
        identifier = self.chat_id
        items = self.attachment_drafts.get(identifier, ())
        selected = self._selected_attachment_key()
        if (step not in (-1, 1) or selected is None or identifier in self.attachment_pending
                or self._attachment_resume_dialog or {"create", "send", "attach-read", "retry-turn"} & self.active
                or self.snapshot.get("inline_attachments_enabled") is not True
                or self.tabs.select() != str(self.chat_tab) or not self.attachment_list.winfo_viewable()
                or not self._thread_visit_current(identifier, self._attachment_selection_revision)
                or tuple(item.source_key for item in items) != self._attachment_painted_keys):
            return
        old = self._attachment_painted_keys.index(selected)
        new = old + step
        if not 0 <= new < len(items):
            return
        ordered = list(items)
        ordered[old], ordered[new] = ordered[new], ordered[old]
        self.attachment_drafts[identifier] = tuple(ordered)
        self._paint_chat_attachments()
        self.status.set(f"已移至第 {new + 1} / {len(items)} 份，尚未提交。")

    def remove_chat_attachment(self):
        identifier = self.chat_id
        selected = self._selected_attachment_key()
        current = self.attachment_drafts.get(identifier, ())
        if (identifier in self.attachment_pending or {"send", "attach-read"} & self.active or selected is None
                or not self._thread_visit_current(identifier, self._attachment_selection_revision)
                or self.tabs.select() != str(self.chat_tab) or not self.attachment_list.winfo_viewable()):
            # The thread Listbox can have changed before its virtual event.
            # A stale remove button/keyboard action must not edit that chat's
            # old staged originals while the new selection is still pending.
            return
        remaining = tuple(item for item in current if item.source_key != selected)
        if len(remaining) == len(current):
            return
        self._attachment_picker_issue = None
        if remaining:
            self.attachment_drafts[identifier] = remaining
        else:
            self.attachment_drafts.pop(identifier, None)
        self.attachment_notices.pop(identifier, None)
        self._paint_chat_attachments()

    def confirm_attachment_exit(self, parent=None):
        """Confirm loss of window-only chat and attachment drafts before explicit exit.

        No original names/bytes, display of draft text, database action or new persistence.
        A hidden service window is not an exit and must never call this gate.
        """
        from tkinter import messagebox, TclError

        def scope():
            # Hold existing references for this one modal; do not read any
            # original data or copy their bytes. Identity, not object-ID
            # reuse or filenames, binds the loss scope across a nested loop.
            drafts = tuple((thread, items) for thread, items in self.attachment_drafts.items()
                           if items and thread not in self.attachment_pending)
            pending = tuple(self.attachment_pending.items())
            # Inactive conversations keep their input in typed; the current
            # widget supersedes its possibly stale cached value. Attachment
            # drafts and unconfirmed batches already have their own warning.
            # Exact text is retained only locally for this modal's loss scope.
            inputs = {**self.typed, self.chat_id: self.compose.get("1.0", "end-1c")}
            # A question can change while its originals (or pending receipt)
            # stay identical. Bind the choice to every unsent text, even when
            # the attachment warning already describes that conversation.
            texts = {thread: value for thread, value in inputs.items() if value.strip()}
            return drafts, pending, "attach-read" in self.active, texts

        def same_rows(old, new):
            return len(old) == len(new) and all(a == b and x is y for (a, x), (b, y) in zip(old, new))

        if self._attachment_exit_prompt_open:
            return False
        before = scope()
        drafts, pending, reading, texts = before
        plain = [thread for thread in texts if not self.attachment_drafts.get(thread)
                 and thread not in self.attachment_pending]
        if not (drafts or pending or reading or plain):
            return True
        try:
            another_dialog = self.root.grab_current() is not None
        except (KeyError, TclError):
            another_dialog = True
        if another_dialog:
            self.status.set("请先关闭当前对话框，再确认退出本机服务。")
            return False
        lines = []
        if plain:
            bound = sum(thread is not None for thread in plain)
            if bound:
                lines.append(f"有 {bound} 个会话保留未发送或尚待核对的文字输入。")
            if None in plain:
                lines.append("还有尚未建立会话的文字输入。" if bound else "有尚未建立会话的文字输入。")
            lines.append("退出后这些窗口内的输入不会保留。若已点过发送，重开后请先核对原会话，避免重复发送。")
        if drafts:
            lines.append(f"有 {len(drafts)} 个会话保留未提交的草稿（共 {sum(len(items) for _, items in drafts)} 份附件）。"
                         "退出后这些附件草稿及未发送的问题不会保留，需要重新选择原件、重新填写。")
        if pending:
            lines.append(f"另有 {len(pending)} 批附件的提交结果尚未确认。若原任务已经登记，退出不会自动撤销。"
                         "重开后请先查看原会话的附件记录或续传清单，避免重复提交。")
        if reading:
            lines.append("仍有原件正在读取或核对；退出将放弃这次尚未完成的选择。")
        lines.append("仍要退出本机服务吗？")
        self._attachment_exit_prompt_open = True
        try:
            confirmed = messagebox.askyesno("确认退出本机服务", "\n\n".join(lines),
                                             parent=parent if parent is not None else self.root,
                                             icon="warning", default=messagebox.NO)
        finally:
            self._attachment_exit_prompt_open = False
        if confirmed is not True:
            return False
        # Modal callbacks can change text or complete an upload/read.
        # Never apply an old confirmation to a changed loss scope.
        after = scope()
        if (after[2] != reading or after[3] != texts
                or not same_rows(drafts, after[0]) or not same_rows(pending, after[1])):
            self.status.set("聊天文字、附件草稿或提交状态已变化，请重新确认退出。")
            return False
        return True

    def _thread_visit_current(self, identifier, revision):
        from tkinter import TclError
        if (getattr(self, "_attachment_selection_revision", None) != revision
                or self.chat_id != identifier):
            return False
        # A listbox can change before its queued selection event updates chat_id.
        # Destroying the native window also retires its outstanding dialogs.
        try:
            row = self.threads.curselection()
        except TclError:
            return False
        return (len(row) == 1 and 0 <= row[0] < len(self.thread_rows)
                and row_id(self.thread_rows[row[0]]) == identifier)

    def edit_attachment_draft(self):
        from tkinter import messagebox
        identifier = self.chat_id
        frozen = self.attachment_pending.get(identifier)
        if not frozen or {"send", "attach-read"} & self.active:
            return
        revision = self._attachment_selection_revision
        if not self._thread_visit_current(identifier, revision):
            return
        proceed = messagebox.askyesno(
            "解锁附件草稿", "修改后再次发送将创建新任务。原任务若已存在，仍保留已收到的附件，不会自动取消。\n\n"
                          "只想恢复原任务时，请用「重试同一任务」。仍要修改吗？", parent=self.root)
        if (proceed and self._thread_visit_current(identifier, revision)
                and self.attachment_pending.get(identifier) is frozen):
            self.attachment_pending.pop(identifier)
            self._attachment_upload_runs.pop(identifier,None)
            self.attachment_notices.pop(identifier, None)
            self._paint_chat_attachments()
            self.compose.focus_set()

    def send_chat_attachments(self, identifier, text):
        if self.snapshot.get("inline_attachments_enabled") is not True:
            self.status.set("请连接支持直接附件的同一本机服务后重试；草稿已保留。")
            return
        frozen = self.attachment_pending.get(identifier)
        if not frozen:
            if not text or len(text) > 8000:
                self.status.set("写清要处理的问题再发送（1 至 8000 字）。")
                return
            files = self.attachment_drafts.get(identifier)
            if not identifier or not files:
                return
            if any(f.field_table for f in files):
                if not self._field_table_picker_ready():
                    self.status.set("本机字段核对入口不可用；未提交任务。")
                    return
                from attachment_typed_field import field_table_batch
                names = tuple(f.filename for f in files)
                if not field_table_batch(names):
                    self.status.set("此类 Word 表须和 TXT 或 XLSX 一起核对字段。请调整附件；未提交任务。")
                    return
                if any(f.relation_table for f in files) and (not _comparison_draft(files)
                        or not _relation_word_intent_matches(text, names)):
                    self.status.set("具名 Word 表只支持明确的按行比较问法及混合格式；未提交附件。")
                    return
            batch = ChatAttachmentBatch(identifier, text, uuid4().hex, files)
            # The receipt container holds only the task ID returned for THIS
            # frozen request, and is carried across ambiguous retry attempts.
            frozen = batch, []
            self._attachment_picker_issue = None
            self.attachment_pending[identifier] = frozen
        batch, verified_receipt = frozen
        if any(f.field_table for f in batch.files) and not self._field_table_picker_ready():
            self.status.set("本机字段核对入口不可用，未续传。")
            return
        if any(f.relation_table for f in batch.files) and (not _comparison_draft(batch.files)
                or not _relation_word_intent_matches(batch.instruction, tuple(f.filename for f in batch.files))):
            self.status.set("具名 Word 表的原比较任务未核对，未续传。")
            return
        self.attachment_link_version += 1
        self.attachment_notices[identifier] = "正在提交这组附件…"
        # Each explicit attempt starts with no current prefix assertion.
        # A retry's existing receipt read may subsequently confirm a prefix.
        attempt,epoch=uuid4().hex,self.snapshot.get("memory_create_epoch")
        self._attachment_upload_runs[identifier]=(frozen,attempt,epoch,None)
        mailbox=self.inbox
        request_id,expected=batch.request_id,len(batch.files)
        def progress(task_id,ready):
            mailbox.put(_ChatUploadProgress(identifier,request_id,attempt,epoch,task_id,ready,expected))
        self._paint_chat_attachments()

        def received(receipt):
            task_id, state = receipt
            self.attachment_pending.pop(identifier, None)
            self._attachment_upload_runs.pop(identifier,None)
            self.attachment_drafts.pop(identifier, None)
            self.attachment_links[identifier] = (task_id, state)
            self.attachment_notices.pop(identifier, None)
            if self.chat_id == identifier:
                self.compose.configure(state="normal")
                if self.compose.get("1.0", "end-1c").strip() == batch.instruction:
                    self.compose.delete("1.0", "end")
                self._paint_chat_attachments()
                self.status.set(f"已确认收到 {len(batch.files)} 份附件。结果请查看附件任务。")
                self.load_chat_attachment_links(identifier)
            elif self.typed.get(identifier, "").strip() == batch.instruction:
                self.typed.pop(identifier, None)

        def failed(message):
            if verified_receipt:
                self.attachment_links[identifier] = (verified_receipt[0], "collecting")
            self.attachment_notices[identifier] = "尚未确认整组送达。重试会继续同一任务。"
            if self.chat_id == identifier:
                self._paint_chat_attachments()
                self.status.set(message)

        self.run("send", lambda: submit_chat_attachments(self.api, batch, verified_receipt,on_progress=progress),
                 received, on_error=failed, notice="正在将附件作为一条本机任务提交…")

    def load_chat_attachment_resumes(self, identifier):
        if self.snapshot.get("inline_attachments_enabled") is not True:
            return
        key = ("attachment-resumes", identifier)
        if key in self.active:
            # A new read request may be a new same-name conversation visit
            # or a newer progress check while the old HTTP reply is delayed.
            # The old run key will retire before the callback; then obtain
            # exactly one replacement instead of repainting obsolete slots.
            self._attachment_resume_refresh.add(identifier)
            return
        self._attachment_resume_refresh.discard(identifier)
        version = self.attachment_link_version
        epoch = self._attachment_selection_revision

        def received(rows):
            newer = identifier in self._attachment_resume_refresh
            self._attachment_resume_refresh.discard(identifier)
            if (self.chat_id != identifier or "send" in self.active
                    or identifier in self.attachment_pending
                    or self.snapshot.get("inline_attachments_enabled") is not True):
                return
            if (newer or version != self.attachment_link_version
                    or epoch != self._attachment_selection_revision):
                self.load_chat_attachment_resumes(identifier)
                return
            self._store_resume_rows(identifier, rows)
            self._update_attachment_summary()
            self.update_controls()

        api = self.api
        self.run(key, lambda: chat_attachment_resumes(api, identifier),
                 received, on_error=lambda _: received(()))

    def choose_chat_attachment_resume(self):
        from tkinter import simpledialog
        identifier = self.chat_id
        rows = self._visible_resume_rows()
        target = (self.attachment_history_open, tuple(r.task_id for r in rows))
        if (not rows or target != self._painted_resume_target or self._attachment_resume_dialog
                or identifier in self.attachment_pending or {"send", "attach-read"} & self.active):
            return
        # A native dialog pumps Tk events. Coming back to the same thread ID
        # does not revive file selection or confirmation from the old visit.
        revision = self._attachment_selection_revision
        if not self._thread_visit_current(identifier, revision):
            return
        visit = (revision, self.attachment_history_open, self.attachment_card_revision)
        index = 0
        if len(rows) > 1:
            details = "\n".join(f"{i}. {brief(row.instruction, 40)}（剩 {len(row.missing)} 份）"
                                for i, row in enumerate(rows, 1))
            self._attachment_resume_dialog = True
            try:
                choice = simpledialog.askinteger("选择原任务", details + "\n\n输入要续传的任务序号：",
                                                minvalue=1, maxvalue=len(rows), parent=self.root)
            finally:
                self._attachment_resume_dialog = False
            if choice is None:
                return
            index = choice - 1
        self._select_chat_resume_files(rows[index], (), visit)

    def _chat_resume_current(self, candidate, visit):
        revision, expanded, card_revision = visit
        return (self._thread_visit_current(candidate.thread_id, revision)
                and self.attachment_history_open == expanded
                and (not expanded or card_revision == self.attachment_card_revision)
                and self.chat_id not in self.attachment_pending
                and self.snapshot.get("inline_attachments_enabled") is True
                and candidate in self._visible_resume_rows()
                and not ({"send", "attach-read"} & self.active))

    def _select_chat_resume_files(self, candidate, selected, visit):
        from tkinter import filedialog, messagebox
        if not self._chat_resume_current(candidate, visit):
            return
        remaining = candidate.missing[len(selected):]
        self._attachment_resume_dialog = True
        try:
            paths = filedialog.askopenfilenames(
                parent=self.root, title=f"续传原件：第 {candidate.received + len(selected) + 1} 份 {remaining[0][0]}",
                filetypes=[("本机工作台支持的文件", tuple("*" + ext for ext in _ATTACH_EXTENSIONS))])
        finally:
            self._attachment_resume_dialog = False
        if not self._chat_resume_current(candidate, visit):
            return
        if not paths:
            self.status.set("已取消本次续传，没有上传文件。")
            return
        paths = tuple(self.root.tk.splitlist(paths) if isinstance(paths, str) else paths)
        field_tables = self._field_table_picker_ready()

        def verify():
            if len(paths) > len(remaining):
                raise ClientError("请只选择仍缺少的原件，按清单顺序选择。没有上传文件。")
            files = read_chat_attachments(paths, selected, field_tables=field_tables)
            if len(files) != len(paths):
                raise ClientError("请按顺序选择不同的原文件。没有上传文件。")
            return verified_missing_prefix(candidate, selected, files)

        def ready(verified):
            if not self._chat_resume_current(candidate, visit):
                return
            missing = candidate.missing[len(verified):]
            if missing:
                self._attachment_resume_dialog = True
                try:
                    keep_going = messagebox.askyesno(
                        "继续核对其它原件",
                        f"已核对 {len(verified)} 份，尚未上传。下一份：{missing[0][0]}。\n要继续选择吗？",
                        parent=self.root)
                finally:
                    self._attachment_resume_dialog = False
                if keep_going:
                    self._select_chat_resume_files(candidate, verified, visit)
                elif self._chat_resume_current(candidate, visit):
                    self.status.set("已取消本次续传，没有上传文件。")
                return

            filenames = "\n".join(f"{i}. {name}" for i, (name, _) in
                                  enumerate(candidate.missing, candidate.received + 1))
            self._attachment_resume_dialog = True
            try:
                confirmed = messagebox.askyesno(
                    "确认续传原任务",
                    f"原任务：{brief(candidate.instruction, 100)}\n"
                    f"只补传这 {len(verified)} 份已核对的原件，不会重复上传已收到的文件：\n\n{filenames}",
                    parent=self.root)
            finally:
                self._attachment_resume_dialog = False
            if self._chat_resume_current(candidate, visit):
                if confirmed:
                    self._resume_verified_chat_attachments(candidate, verified)
                else:
                    self.status.set("已取消本次续传，没有上传文件。")

        def failed(message):
            if self._chat_resume_current(candidate, visit):
                self.status.set(message)

        self.run("attach-read", verify, ready, on_error=failed, notice="正在核对你选中的原件；尚未上传…")

    def _resume_verified_chat_attachments(self, candidate, verified):
        identifier = candidate.thread_id
        if any(f.field_table for f in verified) and not self._field_table_picker_ready():
            self.status.set("本机字段核对入口不可用，未续传。")
            return
        if any(f.relation_table for f in verified) and not _relation_word_intent_matches(
                candidate.instruction, tuple(name for name, _digest in candidate.manifest)):
            self.status.set("具名 Word 表的原比较任务未核对，未续传。")
            return
        self.attachment_link_version += 1
        self.attachment_notices[identifier] = "只续传本任务尚未收到的原件…"
        self._update_attachment_summary()

        def received(receipt):
            rows = tuple(row for row in self.attachment_resume_rows.get(identifier, ())
                         if row.task_id != candidate.task_id)
            if rows:
                self.attachment_resume_rows[identifier] = rows
            else:
                self.attachment_resume_rows.pop(identifier, None)
            self.attachment_links[identifier] = receipt
            self.attachment_notices.pop(identifier, None)
            if self.chat_id == identifier:
                self._update_attachment_summary()
                self.status.set("已确认原任务收齐附件。可以查看它的任务进度。")
                self.load_chat_attachment_links(identifier)

        def failed(message):
            self.attachment_resume_rows.pop(identifier, None)
            self.attachment_notices[identifier] = "尚未确认收齐。请按最新清单续传，不需要重新发起任务。"
            if self.chat_id == identifier:
                self._update_attachment_summary()
                self.status.set(message)
                self.load_chat_attachment_links(identifier)

        self.run("send", lambda: resume_chat_attachments(self.api, candidate, verified),
                 received, on_error=failed, notice="正在续传原任务缺少的附件…")


    def _card_text(self, text):
        self.attachment_card.configure(state="normal")
        self.attachment_card.delete("1.0", "end")
        self.attachment_card.insert("1.0", text)
        self.attachment_card.mark_set("insert", "1.0")
        self.attachment_card.yview_moveto(0)
        self.attachment_card.configure(state="disabled")

    def _current_word_card(self, context):
        if context is None or self.attachment_word_context != context:
            return False
        thread, task, revision = context
        index = self.attachment_choice.current()
        return (self.chat_id == thread and self.attachment_history_open and revision == self.attachment_card_revision
                and 0 <= index < len(self.attachment_history_rows)
                and self.attachment_history_rows[index] == (task, "complete"))

    def _refresh_word_save_controls(self):
        context = self.attachment_word_context
        if not self._current_word_card(context):
            self._show_attachment_widget(self.attachment_word_actions, False)
            return
        self._show_attachment_widget(self.attachment_word_actions, True, fill="x")
        busy = self.attachment_word_dialog or ("attachment-word", *context[:2]) in self.active
        for button in self.attachment_word_buttons:
            button.configure(state="disabled" if busy else "normal")

    def save_attachment_word(self, slot):
        from tkinter import TclError, filedialog

        context = self.attachment_word_context
        if slot not in (1, 2) or not self._current_word_card(context):
            return
        thread, task, _ = context
        key = ("attachment-word", thread, task)
        if self.attachment_word_dialog or key in self.active:
            return
        title = WORD_PAIR_TITLES[slot - 1]
        self.attachment_word_dialog = True
        self._refresh_word_save_controls()
        try:
            destination = filedialog.asksaveasfilename(
                title=f"保存{title} · {self.attachment_choice.get()}", parent=self.root,
                initialfile=word_pair_save_name(task, slot),
                defaultextension=".docx", filetypes=(("Word 文档", "*.docx"),), confirmoverwrite=False)
        except TclError:
            if self._current_word_card(context):
                self.status.set(f"Word 未保存：无法打开{title}的保存窗口，本次未写入文件。请重试。")
            return
        finally:
            self.attachment_word_dialog = False
            self._refresh_word_save_controls()
        if not self._current_word_card(context):
            return
        if not destination:
            self.status.set(f"Word 未保存：已取消保存{title}，本次未写入文件。")
            return
        try:
            destination = _word_save_destination(destination)
        except ClientError as exc:
            self.status.set(str(exc))
            return

        def got(content):
            if not self._current_word_card(context):
                return  # A late GET must not write for a dismissed/switched card.
            def done(cleanup_warning):
                if self._current_word_card(context):
                    # Only the validated, user-picked basename belongs on the current card;
                    # the local destination path never enters chat history or service requests.
                    filename = Path(destination).name
                    message = (f"已保存 Word：「{filename}」（{title}），没有自动打开。"
                               if filename.isprintable() else f"已保存{title}，没有自动打开。")
                    if cleanup_warning:
                        message += "另有隐藏暂存文件未能清理。"
                    self.status.set(message)
            self.run(key, lambda: _save_word_without_replacing(destination, content), done,
                     on_error=failed, notice=f"正在保存{title}…")

        def failed(message):
            if self._current_word_card(context):
                self.status.set(message)

        def ready(_):
            if self._current_word_card(context):
                self.run(key, lambda: self.api.get_chat_word(thread, task, slot), got, on_error=failed,
                         notice=f"正在核对{title}…")

        self.run(key, lambda: _check_new_word_name(destination), ready, on_error=failed,
                 notice="正在检查所选文件名…")

    def _current_table_card(self, context):
        if context is None or self.attachment_table_context is not context:
            return False
        return (self._current_attachment_card(context)
                and self._thread_visit_current(context[0], self._attachment_selection_revision))

    def _refresh_table_controls(self):
        context = self.attachment_table_context
        if not self._current_table_card(context):
            self._show_attachment_widget(self.attachment_table_actions, False)
            return
        self._show_attachment_widget(self.attachment_table_actions, True, fill="x")
        key = ("attachment-table", *context[:2])
        index = self._attachment_table_selected
        citations = context[3].citations
        chosen = citations[index] if 0 <= index < len(citations) else None
        title = ("核对所选关系原值" if isinstance(chosen, _RelationComparisonCitation) else
                 "核对 Excel 引用值" if isinstance(chosen, _MixedXlsxCitation) else "核对 Word 表格原文")
        self.attachment_table_read.configure(text=title,
                                             state="disabled" if key in self.active else "normal")

    def _clear_attachment_table(self):
        self.attachment_table_context = None
        self._attachment_table_revision += 1
        self._attachment_table_selected = -1
        self._attachment_table_visible = False
        self.attachment_table_choice.configure(values=())
        self.attachment_table_choice.set("")
        self._refresh_table_controls()

    def _set_attachment_tables(self, context):
        self.attachment_table_context = context
        citations = context[3].citations
        self.attachment_table_choice.configure(values=tuple(
            (f"附件 {c.slot} · {c.location} · {c.type_label}")
            if isinstance(c, _RelationComparisonCitation) else
            (f"附件 {c.slot} · " + (f"「{c.field}」 · " if c.field is not None else "") + f"{c.sheet}!{c.address}")
            if isinstance(c, _MixedXlsxCitation)
            else (f"附件 {c.slot} · " + (f"「{c.field}」 · " if isinstance(c, _MixedWordFieldCitation) else "")
                  + f"第 {c.table} 表 / 第 {c.row} 行") for c in citations))
        self.attachment_table_choice.current(0)
        self._attachment_table_selected = 0
        if len(citations) > 1 or context[3].cells or any(isinstance(c, _MixedWordFieldCitation) for c in citations):
            self.attachment_table_choice.grid(row=0, column=0, sticky="ew")
            self.attachment_table_read.grid_configure(row=0, column=1, sticky="w", padx=(4, 0))
        else:
            self.attachment_table_choice.grid_remove()
            self.attachment_table_read.grid_configure(row=0, column=0, sticky="w", padx=(0, 0))
        self._refresh_table_controls()

    def select_attachment_table(self, _event=None):
        context = self.attachment_table_context
        if not self._current_table_card(context):
            return
        self._attachment_table_selected = self.attachment_table_choice.current()
        self._attachment_table_revision += 1
        self._attachment_table_visible = False
        self._card_text(context[3].text)
        self._refresh_table_controls()

    def _invalid_attachment_table(self, context):
        if self._current_table_card(context):
            citations = context[3].citations
            index = self._attachment_table_selected
            chosen = citations[index] if 0 <= index < len(citations) else None
            label = ("关系比较的原值与类型" if isinstance(chosen, _RelationComparisonCitation) else
                     "Excel 引用值" if isinstance(chosen, _MixedXlsxCitation) else "Word 表格引用")
            self.reset_attachment_card()
            self._card_text(f"未能核对当前 {label}，未显示原文。请重新查看结果。")

    def open_attachment_table(self):
        context = self.attachment_table_context
        if (not self._current_table_card(context) or self.tabs.select() != str(self.chat_tab)
                or not self.attachment_table_read.winfo_viewable()):
            return
        thread, task, _, detail = context
        index = self.attachment_table_choice.current()
        if index != self._attachment_table_selected:
            self.select_attachment_table()
            return
        key = ("attachment-table", thread, task)
        citations = detail.citations
        if not 0 <= index < len(citations) or key in self.active:
            return
        citation = citations[index]
        relation = isinstance(citation, _RelationComparisonCitation)
        xlsx = isinstance(citation, _MixedXlsxCitation)
        read = _read_relation_comparison_source if relation else _read_mixed_xlsx_source if xlsx else _read_word_table_source
        self._attachment_table_revision += 1
        selection = self._attachment_table_revision
        self._attachment_table_visible = False
        self._card_text("正在核对所选原件的关系原值与类型…" if relation else
                        "正在核对本次 Excel 引用值…" if xlsx else "正在核对本次 Word 表格引用…")

        def current():
            return (self._current_table_card(context) and selection == self._attachment_table_revision
                    and self.attachment_table_choice.current() == index)

        def show(text):
            if current():
                if self.tabs.select() != str(self.chat_tab) or not self.root.winfo_viewable():
                    self._card_text(detail.text)
                    return
                self._attachment_table_visible = True
                self._card_text(text)

        def fail(_message):
            if current():
                self._invalid_attachment_table(context)

        self.run(key, lambda: read(self.api, thread, task, detail, citation), show,
                 on_error=fail)

    def _relation_followup_target(self):
        context = self._attachment_card_context
        if (not self._current_attachment_card(context)
                or self.tabs.select() != str(self.chat_tab) or not self.root.winfo_viewable()
                or not self._thread_visit_current(context[0], self._attachment_selection_revision)
                or not _history_identity(self.snapshot.get("memory_create_epoch"))):
            return None
        detail = context[3]
        if not detail.comparisons or not detail.comparison_instruction:
            return None
        return context, self.snapshot["memory_create_epoch"], self._attachment_selection_revision

    @staticmethod
    def _same_relation_followup_scope(left, right):
        return bool(left and right and left[0] is right[0] and left[1:] == right[1:])

    def _fit_attachment_read_actions(self, _event=None):
        frame = self._attachment_read_actions
        receipt, follow = self.attachment_receipt, self.attachment_relation_followup
        show_receipt, show_follow = bool(receipt.winfo_manager()), bool(follow.winfo_manager())
        if not (show_receipt or show_follow):
            if frame.winfo_manager():
                frame.grid_remove()
            return
        if not frame.winfo_manager():
            frame.grid(row=4, column=0, columnspan=2, sticky="ew", pady=(2, 0))
        if show_follow:
            width = frame.winfo_width()
            if width <= 1:
                width = self.attachment_picker_bar.winfo_width()
            stacked = show_receipt and width < receipt.winfo_reqwidth() + follow.winfo_reqwidth() + 4
            row, column = (1, 0) if stacked else (0, int(show_receipt))
            info = follow.grid_info()
            if (int(info["row"]), int(info["column"])) != (row, column):
                follow.grid_configure(row=row, column=column, sticky="w",
                                      padx=(4, 0) if column else (0, 0))

    def _sync_relation_followup(self):
        target = self._relation_followup_target()
        if self._relation_followup_scope is not None and not self._same_relation_followup_scope(
                self._relation_followup_scope, target):
            self._dismiss_relation_followup()
        button = self.attachment_relation_followup
        if target:
            if not button.winfo_manager():
                button.grid(row=0, column=1, sticky="w", padx=(4, 0))
            context = target[0]
            button.configure(state="disabled" if ("relation-followup", *context[:2]) in self.active
                             or self._relation_followup_window is not None else "normal")
        elif button.winfo_manager():
            button.grid_remove()
        self._fit_attachment_read_actions()

    def _dismiss_relation_followup(self):
        win, self._relation_followup_window = self._relation_followup_window, None
        self._relation_followup_scope = None
        if win is not None and win.winfo_exists():
            win.destroy()

    def open_relation_followup(self):
        scope = self._relation_followup_target()
        if scope is None or self._relation_followup_window is not None or not self.attachment_relation_followup.winfo_viewable():
            return
        context, epoch, _visit = scope
        thread, task, _revision, detail = context
        key = ("relation-followup", thread, task)
        if key in self.active:
            return
        from tkinter.scrolledtext import ScrolledText
        tk, ttk = self.tk, self.ttk
        win = self._relation_followup_window = tk.Toplevel(self.root)
        self._relation_followup_scope = scope
        win.title("同批原件 · 只读续问")
        win.transient(self.root)
        form = ttk.Frame(win, padding=12)
        form.pack(fill="both", expand=True)

        def current():
            return (self._relation_followup_window is win and self._relation_followup_scope is scope
                    and win.winfo_viewable()
                    and self._same_relation_followup_scope(scope, self._relation_followup_target()))

        def close(_event=None):
            if self._relation_followup_window is win:
                self._dismiss_relation_followup()
                self._sync_relation_followup()
        win.protocol("WM_DELETE_WINDOW", close)
        win.bind("<Escape>", close)
        win.bind("<Unmap>", lambda event: close() if event.widget is win else None)
        header = ttk.Label(form, text=f"原附件任务 {task[:12]} · {len(detail.manifest)} 份原件。"
                           "\n只核对另一实体，原结果不变；不重新上传、不保存新问题或结果、不调用模型。",
                           wraplength=420, justify="left")
        header.pack(fill="x", anchor="w")
        manifest_text = ("原任务编号："+task+"\n原问题："+detail.comparison_instruction+"\n原件清单：\n"+
                         "\n".join(f"附件 {i} · {name} · {digest}"
                                   for i,(name,digest) in enumerate(detail.manifest,1)))
        showing_original = False
        def toggle_original():
            nonlocal showing_original
            if not current():
                return
            showing_original = not showing_original
            origin.configure(state="normal")
            origin.delete("1.0","end")
            origin.insert("1.0", "原核对结果（不是本次续问）\n"+detail.text if showing_original else manifest_text)
            origin.configure(state="disabled")
            origin.yview_moveto(0)
            switch.configure(text="返回原问题与文件" if showing_original else "查看原核对结果")
        switch = ttk.Button(form, text="查看原核对结果", width=0, command=toggle_original)
        switch.pack(anchor="w")
        origin = ScrolledText(form, wrap="word", height=4, width=42, state="normal", exportselection=False)
        origin.insert("1.0",manifest_text)
        origin.configure(state="disabled")
        origin.pack(fill="x", pady=(2, 5))
        row = ttk.Frame(form)
        row.pack(fill="x")
        ttk.Label(row, text="另一实体原文").pack(side="left", padx=(0, 6))
        entity = tk.StringVar(win, value="")
        edit = ttk.Entry(row, textvariable=entity, width=18)
        edit.pack(fill="x", expand=True)
        preview = ttk.Label(form, wraplength=420, justify="left")
        preview.pack(fill="x", pady=(4, 5))
        bar = ttk.Frame(form)
        bar.pack(side="bottom", fill="x", pady=(5, 0))
        copy_notice = ttk.Label(form, text="复制不等于保存到会话。", wraplength=420, justify="left")
        copy_notice.pack(side="bottom", fill="x", pady=(3, 0))
        output = ScrolledText(form, wrap="word", height=7, width=42, state="disabled", exportselection=False)
        output.pack(fill="both", expand=True)
        revision = 0
        verified = None

        def retire_copy():
            nonlocal verified
            verified = None
            copy_button.configure(state="disabled")
            copy_notice.configure(text="复制不等于保存到会话。")

        def paint_result(text, *, proven=False):
            nonlocal verified
            retire_copy()
            output.configure(state="normal")
            output.delete("1.0","end")
            output.insert("1.0",text)
            output.configure(state="disabled")
            output.yview_moveto(0)
            if proven:
                verified = (revision, query(), text)
                copy_button.configure(state="normal")

        def query():
            return _relation_followup_query(detail, entity.get())

        def copy_report():
            # Only the exact, currently displayed verified transcript from
            # this modal may be copied. Never refetch, copy old question or
            # hidden receipt fields, paste into chat, or persist a report.
            if (not current() or key in self.active or verified is None
                    or verified[:2] != (revision, query())
                    or output.get("1.0", "end-1c") != verified[2]):
                return
            try:
                win.clipboard_clear()
                win.clipboard_append(verified[2])
            except tk.TclError:
                copy_notice.configure(text="未能复制到系统剪贴板；没有保存到会话。")
            else:
                copy_notice.configure(text="已复制到系统剪贴板；未保存到会话。")

        def repaint(*_args):
            nonlocal revision
            revision += 1  # Edit then undo must not accept an older reply.
            paint_result("")
            question = query()
            preview.configure(text=question or "请输入不同且完整的实体原文，不改原表头与目标列。")
            execute.configure(state="normal" if question and key not in self.active else "disabled")

        def read():
            question = query()
            if (not current() or question is None or preview.cget("text") != question or key in self.active):
                return
            captured = revision
            execute.configure(state="disabled")
            paint_result("正在核对本次明确问题。原任务及原结果不会改变…")

            def finish(text, *, ok):
                if not current():
                    return
                if revision != captured or query() != question:
                    execute.configure(state="normal" if query() else "disabled")
                    return
                paint_result(text if ok else "未能核对完整原件的本次续问，未显示部分值。", proven=ok)
                execute.configure(state="normal")

            if not self.run(key, lambda: _read_relation_followup(self.api, thread, task, detail, epoch, question),
                            lambda result: finish(result, ok=True), on_error=lambda _: finish("", ok=False)):
                paint_result("")
                execute.configure(state="normal")

        execute = ttk.Button(bar, text="仅核对此问题", command=read, width=0)
        execute.pack(side="right")
        ttk.Button(bar, text="关闭", command=close, width=0).pack(side="right", padx=(0, 6))
        copy_button = ttk.Button(bar, text="复制本次临时核对", command=copy_report, width=0, state="disabled")
        copy_button.pack(side="left", padx=(0, 4))
        def fit(event):
            if event.width > 40:
                width = min(420, event.width - 32)
                for label in (header,preview,copy_notice):
                    if int(label.cget("wraplength")) != width:
                        label.configure(wraplength=width)
        form.bind("<Configure>", fit, add="+")
        token = entity.trace_add("write", repaint)
        def cleanup(event):
            if event.widget is win:
                entity.trace_remove("write",token)
                if self._relation_followup_window is win:
                    self._relation_followup_window = self._relation_followup_scope = None
        win.bind("<Destroy>", cleanup, add="+")
        repaint()
        self._sync_relation_followup()
        win.grab_set()
        edit.focus_set()

    def _attachment_receipt_target(self):
        selected=self._attachment_task_target()
        epoch=self.snapshot.get("memory_create_epoch")
        if (selected is None or not selected[2] or selected[4] not in ("complete","failed")
                or not _history_identity(epoch)
                or self.tabs.select()!=str(self.chat_tab) or not self.root.winfo_viewable()
                or not self._thread_visit_current(selected[0],selected[1])):
            return None
        return (*selected,epoch)

    def _retire_attachment_receipt(self):
        old,self._attachment_receipt_context=self._attachment_receipt_context,None
        if old is not None and old[1]==self.attachment_card_revision:
            self._card_text("当前会话、批次或本机服务已变化，请重新查看收件清单。")

    def _sync_attachment_receipt(self):
        target=self._attachment_receipt_target()
        old=self._attachment_receipt_context
        if old is not None and old[0]!=target:
            self._retire_attachment_receipt()
        button=self.attachment_receipt
        if target is None:
            if button.winfo_manager():
                button.grid_remove()
            button.configure(state="disabled")
            self._fit_attachment_read_actions()
            return
        if not button.winfo_manager():
            button.grid(row=0,column=0,sticky="w")
        busy=any((kind,target[0],target[3]) in self.active for kind in ("attachment-receipt","attachment-card"))
        button.configure(state="disabled" if busy else "normal")
        self._fit_attachment_read_actions()

    def open_attachment_receipt(self):
        target=self._attachment_receipt_target()
        if target is None or not self.attachment_receipt.winfo_viewable():
            return
        thread,_visit,_expanded,task,state,epoch=target
        key=("attachment-receipt",thread,task)
        if key in self.active or ("attachment-card",thread,task) in self.active:
            return
        self._dismiss_relation_followup()
        self._retire_private_attachment_dialog()
        if before_change:=getattr(self,"_attachment_card_invalidation",None):
            before_change()
        self.attachment_card_revision+=1
        self._attachment_card_context=None
        self.attachment_word_context=None
        self._clear_attachment_table()
        self._sync_relation_followup()
        self._refresh_word_save_controls()
        context=(target,self.attachment_card_revision)
        self._attachment_receipt_context=context
        self._card_text("正在核对所选批次的登记收件清单…")

        def current():
            return (self._attachment_receipt_context is context
                    and self.attachment_card_revision==context[1]
                    and self._attachment_receipt_target()==target)
        def show(text):
            if current():
                self._card_text(text)
                self._sync_attachment_receipt()
        if not self.run(key,lambda:_read_attachment_receipt(self.api,thread,task,state,epoch),
                        show,on_error=lambda _:show("未能核对所选批次的登记记录，未显示原件收件清单。")):
            show("未能开始核对，未显示原件收件清单。")

    def _current_attachment_card(self, context):
        if context is None or self._attachment_card_context is not context:
            return False
        thread, task, revision, _ = context
        index = self.attachment_choice.current()
        return (self.chat_id == thread and self.attachment_history_open
                and self.attachment_card_revision == revision and self.attachment_history_phase == "ready"
                and 0 <= index < len(self.attachment_history_rows)
                and self.attachment_history_rows[index] == (task, "complete"))

    def _invalid_visible_attachment_card(self, context):
        if not self._current_attachment_card(context):
            return
        if self._attachment_table_visible:
            self._invalid_attachment_table(self.attachment_table_context)
            return
        self.reset_attachment_card()
        self._card_text("未能核对当前附件清单和已完成结果，未显示旧结果。请重新查看结果。")

    def _check_visible_attachment_card(self):
        # Even ordinary literal results can be rejected after a partial
        # restore while their task-link still says complete. Recheck the
        # already opened card's metadata only; never reopen an original.
        context = self._attachment_card_context
        if (not self._current_attachment_card(context) or self.tabs.select() != str(self.chat_tab)
                or not self.root.winfo_viewable()):
            return
        thread, task, _, detail = context

        def checked(fresh):
            if self._current_attachment_card(context) and fresh != detail:
                self._invalid_visible_attachment_card(context)

        api = self.api
        self.run(("attachment-card-check", thread, task),
                 lambda: _read_attachment_detail(api, thread, task), checked, on_error=checked)

    def _retire_private_attachment_dialog(self):
        dialog = getattr(self, "_private_attachment_dialog", None)
        self._private_attachment_dialog = None
        if dialog is not None and dialog.window.winfo_exists():
            dialog.close()

    def reset_attachment_card(self):
        if self.attachment_word_context is not None and self.status.get().startswith(("已保存 Word：", "Word 未保存：")):
            self.status.set("已收起上一份 Word 的保存提示。")
        self._dismiss_relation_followup()
        self._retire_private_attachment_dialog()
        self.attachment_card_revision += 1
        self._attachment_card_context = None
        self._attachment_receipt_context = None
        self.attachment_word_context = None
        self._clear_attachment_table()
        self._sync_relation_followup()
        if before_change := getattr(self, "_attachment_card_invalidation", None):
            before_change()  # optional local view observer; never authorizes a read
        self._refresh_word_save_controls()
        index = self.attachment_choice.current()
        state = self.attachment_history_rows[index][1] if 0 <= index < len(self.attachment_history_rows) else None
        self.attachment_read.configure(state="normal" if state == "complete" else "disabled")
        if state:
            text = {"complete": "点「查看结果」，核对这批原件和已有的处理结果。",
                    "collecting": "这批附件还没有收齐，暂时没有结果。",
                    "queued": "这批附件已排队，暂时没有结果。",
                    "running": "正在处理这批附件，结果尚未就绪。",
                    "failed": "这批附件未处理完成，没有可核对的结果。可查看登记收件清单。"}[state]
        elif self.attachment_history_phase == "error":
            text = "未能读取附件记录。可以用窗口顶部的「刷新」重新核对。"
        elif self.attachment_history_phase == "loading":
            text = "正在读取本会话的附件记录…"
        else:
            text = "没有查到本会话的附件记录。"
        self._card_text(text)
        self._update_attachment_summary()

    def _paint_attachment_history(self, rows, phase="ready"):
        if rows == self.attachment_history_rows and phase == self.attachment_history_phase:
            return
        index = self.attachment_choice.current()
        old = self.attachment_history_rows[index] if 0 <= index < len(self.attachment_history_rows) else None
        self.attachment_history_rows = rows
        self.attachment_history_phase = phase
        # Registrations arrive newest first. No filename or time is exposed here;
        # building a label must never trigger a receipt fetch.
        self.attachment_choice.configure(values=[
            ("最新一批" if i == 1 else f"从新到旧第 {i} 批") + " · " + _ATTACH_STATES[state]
            for i, (_, state) in enumerate(rows, 1)])
        if rows:
            selected = next((i for i, row in enumerate(rows) if old and row[0] == old[0]), 0)
            self.attachment_choice.current(selected)
            if rows[selected] != old:
                self.reset_attachment_card()
        else:
            self.attachment_choice.set("")
            if phase == "hidden":
                self.attachment_history_open = False
            self.reset_attachment_card()
        self._show_attachment_widget(self.attachment_picker_bar, bool(rows), fill="x", before=self.attachment_card.frame)
        self._show_attachment_widget(self.attachment_history_button, phase != "hidden",
                                     **self._attachment_history_placement)
        self._show_attachment_widget(self.attachment_tray, self.attachment_history_open,
                                     fill="x", after=self._attachment_tray_anchor)
        self._label_attachment_history()
        self._refresh_empty_intro()
        if hasattr(self, "_notice_attachment_button"):
            self._sync_notice_attachment()

    def _label_attachment_history(self):
        if self._attachment_results_only and self.attachment_history_open:
            # Word save actions retain their established return label.
            # In the compact receipt/result view, make the return to the
            # full conversation explicit even when its transcript is short.
            text = "返回附件" if self.attachment_word_actions.winfo_manager() else "返回对话"
            if self.attachment_history_button.cget("text") != text:
                self.attachment_history_button.configure(text=text)
            return
        action = "收起附件记录" if self.attachment_history_open else "本会话的附件记录"
        suffix = f"（{len(self.attachment_history_rows)} 批）" if self.attachment_history_phase == "ready" else ""
        self.attachment_history_button.configure(text=action + suffix)

    def toggle_attachment_history(self):
        if self.attachment_history_phase == "hidden":
            return
        self.attachment_history_open = not self.attachment_history_open
        self.reset_attachment_card()
        self._label_attachment_history()
        self._show_attachment_widget(self.attachment_tray, self.attachment_history_open,
                                     fill="x", after=self._attachment_tray_anchor)

    def open_attachment_card(self):
        self._dismiss_relation_followup()
        self._retire_private_attachment_dialog()
        if before_change := getattr(self, "_attachment_card_invalidation", None):
            before_change()  # optional local view observer; never authorizes a read
        index = self.attachment_choice.current()
        if (not self.chat_id or not self.attachment_history_open
                or not 0 <= index < len(self.attachment_history_rows)):
            return
        task, state = self.attachment_history_rows[index]
        if state != "complete":
            return
        thread = self.chat_id
        key = ("attachment-card", thread, task)
        if key in self.active:
            self._card_text("正在等待上次读取结束；请稍后再查看。")
            return
        self.attachment_card_revision += 1
        self._attachment_card_context = None
        self._attachment_receipt_context = None
        self.attachment_word_context = None
        self._clear_attachment_table()
        self._sync_relation_followup()
        self._refresh_word_save_controls()
        revision = self.attachment_card_revision
        def show(detail):
            current = self.attachment_choice.current()
            if (self.chat_id == thread and self.attachment_history_open and revision == self.attachment_card_revision
                    and 0 <= current < len(self.attachment_history_rows)
                    and self.attachment_history_rows[current] == (task, "complete")):
                if isinstance(detail, _AttachmentDetail):
                    self._attachment_card_context = (thread, task, revision, detail)
                    prefix = "两份 Word 已就绪。\n" if detail.word_pair else ""
                    self._card_text(prefix + detail.text)
                    if detail.word_pair:
                        self.attachment_word_context = (thread, task, revision)
                    if detail.citations:
                        self._set_attachment_tables(self._attachment_card_context)
                else:
                    self._card_text(detail)
                self._refresh_word_save_controls()
                self._sync_relation_followup()
                self.attachment_read.configure(state="normal")
        self.attachment_read.configure(state="disabled")
        self._card_text("正在核对原会话和附件清单…")
        self.run(key, lambda: _read_attachment_detail(self.api, thread, task),
                 show, on_error=show)

    def load_chat_attachment_links(self, identifier):
        if self.snapshot.get("inline_attachments_enabled") is not True:
            self._paint_attachment_history((), "hidden")
            return
        known = self.attachment_links.get(identifier)
        # A confirmed non-collecting receipt makes an older empty history
        # stale. Keep the last-upload link when collapsed, but do not present
        # an empty list as current while its replacement read is in flight.
        if self.attachment_history_phase == "hidden" or (
                self.chat_id == identifier and self.attachment_history_phase == "ready"
                and not self.attachment_history_rows and known and known[1] != "collecting"
                and "send" not in self.active and identifier not in self.attachment_pending):
            self._paint_attachment_history((), "loading")
        self.load_chat_attachment_resumes(identifier)
        version = self.attachment_link_version
        epoch = self._attachment_selection_revision

        def received(rows):
            # A -> B -> A can coalesce the new A read with its old in-flight
            # one. Never repaint the old reply; ask once for the current visit.
            if self.chat_id == identifier and epoch != self._attachment_selection_revision:
                self.load_chat_attachment_links(identifier)
                return
            # A confirmed send/resume may likewise have coalesced its new
            # read with a pre-mutation request. The old callback's run key
            # has retired; fetch the current scope once instead of waiting
            # for the next passive tick. Never refresh an abandoned scope or
            # compete with a still-unconfirmed send.
            if (self.chat_id == identifier and version != self.attachment_link_version
                    and "send" not in self.active and identifier not in self.attachment_pending):
                self.load_chat_attachment_links(identifier)
                return
            if (self.chat_id != identifier or "send" in self.active or identifier in self.attachment_pending
                    or version != self.attachment_link_version or epoch != self._attachment_selection_revision):
                return
            self._paint_attachment_history(rows or (), "error" if rows is None else "ready")
            # Retire obsolete cached resume rows as soon as a current
            # metadata link proves the batch is no longer collecting.
            self._store_resume_rows(identifier, self.attachment_resume_rows.get(identifier, ()))
            if rows:
                self.attachment_links[identifier] = rows[0]
            else:
                self.attachment_links.pop(identifier, None)
            self._update_attachment_summary()
            self._check_visible_attachment_card()

        api = self.api
        self.run(("attachment-links", identifier),
                 lambda: attachment_history_rows(api.request(thread_path(identifier) + "/task-links")),
                 received, on_error=lambda _: received(None))

    def open_chat_attachment_task(self):
        target = self._attachment_task_target()
        card_revision = self.attachment_card_revision

        def current():
            return (target is not None and target == self._attachment_task_link_target
                    and target == self._attachment_task_target()
                    and self.tabs.select() == str(self.chat_tab) and self.attachment_link.winfo_viewable()
                    and self._thread_visit_current(target[0], target[1])
                    and (not target[2] or self.attachment_card_revision == card_revision))

        if not current():
            # A queued selection can precede its virtual selection event. Do
            # not open either the old or new batch on that mismatched click.
            self._sync_attachment_task_link()
            return
        thread, _, history, task, _ = target
        if not history:
            self._open_workbench_task(task)  # retain explicit last-upload/resume receipt path
            return

        def verified(rows):
            if not current():
                return
            if not rows or not any(t == task and state != "collecting" for t, state in rows):
                self.status.set("未能核对所选附件任务；没有打开其他批次。")
                return
            self._open_workbench_task(task)

        # A single explicit read of scoped registrations, never originals or
        # task contents. A delayed response cannot survive a selection change,
        # including leaving and returning to the same batch/card.
        self.run(("attachment-task-open", thread, task),
                 lambda: attachment_history_rows(self.api.request(thread_path(thread) + "/task-links")),
                 verified, on_error=lambda _: verified(None), notice="正在核对所选附件任务…")


    def update_controls(self):
        self._sync_alert_dismiss_control()
        self._sync_memory_create_controls()
        self._sync_draft_create_controls()
        self._sync_draft_decision_controls(self.selected_record("drafts"))
        self._sync_preview_create_controls()
        self._sync_followup_create_controls()
        self._sync_reminder_create_controls()
        self._refresh_word_save_controls()
        self._refresh_table_controls()
        self._sync_relation_followup()
        self._sync_attachment_receipt()
        items = self.attachment_drafts.get(self.chat_id, ())
        frozen = self.chat_id in self.attachment_pending
        # A pending explicit create has no confirmed destination yet. Keep
        # the editor usable, but never deliver its draft to the old chat
        # (or auto-create a second chat from an unbound first draft).
        busy = bool({"create", "send", "attach-read"} & self.active)
        first_pending = self._first_offline_scope_pending()
        self._show_attachment_widget(self.first_offline_button, self._first_offline_available(),
                                     anchor="w", before=self.compose, side="bottom", pady=(2, 0))
        self.first_offline_button.configure(state="disabled" if busy else "normal")
        expired_first = self._first_offline_pending if self._first_offline_epoch_retired else None
        self._show_attachment_widget(self.first_offline_abandon_button, expired_first is not None,
                                     anchor="w", before=self.compose, side="bottom", pady=(2, 0))
        self._show_attachment_widget(self.first_offline_expired_label, expired_first is not None,
                                     anchor="w", before=self.compose, side="bottom", pady=(2, 0))
        self.first_offline_abandon_button.configure(
            state="disabled" if busy or (expired_first is not None and
                    ("first-offline-check", expired_first.operation) in self.active) else "normal")
        self.send_button.configure(text="重试同一任务" if frozen else ("发送附件任务" if items else "发送"),
                                   state="disabled" if busy or first_pending else "normal")
        self.new_button.configure(state="disabled" if busy or (first_pending and self.chat_id is None) else "normal")
        draft_available = self._unbound_entry_available()
        self._show_attachment_widget(self.new_draft_button, draft_available,
                                     fill="x", before=self.threads, pady=(3, 4))
        self.new_draft_button.configure(
            text=("核对草稿…" if self._first_offline_pending or self._auto_create_unconfirmed else
                  "继续草稿" if self.typed.get(None) else "＋ 新草稿"),
            state="disabled" if self.chat_id is None or busy or "retry-turn" in self.active
                   or self._attachment_resume_dialog else "normal")
        identifier = self.chat_id
        separate = self._has_separate_attachment_context(identifier)
        pending = self.unacknowledged_turns.get(identifier)
        separate_ready = self._can_send_separate(identifier)
        chat_label = "重试独立文字…" if pending and pending.separate else "另发文字…"
        chat_only_ready = separate_ready if separate else not (busy or items or "retry-turn" in self.active)
        self.chat_only_button.configure(text=chat_label if separate else "仅聊天",
                                        state="normal" if chat_only_ready and not first_pending else "disabled")
        editable = self.chat_id is not None and not busy and not frozen
        can_attach = editable and self.snapshot.get("inline_attachments_enabled") is True
        start_attachment = self._can_start_attachment_thread()
        self.attach_button.configure(
            text="新建会话并加附件…" if self.chat_id is None else "＋ 附件",
            state="normal" if (start_attachment or can_attach) and len(items) < ATTACHMENT_LIMIT else "disabled")
        selected_key = self._selected_attachment_key()
        self.attachment_remove.configure(state="normal" if editable and selected_key is not None else "disabled")
        can_move = (can_attach and selected_key is not None and not self._attachment_resume_dialog
                    and "retry-turn" not in self.active)
        index = self._attachment_painted_keys.index(selected_key) if can_move else -1
        for step, button in zip((-1, 1), self._attachment_move_buttons):
            if len(items) > 1 and not frozen:
                if not button.winfo_manager():
                    button.grid()
                button.configure(state="normal" if can_move and 0 <= index + step < len(items) else "disabled")
            elif button.winfo_manager():
                button.grid_remove()
        self.attachment_edit.configure(state="normal" if frozen and not busy else "disabled")
        self.attachment_resume.configure(state="normal" if editable and not self._attachment_resume_dialog
                                         and self.attachment_resume_rows.get(self.chat_id) else "disabled")
        self.compose.configure(state="disabled" if frozen else "normal")
        self._sync_mixed_field_example()
        turn_busy = bool({"create", "send", "retry-turn"} & self.active)
        self.retry_button.configure(state="normal" if self.tracked_turn and self.tracked_turn.get("retryable") and not turn_busy else "disabled")
        pending_turn = self.unacknowledged_turns.get(self.chat_id)
        show_turn_check = pending_turn is not None and self.snapshot.get("turn_resume_enabled") is True
        self._show_attachment_widget(self.turn_receipt_button, show_turn_check or (first_pending is not None and not expired_first), anchor="w",
                                     before=self.compose, side="bottom", pady=(4, 0))
        checking_turn = pending_turn is not None and ("tracked-status", pending_turn.operation) in self.active
        self.turn_receipt_button.configure(state="disabled" if turn_busy or checking_turn or
                                          (first_pending and ("first-offline-check", first_pending.operation) in self.active)
                                          else "normal")
        item = self.chat_proposals[self.proposal_index] if self.chat_proposals else {}
        unknown = (self.chat_id, item.get("id")) in self.uncertain_proposals
        busy_proposal = bool({"decide-proposal", "check-proposal"} & self.active)
        selected = bool(item) and self._thread_visit_current(self.chat_id, self._attachment_selection_revision)
        if item:
            label = "决定待核对" if unknown else {"pending": "待确认", "approved": "已确认",
                                                  "rejected": "已拒绝", "expired": "已过期"}[item["state"]]
            if not selected and (unknown or item["state"] == "pending"):
                label = "等待会话同步"
            self.proposal_frame.configure(text=label + " · 仅本机")
        proposal_state = "normal" if selected and item.get("state") == "pending" and not unknown and not busy_proposal else "disabled"
        self.proposal_check.configure(state="normal" if selected and unknown and not busy_proposal else "disabled")
        self.proposal_approve.configure(state=proposal_state)
        self.proposal_reject.configure(state=proposal_state)
        entry = getattr(self, "_ordinary_native_text", None)
        if entry is not None:
            entry.sync()

    def run(self, key, work, on_done, *, on_error=None, notice=None):
        inbox = self.inbox
        if key in self.active or inbox.retired:
            return False
        self.active.add(key)
        if key in ("create-reminder", "change-reminders", "create-followup", "change-followups"):
            self._sync_reminder_overview()
        self._result_callbacks[key] = (on_done, on_error or self.status.set)
        self.update_controls()
        if notice:
            self.status.set(notice)
        def background():
            try:
                job = (key, True, work())
            except Exception as exc:
                problem = str(exc) if isinstance(exc, (ClientError, ValueError)) else "操作失败，请刷新并检查本机服务。"
                job = (key, False, problem)
            # Never hand Tk-bound callbacks to a worker or queue one after
            # its window has been destroyed. The service work is unchanged.
            inbox.put(job)
        threading.Thread(target=background, daemon=True).start()
        return True

    def pump(self):
        try:
            while not self.inbox.retired:
                message=self.inbox.get_nowait()
                if type(message) is _ChatUploadProgress:
                    self._apply_chat_upload_progress(message)
                    continue
                key,ok,value=message
                callbacks = self._result_callbacks.pop(key, None)
                self.active.discard(key)
                if callbacks is None:
                    continue
                self.update_controls()
                try:
                    callbacks[0 if ok else 1](value)
                except (KeyError, TypeError, ValueError, IndexError):
                    self.status.set("本机服务的数据格式不匹配，请检查服务与客户端版本。")
                if key in ("create-reminder", "change-reminders", "create-followup", "change-followups"):
                    self._sync_reminder_overview()
        except queue.Empty:
            pass
        if not self.inbox.retired:
            self.root.after(70, self.pump)

    def tick(self):
        self.refresh(False, sync_history=True)
        if self.chat_id and not ({"send", "retry-turn"} & self.active):
            self.load_tracked_turn(self.chat_id)
            self.load_chat_attachment_links(self.chat_id)
        self.root.after(7000, self.tick)

    def _empty_chat_status(self, snapshot):
        return "工作台已就绪。输入第一条消息即可新建会话。"

    def refresh(self, explicit=False, *, sync_history=False):
        watch = (self.chat_id, self.history_number, self._attachment_selection_revision,
                 self._live_history) if sync_history else None
        memory_revision = self._memory_revision
        memory_scope = self._followup_receipt_scope()
        memory_checks = (tuple((key, change) for key, change in self._unverified_memory_changes.items()
                               if key[0] == memory_scope) if explicit and memory_scope is not None else ())
        reminder_revision = self._reminder_revision
        followup_revision = self._followup_revision
        alert_revision = self._alert_revision
        write_revision = self._write_revision
        draft_revision = self._draft_create_revision

        api, valid_memory_row = self.api, self._valid_memory_row

        def read_overview():
            snapshot = api.request(BASE)
            matches = {}
            if memory_checks:
                rows = snapshot.get("memory")
                if (type(rows) is list and all(valid_memory_row(row) for row in rows)
                        and len({row["id"] for row in rows}) == len(rows)):
                    for key, (original, submitted) in memory_checks:
                        scope, ident = key
                        if snapshot.get("memory_create_epoch") != scope[0]:
                            continue
                        current = next((row for row in rows if row["id"] == ident), None)
                        if current is None:
                            # Complete local list proves current absence, not
                            # that this earlier mutation actually committed.
                            matches[key] = None
                        elif current["created_at"] == original["created_at"]:
                            try:
                                exact = api.request(BASE + "/memory/" + ident + "/epoch/" + scope[0])
                            except ClientError:
                                continue
                            if exact == current and valid_memory_row(exact):
                                matches[key] = exact
            return snapshot, matches

        def applied(pair):
            snapshot, memory_matches = pair
            plan_rows = {key: snapshot.get(key) for key in ("followups", "reminders", "alerts")}
            incoming_alert_epoch = snapshot.get("memory_create_epoch")
            alert_scope_changed = (_history_identity(incoming_alert_epoch)
                                   and incoming_alert_epoch != self._alert_epoch)
            replacement_alert_scope = alert_scope_changed and self._alert_epoch is not None
            if alert_scope_changed:
                self._alert_epoch = incoming_alert_epoch
                self._alert_epoch_generation += 1
                if replacement_alert_scope:
                    # The same identifier can exist in a restored workspace.
                    # Never transfer the previous selected notice to a new
                    # service; the owner must deliberately choose it again.
                    self.panels["alerts"][2]._focus_id = ""
                    self.panels["followups"][2]._focus_id = ""
                    self.panels["reminders"][2]._focus_id = ""
                    self.panels["drafts"][2]._focus_id = ""
                    self.panels["memory"][2]._focus_id = ""
                    # Known old receipts may not replace the actual rows or
                    # linked alerts returned by a restored workspace.
                    self._confirmed_reminder_creates.clear()
                    self._confirmed_followup_creates.clear()
                    self._confirmed_draft_creates.clear()
                    self._confirmed_preview_creates.clear()
                    self.panels["actions"][2]._focus_id = ""
                    if self.status.get().startswith(("正在提交文件操作决定", "已收到文件写入回执",
                                                     "已拒绝，未写入", "还不能确认结果，请核对本机记录")):
                        self.status.set("本机文件操作服务已变化，原决定结果不能确认当前记录。请重新核对。")
                    if self.status.get().startswith(("草稿已保存", "已核对：原草稿已经保存", "已核对原预览:",
                                                     "已核对原预览：", "仅生成了预览")):
                        self.status.set("本机审批服务已变化，原创建结果不能用于当前记录。请重新核对。")
                    if self.status.get().startswith(("记忆已更新。", "记忆已删除。", "记忆操作未确认。",
                                                     "已收到编辑回执", "已核对原编号的记忆")):
                        self.status.set("本机记忆服务已变化，原修改回执不能确认当前记录。请重新选择。")
                    if self.status.get().startswith(("正在提交草稿决定", "正在核对草稿原决定",
                                                     "草稿决定尚未确认", "已收到决定回执：这条草稿",
                                                     "已核对：这条草稿")):
                        self.status.set("本机草稿服务已变化，原决定不能确认当前记录。请重新选择。")
                    if self.status.get().startswith(("提醒已保存（", "已核对原提醒（")):
                        self.status.set("本机提醒服务已变化，原保存结果不能用于当前记录。请重新核对。")
                    if self.status.get() in ("正在撤回提醒…", "提醒已撤回。", _REMINDER_UNCONFIRMED,
                                             "已核对：这条提醒已取消。", "已核对：这条提醒仍待触发。",
                                             "已核对：这条提醒已经触发。"):
                        self.status.set("本机提醒服务已变化，原撤回结果不能确认当前计划。请重新选择。")
                    if self.status.get() in ("正在完成跟进…", "跟进已完成。", _FOLLOWUP_UNCONFIRMED):
                        self.status.set("本机跟进服务已变化，原完成结果不能用于当前记录。请重新核对。")
                    self._alert_reader = self._notice_plan_jump = None
                    if self.status.get() in ("正在标记已读…", "通知已标记为已读。",
                                             "已读操作未确认，请核对未读列表。"):
                        self.status.set("本机通知服务已变化，请重新选择通知。原已读结果不能确认当前记录。")
            followup_scope = ((incoming_alert_epoch, self._alert_epoch_generation)
                              if _history_identity(incoming_alert_epoch) else None)
            # A poll started before the POST settled cannot resolve a lost
            # reply or revert a confirmed receipt. Keep the other panels live.
            stale_drafts = draft_revision != self._draft_create_revision and not alert_scope_changed
            if stale_drafts:
                snapshot = {**snapshot, "drafts": self.snapshot.get("drafts", [])}
            else:
                rows = snapshot.get("drafts", [])
                for ident, receipt in (tuple(self._confirmed_draft_creates.items()) if followup_scope is not None else ()):
                    matches = [row for row in rows if row_id(row) == ident]
                    # Do not erase a proven receipt just because the overview
                    # is incomplete. A matching current row may advance a
                    # pending decision, but must not reverse a terminal one.
                    if (len(matches) == 1 and self._matches_draft_create((ident, receipt["text"]), matches[0])
                            and matches[0]["created_at"] == receipt["created_at"]
                            and (receipt["state"] == "pending" or matches[0]["state"] == receipt["state"])):
                        del self._confirmed_draft_creates[ident]
                    else:
                        rows = [receipt, *(row for row in rows if row_id(row) != ident)]
                if (self._pending_draft_create is not None and followup_scope is not None
                        and self._pending_draft_scope == followup_scope):
                    # Broad polls neither verify a lost creation receipt nor
                    # offer its unverified row for approval. Only its exact read can.
                    ident, _ = self._pending_draft_create
                    rows = [row for row in rows if row_id(row) != ident]
                for (scope, ident), original in self._unverified_draft_decisions.items():
                    if followup_scope is None or scope != followup_scope:
                        continue
                    matching = [row for row in rows if row_id(row) == ident]
                    before = [row for row in self.snapshot.get("drafts", []) if row_id(row) == ident]
                    terminal = (len(before) == 1 and self._same_draft(original, before[0])
                                and before[0]["state"] != "pending")
                    if (len(matching) != 1 or not self._same_draft(original, matching[0])
                            or terminal and matching[0] != before[0]):
                        # Do not discard a terminal observation while waiting
                        # for the explicit exact read. It is not permission to repeat.
                        pinned = before[0] if terminal else original
                        rows = [pinned, *(row for row in rows if row_id(row) != ident)]
                snapshot = {**snapshot, "drafts": rows}
            stale_writes = write_revision != self._write_revision and not alert_scope_changed
            if stale_writes or (self._sending_write and
                                (followup_scope is None or self._sending_write_scope == followup_scope)):
                snapshot = {**snapshot, "actions": self.snapshot.get("actions", [])}
            else:
                observed = snapshot.get("actions") or []
                rows = self._check_writes(observed, scope=followup_scope) if self._unverified_writes else observed
                snapshot = {**snapshot, "actions": self._reconcile_preview_creates(observed, rows, scope=followup_scope)}
            observed_reminders = snapshot.get("reminders", [])
            stale_reminders = reminder_revision != self._reminder_revision and not alert_scope_changed
            was_checking_reminders = bool(self._unverified_reminders)
            if stale_reminders:
                snapshot = {**snapshot, "reminders": self.snapshot.get("reminders", [])}
            elif was_checking_reminders and followup_scope is not None:
                for row in snapshot.get("reminders", []):
                    pending_key = (followup_scope, row_id(row))
                    target = self._unverified_reminders.get(pending_key)
                    if target is None or not _same_reminder(target, row):
                        continue
                    state, stamp = row.get("state"), row.get("cancelled_at")
                    if state == "cancelled":
                        try:
                            if not (isinstance(stamp, str) and stamp.endswith("+00:00") and
                                    datetime.fromisoformat(stamp).isoformat(timespec="microseconds") == stamp):
                                continue
                        except ValueError:
                            continue
                        notice = "已核对：这条提醒已取消。"
                    elif state in ("scheduled", "fired") and "cancelled_at" in row and stamp is None:
                        notice = ("已核对：这条提醒仍待触发。" if state == "scheduled"
                                  else "已核对：这条提醒已经触发。")
                    else:
                        continue
                    del self._unverified_reminders[pending_key]
                    if self.status.get() in (_REMINDER_UNCONFIRMED, "正在刷新…"):
                        self.status.set(notice)
            if not stale_reminders and followup_scope is not None and self._confirmed_reminder_creates:
                # Keep a just-verified exact receipt until the overview has
                # its own matching current row. Missing/conflicting same-ID
                # rows or a terminal rollback cannot reopen its creation.
                rows = snapshot.get("reminders", [])
                for ident, receipt in tuple(self._confirmed_reminder_creates.items()):
                    matches = [row for row in rows if row_id(row) == ident]
                    pending = (ident, receipt["text"], receipt["due_at"])
                    if (len(matches) == 1 and self._matches_reminder_create(pending, matches[0])
                            and matches[0]["created_at"] == receipt["created_at"]
                            and (receipt["state"] == "scheduled" or matches[0] == receipt)):
                        del self._confirmed_reminder_creates[ident]
                    else:
                        rows = [receipt, *(row for row in rows if row_id(row) != ident)]
                snapshot = {**snapshot, "reminders": rows}
            if (self._pending_reminder_create is not None and followup_scope is not None
                    and self._pending_reminder_scope == followup_scope):
                # A broad poll may contain the committed plan, but cannot
                # settle the unknown create. Keep its real alerts visible:
                # a reminder can already have fired while its create is uncertain.
                pending = self._pending_reminder_create
                ident = pending[0]
                # A final state from this service can disqualify an older
                # receipt, but a broad read never confirms the creation.
                if not stale_reminders and self._pending_reminder_terminal is None:
                    matches = [row for row in observed_reminders if row_id(row) == ident]
                    if (len(matches) == 1 and self._matches_reminder_create(pending, matches[0])
                            and matches[0]["state"] in ("cancelled", "fired")):
                        self._pending_reminder_terminal = matches[0]
                snapshot = {**snapshot, "reminders": [row for row in snapshot.get("reminders", [])
                                                     if row_id(row) != ident]}
            observed_followups = snapshot.get("followups", [])
            verified_done_links = {(row["reminder_id"], row["due_at"])
                                   for row in self._confirmed_followup_creates.values()
                                   if followup_scope is not None and row["state"] == "done" and row["reminder_id"] is not None}
            was_checking_followups = bool(self._unverified_followups)
            stale_followups = followup_revision != self._followup_revision and not alert_scope_changed
            if stale_followups:
                snapshot = {**snapshot, "followups": self.snapshot.get("followups", [])}
            else:
                # Only a fresh authoritative list can unblock a lost receipt.
                for row in snapshot.get("followups", []):
                    target = self._unverified_followups.get(row_id(row))
                    if (target is None or not _same_followup(target, row) or followup_scope is None
                            or self._unverified_followup_scopes.get(row_id(row)) != followup_scope):
                        continue
                    # A genuine open read can precede the original POST's
                    # transaction. Only the exact terminal row settles it.
                    if _completed_followup_receipt(target, row):
                        del self._unverified_followups[row_id(row)]
                        self._unverified_followup_scopes.pop(row_id(row), None)
                        if self.status.get() == _FOLLOWUP_UNCONFIRMED:
                            self.status.set("已核对：跟进已完成。")
            if not stale_followups and self._confirmed_followup_creates:
                rows = snapshot.get("followups", [])
                for ident, receipt in tuple(self._confirmed_followup_creates.items()):
                    matches = [row for row in rows if row_id(row) == ident]
                    if len(matches) == 1 and _same_followup(receipt, matches[0]):
                        current = matches[0]
                        advanced = (_completed_followup_receipt(receipt, current) and
                                    (receipt["state"] == "open" or current == receipt))
                        unchanged_open = (receipt["state"] == current.get("state") == "open"
                                          and current.get("completed_at") is None)
                        if advanced or unchanged_open:
                            del self._confirmed_followup_creates[ident]
                            continue
                    rows = [receipt, *(row for row in rows if row_id(row) != ident)]
                snapshot = {**snapshot, "followups": rows}
            if (self._pending_followup_create is not None and followup_scope is not None
                    and self._pending_followup_scope == followup_scope):
                # The overview cannot settle the missing create receipt.
                # Do not offer this unverified row for a new completion.
                pending = self._pending_followup_create
                ident = pending[0]
                matches = [row for row in observed_followups if row_id(row) == ident]
                if len(matches) == 1 and not stale_followups and (pending[3] is None or not stale_reminders):
                    self._observe_pending_followup(pending, matches[0], observed_reminders)
                if len(matches) == 1 and pending[3] is not None:
                    row = matches[0]
                    linked = [item for item in snapshot.get("reminders", [])
                              if row_id(item) == row.get("reminder_id")]
                    if (len(linked) == 1 and self._matches_followup_create(
                            pending, {"followup": row, "reminder": linked[0]})):
                        # This broad-list binding is only used to withhold
                        # cancellation of the proven linked plan, not to
                        # confirm creation. Never guess by text/time alone.
                        if self._pending_followup_link is None:
                            self._pending_followup_link = linked[0]
                snapshot = {**snapshot, "followups": [row for row in snapshot.get("followups", [])
                                                      if row_id(row) != ident]}
                if self._pending_followup_link is not None:
                    snapshot = {**snapshot, "reminders": [
                        row for row in snapshot.get("reminders", [])
                        if not _same_reminder(self._pending_followup_link, row)]}
            stale_memory = memory_revision != self._memory_revision and not alert_scope_changed
            stale_alerts = alert_revision != self._alert_revision and not alert_scope_changed
            if stale_alerts:
                # A poll captured before the read receipt must not bring it back.
                snapshot = {**snapshot, "alerts": self.snapshot.get("alerts", [])}
            if verified_done_links:
                snapshot = {**snapshot, "alerts": [alert for alert in snapshot.get("alerts", [])
                    if (alert.get("reminder_id"), alert.get("due_at")) not in verified_done_links]}
            if stale_memory:
                # A captured GET can arrive after a successful local memory
                # write. Keep its other panels, but never restore that old list.
                snapshot = {**snapshot, "memory": self.snapshot.get("memory", [])}
            # A current overview remains visible even while creation is
            # unconfirmed: actual memories may already influence replies.
            # Remember if a fresh overview arrived during an exact request;
            # its contradictory current contents must not be overwritten by
            # a late receipt. Only another explicit exact read can settle it.
            if not stale_memory:
                self._memory_view_serial += 1
                if self._pending_memory_create is not None:
                    self._memory_create_observed = True
                if memory_matches:
                    self._settle_memory_changes(memory_checks, memory_matches, scope=followup_scope)
            self.snapshot = snapshot
            self._intro_snapshot_ok = True
            # A current linked plan is a property of the original atomic read,
            # not an independently pinned create/completion/cancel receipt.
            # Keep a separate local observation; later client overlays cannot
            # turn an incomplete or stale pair into a verified current state.
            self._followup_plan_overview = (
                ((followup_scope, self._followup_revision, self._reminder_revision, self._alert_revision),
                 {key: [dict(row) if key != "alerts" else {"reminder_id": row.get("reminder_id")}
                        for row in rows] for key, rows in plan_rows.items()})
                if (followup_scope is not None and not (stale_followups or stale_reminders or stale_alerts)
                    and all(isinstance(rows, list) and all(isinstance(row, dict) for row in rows)
                            for rows in plan_rows.values())) else None)
            self._sync_recurring_resume_cue()
            pending_first = self._first_offline_pending
            observed_epoch = snapshot.get("memory_create_epoch")
            if (pending_first is not None and _history_identity(observed_epoch)
                    and observed_epoch != pending_first.epoch):
                # An observed replacement service permanently retires this
                # window's old receipt address, even if an older overview
                # arrives later. A missing/malformed epoch is not evidence.
                self._first_offline_epoch_retired = True
                if self._first_offline_scope_pending() is pending_first:
                    self.status.set("本机服务已变化，旧首发可能已保存。请先查看历史，不要重发。")
            self._refresh_empty_intro()
            if self._retire_stale_chat_upload_progress():
                self._paint_chat_attachments()
            else:
                self._update_attachment_summary()
            self.update_controls()
            if snapshot.get("chat_proposals_enabled") and not self.tz_row.winfo_manager():
                self.tz_row.pack(side="left", padx=12, before=self._chat_shortcut)
            elif not snapshot.get("chat_proposals_enabled") and self.tz_row.winfo_manager():
                self.tz_row.pack_forget()
            mode = local_model_status(snapshot.get("model_enabled"))
            self.connection.set(f"127.0.0.1:{self.api.port}  ·  {mode}")
            self.refresh_thread_list(snapshot.get("threads") or [])
            for key in self.panels:
                self.fill_panel(key)
            alerts = {row_id(r) for r in snapshot.get("alerts", []) if not r.get("dismissed")}
            active_chat = "send" in self.active
            if alerts and self.last_alerts is not None and alerts - self.last_alerts and not active_chat:
                self.status.set("有新通知，请查看「通知」。")
            self.last_alerts = alerts
            if (explicit and not was_checking_reminders and not stale_reminders
                    and not was_checking_followups and not stale_followups
                    and not stale_memory and not stale_alerts and not stale_writes and not stale_drafts
                    and self._pending_memory_create is None
                    and self._pending_draft_create is None and self._pending_preview_create is None
                    and self._pending_reminder_create is None
                    and self._pending_followup_create is None
                    and not self.thread_rows and not active_chat and not self._unverified_writes):
                self.status.set(self._empty_chat_status(snapshot))
            if (self.chat_id is None and self.thread_rows and not active_chat
                    and not self._explicit_unbound_draft
                    and "create" not in self.active and not self._auto_create_unconfirmed and self._first_offline_pending is None
                    and not self.compose.get("1.0", "end-1c")):
                # Do not let a broad list preempt an unbound first draft, or
                # outrun the exact receipt of an explicit new conversation.
                self.activate(row_id(self.thread_rows[0]))
            elif explicit and self.chat_id and not active_chat:
                self.load_history(self.chat_id)
                self.load_chat_attachment_links(self.chat_id)
                self.load_chat_proposals(self.chat_id)
                self.load_tracked_turn(self.chat_id)
            elif watch is not None:
                self._sync_open_history(*watch)
            if stale_reminders or stale_followups or stale_memory or stale_alerts or stale_writes or stale_drafts:
                self.refresh()
        def disconnected(msg):
            self._intro_snapshot_ok = False
            self._followup_plan_overview = None
            self._sync_reminder_overview()
            selected_plan = self.selected_record("reminders")
            if selected_plan and selected_plan.get("state") in ("fired", "cancelled"):
                self.panel_detail("reminders")  # Retire the previously verified event time.
            self.panel_detail("followups")
            self._sync_recurring_resume_cue()
            self._sync_alert_dismiss_control()
            self._invalid_visible_attachment_card(self._attachment_card_context)
            self._refresh_empty_intro()
            self._close_alert_reader()
            # An overview read can fail even while the launcher-owned service
            # is running. Retry the same workspace, not a second server.
            self.connection.set(f"状态未确认 · 127.0.0.1:{self.api.port} · 点「刷新」重试，无需配置模型。")
            if (reminder_revision != self._reminder_revision or followup_revision != self._followup_revision
                    or memory_revision != self._memory_revision
                    or alert_revision != self._alert_revision
                    or write_revision != self._write_revision or draft_revision != self._draft_create_revision):
                self.refresh()
            elif explicit:
                self.status.set(msg)
        self.run("snapshot", read_overview, applied,
                 on_error=disconnected, notice="正在刷新…" if explicit else None)

    def _detach_memory_search(self):
        stop = vars(self).pop("_stop_memory_search", None)
        if stop is not None:
            stop()

    def selected_record(self, key):
        # Memory list indices belong to its currently rendered local search, not the full snapshot.
        rows = self._memory_rows if key == "memory" else self.snapshot.get(key) or []
        index = self.panels[key][2].curselection()
        return rows[index[0]] if index and index[0] < len(rows) else None

    def _observed_reminder_snapshot(self, row):
        """Original atomic observation of exactly this visible reminder."""
        scope = self._followup_receipt_scope()
        seen = self._followup_plan_overview
        ident = row_id(row)
        if (not self._intro_snapshot_ok or scope is None or seen is None
                or seen[0] != (scope, self._followup_revision, self._reminder_revision, self._alert_revision)
                or [r for r in seen[1]["reminders"] if row_id(r) == ident] != [row]):
            return None
        return seen[1]

    def _visible_fired_notice_clock(self, row):
        # A missing/dismissed notice is not evidence that delivery failed.
        seen = self._observed_reminder_snapshot(row)
        ident = row_id(row)
        if seen is None or sum(r["reminder_id"] == ident for r in seen["alerts"]) != 1:
            return None
        matches = [r for r in self.snapshot.get("alerts", ()) if r.get("reminder_id") == ident]
        if len(matches) == 1:
            return _verified_notice_times(self.snapshot).get(row_id(matches[0]))
        return None

    def _linked_reminder_status(self, row):
        """A completed/uncertain follow-up cannot leave an actionable old plan."""
        if row is None or row.get("state") != "scheduled":
            return None
        linked = [item for item in self.snapshot.get("followups", [])
                  if item.get("reminder_id") == row.get("id")]
        if len(linked) != 1:
            return None
        item = linked[0]
        if (not item.get("due_at") or item["due_at"] != row.get("due_at")
                or item.get("created_at") != row.get("created_at")
                or f"跟进：{item.get('text')} · {item.get('next_step')}" != row.get("text")):
            return None
        if _completed_followup_receipt(item, item):
            return "关联跟进已完成，提醒是已触发还是已撤回尚待核对。请刷新列表，不要再次撤回。"
        if self._pending_followup_create is not None and row_id(item) == self._pending_followup_create[0]:
            return "关联跟进保存回执尚未核对。提醒状态待核对，不会重复撤回。"
        target = self._unverified_followups.get(row_id(item))
        if target is not None and _same_followup(target, item):
            return "关联跟进完成尚未确认，提醒状态待核对。请刷新列表，不要再次撤回。"
        return None

    def fill_panel(self, key, *, locally_deleted_memory=None):
        frame, title, box, detail = self.panels[key]
        rows = self.snapshot.get(key) or []
        previous = getattr(box, "_focus_id", None)
        searching = False
        if key == "memory":
            # Fold only the local search key, never the displayed or edited
            # note. Compatibility-equivalent notes can still have distinct IDs.
            def memory_search_key(text):
                return unicodedata.normalize("NFKC", text).casefold()

            terms = tuple(dict.fromkeys(memory_search_key(self._memory_query.get()).split()))
            searching = bool(terms)
            total = len(rows)
            # Number identical full bodies oldest-first within the already loaded
            # overview. Neither a filter nor a newer copy renumbers an older row.
            totals = Counter(row_text(row) for row in rows)
            captions = _distinct_list_captions(totals)
            # List rows flatten whitespace; distinguish different literal notes
            # that would otherwise look identical before opening their detail.
            # Compute from all loaded notes, not just the filtered result.
            layouts = {}
            for body in dict.fromkeys(row_text(r) for r in reversed(rows)):
                layouts.setdefault(" ".join(body.split()), []).append(body)
            for variants in layouts.values():
                if len(variants) < 2:
                    continue
                cues = [f"{len(body.splitlines()) or 1} 行 · {body.count(' ')} 个空格"
                        for body in variants]
                counts, seen_layout = Counter(cues), Counter()
                for body, cue in zip(variants, cues):
                    seen_layout[cue] += 1
                    extra = f" · 排版 {seen_layout[cue]}/{counts[cue]}" if counts[cue] > 1 else ""
                    captions[body] = f"{cue}{extra}    {captions[body]}"
            seen = Counter()
            box._memory_copy_labels = {}
            for row in reversed(rows):
                body = row_text(row)
                if totals[body] > 1:
                    seen[body] += 1
                    box._memory_copy_labels[row_id(row)] = f"同文记忆 {seen[body]} / {totals[body]}"
            if searching:
                # Match all tokens in the same note, even across lines; never
                # combine records or rewrite the literal body used for review.
                def matches(row):
                    body = memory_search_key(row_text(row))
                    return all(term in body for term in terms)
                rows = [r for r in rows if matches(r)]
            self._memory_rows = rows
            self._memory_count.configure(text=f"找到 {len(rows)} / {total} 条" if searching else "")
        anchored = key in ("alerts", "reminders", "memory", "followups", "drafts", "actions")
        top_row, selected_visible = None, False
        if anchored:
            # Rebuilding a Tk Listbox resets both its viewport and its active
            # keyboard row, even when the selection is restored separately.
            ids = getattr(box, "_row_ids", ())
            if ids:
                top_row = ids[box.nearest(0)]
                selected = box.curselection()
                selected_visible = bool(selected and box.bbox(selected[0]))
            box._row_ids = [row_id(r) for r in rows]
        box.delete(0, "end")
        # A background removal must not hand an edit/delete button to another
        # memory, even if its abbreviated label looks identical. Only a confirmed
        # local delete of the exact current selection may advance the list.
        hold_memory = (key == "memory" and previous is not None and previous != locally_deleted_memory
                       and (previous == "" or all(row_id(r) != previous for r in self.snapshot.get("memory", ()))))
        choice = None if (searching or hold_memory or (key == "alerts" and previous is not None)
                          or (key in ("followups", "drafts", "actions", "reminders") and previous == "")) else 0
        notice_times = _verified_notice_times(self.snapshot) if key == "alerts" else {}
        # Match the task selector's identity cue using only already visible
        # task notices. It is presentation, not a source or navigation grant.
        task_notice_ids = {}
        if key == "alerts":
            for i, r in enumerate(rows):
                if "task_id" in r:
                    source = _alert_source(r, (), ())
                    if source and source[0] == "task":
                        task_notice_ids[i] = source[1]
        short_counts = Counter(task[:8] for task in set(task_notice_ids.values()))
        # Distinguish rows whose visible title is identical, including titles
        # which only differ beyond the normal abbreviated caption.
        followup_captions = Counter(brief(row_text(r)) for r in rows) if key == "followups" else {}
        clipped_followups = _followup_clipped_cues(rows) if key == "followups" else {}
        followup_short_counts = (Counter(row_id(r)[:8] for r in rows if _TASK_ID.fullmatch(row_id(r)))
                                 if key == "followups" else {})
        if key == "drafts":
            # Choosing a pending draft should not require opening every
            # lookalike. Use original distinguishing words, and identify
            # separate records when their displayed captions still match.
            captions = _distinct_list_captions(row_text(r) for r in rows)
            draft_counts = Counter(captions[row_text(r)] for r in rows)
            draft_short_ids = Counter(row_id(r)[:8] for r in rows if _history_identity(row_id(r)))
        if key == "reminders":
            box._twin_ids = _reminder_twin_ids(rows)
            clipped_plans = _reminder_clipped_captions(rows)
        for i, r in enumerate(rows):
            if row_id(r) == previous:
                choice = i
            state = self._write_label(r) if key == "actions" else self.labels.get(r.get("state"), "")
            if key == "reminders" and self._linked_reminder_status(r):
                state = "待核对"
            if key == "drafts" and self._unverified_draft_decision(r) is not None:
                state = "决定待核对"
            prefix = (reminder_plan_clock(r.get("due_at"))[0] + " · " + state) if key == "reminders" else (state if key in ("drafts", "followups", "actions") else "")
            if key == "reminders" and row_id(r) in box._twin_ids:
                # Put the identity before the variable-width caption, including at minimum size.
                prefix = f"#{row_id(r)} · {prefix}"
            if key == "memory":
                prefix = box._memory_copy_labels.get(row_id(r), "")
            if key == "alerts" and _reminder_notice_candidate(r):
                clock = notice_times.get(row_id(r))
                prefix = ("计划 " + clock[1][:16] + " · " + clock[0]) if clock else "提醒时间待核对"
            if key == "alerts" and (task := task_notice_ids.get(i)):
                prefix = "任务 " + (task[:8] if short_counts[task[:8]] == 1 else task)
            if key == "followups" and followup_captions.get(brief(row_text(r)), 0) > 1:
                ident = row_id(r)
                if _TASK_ID.fullmatch(ident):
                    cue = ident[:8] if followup_short_counts[ident[:8]] == 1 else ident
                    if ident in clipped_followups:
                        prefix = f"{clipped_followups[ident]}    ·    {state} · {cue}"
                    else:
                        prefix = f"{state} · {cue} · 下一步：{brief(r.get('next_step'), 24)}"
            caption = captions[row_text(r)] if key in ("memory", "drafts") else brief(r["title"] if key == "actions" else row_text(r))
            if key == "drafts" and draft_counts[caption] > 1 and _history_identity(row_id(r)):
                ident = row_id(r)
                cue = ident[:8] if draft_short_ids[ident[:8]] == 1 else ident
                prefix += f" · #{cue}"
            label = (prefix + "    " if prefix else "") + caption
            if key == "reminders" and row_id(r) in clipped_plans:
                # Show the distinguishing words before a long clock at minimum
                # width. True identical twins keep their existing exact ID first.
                cue = clipped_plans[row_id(r)]
                label = (f"{prefix}    {cue}" if row_id(r) in box._twin_ids else f"{cue}    {prefix}")
            box.insert("end", label)
        if anchored and top_row in box._row_ids:
            box.yview(box._row_ids.index(top_row))
        if rows and choice is not None:
            box.selection_set(choice)
            if anchored:
                box.activate(choice)
                box.selection_anchor(choice)
                if selected_visible:
                    box.see(choice)
        if hold_memory and choice is None:
            box._focus_id = ""  # Retain a lost selection across polls until the owner picks.
        self.panel_detail(key)
        if (key == "memory" and searching and choice is None and previous
                and previous != locally_deleted_memory and not hold_memory):
            # The exact row still exists, but search hid it. Keep its identity
            # for restoring the list, not a selection: the detail and action
            # buttons above stay empty/disabled until it is visible again.
            box._focus_id = previous
        if key == "reminders":
            self._sync_reminder_overview()
        count = len([r for r in rows if not r.get("dismissed")]) if key == "alerts" else len(rows)
        if key == "followups":
            count = sum(r.get("state") == "open" for r in rows)
        if key == "memory":
            count = total  # Tab count is the saved total; the field shows local matches.
        caption = f" {title} ({count}) "
        if self.tabs.tab(frame, "text") != caption:
            self.tabs.tab(frame, text=caption)
            self._fit_native_tab_labels()

    def panel_detail(self, key):
        _, _, box, detail = self.panels[key]
        row = self.selected_record(key)
        waiting_memory = key == "memory" and getattr(box, "_focus_id", None) == ""
        waiting_notice = key == "alerts" and getattr(box, "_focus_id", None) == ""
        waiting_followup = key == "followups" and getattr(box, "_focus_id", None) == ""
        waiting_draft = key == "drafts" and getattr(box, "_focus_id", None) == ""
        waiting_action = key == "actions" and getattr(box, "_focus_id", None) == ""
        waiting_reminder = key == "reminders" and getattr(box, "_focus_id", None) == ""
        box._focus_id = row_id(row) if row else ("" if waiting_memory or waiting_notice or waiting_followup
                                                   or waiting_draft or waiting_action or waiting_reminder else None)
        value = row_text(row) if row else "暂无记录。"
        if key == "memory":
            self._sync_memory_edit_controls(row)
            copy_label = box._memory_copy_labels.get(row_id(row)) if row else None
            if copy_label:
                clock = reminder_plan_clock(row.get("created_at"))[0]
                saved = "保存时间待核对" if clock == "时间无法核对" else "保存于 " + clock
                value = f"{copy_label} · {saved}\n\n{value}"
            if self._memory_create_unconfirmed(row):
                value += "\n\n这是当前列表内容。该编号的新增保存尚未核对；请先核对或停止本次跟踪，再编辑或删除。"
            if not row and self._memory_query.get().strip():
                value = ("请选择一条匹配的记忆。" if self._memory_rows
                         else "没有匹配的记忆。可以换个关键词，或清除查找。")
            elif not row and waiting_memory and self._memory_rows:
                value = "请选择一条记忆，再编辑或删除。"
        if key == "reminders":
            linked_pending = self._linked_reminder_status(row)
            scope = self._followup_receipt_scope()
            checking = bool(row and (scope, row_id(row)) in self._unverified_reminders)
            self._cancel_plan_button.configure(text="核对撤回状态" if checking else "撤回所选",
                state="normal" if scope is not None and not linked_pending
                and (checking or row and row.get("state") == "scheduled") else "disabled")
            if row:
                local_clock, utc_clock = reminder_plan_clock(row.get("due_at"))
                cue = f"同名同刻 · 提醒编号：{row_id(row)}\n" if row_id(row) in box._twin_ids else ""
                clocks = f"{cue}本机时间：{local_clock}\nUTC：{utc_clock}"
                if row.get("state") == "fired":
                    notice_clock = self._visible_fired_notice_clock(row)
                    clocks += (f"\n本机通知记录：{notice_clock[0]}\n通知记录时间（本机）：{notice_clock[2]}"
                               "\n这条记录不代表送达、已读或事项完成。"
                               if notice_clock else "\n通知记录时间待核对。")
                elif row.get("state") == "cancelled":
                    # The immediate POST receipt has no withdrawal timestamp.
                    # Only show the recorded time from this exact overview row.
                    stamp = row.get("cancelled_at")
                    local, utc_clock = reminder_plan_clock(stamp)
                    if (self._observed_reminder_snapshot(row) is not None and isinstance(stamp, str)
                            and utc_clock != "时间无法核对" and stamp.endswith("+00:00")
                            and datetime.fromisoformat(stamp).isoformat(timespec="microseconds") == stamp):
                        clocks += f"\n提醒状态：已撤回\n撤回时间（本机）：{local}"
                    else:
                        clocks += "\n撤回记录待核对。"
                value = clocks + "\n\n" + value
                if linked_pending:
                    value += "\n\n" + linked_pending
                elif checking:
                    value += "\n\n撤回结果待核对。核对只读取提醒记录，不会再次撤回。"
                if any(other != scope and ident == row_id(row) for other, ident in self._unverified_reminders):
                    value += "\n\n原撤回请求属于其他服务；当前记录不能确认原请求。"
            elif waiting_reminder and self.snapshot.get("reminders"):
                value = "本机提醒服务已变化，请重新选择计划。"
        if key == "alerts":
            if _reminder_notice_candidate(row):
                clock = _verified_notice_times(self.snapshot).get(row_id(row))
                if clock is None:
                    value += "\n\n提醒时间待核对。"
                else:
                    status, due_local, record_local, due_utc, record_utc = clock
                    value += (f"\n\n通知记录：{status}\n原计划时间（本机）：{due_local}"
                              f"\n通知记录时间（本机）：{record_local}"
                              f"\n原计划 UTC：{due_utc}\n通知记录 UTC：{record_utc}"
                              "\n仅为本机通知记录，不代表送达、已读或事项完成。")
            source = _alert_source(row, self.snapshot.get("followups", []), self.snapshot.get("reminders", []))
            if source and source[0] == "task":
                value += "\n\n任务编号：" + source[1]
            jump = self._notice_plan_jump
            if jump and (not row or _notice_plan_binding(self.snapshot, row_id(row)) != jump[1]):
                self._notice_plan_jump = jump = None
            reader = self._alert_reader
            if reader and source not in (("chat", reader[1]), ("file-watch", reader[1])):
                self._alert_reader = reader = None
            label = {"task": "打开任务", "followup": "查看跟进", "reminder": "查看提醒计划",
                     "chat": "查看原消息", "file-watch": "查看变更回执"}[source[0]] if source else "查看来源"
            if reader:
                watch_receipt = source[0] == "file-watch"
                label = "收起变更回执" if watch_receipt else "收起原消息"
                if watch_receipt:
                    value += "\n\n" + ("正在核对变更回执…" if reader[2] is None else reader[2])
                else:
                    value += "\n\n" + ("正在核对原消息…" if reader[2] is None else "原对话 · 你当时说\n" + reader[2])
            if jump:
                label = "正在核对来源…"
            self._open_alert_button.configure(text=label, state="normal" if source and not jump else "disabled")
            self._sync_alert_dismiss_control()
            self._sync_notice_attachment()
            if row is None and self.snapshot.get("alerts"):
                box._focus_id = ""  # Remain unselected across subsequent polls.
                value = "请选择一条通知。"
            watch = self.snapshot.get("file_watch") or {}
            active = watch.get("active")
            if watch.get("enabled") and not (row and row.get("kind") == "file-watch"):
                value += ("\n\n当前只监视 dot-watch 中的 " + active["filename"] if active
                          else "\n\n没有启用文件监视。")
        if key == "followups":
            detail._step_entry = None
            pair = self._visible_followup_pair(row) if row else None
            self._followup_plan_button.configure(state="normal" if pair and pair["reminder"] else "disabled")
            self._followup_complete_button.configure(state="normal" if row and row.get("state") == "open" else "disabled")
        if row and key == "followups":
            # Read the same already-checked overview, not a reminder status or
            # the time this list happened to refresh.
            status = self.labels.get(row["state"], "待核对") if pair else "待核对"
            summary = "跟进状态：" + status
            if pair and row["state"] == "done" and _completed_followup_receipt(row, row):
                summary += "\n完成时间（本机）：" + reminder_plan_clock(row["completed_at"])[0]
            value = summary + "\n\n" + value
            value += "\n\n关联提醒：" + self._followup_plan_label(pair)
            if row.get("due_at") is not None:
                local_clock, utc_clock = reminder_plan_clock(row.get("due_at"))
                value += f"\n原计划时间（本机）：{local_clock}\nUTC：{utc_clock}"
            # Compute the start from this rendered field boundary; the title and
            # step may themselves contain newlines or the literal label.
            detail._step_entry = (row_id(row), f"{value.count(chr(10)) + 3}.{len('下一步：')}")
            value += "\n\n下一步：" + row["next_step"]
            if _TASK_ID.fullmatch(row_id(row)):
                value += "\n\n跟进编号：" + row_id(row)
            if row_id(row) in self._unverified_followups:
                if self._unverified_followup_scopes.get(row_id(row)) != self._followup_receipt_scope():
                    value += "\n原完成请求属于其他服务或暂未核实；当前记录不能确认原请求，不会再次提交。"
                else:
                    value += "\n完成请求尚未核实。点击「完成所选」只会刷新状态，不会再次提交。"
        if key == "actions":
            allow, reject, check = self._write_buttons
            unknown = bool(row and row["id"] in self._unverified_writes)
            unconfirmed_create = bool(row and self._preview_create_unconfirmed(row["id"]))
            scope = self._followup_receipt_scope()
            state = (row["state"] if row and scope is not None and not unknown
                     and not unconfirmed_create and not self._sending_write else None)
            allow.configure(state="normal" if state in ("pending", "approved") else "disabled")
            reject.configure(state="normal" if state == "pending" else "disabled")
            check.configure(state="normal" if unknown and not self._sending_write else "disabled")
            if row:
                label = self._write_label(row)
                if unconfirmed_create:
                    label = "预览创建尚未确认。请在草稿页核对原编号，不要提交决定。"
                elif unknown:
                    if scope is not None and self._unverified_write_scopes.get(row["id"]) != scope:
                        label += "。原决定属于其他服务，当前记录不能核对原结果；不会再次提交。"
                    else:
                        label += "。核对只读取记录，不会重新提交决定。"
                elif row["state"] == "written":
                    label += f"\n写入时间：{local_stamp(row['written_at'])}（本机时间）。历史回执不代表文件仍在原处。"
                elif state == "approved":
                    label += "。不会自动重试。请先核对目标文件和目录权限。"
                value = (f"操作：新建本机 Markdown 文件（不覆盖）\n标题：{row['title']}\n"
                         f"路径：{row['destination']}\n状态：{label}\n\n正文：\n{row['text']}")
        draft_changed = False
        if key == "drafts":
            rendered = self._draft_review_key(row)
            draft_changed = rendered != getattr(box, "_draft_review", None)
            if draft_changed:
                box._draft_review = rendered
                box._draft_review_revision = getattr(box, "_draft_review_revision", 0) + 1
            self._sync_draft_decision_controls(row)
            if row:
                if self._unverified_draft_decision(row) is not None:
                    value = "状态：决定待核对\n仅核对原编号，不会再次提交决定。\n\n" + value
                else:
                    value = "状态：" + self.labels.get(row.get("state"), "待确认") + "\n\n" + value
            elif waiting_draft and self.snapshot.get("drafts"):
                value = "本机草稿服务已变化，请重新选择并核对草稿全文。"
        # An unchanged seven-second poll should not jump back to the top
        # while the owner is reading a long preview.
        plan_changed = False
        if key in ("followups", "reminders"):
            scope = self._followup_receipt_scope()
            plan = (scope, row_id(row), row.get("state")) if scope is not None and row else None
            plan_changed = plan is None or plan != getattr(detail, "_reading_plan", None)
            detail._reading_plan = plan
        notice_changed = False
        if key == "alerts":
            # Identical text can belong to different notifications. Preserve
            # a reading position only for the same uniquely selected notice.
            scope = self._followup_receipt_scope()
            ident = row_id(row) if row is not None else None
            notice = ((scope, ident, row.get("state")) if scope is not None and _history_identity(ident)
                      and sum(row_id(item) == ident for item in self.snapshot.get("alerts", ())) == 1 else None)
            notice_changed = notice is None or notice != getattr(detail, "_reading_notice", None)
            detail._reading_notice = notice
        if (draft_changed or plan_changed or notice_changed
                or key not in ("actions", "memory", "drafts", "followups", "reminders", "alerts")
                or detail.get("1.0", "end-1c") != value):
            detail.configure(state="normal")
            detail.delete("1.0", "end")
            detail.insert("end", value)
            if key in ("memory", "reminders", "followups", "drafts", "actions") or notice_changed:
                # Start a newly rendered record at its beginning, not Tk's
                # post-insert end mark. Unchanged notes stay put across polls.
                detail.mark_set("insert", "1.0")
                detail.yview_moveto(0)
            detail.configure(state="disabled")
        if key == "actions":
            rendered = self._action_preview_key(row)
            if rendered != getattr(box, "_action_preview", None):
                box._action_preview_revision = getattr(box, "_action_preview_revision", 0) + 1
                box._action_preview = rendered

    @staticmethod
    def _action_preview_key(row):
        if row is None:
            return None
        return tuple(row.get(key) for key in ("id", "binding", "state", "title", "destination", "text",
                                              "kind", "created_at", "content_sha256"))

    def refresh_thread_list(self, rows):
        box = self.threads
        previous = self.thread_rows
        selected = box.curselection()
        browsing = bool(selected and selected[0] < len(previous)
                        and row_id(previous[selected[0]]) == self.chat_id
                        and box.bbox(selected[0]) is None)
        self.thread_rows = rows
        if rows != previous:
            top = row_id(previous[box.nearest(0)]) if previous and box.size() else None
            box.delete(0, "end")
            for row in rows:
                identifier = row_id(row)
                title = brief(row.get("title") or "新会话", 32)
                # Put the same short identity cue as the finder ahead of the
                # caption, where a narrow rail cannot hide it behind a title.
                box.insert("end", f"{identifier[:8]} · {title}" if _TASK_ID.fullmatch(identifier) else title)
            if top:
                anchor = next((i for i, row in enumerate(rows) if row_id(row) == top), None)
                if anchor is not None:
                    box.yview(anchor)
        self.mark_thread(reveal=not browsing)
        if rows != previous:
            refresh_finder = getattr(getattr(self, "_finder_window", None), "_refresh_loaded_rows", None)
            if refresh_finder is not None:
                refresh_finder()
        # The model review gate depends on the actual selected row, not just
        # chat_id. A fast history reply can run controls before this list.
        entry = getattr(self, "_ordinary_native_text", None)
        if entry is not None:
            entry.sync()

    def _paint_current_thread(self, row):
        if row is not None:
            identifier, title = row_id(row), row.get("title")
            if _TASK_ID.fullmatch(identifier) and isinstance(title, str) and title.strip():
                caption = f"{identifier[:8]} · {title} · 编号 {identifier}"
            else:
                caption = "当前会话资料待核对"
        elif self.chat_id is not None:
            caption = "当前会话资料待核对"
        elif self._explicit_unbound_draft:
            caption = "新会话草稿 · 未绑定"
        else:
            caption = "未选择已保存会话"
        # An ordinary overview refresh must not reset the owner's read
        # position or selection in the unchanged read-only title.
        if self._current_thread_text.get() != caption:
            self._current_thread_text.set(caption)
            self._current_thread_reader.selection_clear()
            self._current_thread_reader.xview_moveto(0)

    def mark_thread(self, *, reveal=True):
        self.threads.selection_clear(0, "end")
        selected = None
        for i, row in enumerate(self.thread_rows):
            if row_id(row) == self.chat_id:
                self.threads.selection_set(i)
                # Tk moves from the active row on Up/Down, not from the selection.
                self.threads.activate(i)
                self.threads.selection_anchor(i)
                if reveal:
                    self.threads.see(i)
                self.chat_title.set(brief(row.get("title") or "新会话"))
                selected = row
                break
        self._paint_current_thread(selected)
        if self.chat_proposals:
            # A fresh preview can precede the first list containing its thread.
            self.update_controls()

    def find_thread(self, _=None):
        """Find loaded titles or displayed identifiers. Exact selection opens history."""
        tk, ttk = self.tk, self.ttk
        previous = self._finder_window
        if previous is not None and previous.winfo_exists():
            previous.lift()
            return "break"
        win = self._finder_window = tk.Toplevel(self.root)
        win.title("查找会话")
        win.transient(self.root)
        frame = ttk.Frame(win, padding=12)
        frame.pack(fill="both", expand=True)
        intro = "查已载入标题/编号；空格分隔词"
        hint = ttk.Label(frame, text=intro, wraplength=420, justify="left")
        hint.pack(fill="x", anchor="w")

        def fit_hint(event):
            if event.width > 32:
                width = max(1, min(420, event.width - 28))
                if int(hint.cget("wraplength")) != width:
                    hint.configure(wraplength=width)

        frame.bind("<Configure>", fit_hint, add="+")
        query = tk.StringVar(master=win)
        entry = ttk.Entry(frame, textvariable=query, width=42)
        entry.pack(fill="x", pady=(6, 5))
        buttons = ttk.Frame(frame)
        buttons.pack(side="bottom", fill="x", pady=(8, 0))
        from tkinter.scrolledtext import ScrolledText
        # A long caption must not push the list (and another same-name row)
        # out of the compact dialog. The exact selected identity is always
        # in a bounded, scrollable reader, independent of the result list.
        detail = ScrolledText(frame, wrap="char", height=3, width=1, padx=4, pady=2,
                              takefocus=True, state="disabled", exportselection=False)
        detail.pack(side="bottom", fill="x", pady=(4, 0))

        def scroll_detail(*args):
            if args and args[0] == "moveto":
                # Tk can retain the old line-pixel total briefly after a
                # resize. A thumb fraction is not accurate until the wrapped
                # lines of this bounded title/identity have been measured.
                # Synchronise those real metrics before this one user drag.
                detail.count("1.0", "end", "update", "ypixels")
            detail.yview(*args)

        detail.vbar.configure(takefocus=False, command=scroll_detail)
        detail.bind("<Tab>", self.traverse_composer)
        detail.bind("<Shift-Tab>", lambda event: self.traverse_composer(event, reverse=True))
        if self.root.tk.call("tk", "windowingsystem") == "x11":
            # Ctrl+A on stock X11 Text is line motion; copy the reviewed
            # thread summary, without touching the result or the chat draft.
            detail.bind("<Control-a>", self._select_all_chat_text)
            detail.bind("<ISO_Left_Tab>", lambda event: self.traverse_composer(event, reverse=True))

        def paint_info(text):
            detail.configure(state="normal")
            detail.delete("1.0", "end")
            detail.insert("1.0", text)
            detail.mark_set("insert", "1.0")
            detail.configure(state="disabled")
            detail.yview_moveto(0)
        grid = ttk.Frame(frame)
        grid.pack(fill="both", expand=True)
        grid.columnconfigure(0, weight=1)
        grid.rowconfigure(0, weight=1)
        box = tk.Listbox(grid, height=7, width=56, exportselection=False)
        vertical = ttk.Scrollbar(grid, orient="vertical", command=box.yview)
        horizontal = ttk.Scrollbar(grid, orient="horizontal", command=box.xview)
        box.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        box.grid(row=0, column=0, sticky="nsew")
        vertical.grid(row=0, column=1, sticky="ns")
        horizontal.grid(row=1, column=0, sticky="ew")
        # Native Tab uses window stacking order, not pack order. The lower
        # panels are packed first to reserve their height, but a keyboard
        # reader should visit results, exact identity, then Open/Cancel.
        grid.lower(detail.frame)
        buttons.lift()
        matches = []
        painted = None

        def summary():
            return f"{len(matches)} 个匹配。选择后打开。" if matches else "没有匹配的已载入会话。"

        def close(_event=None):
            self._finder_window = None
            win.destroy()
            self.threads.focus_set()
            return "break"

        def select(_event=None, *, reconfirm=False):
            nonlocal painted
            ix = box.curselection()
            hint.configure(text="选择已变化，核对编号后再打开。" if reconfirm else intro)
            if not ix or ix[0] >= len(matches):
                painted = None
                paint_info(summary())
                go.state(["disabled"])
                return
            painted = matches[ix[0]]
            identifier, title, stamp = painted
            instant = reminder_plan_clock(stamp)[0] if stamp else "未记录"
            paint_info(f"会话编号：{identifier}\n创建时间（本机）：{instant}\n标题：{title}")
            go.state(["!disabled"])

        def identity(row):
            return row_id(row), str(row.get("title") or "新会话"), row.get("created_at")

        def search_text(text):
            # Only the local search key is folded; display and open_selected()
            # keep the exact original title, timestamp and conversation ID.
            return unicodedata.normalize("NFKC", text).casefold()

        def fill(*_args, overview=False):
            nonlocal painted
            terms = search_text(query.get()).split()
            updated = []
            for row in self.thread_rows:
                key, title, stamp = identity(row)
                folded = search_text(title)
                # The rail already exposes the short ID and the selected
                # reader the full ID. Match either exact form, not arbitrary
                # ID fragments, and never query unloaded conversations.
                identifiers = (key[:8], key) if _TASK_ID.fullmatch(key) else ()
                if key and all(term in folded or term in identifiers for term in terms):
                    updated.append((key, title, stamp))
            if overview and updated == matches:
                return  # Changes to other titles must not disturb the reader.
            # Keep a reviewed identity, not its old position: a new thread
            # can be inserted ahead of several same-name rows in a live poll.
            ix = box.curselection()
            keep = (overview and ix and ix[0] < len(matches)
                    and matches[ix[0]] == painted and updated.count(painted) == 1)
            top = matches[box.nearest(0)] if overview and matches else None
            matches[:] = updated
            box.delete(0, "end")
            if matches:
                # Keep the distinguishing identity at the visible start of
                # the row, even when two titles differ beyond the viewport.
                box.insert("end", *(f"{key[:8]}  ·  {local_stamp(stamp)}  ·  {title}" for key, title, stamp in matches))
            if top in matches:
                box.yview(matches.index(top))
            if keep:
                pos = matches.index(painted)
                box.selection_set(pos)
                box.activate(pos)
                box.selection_anchor(pos)
                return  # Do not erase a selection inside the unchanged detail.
            changed = overview and painted is not None
            painted = None
            hint.configure(text="会话列表已更新，请重新选择。" if changed else intro)
            paint_info(summary())
            go.state(["disabled"])

        win._refresh_loaded_rows = lambda: fill(overview=True)

        def open_selected(_event=None):
            ix = box.curselection()
            if ix and ix[0] < len(matches):
                selected = matches[ix[0]]
                if selected != painted:
                    # A native selection can precede its virtual event. An
                    # old visible identity is not a request to open another
                    # same-name conversation. Paint first, require a fresh click.
                    select(reconfirm=True)
                    return "break"
                if selected in map(identity, self.thread_rows):
                    key = selected[0]
                    close()
                    if key != self.chat_id:
                        self.activate(key)
                    self.compose.focus_set()
                else:
                    fill()
                    paint_info("会话列表已更新，请重新选择。")
            return "break"

        def enter_results(_event):
            if matches:
                ix = box.curselection()
                # Looking back at unchanged search terms does not choose a
                # different conversation. Only resume a still-reviewed match;
                # a changed query/overview has already invalidated its identity.
                reviewed = bool(ix and ix[0] < len(matches) and matches[ix[0]] == painted)
                pos = ix[0] if reviewed else 0
                box.focus_set()
                if not reviewed:
                    box.selection_clear(0, "end")
                    box.selection_set(pos)
                    select()
                box.activate(pos)
                box.selection_anchor(pos)
                box.see(pos)
            return "break"

        go = ttk.Button(buttons, text="打开会话", command=open_selected)
        go.pack(side="right")
        cancel = ttk.Button(buttons, text="取消", command=close)
        cancel.pack(side="right", padx=(0, 6))

        last_layout = None

        def fit_height(_event=None):
            nonlocal last_layout
            height = frame.winfo_height()
            if height <= 1:
                return
            # Use this display's actual font metrics, not a DPI assumption.
            # Always reserve two complete result rows and the horizontal
            # scrollbar before allowing the bounded title reader more lines.
            def linespace(widget):
                return int(widget.tk.call("font", "metrics", widget.cget("font"), "-linespace"))

            row_edges = 2 * (int(box.cget("borderwidth")) + int(box.cget("highlightthickness")))
            configured_rows = max(1, int(box.cget("height")))
            row_height = max(linespace(box), (box.winfo_reqheight() - row_edges + configured_rows - 1)
                             // configured_rows)
            list_height = max(row_edges + 2 * row_height, vertical.winfo_reqheight()) + horizontal.winfo_reqheight()
            text_line = max(1, linespace(detail))
            text_edges = 2 * sum(int(detail.cget(k)) for k in ("pady", "borderwidth", "highlightthickness"))

            def reader_height(lines):
                return max(text_edges + lines * text_line, detail.vbar.winfo_reqheight())

            fixed = hint.winfo_reqheight() + entry.winfo_reqheight() + max(go.winfo_reqheight(), cancel.winfo_reqheight()) + list_height
            normal = fixed + 24 + 11 + 8 + 4 + reader_height(3)
            compact = height < normal
            # At compact sizes, trim only redundant whitespace rather than
            # the font, controls, scrollbars or either complete result row.
            # Retain the usual spacing whenever the actual display permits.
            snug = (2, (2, 0), (1, 0), (1, 0))
            roomy = (4, (2, 1), (2, 0), (2, 0))
            def spacing_size(spacing):
                p, *gaps = spacing
                return 2 * p + sum(sum(gap) for gap in gaps)
            if compact:
                spacing = roomy if height >= fixed + spacing_size(roomy) + reader_height(1) else snug
            else:
                spacing = (12, (6, 5), (8, 0), (4, 0))
            pad, entry_gap, action_gap, detail_gap = spacing
            used = fixed + spacing_size(spacing)
            lines = next((n for n in (3, 2, 1) if used + reader_height(n) <= height), 1)
            # Exceptionally large accessibility fonts may not physically
            # fit both rows and even one reader line in a 235px window. Ask
            # Tk for only that measured minimum; never clip either control.
            minimum = fixed + spacing_size(snug) + reader_height(1)
            # At extreme magnification the action buttons can exceed the
            # compact width as well. Do not let packing cut off Cancel.
            min_width = 24 + max(go.winfo_reqwidth() + cancel.winfo_reqwidth() + 6,
                                 vertical.winfo_reqwidth() + horizontal.winfo_reqwidth(),
                                 detail.vbar.winfo_reqwidth() + detail.winfo_reqwidth())
            layout = (pad, entry_gap, action_gap, detail_gap, lines, min_width, minimum)
            if layout == last_layout:
                return
            last_layout = layout
            frame.configure(padding=(12, pad))
            entry.pack_configure(pady=entry_gap)
            buttons.pack_configure(pady=action_gap)
            detail.pack_configure(pady=detail_gap)
            if int(detail.cget("height")) != lines:
                detail.configure(height=lines)
            if win.minsize() != (min_width, minimum):
                win.minsize(min_width, minimum)

        for widget in (frame, hint, entry, go, cancel, detail, box, horizontal, vertical):
            widget.bind("<Configure>", fit_height, add="+")
        box.bind("<<ListboxSelect>>", select)
        box.bind("<Return>", open_selected)
        box.bind("<KP_Enter>", open_selected)
        entry.bind("<Down>", enter_results)
        win.bind("<Escape>", close)
        win.protocol("WM_DELETE_WINDOW", close)
        trace = query.trace_add("write", fill)
        def cleanup(event):
            if event.widget is win:
                query.trace_remove("write", trace)
                del win._refresh_loaded_rows
                if self._finder_window is win:
                    self._finder_window = None
        win.bind("<Destroy>", cleanup)
        fill()
        win.grab_set()
        entry.focus_set()
        return "break"

    def select_thread(self, _=None):
        ix = self.threads.curselection()
        if ix and ix[0] < len(self.thread_rows):
            identifier = row_id(self.thread_rows[ix[0]])
            if identifier and identifier != self.chat_id:
                self.activate(identifier)

    def _unbound_entry_available(self):
        # This is a client-only view, not another listener or grant. Show it
        # in the ordinary offline workspace. If a prior draft or uncertain
        # first send exists, retain its navigation even during disconnection.
        return (self._explicit_unbound_draft or bool(self.typed.get(None)) or
                self._first_offline_pending is not None or self._auto_create_unconfirmed or
                (self._intro_snapshot_ok and self.snapshot.get("first_offline_turn_enabled") is True
                 and self.snapshot.get("model_enabled") is False))

    def start_new_draft(self):
        if (self.chat_id is None or not self._unbound_entry_available()
                or self.tabs.select() != str(self.chat_tab)
                or {"create", "send", "retry-turn", "attach-read"} & self.active
                or self._attachment_resume_dialog):
            return
        self.activate(None, unbound=True)

    def activate(self, identifier, *, unbound=False):
        # The new-draft view has no thread ID, but its ordinary unsent editor
        # still owns a caret and replacement range. A first-send receipt or
        # in-flight create is a different lifecycle; never carry its indices.
        plain_unbound = (self._first_offline_pending is None and not self._auto_create_unconfirmed
                         and not ({"create", "send", "retry-turn", "attach-read"} & self.active))
        park_position = self.chat_id is not None or (self._explicit_unbound_draft and plain_unbound)
        if unbound:
            if identifier is not None or self.chat_id is None:
                return
            self._explicit_unbound_draft = True
        elif not identifier:
            return
        else:
            self._explicit_unbound_draft = False
        # A selected existing conversation does not retire the uncertain
        # unbound draft. Only its own verified recovery/explicit destination
        # can retire that slot's guard; otherwise a return could resend it.
        changed_chat = identifier != self.chat_id
        if changed_chat:
            entry = getattr(self, "_ordinary_native_text", None)
            if entry is not None:
                entry.changed()
            self._attachment_selection_revision += 1
            self._attachment_picker_issue = None
            # A new visit needs its own current missing-originals proof.
            # Do not briefly show a previous visit's cached recovery action.
            self.attachment_resume_rows.pop(identifier, None)
            self._paint_attachment_history((), "hidden")
        self.typed[self.chat_id] = self.compose.get("1.0", "end-1c")
        epoch = self.snapshot.get("memory_create_epoch")
        if (changed_chat and park_position and self.typed[self.chat_id] and self._intro_snapshot_ok
                and _history_identity(epoch) and not self.attachment_drafts.get(self.chat_id)
                and self.chat_id not in self.attachment_pending):
            # A selection has an active caret and a fixed end for Shift-arrow.
            # Store only widget positions for this ordinary parked input.
            selected = tuple(map(str, self.compose.tag_ranges("sel")))
            caret = self.compose.index("insert")
            anchor = None
            if selected and self.compose.tk.call("info", "commands", "::tk::TextAnchor"):
                mark = self.compose.tk.call("::tk::TextAnchor", self.compose)
                if str(mark) in self.compose.mark_names():
                    anchor = (mark, self.compose.index(mark))
            # A parked draft's visible line may differ from its caret, even
            # before it has a thread ID. park_position already excludes any
            # unbound first-send/create lifecycle whose identity is uncertain.
            reading_at = (self.compose.index("@0,0") if self.compose.winfo_viewable()
                          and self.compose.bbox("insert") is None else None)
            self._draft_positions[self.chat_id] = (epoch, caret, selected, anchor, reading_at)
        self.chat_id = identifier
        self.compose.configure(state="normal")
        self.chat_proposals, self.proposal_index = [], 0
        self.tracked_turn = None
        self.paint_tracked_turn()
        self.render_chat_proposal()
        if changed_chat:
            draft = self.typed.pop(None, "") if unbound else self.typed.get(identifier, "")
            # Restoring this slot into the shared widget isn't a new user edit.
            self._restoring_chat_draft = True
            try:
                self.compose.delete("1.0", "end")
                self.compose.insert("1.0", draft)
            finally:
                self._restoring_chat_draft = False
            position = self._draft_positions.pop(identifier, None)
            if (draft and position and self._intro_snapshot_ok and position[0] == epoch
                    and (identifier is not None or (unbound and plain_unbound))
                    and not self.attachment_drafts.get(identifier) and identifier not in self.attachment_pending):
                _, caret, selected, anchor, reading_at = position
                self.compose.mark_set("insert", caret)
                if len(selected) == 2:
                    self.compose.tag_add("sel", *selected)
                    if anchor:
                        self.compose.mark_set(*anchor)
                if reading_at is None:
                    self.compose.see("insert")
                else:
                    self.compose.yview(reading_at)
            # The widget is reused for every conversation. Its undo/redo
            # stack includes programmatic deletes/inserts; retaining it lets
            # Ctrl+Z reveal another conversation's unsent draft here.
            self.compose.edit_reset()
        self._paint_chat_attachments()
        self.mark_thread()
        if unbound:
            self.history_number += 1
            self.chat_title.set("新会话草稿 · 未绑定")
            self.write_history([])
            self.update_controls()
            if self._first_offline_pending:
                self.status.set("首发尚未核对；草稿保留。请核对原消息，不要重发。")
            elif self._auto_create_unconfirmed:
                self.status.set("此前的首发或新建仍未核对。请先查看历史，再明确选择会话。")
            else:
                self.status.set("新草稿仅在当前窗口保存；发送前没有新建会话。")
            self.compose.focus_set()
            return
        self.write_history([], empty="正在读取会话…")
        self.load_history(identifier)
        self.load_chat_proposals(identifier)
        self.load_tracked_turn(identifier)
        self.load_chat_attachment_links(identifier)

    def paint_tracked_turn(self):
        turn = self.tracked_turn
        if not turn:
            self.tracked_frame.pack_forget()
            return
        self.tracked_text.set(TURN_LABELS.get(turn["state"], "") + "  " + brief(row_text(turn.get("user_message") or {}), 92))
        if not self.tracked_frame.winfo_manager():
            self.tracked_frame.pack(side="bottom", fill="x", pady=(0, 6), after=self.compose)
        if turn.get("retryable"):
            self.retry_button.pack(anchor="w", pady=(4, 0))
        else:
            self.retry_button.pack_forget()
        self.update_controls()

    def load_tracked_turn(self, identifier):
        if not self.snapshot.get("turn_resume_enabled"):
            return
        self.tracked_turn_version += 1
        version = self.tracked_turn_version
        def received(doc):
            if self.chat_id != identifier or version != self.tracked_turn_version:
                return
            candidates = [r for r in doc.get("turns", [])
                          if r.get("thread_id") == identifier and r.get("state") in TURN_LABELS]
            self.tracked_turn = next((r for r in candidates if r.get("retryable")), None)
            self.tracked_turn = self.tracked_turn or (candidates[0] if candidates else None)
            self.paint_tracked_turn()
        api = self.api
        self.run(("tracked-turns", version), lambda: api.request(thread_path(identifier) + "/turns"),
                 received, on_error=lambda _: None)

    def retry_turn(self):
        item = self.tracked_turn
        identifier = self.chat_id
        if not item or item.get("thread_id") != identifier or not item.get("retryable") or {"send", "create"} & self.active:
            return
        def received(doc):
            if self.chat_id == identifier:
                self.history_number += 1
                self.write_history(doc.get("messages", []))
                state = (doc.get("turn") or {}).get("state")
                self.status.set("回复已保存。" if state == "complete" else TURN_LABELS.get(state, "请核对回复状态。"))
                self.load_tracked_turn(identifier)
        self.run("retry-turn", lambda: self.api.chat_post(thread_path(identifier) + "/turns",
                 {"id":item["id"], "retry":True, "expected_attempts":item["attempts"]}), received,
                 notice="正在继续这条本机回复…")

    def load_chat_proposals(self, identifier):
        if not self.snapshot.get("chat_proposals_enabled"):
            return
        self.proposal_version += 1
        version = self.proposal_version
        def loaded(doc):
            if self.chat_id != identifier or version != self.proposal_version:
                return
            selected = self.chat_proposals[self.proposal_index]["id"] if self.chat_proposals else None
            self.chat_proposals = self.visible_chat_proposals(identifier, doc)
            self.proposal_index = next((i for i, item in enumerate(self.chat_proposals)
                                        if item.get("id") == selected), 0)
            self.render_chat_proposal()
        self.run(("proposal-list", version),
                 lambda: self.api.request(thread_path(identifier) + "/proposals"), loaded)

    def visible_chat_proposals(self, thread, doc):
        guarded = [row for (owner, _), row in self.uncertain_proposals.items() if owner == thread]
        guard_ids = {row["id"] for row in guarded}
        rows = doc.get("proposals") if isinstance(doc, dict) else None
        if not isinstance(rows, list):
            return guarded
        ids = [row.get("id") for row in rows if isinstance(row, dict)]
        valid = [r for r in rows if _proposal_record(r, thread) and ids.count(r["id"]) == 1 and r["id"] not in guard_ids]
        pending = [r for r in valid if r["state"] == "pending"]
        # With no actionable decision, show the latest outcome, including expiry.
        return guarded + pending or [r for r in valid if r["state"] in ("approved", "rejected", "expired")][:1]

    def render_chat_proposal(self):
        if not self.chat_proposals:
            self.proposal_frame.pack_forget()
            return
        item = self.chat_proposals[self.proposal_index]
        unknown = (self.chat_id, item["id"]) in self.uncertain_proposals
        if unknown:
            self.proposal_check.pack(side="left", before=self.proposal_next)
        else:
            self.proposal_check.pack_forget()
        self.update_controls()
        payload = item["payload"]
        lines = ["创建本机提醒" if item["kind"] == "reminder" else "记录本机跟进",
                 payload["text"]]
        if payload.get("next_step"):
            lines.append("下一步：" + payload["next_step"])
        if payload.get("due_at"):
            exact = item.get("preview_local_time") or payload["due_at"]
            lines.append("提醒时间：" + exact.replace("T", " ", 1))
        else:
            lines.append("不设置提醒时间")
        if unknown:
            lines.append("决定待核对；核对只读取原提议，不会重复提交。")
        elif item["state"] == "approved":
            lines.append("已创建提醒 · 回执已保存" if item["kind"] == "reminder" else "已记录跟进 · 回执已保存")
        elif item["state"] == "rejected":
            lines.append("已拒绝，没有创建事项。")
        elif item["state"] == "expired":
            subject = "提醒" if item["kind"] == "reminder" else "跟进"
            lines[0] = "原请求：" + subject
            lines.append(f"确认期限已过，没有创建{subject}。如仍需要，请发一条新的请求。")
        if len(self.chat_proposals) > 1:
            lines.append(f"第 {self.proposal_index + 1}／{len(self.chat_proposals)} 项")
        preview = "\n".join(lines)
        self.proposal_text.set(preview)
        # Keep the reader's position/selection on a same-record refresh.
        # A different preview starts at the beginning, never omits the end.
        if self.proposal_body.get("1.0", "end-1c") != preview:
            self.proposal_body.configure(state="normal")
            self.proposal_body.delete("1.0", "end")
            self.proposal_body.insert("1.0", preview)
            self.proposal_body.configure(state="disabled")
            self.proposal_body.yview_moveto(0)
        self.proposal_next.configure(state="normal" if len(self.chat_proposals) > 1 else "disabled")
        if not self.proposal_frame.winfo_manager():
            self.proposal_frame.pack(side="bottom", fill="x", pady=(0, 8), after=self.compose)

    def cycle_chat_proposal(self):
        if self.chat_proposals:
            self.proposal_index = (self.proposal_index + 1) % len(self.chat_proposals)
            self.render_chat_proposal()

    def check_chat_proposal(self):
        if not self.chat_proposals or {"decide-proposal", "check-proposal"} & self.active:
            return
        shown = self.chat_proposals[self.proposal_index]
        thread = self.chat_id
        key = (thread, shown["id"])
        visit = self._attachment_selection_revision
        original = self.uncertain_proposals.get(key)
        if original is None or not self._thread_visit_current(thread, visit):
            return
        def done(doc):
            if self.uncertain_proposals.get(key) is not original or not self._thread_visit_current(thread, visit):
                return
            row = doc.get("proposal") if isinstance(doc, dict) else None
            if not _proposal_record(row, thread, original):
                self.status.set("仍未核对到原提议；没有重新提交。")
                return
            del self.uncertain_proposals[key]
            self.proposal_version += 1
            # Only this card was read. Preserve other displayed cards and their guards.
            self.chat_proposals = [row] + [r for r in self.chat_proposals if r["id"] != key[1]]
            self.proposal_index = 0
            self.render_chat_proposal()
            self.status.set({"approved": "已核对：本机已批准。", "rejected": "已核对：本机已拒绝。",
                             "pending": "仍待确认；没有重新提交。", "expired": "已过期；未创建事项。"}[row["state"]])
            self.refresh()
        self.run("check-proposal", lambda: self.api.request(thread_path(thread) + "/proposals/" + key[1]), done,
                 on_error=lambda _: self.status.set("仍未能核对本机决定。")
                 if self._thread_visit_current(thread, visit) else None)

    def decide_chat_proposal(self, decision):
        if (decision not in ("approve", "reject") or not self.chat_id or not self.chat_proposals
                or {"decide-proposal", "check-proposal"} & self.active):
            return
        thread = self.chat_id
        shown = self.chat_proposals[self.proposal_index]
        if not _proposal_record(shown, thread) or shown["state"] != "pending":
            return
        key = (thread, shown["id"])
        visit = self._attachment_selection_revision
        if key in self.uncertain_proposals or not self._thread_visit_current(thread, visit):
            return
        self.proposal_version += 1
        def uncertain(_):
            self.uncertain_proposals[key] = shown
            if not self._thread_visit_current(thread, visit):
                # Never repaint another visit with the first visit's reply.
                if self.chat_id == thread:
                    self.load_chat_proposals(thread)
                return
            self.proposal_version += 1
            self.chat_proposals = [shown] + [r for r in self.chat_proposals if r["id"] != key[1]]
            self.proposal_index = 0
            self.render_chat_proposal()
            self.status.set("决定未确认，请先核对本机记录。")
        def done(doc):
            row = doc.get("proposal") if isinstance(doc, dict) else None
            if (not _proposal_record(row, thread, shown) or doc.get("status") != "decided"
                    or row["state"] not in ("approved" if decision == "approve" else "rejected", "expired")
                    or row["receipt"] is None):
                uncertain(None)
                return
            if not self._thread_visit_current(thread, visit):
                # Never repaint another visit with the first visit's reply.
                if self.chat_id == thread:
                    self.load_chat_proposals(thread)
                return
            self.proposal_version += 1
            self.chat_proposals = self.visible_chat_proposals(thread, {"proposals": [row] +
                [r for r in self.chat_proposals if r["id"] != key[1]]})
            self.proposal_index = 0
            self.render_chat_proposal()
            self.status.set({"approved": "已创建，可在提醒或跟进中查看。", "rejected": "已拒绝，没有创建事项。",
                             "expired": "提议已过期，没有创建事项。"}[row["state"]])
            self.load_chat_proposals(thread)
            self.refresh()
        self.run("decide-proposal", lambda: self.api.request(thread_path(thread) + "/proposals",
                 {"id": key[1], "decision": decision}), done, on_error=uncertain, notice="正在保存本机决定…")

    def _sync_open_history(self, identifier, version, visit, seen):
        """Passive, exact-thread GETs only; never resolve a write receipt."""
        if seen is None or not _history_identity(identifier):
            return
        thread, epoch, prior = seen
        if thread != identifier or not _history_identity(epoch):
            return
        from tkinter import TclError

        def current():
            local_text = getattr(self, "_ordinary_native_text", None)
            if (self._live_history is not seen or self.history_number != version
                    or not self._intro_snapshot_ok or self.snapshot.get("memory_create_epoch") != epoch
                    or not self._thread_visit_current(identifier, visit)
                    or identifier in self.unacknowledged_turns or identifier in self.attachment_pending
                    or local_text is not None and identifier in local_text.pending
                    or {"create", "send", "retry-turn", "attach-read",
                        "decide-proposal", "check-proposal"} & self.active
                    or sum(row_id(r) == identifier for r in self.thread_rows) != 1):
                return False
            try:
                return (self.root.winfo_viewable() and self.tabs.select() == str(self.chat_tab)
                        and self.root.grab_current() is None)
            except (TclError, KeyError):
                return False

        if not current() or "live-history" in self.active:
            return

        api = self.api
        path = thread_path(identifier)
        head_path = path + "/history-head"
        def read_head(doc):
            if (isinstance(doc, dict) and doc.get("thread_id") == identifier
                    and doc.get("epoch") == epoch and "last_message_id" in doc):
                return doc["last_message_id"]
            return False

        def head_received(doc):
            if not current():
                return
            head = read_head(doc)
            if head == (prior[-1][0] if prior else None) or not _history_identity(head):
                return

            def history_received(reply):
                if not current():
                    return
                messages = reply.get("messages") if isinstance(reply, dict) else None
                rows = _history_rows(messages, identifier)
                if (rows is None or len(rows) <= len(prior) or rows[:len(prior)] != prior
                        or rows[-1][0] != head):
                    return

                # The legacy transcript response has no epoch. Recheck the
                # head after the read so a replacement service on the same
                # port cannot silently extend a previous service's history.
                def checked(final_head):
                    if current() and read_head(final_head) == head:
                        self.history_number += 1
                        self.write_history(messages, preserve_reader=True)

                self.run("live-history", lambda: api.request(head_path),
                         checked, on_error=lambda _: None)

            self.run("live-history", lambda: api.request(path),
                     history_received, on_error=lambda _: None)

        self.run("live-history", lambda: api.request(head_path),
                 head_received, on_error=lambda _: None)

    def load_history(self, identifier, *, ready_notice="会话已就绪。", on_error=None):
        self.history_number += 1
        version = self.history_number
        epoch = self.snapshot.get("memory_create_epoch")
        self._live_history = None
        def show(doc):
            if self.chat_id == identifier and self.history_number == version:
                # A read-only reload should not scroll a selected excerpt away.
                # Fresh visits/non-prefix replacements still redraw from scratch.
                self.write_history(doc.get("messages", []), preserve_reader=True)
                if self.snapshot.get("memory_create_epoch") != epoch or "messages" not in doc:
                    self._live_history = None
                # A text turn in another conversation must not leave its
                # “waiting for reply” notice on this already loaded history.
                owner = getattr(self, "_ordinary_send_owner", None)
                if "send" not in self.active:
                    self.status.set(ready_notice)
                elif owner is not None:
                    self.status.set(TEXT_SEND_PENDING if owner == (identifier,) else ready_notice)
        self.run(("history", version), lambda: self.api.request(thread_path(identifier)), show, on_error=on_error)

    def _open_intro_memory(self):
        # Reuse the ordinary explicit entry form. Merely opening or cancelling
        # it must not create a memory, create a conversation, or touch a draft.
        if (self.chat_id is None and self._intro_owner == (None,) and self._intro_snapshot_ok
                and self.snapshot.get("model_enabled") is False and isinstance(self.snapshot.get("memory"), list)
                and not self.active & {"send", "create", "change-memory"}):
            self.add_memory()

    def _refresh_empty_intro(self):
        # Only a successfully loaded, actually empty text history can show the
        # hint. A delayed settings/attachment refresh must not replace real
        # messages, a loading/error notice, or a different conversation.
        owner = getattr(self, "_intro_owner", None)
        if owner is None or owner != (self.chat_id,):
            return
        ready = self._intro_snapshot_ok
        rows = self.attachment_history_rows if self.chat_id and self.attachment_history_phase == "ready" else ()
        model = self.snapshot.get("model_enabled") if ready else None
        offer_memory = False
        if rows and ready:
            title = f"这段会话有 {len(rows)} 批附件"
            body = "文字消息会显示在这里。打开「本会话的附件记录」，可以逐批查看状态和已有的结果。"
        elif not ready:
            title, body = "本机助手", "尚未确认服务状态。你可以先写下想做的事。"
        elif self.chat_id:
            title = "会话里的文字会显示在这里"
            body = ("用下方的「＋ 附件」把多份文件放进同一条任务。"
                    if self.snapshot.get("inline_attachments_enabled") is True else "可以在下方写第一条消息。")
        elif self._explicit_unbound_draft:
            title = "先写好这条消息"
            body = ("这是一份未绑定的草稿。切换会话后仍可回来继续写；发送前不会新建本机会话。"
                    + (" 当前离线模式，不生成模型回答。" if model is False else ""))
        elif model is False:
            offer_memory = isinstance(self.snapshot.get("memory"), list)
            title = "有什么偏好，希望助手记住？" if offer_memory else "先在本机记下想法"
            body = ("当前是离线模式，普通问题暂不生成模型回答。你可以先保存一条偏好，之后在「记忆」里查看或修改。"
                    if offer_memory else "普通问题暂不生成模型回答。在下方写一条记录，发送后会保存在本机会话。")
        elif model is True:
            title, body = "今天想做什么？", "在下方写第一条消息，就会自动新建会话。本机模型已配置，连接尚未核实。"
        else:
            title, body = "从一条消息开始", "在下方写下想做的事。模型状态尚未确认。"
        key = (self.chat_id, title, body, offer_memory)
        if self._intro_key == key:
            return
        self._intro_key = key
        self._remove_intro_button()
        self.history.configure(state="normal")
        self.history.delete("1.0", "end")
        self.history.insert("end", title + "\n", "intro-title")
        self.history.insert("end", body, "intro-body")
        if offer_memory:
            self.history.insert("end", "\n", "intro-body")
            self._intro_button = self.ttk.Button(self.history, text="记下我的偏好…", command=self._open_intro_memory)
            if getattr(self, "_workspace_style", False):
                self._intro_button.configure(style="WorkPrimary.TButton")
            self.history.window_create("end", window=self._intro_button, padx=8, pady=3)
        # The viewport starts at the title; begin keyboard reading there too,
        # not at Tk's trailing newline after the embedded preference action.
        self.history.mark_set("insert", "1.0")
        self.history.configure(state="disabled")
        self.history.yview_moveto(0)

    def _remove_intro_button(self):
        if self._intro_button is not None:
            self._intro_button.destroy()
            self._intro_button = None

    def write_history(self, messages, empty=None, *, preserve_reader=False):
        # A loading/error/foreign history cannot anchor a passive append.
        epoch = self.snapshot.get("memory_create_epoch")
        known = _history_rows(messages, self.chat_id) if empty is None else None
        self._live_history = ((self.chat_id, epoch, known) if known is not None
                              and self._intro_snapshot_ok and _history_identity(epoch) else None)
        archive = getattr(self, "_native_history_archive", None)
        if archive is not None:
            archive.invalidate_render()
        seen = [] if archive is not None and messages and len(messages) <= 500 else None
        if not messages:
            # An empty, loading or unconfirmed view is a hard boundary. Do
            # not retain the old selection or rendered rows across visits.
            self._transcript_thread, self._transcript_rows = None, ()
            self._latest_button.pack_forget()
            if empty is None:
                self._intro_owner = (self.chat_id,)
                self._refresh_empty_intro()
                return
        self._intro_owner = self._intro_key = None
        self._remove_intro_button()
        speakers = {"user": "你", "assistant": "助手", "system": "系统"}
        rows = []
        same_owner = bool(messages and self.chat_id)
        for m in messages:
            role = m.get("role")
            stamp = local_stamp(m.get("created_at"))
            heading = speakers.get(role, "消息") + ("   " + stamp if stamp else "")
            body = row_text(m)
            rows.append((m.get("id"), role, heading, body))
            if m.get("thread_id") != self.chat_id:
                same_owner = False
                seen = None
            elif seen is not None:
                if role in ("user", "assistant") and m.get("text") == body:
                    seen.append((role, body))
                elif role != "system":
                    seen = None

        # Only extend an exact, still-visible prefix of this conversation.
        # Leaving existing Tk ranges untouched also preserves wrapped scroll
        # positions, selections and keyboard focus while a reader looks back.
        rows = tuple(rows)
        previous = self._transcript_rows
        extend = same_owner and self._transcript_thread == self.chat_id and rows[:len(previous)] == previous
        start = len(previous) if extend else 0
        if not extend or len(rows) > start:
            follow = not extend or (self.history.yview()[1] >= 1.0
                                    and not (preserve_reader and self.history.tag_ranges("sel")))
            self.history.configure(state="normal")
            if not extend:
                self.history.delete("1.0", "end")
            if not messages:
                self.history.insert("end", empty)
            for _, _, heading, body in rows[start:]:
                self.history.insert("end", heading + "\n", "speaker")
                self.history.insert("end", body + "\n\n", ())
            self.history.configure(state="disabled")
            if follow:
                self._latest_button.pack_forget()
                self.history.see("end")
            elif not self._latest_button.winfo_manager():
                self._latest_button.pack(**self._latest_pack)
        self._transcript_thread = self.chat_id if same_owner else None
        self._transcript_rows = rows if same_owner else ()
        if seen:
            archive.rendered(seen)

    def new_thread(self, *, attach_after=False):
        if self.chat_id is None and self._first_offline_scope_pending():
            self.status.set("请先核对这条离线首发，未重复新建会话。")
            return
        from tkinter import simpledialog
        if attach_after:
            if (not self._can_start_attachment_thread() or self.tabs.select() != str(self.chat_tab)
                    or not self.root.winfo_viewable()):
                return
            original = (self._attachment_selection_revision, self.compose.get("1.0", "end-1c"))
        title = simpledialog.askstring("新建会话", "会话标题（最多 160 字）：", parent=self.root, initialvalue="新会话")
        # The service rejects titles longer than 160 code points. Keep the
        # actual pasted title for correction instead of closing its only editor
        # and attempting a create which cannot succeed. Cancel still does nothing.
        while title and len(title.strip()) > 160 and "create" not in self.active:
            excess = len(title.strip()) - 160
            title = simpledialog.askstring("修改会话标题",
                                           f"标题超出 {excess} 字，尚未创建。请修改原文（最多 160 字）：",
                                           parent=self.root, initialvalue=title)
        if not title or not title.strip() or "create" in self.active:
            return
        if attach_after and (not self._can_start_attachment_thread()
                or self.tabs.select() != str(self.chat_tab) or not self.root.winfo_viewable()
                or original != (self._attachment_selection_revision, self.compose.get("1.0", "end-1c"))):
            self.status.set("输入或会话已变化，未创建会话，也未打开文件选择器。")
            return
        title = title.strip()

        def unbound_text():
            return (self.chat_id is None and not self.attachment_drafts.get(None)
                    and None not in self.attachment_pending and not self.attachment_resume_rows.get(None)
                    and None not in self.unacknowledged_turns and not self._attachment_resume_dialog
                    and "send" not in self.active)

        # An explicitly created new conversation is a safe destination for the
        # owner's *unsent* initial text, but no other history or attachment.
        # Do not infer that an existing/list-discovered conversation is that destination.
        draft = self.compose.get("1.0", "end-1c")
        observed_threads = self.snapshot.get("threads")
        first = bool(draft) and unbound_text()
        guarded = first or attach_after or (self.chat_id is None and self._auto_create_unconfirmed)
        if guarded and (not self._intro_snapshot_ok or not isinstance(observed_threads, list)):
            self.status.set("尚未核对会话列表。首条草稿仍保留，请刷新后再新建会话。")
            return
        known_ids = {row_id(row) for row in self.thread_rows}
        if guarded:
            known_ids.update(row_id(row) for row in observed_threads)
        visit = self._attachment_selection_revision

        def created(doc):
            row = doc.get("thread", doc) if isinstance(doc, dict) else None
            if guarded:
                try:
                    stamp = row["created_at"]
                    identifier = row["id"]
                    confirmed = (isinstance(identifier, str) and re.fullmatch(r"[0-9a-f]{32}", identifier)
                                 and identifier not in known_ids and row["title"] == title and isinstance(stamp, str) and stamp.endswith("+00:00")
                                 and datetime.fromisoformat(stamp).isoformat(timespec="microseconds") == stamp)
                except (KeyError, TypeError, ValueError, AttributeError):
                    confirmed = False
                if not confirmed:
                    self.status.set("新会话尚未核对，首条草稿未移动，也未发送。")
                    self.refresh()
                    return
                if (not unbound_text() or self._attachment_selection_revision != visit
                        or self.compose.get("1.0", "end-1c") != draft
                        or self.typed.get(identifier)
                        or (attach_after and (not self._can_start_attachment_thread()
                            or self.tabs.select() != str(self.chat_tab) or not self.root.winfo_viewable()
                            or identifier in self.attachment_drafts
                            or identifier in self.attachment_pending))):
                    # The original view changed during the POST. Do not steal
                    # the current selection or transfer a changed/unrelated draft.
                    self.status.set("新会话已创建，输入状态已变化；未移动草稿，也未发送。")
                    self.refresh()
                    return
                self.typed[identifier] = draft
                if attach_after:
                    # Render the exact validated creation receipt (not a
                    # guessed list ID). Only now can a native picker be
                    # tied to the same selected conversation; no file reads
                    # or model/task requests happened during its creation.
                    confirmed_row = {"id": identifier, "title": title, "created_at": stamp}
                    rows = [confirmed_row, *(item for item in self.thread_rows if row_id(item) != identifier)]
                    self.snapshot = {**self.snapshot, "threads": rows}
                    self.refresh_thread_list(rows)
                self._auto_create_unconfirmed = self._first_offline_abandoned = False
                self.activate(identifier)
                self.typed.pop(None, None)
                if attach_after:
                    self.choose_chat_attachments(_first_confirmed=(
                        identifier, self._attachment_selection_revision, draft))
            else:
                # The create receipt belongs to the original navigation
                # visit. Even an A→B→A return is a newer explicit choice.
                if self._attachment_selection_revision != visit:
                    self.status.set("新会话已创建，保留当前会话和草稿。")
                    self.refresh()
                    return
                self.activate(row_id(row))
            self.refresh()
        api = self.api
        self.run("create", lambda: api.request(BASE + "/threads", {"title": title}),
                 created, notice="正在新建会话；收到确认前不会发送输入。")

    def _traverse_history(self, event):
        # A compact/high-DPI empty transcript can put its embedded action
        # below the viewport. Tk skips unmapped children in normal Tab order.
        # Reveal this existing action only on explicit forward navigation,
        # so keyboard owners can reach it without changing any conversation.
        button = self._intro_button
        if button is not None and not button.winfo_ismapped():
            self.history.see("end-1c")
            self.history.update_idletasks()
        return self.traverse_composer(event)

    @staticmethod
    def traverse_composer(event, *, reverse=False):
        widget = event.widget
        target = widget.tk_focusPrev() if reverse else widget.tk_focusNext()
        if target is not None:
            target.focus_set()
        return "break"

    def send_key(self):
        self.send()
        return "break"

    def check_turn_receipt(self):
        if first := self._first_offline_scope_pending():
            self._read_first_offline(first)
            return
        pending = self.unacknowledged_turns.get(self.chat_id)
        if pending:
            self._check_turn_receipt(pending, manual=True)

    def _take_ordinary_draft_claim(self, slot, claim):
        if claim is None or self._ordinary_draft_claims.get(slot) is not claim:
            return False
        del self._ordinary_draft_claims[slot]
        return True

    def _check_turn_receipt(self, pending, *, manual=False):
        identifier, op = pending.thread, pending.operation
        selection, history = self._attachment_selection_revision, self.history_number
        def current():
            return (self.chat_id == identifier and self._attachment_selection_revision == selection
                    and self.history_number == history and self.unacknowledged_turns.get(identifier) is pending
                    and self.snapshot.get("turn_resume_enabled") is True
                    and not ({"send", "retry-turn"} & self.active))

        def unknown(_=None):
            if manual and current():
                self.status.set("还不能确认这条消息是否已保存。没有重新发送。")

        def checked(doc):
            if not current():
                return
            if not _matches_chat_turn_receipt(doc, identifier, op, pending.text):
                unknown()
                return
            del self.unacknowledged_turns[identifier]
            if (not pending.separate and self._take_ordinary_draft_claim(identifier, pending.draft_claim)
                    and not self.attachment_drafts.get(identifier)
                    and self.compose.get("1.0", "end-1c") == pending.raw):
                self.compose.delete("1.0", "end")
            had_focus = self.root.focus_get() == self.turn_receipt_button
            self.update_controls()
            if had_focus:
                self.compose.focus_set()
            saved = "已核对：这条消息已经保存，无需重发。"
            self.status.set(saved)
            self.load_history(identifier, ready_notice=saved, on_error=lambda _: None)
            self.load_tracked_turn(identifier)

        if current():
            self.run(("tracked-status", op), lambda: self.api.request(thread_path(identifier) + "/turns/" + op),
                     checked, on_error=unknown,
                     notice="正在核对上一条消息是否已保存，不会重新发送。" if manual else None)

    def _has_separate_attachment_context(self, identifier):
        pending = self.unacknowledged_turns.get(identifier)
        return bool(identifier and (identifier in self.attachment_pending
                                    or self.attachment_resume_rows.get(identifier)
                                    or (pending and pending.separate)))

    def _can_send_separate(self, identifier):
        pending = self.unacknowledged_turns.get(identifier)
        return (self._has_separate_attachment_context(identifier)
                and self.snapshot.get("turn_resume_enabled") is True
                and not ({"create", "send", "retry-turn", "attach-read"} & self.active)
                and not self._attachment_resume_dialog
                and (pending is None or (pending.separate and
                     ("tracked-status", pending.operation) not in self.active)))

    def chat_only(self):
        if self._has_separate_attachment_context(self.chat_id):
            self.send_separate_attachment_message()
        else:
            self.send(as_chat=True)

    def _prompt_separate_attachment_text(self, thread_label, previous):
        from tkinter import simpledialog

        class SeparateText(simpledialog.Dialog):
            def body(dialog, frame):
                label = ("上次保存状态未确认。只会按原编号核对或重试同一条文字，不会再发附件。"
                         if previous else "只发送这里输入的文字，不使用附件、也不清空原来的草稿。")
                self.ttk.Label(frame, text=thread_label, wraplength=375).pack(anchor="w")
                self.ttk.Label(frame, text=label, wraplength=375).pack(anchor="w", pady=(4, 8))
                dialog.entry = self.tk.Text(frame, width=45, height=5, wrap="word", padx=6, pady=6,
                                            undo=not previous, exportselection=False)
                dialog.entry.pack(fill="both", expand=True)
                dialog.hint = self.ttk.Label(frame, text="最多 8000 字")
                dialog.hint.pack(anchor="w", pady=(3, 0))
                if previous:
                    dialog.entry.insert("1.0", previous.raw)
                    dialog.entry.configure(state="disabled")
                dialog.entry.bind("<Tab>", self.traverse_composer)
                dialog.entry.bind("<Shift-Tab>", lambda event: self.traverse_composer(event, reverse=True))
                if self.root.tk.call("tk", "windowingsystem") == "x11":
                    dialog.entry.bind("<ISO_Left_Tab>", lambda event: self.traverse_composer(event, reverse=True))
                    dialog.entry.bind("<Control-a>", self._select_all_chat_text)
                    if not previous:
                        # This modal sends its own message, never the locked attachment draft.
                        dialog.entry.bind("<<Paste>>", lambda event: self._replace_selected_text_paste(
                            event, lambda: (self.chat_id, self._attachment_selection_revision,
                                            self.root.grab_current())), add="+")
                # No dialog-level Return binding: on the editor it makes a newline.
                return dialog.entry

            def buttonbox(dialog):
                bar = self.ttk.Frame(dialog, padding=(8, 0, 8, 8))
                label = "重试同一条文字" if previous else "发送文字"
                cancel = self.ttk.Button(bar, text="取消", command=dialog.cancel)
                cancel.pack(side="right")
                send = self.ttk.Button(bar, text=label, command=dialog.ok)
                send.pack(side="right", padx=(0, 6))
                # Return belongs to the focused button; in the editor it
                # still inserts a newline. X11 ttk buttons do not handle both
                # Return keys consistently across Tk releases.
                def activate(event):
                    event.widget.invoke()
                    return "break"
                for button in (cancel, send):
                    button.bind("<Return>", activate)
                    button.bind("<KP_Enter>", activate)
                dialog.bind("<Escape>", dialog.cancel)
                bar.pack(fill="x")

            def validate(dialog):
                raw = dialog.entry.get("1.0", "end-1c")
                if previous and raw != previous.raw:
                    return False
                if not 1 <= len(raw.strip()) <= 8000:
                    dialog.hint.configure(text="请输入 1 至 8000 字再发送。")
                    return False
                dialog.result = raw
                return True

        return SeparateText(self.root, title="另发一条文字消息").result

    def send_separate_attachment_message(self):
        identifier = self.chat_id
        if not self._can_send_separate(identifier):
            return
        revision = self._attachment_selection_revision
        previous = self.unacknowledged_turns.get(identifier)
        thread = next((row for row in self.thread_rows if row_id(row) == identifier), None)
        title = brief((thread or {}).get("title") or "未命名会话", 32)
        self._attachment_resume_dialog = True
        self.update_controls()
        try:
            raw = self._prompt_separate_attachment_text(f"当前会话：{title} · {identifier[:8]}", previous)
        finally:
            self._attachment_resume_dialog = False
            self.update_controls()
        if (raw is None or self.chat_id != identifier or revision != self._attachment_selection_revision
                or previous is not self.unacknowledged_turns.get(identifier) or not self._can_send_separate(identifier)):
            return
        text = raw.strip()
        if not 1 <= len(text) <= 8000 or (previous and previous.raw != raw):
            return
        # Use the normal tracked text lane, without touching the attachment
        # composer, batch request, task IDs, proposal side path or file upload.
        pending = previous or _PendingChatTurn(identifier, text, str(uuid4()), raw, separate=True)
        path = thread_path(identifier) + "/turns"

        def work():
            doc = self.api.chat_post(path, {"id": pending.operation, "text": pending.text})
            if not _matches_chat_turn_receipt(doc, identifier, pending.operation, pending.text):
                raise ClientError("未能核对独立消息的保存回执。")
            return doc

        def received(doc):
            if self.unacknowledged_turns.get(identifier) is pending:
                del self.unacknowledged_turns[identifier]
            if self.chat_id == identifier:
                self.history_number += 1
                self.write_history(doc.get("messages", []))
                state = doc["turn"].get("state")
                reply = "" if state == "complete" else " " + TURN_LABELS.get(state, "请查看回复状态。")
                self.status.set("已保存独立文字。未发送附件。" + reply)
                self.load_tracked_turn(identifier)
            self.update_controls()

        def failed(msg):
            self.unacknowledged_turns[identifier] = pending
            self.update_controls()
            if self.chat_id == identifier:
                self.status.set(msg + " 请先核对这条独立文字。未发送附件。")
                self._check_turn_receipt(pending)

        self.run("send", work, received, on_error=failed, notice="正在单独发送文字，不会提交附件…")

    def _first_offline_scope_pending(self):
        row = self._first_offline_pending
        return row if row is not None and self.chat_id in (None, row.thread) else None

    def _first_offline_available(self):
        return (self.chat_id is None and self._first_offline_pending is None and self._intro_snapshot_ok
                and not self._auto_create_unconfirmed and not self.threads.curselection()
                and self.snapshot.get("first_offline_turn_enabled") is True
                and self.snapshot.get("model_enabled") is False
                and self.snapshot.get("turn_resume_enabled") is True
                and self.snapshot.get("chat_proposals_enabled") is True
                and _history_identity(self.snapshot.get("memory_create_epoch"))
                and isinstance(self.snapshot.get("threads"), list)
                and not self.attachment_drafts.get(None) and None not in self.attachment_pending
                and not self.attachment_resume_rows.get(None) and None not in self.unacknowledged_turns
                and not self._attachment_resume_dialog)

    def _abandon_first_offline(self):
        from tkinter import messagebox
        req = self._first_offline_pending
        if (req is None or not self._first_offline_epoch_retired
                or {"create", "send", "retry-turn", "attach-read", ("first-offline-check", req.operation)} & self.active):
            return
        if not messagebox.askyesno(
                "放下离线首发核对", "旧服务已变化，这条消息可能已经保存，仍无法确认。"
                "\n请先查看旧会话历史，不要按原输入再次发送。"
                "\n确定放下本次核对吗？原稿和当前输入仍保留，不会发送或删除消息。",
                parent=self.root, default="no"):
            return
        if self._first_offline_pending is not req or not self._first_offline_epoch_retired:
            return
        self._first_offline_pending = None
        # The guard belongs to the unbound draft even if another chat is
        # currently selected. A later return must not resurrect a first POST.
        self._auto_create_unconfirmed = True
        self._first_offline_abandoned = True
        self.update_controls()
        self.status.set("已放下旧首发核对；消息仍未确认。请查看历史后再决定，未重发。原稿保留。")

    def _first_offline_done(self, req, doc):
        if self._first_offline_pending is not req:
            return
        if (self._first_offline_epoch_retired or not _first_offline_matches(doc, req)
                or self.snapshot.get("memory_create_epoch") != req.epoch):
            return False
        self._first_offline_pending = None
        if (self.chat_id is None and self._attachment_selection_revision == req.visit
                and not self.threads.curselection()):
            self.chat_id = req.thread
            self._explicit_unbound_draft = False
            if not self._first_offline_draft_edited and self.compose.get("1.0", "end-1c") == req.raw:
                self.compose.delete("1.0", "end")
                self.compose.edit_reset()
            self.history_number += 1
            self.write_history(doc["messages"])
            self.load_tracked_turn(req.thread)
        elif self.chat_id is None:
            # The user has returned to the local slot in a newer visit.
            # Confirming the old receipt must not steal that new selection.
            if not self._first_offline_draft_edited and self.compose.get("1.0", "end-1c") == req.raw:
                self.compose.delete("1.0", "end")
                self.compose.edit_reset()
            elif self.compose.get("1.0", "end-1c"):
                self._auto_create_unconfirmed = self._first_offline_abandoned = True
            self.status.set("已核对旧首发已保存；没有切换会话或重发。当前编辑保留。")
        elif not self._first_offline_draft_edited and self.typed.get(None) == req.raw:
            self.typed.pop(None, None)
        elif self.typed.get(None):
            self._auto_create_unconfirmed = self._first_offline_abandoned = True
        if self.chat_id == req.thread:
            saved = "已核对：这条离线消息已保存，没有调用模型。"
            self.status.set(saved)
            self.load_history(req.thread, ready_notice=saved, on_error=lambda _: None)
        self.update_controls()
        self.refresh()
        return True

    def _read_first_offline(self, req):
        if self._first_offline_pending is not req:
            return
        def unknown(_=None):
            if self._first_offline_scope_pending() is req:
                self.status.set("本机服务已变化，旧首发可能已保存。请查看历史，或放下核对，不要重发。"
                                if self._first_offline_epoch_retired else
                                "离线首发仍未核对。输入保留，没有重发；可再次核对原消息。")
        if (self._first_offline_epoch_retired or not self._intro_snapshot_ok
                or self.snapshot.get("memory_create_epoch") != req.epoch):
            unknown()
            return
        def received(doc):
            if not self._first_offline_done(req, doc):
                unknown()
        self.run(("first-offline-check", req.operation),
                 lambda: self.api.request(BASE + "/first-offline-turn/" + req.epoch + "/" + req.operation),
                 received, on_error=unknown)

    def first_offline_send(self):
        if (not self._first_offline_available() or {"create", "send", "attach-read", "retry-turn"} & self.active
                or self.tabs.select() != str(self.chat_tab)):
            return
        raw = self.compose.get("1.0", "end-1c")
        text, zone = raw.strip(), self.proposal_timezone.get().strip()
        if not text or len(text) > 8000 or "\0" in text or len(zone) > 64:
            self.status.set("请核对普通文字（1 至 8000 字）和时区，尚未发送。")
            return
        operation = str(uuid4())
        compact = operation.replace("-", "")
        thread = compact[:12] + "8" + compact[13:]
        if any(row_id(r) == thread for r in [*self.thread_rows, *self.snapshot["threads"]]):
            self.status.set("会话编号已有记录，尚未发送。")
            return
        req = _FirstOfflineSend(self.snapshot["memory_create_epoch"], operation, thread,
                                brief(text, 32), text, raw, self._attachment_selection_revision)
        self._first_offline_epoch_retired = False
        self._first_offline_draft_edited = False
        self._first_offline_pending = req
        payload = {"operation_id": req.operation, "epoch": req.epoch, "title": req.title,
                   "text": req.text, "timezone": zone}
        def unknown(_=None):
            self._ordinary_send_owner = None
            self._read_first_offline(req)
        def received(doc):
            self._ordinary_send_owner = None
            if (not self._first_offline_epoch_retired and type(doc) is dict and doc.get("no_write") is True and
                    doc == {"status": "not_eligible", "operation_id": operation, "epoch": req.epoch,
                            "thread_id": thread, "no_write": True} and self.snapshot.get("memory_create_epoch") == req.epoch):
                self._first_offline_pending = None
                self.update_controls()
                if self.chat_id is None:
                    self.status.set("这段文字可能包含待办或提醒，未创建会话、未发送。可改用「发送」查看预览。")
                return
            if not self._first_offline_done(req, doc):
                unknown()
        self._ordinary_send_owner = (None,)
        self.run("send", lambda: self.api.request(BASE + "/first-offline-turn", payload),
                 received, on_error=unknown, notice="正在保存离线首条消息，不会调用模型。")

    def send(self, *, as_chat=False):
        if self._first_offline_scope_pending():
            self.status.set("请先核对这条离线首发，未重新发送。")
            return
        if "create" in self.active:  # Ctrl/Command+Enter bypasses the disabled button.
            self.status.set("正在新建会话；请等到会话切换后再发送。")
            return
        if {"send", "retry-turn", "attach-read"} & self.active:
            return
        initial = self.chat_id
        raw = self.compose.get("1.0", "end-1c")
        text = raw.strip()
        if self.attachment_drafts.get(initial):
            if not as_chat:
                self.send_chat_attachments(initial, text)
            return
        previous = self.unacknowledged_turns.get(initial)
        if previous and previous.separate:
            self.status.set("独立消息尚未确认。请先核对，或用「重试独立文字」继续原消息。")
            return
        if not text or len(text) > 8000:
            self.status.set("请输入 1 至 8000 字再发送。")
            return
        known_ids = set()
        if initial is None:
            if self._auto_create_unconfirmed:
                self.status.set("旧首发可能已保存。请先查看历史；如需另发，请明确新建会话。"
                                if self._first_offline_abandoned else
                                "尚未核对上一次新建会话，消息没有发送。请先复制当前输入，再手动选择会话或明确新建。")
                return
            observed_threads = self.snapshot.get("threads")
            if not self._intro_snapshot_ok or not isinstance(observed_threads, list):
                self.status.set("尚未核对会话列表。首条草稿仍保留，请刷新后再发送。")
                return
            known_ids = {row_id(row) for row in self.thread_rows}
            known_ids.update(row_id(row) for row in observed_threads)
        created, tracked = [], []
        resume_enabled = self.snapshot.get("turn_resume_enabled")
        unacknowledged = self.unacknowledged_turns.get(initial)
        proposal_enabled = self.snapshot.get("chat_proposals_enabled") and not as_chat
        explicit_timezone = self.proposal_timezone.get().strip()
        def work():
            identifier = initial
            if not identifier:
                title = brief(text, 32)
                doc = self.api.request(BASE + "/threads", {"title": title})
                row = doc.get("thread", doc) if isinstance(doc, dict) else None
                # A malformed receipt can follow a real create. As with
                # named first-draft creation, a known same-title row is not
                # the new destination, and no list lookup can authorize use.
                try:
                    identifier, stamp = row["id"], row["created_at"]
                    confirmed = (isinstance(identifier, str) and _TASK_ID.fullmatch(identifier) is not None
                                 and identifier not in known_ids and row["title"] == title
                                 and isinstance(stamp, str) and stamp.endswith("+00:00")
                                 and datetime.fromisoformat(stamp).isoformat(timespec="microseconds") == stamp)
                except (KeyError, TypeError, ValueError, AttributeError):
                    confirmed = False
                if not confirmed:
                    raise ClientError("未能核对新会话的回执。")
                created.append(identifier)
            if proposal_enabled:
                preview = self.api.request(thread_path(identifier) + "/proposals",
                                           {"text": text, "timezone": explicit_timezone})
                if preview.get("status") != "abstain":
                    return identifier, preview
            if resume_enabled:
                op = (unacknowledged.operation if unacknowledged
                      and unacknowledged.thread == identifier and unacknowledged.text == text else str(uuid4()))
                tracked.append((identifier, op))
                response = self.api.chat_post(thread_path(identifier) + "/turns", {"id": op, "text": text})
                if not _matches_chat_turn_receipt(response, identifier, op, text):
                    raise ClientError("未能核对这条消息的保存回执。")
                return identifier, response
            return identifier, self.api.chat(identifier, text)
        # The value sent to the service is not the identity of a draft. A
        # delayed receipt may retire this exact submission, not newly pasted
        # identical text, even when its conversation has since been parked.
        claim = object()
        self._ordinary_draft_claims[initial] = claim
        def received(pair):
            unchanged = self._take_ordinary_draft_claim(initial, claim)
            visible_submission = unchanged and self.chat_id == initial
            self._ordinary_send_owner = None
            identifier, doc = pair
            # The service receives trimmed text; only the exact editor snapshot
            # may be cleared. A new line or indentation is already a draft edit.
            proposal_state = doc.get("status")
            if tracked:
                self.unacknowledged_turns.pop(identifier, None)
            if proposal_state in ("clarify", "proposal"):
                if self.chat_id not in (initial, identifier):
                    row = doc.get("proposal")
                    if (unchanged and created and proposal_state == "proposal" and self.typed.get(None) == raw
                            and _proposal_record(row, identifier) and row["state"] == "pending"):
                        # Only the detached, unchanged first draft needs this check.
                        # A clarification has no saved source. A title, payload or
                        # unrelated message in the new thread is not this receipt.
                        self._ordinary_draft_claims[initial] = claim
                        def checked(history):
                            self._ordinary_send_owner = None
                            messages = history.get("messages") if isinstance(history, dict) else None
                            rows = _history_rows(messages, identifier)
                            if (self._take_ordinary_draft_claim(initial, claim) and rows
                                    and self.typed.get(None) == raw and any(
                                    m[:4] == (row["message_id"], identifier, "user", text) for m in rows)):
                                self.typed.pop(None, None)
                        self._ordinary_send_owner = (None,)
                        self.run("send", lambda: self.api.request(thread_path(identifier)),
                                 checked, on_error=lambda _: checked(None))
                    return
                self.chat_id = identifier
                if proposal_state == "clarify":
                    if initial is None:
                        self.write_history([])  # A first clarification created a conversation, not a message.
                    self.status.set(doc.get("message") or "请补充时间或下一步。")
                else:
                    if visible_submission and self.compose.get("1.0", "end-1c") == raw:
                        self.compose.delete("1.0", "end")
                    self.chat_proposals = [doc["proposal"]]
                    self.proposal_index = 0
                    self.render_chat_proposal()
                    self.load_history(identifier)
                    self.load_chat_proposals(identifier)
                    self.status.set("已生成本机预览，尚未创建。")
                self.refresh()
                return
            if self.chat_id == initial or self.chat_id == identifier:
                self.chat_id = identifier
                self.history_number += 1
                if visible_submission and self.compose.get("1.0", "end-1c") == raw:
                    self.compose.delete("1.0", "end")
                self.write_history(doc.get("messages", []))
            elif unchanged and self.typed.get(initial) == raw:
                self.typed.pop(initial, None)
            if self.chat_id == identifier:
                result_state = (doc.get("turn") or {}).get("state", "complete")
                self.status.set("回复已保存至本机会话。" if result_state == "complete"
                                else TURN_LABELS.get(result_state, "请核对回复状态。"))
                self.load_tracked_turn(identifier)
            self.refresh()
        def failed(msg):
            unchanged = self._take_ordinary_draft_claim(initial, claim)
            same_editor = self.chat_id == initial
            self._ordinary_send_owner = None
            if initial is None and not created:
                # The create may have committed, but neither proposal nor
                # turn was dispatched. Preserve the editor and require a
                # deliberate destination instead of automatically duplicating
                # the create or routing by a title from a later list.
                self._auto_create_unconfirmed = True
                if self.chat_id is None:
                    self.status.set("新建会话未核对，消息没有发送。当前输入保留；请先复制当前输入，再手动选择会话或明确新建。")
                self.refresh()
                return
            if created and self.chat_id is None:
                self.chat_id = created[0]
                self.write_history([], empty="消息状态尚未确认。请先核对本机会话。")
            if tracked:
                identifier, op = tracked[0]
                if unchanged and (identifier == initial or same_editor):
                    self._ordinary_draft_claims[identifier] = claim
                awaiting = _PendingChatTurn(identifier, text, op, raw, draft_claim=claim)
                self.unacknowledged_turns[identifier] = awaiting
                if self.chat_id != identifier:
                    self.refresh()
                    return
                self.status.set(msg + " 请先核对已存消息或待继续回复，不要重复发送。")
                self._check_turn_receipt(awaiting)
            elif self.chat_id == (created[0] if created else initial):
                self.status.set(msg)
            self.refresh()
        # A tuple distinguishes “first message, no thread yet” from other
        # send workflows which have their own status/attachment policy.
        self._ordinary_send_owner = (initial,)
        self.run("send", work, received, on_error=failed, notice=TEXT_SEND_PENDING)

    def mutate(self, area, data, *, original=None, scope=None):
        memory_view = self._memory_view_serial if area == "memory" else None
        key = (scope, original["id"]) if area == "memory" else None
        def unconfirmed(message=None):
            if area == "memory":
                if "text" in data:
                    self._retained_memory_edits[key] = data["text"]
                if message not in (MEMORY_CHANGED, MEMORY_SERVICE_CHANGED):
                    self._unverified_memory_changes[key] = (original, data)
                    self._memory_revision += 1
                self._sync_memory_create_controls()
            if message in (MEMORY_CHANGED, MEMORY_SERVICE_CHANGED):
                # A GET already in flight can predate the other window's
                # write. Discard its memory panel and request a fresh one.
                self._memory_revision += 1
                if self.tabs.select() == str(self.panels["memory"][0]):
                    self.status.set(message)
                self.refresh()
                return
            note = "记忆操作未确认。请先刷新核对，不要直接重试。"
            if self.tabs.select() == str(self.panels["memory"][0]):
                self.status.set(note + (" " + message if message else ""))

        def done(receipt):
            if area == "memory":
                if scope != self._followup_receipt_scope():
                    # Never apply a late old edit/delete to the current workspace.
                    unconfirmed("原服务的修改回执不能确认当前记录；原输入已保留。")
                    self.refresh()
                    return
                if not self._apply_memory_receipt(data, receipt, memory_view, original):
                    unconfirmed()
                    return
                self._retained_memory_edits.pop(key, None)
                self._sync_memory_create_controls()
            else:
                self.status.set("已保存。")
            self.refresh()
        self.run("change-" + area, lambda: self.api.request(BASE + "/" + area, data), done,
                 on_error=unconfirmed if area == "memory" else None, notice="正在保存至本机…")

    def _apply_memory_receipt(self, data, receipt, memory_view, original):
        deleting = data.get("delete") is True
        requested = data.get("id")
        identifier = requested
        if (not self._valid_memory_row(original) or identifier != original["id"]
                or (deleting and (type(receipt) is not dict or set(receipt) != {"ok"} or receipt["ok"] is not True))
                or (not deleting and (not self._valid_memory_row(receipt)
                                      or receipt != {**original, "text": data["text"]}))):
            return False
        rows = self.snapshot.get("memory") or []
        if (not deleting and requested is not None and memory_view != self._memory_view_serial
                and [row for row in rows if row_id(row) == identifier] != [receipt]):
            # HTTP success confirms an edit happened, not that it is still
            # current. Another window can replace it (even back to the original
            # text) or delete it before this callback. The caller refreshes;
            # do not roll back the observed list/selection in the meantime.
            self._memory_revision += 1
            if self.tabs.select() == str(self.panels["memory"][0]):
                self.status.set("已收到编辑回执，但与列表不一致。保留当前列表，未重复编辑。")
            return True
        if deleting:
            rows = [row for row in rows if row_id(row) != identifier]
        elif any(row_id(row) == identifier for row in rows):
            rows = [receipt if row_id(row) == identifier else row for row in rows]
        else:
            rows = [receipt, *rows]
        self._memory_revision += 1
        self.snapshot["memory"] = rows
        self.fill_panel("memory", locally_deleted_memory=identifier if deleting else None)
        if self.tabs.select() == str(self.panels["memory"][0]):
            self.status.set("记忆已删除。" if deleting else "记忆已更新。")
        return True

    def prompt_text(self, title, question, initialvalue=None):
        from tkinter import simpledialog
        value = simpledialog.askstring(title, question, parent=self.root, initialvalue=initialvalue)
        return value.strip() if value else ""

    def prompt_memory_text(self, title, question, initialvalue=""):
        return self._prompt_bounded_body(title, question, initialvalue, label="记忆正文", limit=2048)

    def _prompt_bounded_body(self, title, question, initialvalue, *, label, limit):
        """Validate in the live editor, with no truncation or write until explicit save."""
        from tkinter import simpledialog, ttk

        class BoundedBodyDialog(simpledialog.Dialog):
            @staticmethod
            def valid_value(value):
                return bool(value and len(value) <= limit and "\0" not in value)

            def show_correction(dialog, value):
                if not dialog.showing_error:
                    return
                value = value.strip()
                if dialog.valid_value(value):
                    message = "当前输入符合要求，尚未保存。"
                else:
                    message = (f"当前 {len(value)} 字。请输入 1 至 {limit} 字，且不能包含空字符。"
                               "原输入未丢弃，也未提交。")
                dialog.feedback.configure(text=message)

            def body(dialog, frame):
                dialog.showing_error = False
                dialog.single_text = None
                ttk.Label(frame, text=question, wraplength=420, justify="left").pack(anchor="w", pady=(0, 7))
                area = ttk.Frame(frame)
                area.pack(fill="both", expand=True)
                dialog.feedback = ttk.Label(frame, text=f"{label}：1 至 {limit} 字。", wraplength=420, justify="left")
                dialog.feedback.pack(anchor="w", fill="x", pady=(7, 0))
                dialog.multiline = False

                def open_multiline(value, cursor="1.0"):
                    dialog.multiline = True
                    editor = self.tk.Text(area, width=44, height=6, wrap="word", undo=True, padx=5, pady=4)
                    dialog.entry = editor
                    scroll = ttk.Scrollbar(area, orient="vertical", command=editor.yview, takefocus=False)
                    editor.configure(yscrollcommand=scroll.set)
                    scroll.pack(side="right", fill="y")
                    editor.pack(fill="both", expand=True)
                    editor.insert("1.0", value)
                    editor.edit_reset()
                    editor.mark_set("insert", cursor)
                    editor.see("insert")
                    editor.bind("<Tab>", self.traverse_composer)
                    editor.bind("<Shift-Tab>", lambda event: self.traverse_composer(event, reverse=True))
                    if self.root.tk.call("tk", "windowingsystem") == "x11":
                        editor.bind("<ISO_Left_Tab>", lambda event: self.traverse_composer(event, reverse=True))
                        # Match the chat editor: X11's default Ctrl+A only goes
                        # to the start of a line, leaving old lines in a full rewrite.
                        editor.bind("<Control-a>", self._select_all_chat_text)
                        editor.bind("<<Paste>>", lambda event: self._replace_selected_text_paste(
                            event, lambda: dialog.grab_current() is dialog and dialog.entry is editor))
                    dialog.feedback.configure(text=f"{label}：1 至 {limit} 字。回车换行；选“保存”才会提交。")
                    def body_changed(_event):
                        if editor.edit_modified():
                            editor.edit_modified(False)
                            if dialog.showing_error:
                                dialog.show_correction(editor.get("1.0", "end-1c"))
                    editor.edit_modified(False)
                    editor.bind("<<Modified>>", body_changed)
                    dialog.show_correction(value)

                if "\n" in initialvalue:
                    open_multiline(initialvalue)
                else:
                    dialog.single_text = self.tk.StringVar(master=dialog)
                    entry = dialog.entry = ttk.Entry(area, width=44, textvariable=dialog.single_text)
                    dialog.single_text.trace_add("write", lambda *_: dialog.show_correction(dialog.single_text.get())
                                                 if dialog.showing_error else None)
                    entry.pack(fill="x", expand=True)
                    entry.insert(0, initialvalue)
                    entry.selection_range(0, "end")
                    def expand():
                        value, position = entry.get(), entry.index("insert")
                        bounds = ((entry.index("sel.first"), entry.index("sel.last"))
                                  if entry.selection_present() else None)
                        entry.destroy()
                        expand_button.destroy()

                        def text_index(offset):
                            # A paste may contain line breaks even in an Entry.
                            # Use Tk columns: "+ N chars" traverses astral characters
                            # differently from Entry indices on Tk 8.
                            if "\n" not in value:
                                return f"1.{offset}"
                            for number, line in enumerate(value.split("\n"), 1):
                                width = int(dialog.tk.call("string", "length", line))
                                if offset <= width:
                                    return f"{number}.{offset}"
                                offset -= width + 1
                            return "end-1c"

                        open_multiline(value, text_index(position))
                        if bounds:
                            first, last = bounds
                            editor = dialog.entry
                            editor.tag_add("sel", text_index(first), text_index(last))
                            if editor.tk.call("info", "commands", "::tk::TextAnchor"):
                                editor.mark_set(editor.tk.call("::tk::TextAnchor", editor),
                                                text_index(last if position == first else first))
                        dialog.initial_focus = dialog.entry
                        dialog.entry.focus_set()
                    # At the dialog bindtag, TEntry has already pasted using
                    # the platform's selection/clipboard semantics. Show actual
                    # line breaks before Return can be mistaken for Save.
                    def show_pasted_lines(event):
                        if event.widget is entry and dialog.entry is entry and "\n" in entry.get():
                            expand()

                    dialog.bind("<<Paste>>", show_pasted_lines, add="+")
                    # On X11 the middle button transfers PRIMARY, not CLIPBOARD.
                    # Let TEntry handle the real paste (or a scan with no paste)
                    # first; promote actual multiline content before Return.
                    if self.root.tk.call("tk", "windowingsystem") == "x11":
                        dialog.bind("<<PasteSelection>>", show_pasted_lines, add="+")
                        dialog.bind("<ButtonRelease-2>", show_pasted_lines, add="+")
                    expand_button = ttk.Button(area, text="多行编辑", command=expand)
                    expand_button.pack(anchor="e", pady=(4, 0))
                return dialog.entry

            def buttonbox(dialog):
                bar = ttk.Frame(dialog, padding=(8, 4))
                save = ttk.Button(bar, text="保存", command=dialog.ok, default="active")
                cancel = ttk.Button(bar, text="取消", command=dialog.cancel)
                save.pack(side="left", padx=4)
                cancel.pack(side="right", padx=4)
                bar.pack()

                # A toplevel Return binding also fires on the focused Cancel
                # button. Route the key before platform-specific class bindings.
                def activate(event):
                    if event.widget is dialog.entry:
                        dialog.ok()
                    else:
                        event.widget.invoke()
                    return "break"

                for widget in ((save, cancel) if dialog.multiline else (dialog.entry, save, cancel)):
                    widget.bind("<Return>", activate)
                    widget.bind("<KP_Enter>", activate)
                dialog.bind("<Escape>", dialog.cancel)

            def validate(dialog):
                value = (dialog.entry.get("1.0", "end-1c") if dialog.multiline else dialog.entry.get()).strip()
                if not dialog.valid_value(value):
                    dialog.showing_error = True
                    dialog.show_correction(value)
                    return False
                dialog.result = value
                return True

            def destroy(dialog):
                super().destroy()
                # Drop child/parent cycles before starting the HTTP worker.
                dialog.entry = dialog.feedback = dialog.single_text = None

        return BoundedBodyDialog(self.root, title).result or ""

    def require_selection(self, key):
        r = self.selected_record(key)
        if not r:
            self.status.set("请先选择一条记录。")
        return r

    def _memory_create_unconfirmed(self, row):
        pending = self._pending_memory_create
        return row is not None and pending is not None and row_id(row) == pending[0]

    def _sync_memory_edit_controls(self, row):
        scope = self._followup_receipt_scope()
        enabled = (scope is not None and bool(row) and "change-memory" not in self.active
                   and not self._memory_create_unconfirmed(row)
                   and (scope, row_id(row)) not in self._unverified_memory_changes)
        for button in self._memory_buttons:
            button.configure(state="normal" if enabled else "disabled")

    def _sync_memory_create_controls(self):
        pending = self._pending_memory_create is not None
        busy = "change-memory" in self.active
        self._memory_new_button.configure(text="查看并核对记忆…" if pending else "新增记忆",
                                          state="disabled" if busy else "normal")
        notice = self._memory_create_notice
        if pending:
            notice.configure(text=("正在核对原记忆；不重复保存。" if busy else
                                  "记忆保存尚未确认。列表显示当前记录；原文仍在窗口中。核对只读原编号，不会重新保存。"))
            if not notice.winfo_manager():
                notice.pack(before=self.panels["memory"][2], anchor="w", fill="x", pady=(0, 5))
        else:
            notice.pack_forget()
        change = self._memory_change_notice
        waiting = self._unverified_memory_changes
        if waiting or self._retained_memory_edits:
            change.configure(text=f"查看待核对修改（{len(waiting)}）及保留文字…",
                             state="disabled" if busy else "normal")
            if not change.winfo_manager():
                change.pack(before=self.panels["memory"][2], anchor="w", pady=(0, 5))
        else:
            change.pack_forget()
        self._sync_memory_edit_controls(self.selected_record("memory"))

    @classmethod
    def _valid_memory_row(cls, row):
        return (type(row) is dict and type(row.get("id")) is str and _TASK_ID.fullmatch(row["id"]) is not None
                and type(row.get("text")) is str and 0 < len(row["text"]) <= 8192
                and cls._matches_memory_create((row["id"], row["text"]), row))

    def _settle_memory_changes(self, checked, matches, *, scope):
        # Only an explicit fresh overview + exact current receipt can release
        # a still-existing target. No historical success is inferred.
        settled = 0
        for key, original in checked:
            if (key[0] != scope or key not in matches
                    or self._unverified_memory_changes.get(key) is not original):
                continue
            row = matches[key]
            _, data = original
            if row is not None and row["text"] == data.get("text"):
                self._retained_memory_edits.pop(key, None)
            del self._unverified_memory_changes[key]
            settled += 1
        if settled and self.tabs.select() == str(self.panels["memory"][0]):
            self.status.set(f"已核对 {settled} 条原编号的当前状态。未重新提交修改；尚需的原输入已保留。")

    def _review_memory_changes(self):
        from tkinter import simpledialog, messagebox
        from tkinter.scrolledtext import ScrolledText
        waiting = dict(self._unverified_memory_changes)
        retained = dict(self._retained_memory_edits)
        scope = self._followup_receipt_scope()

        class ChangeReview(simpledialog.Dialog):
            def body(dialog, frame):
                self.ttk.Label(frame, text="核对只读取当前记忆。旧操作可能已保存；未确认文字只保留在本窗口。",
                               wraplength=440, justify="left").pack(anchor="w")
                view = ScrolledText(frame, wrap="word", width=54, height=8)
                view.pack(fill="both", expand=True)
                for key in dict.fromkeys((*waiting, *retained)):
                    label = ("决定待核对" if key in waiting else "已保留输入，未自动重试")
                    if key[0] != scope:
                        label += " · 原服务，当前不能核对"
                    view.insert("end", f"{label} · 原编号 {key[1]}\n")
                    view.insert("end", retained.get(key, "删除请求：没有新增文字。") + "\n\n")
                view.configure(state="disabled")
                return view

            def buttonbox(dialog):
                bar = self.ttk.Frame(dialog, padding=8)
                def refresh():
                    dialog.result = "check"
                    dialog.cancel()
                self.ttk.Button(bar, text="仅刷新核对", command=refresh).pack(side="left")
                if any(ident not in waiting for ident in retained):
                    def forget():
                        if messagebox.askyesno("清除保留文字？", "仅丢弃本窗口已核对的保留输入，不删除或修改任何本机记忆。",
                                               parent=dialog, default="no"):
                            dialog.result = "forget"
                            dialog.cancel()
                    self.ttk.Button(bar, text="清除已核对文字…", command=forget).pack(side="left", padx=6)
                self.ttk.Button(bar, text="关闭", command=dialog.cancel).pack(side="right")
                bar.pack(fill="x")
                dialog.bind("<Escape>", dialog.cancel)

        choice = ChangeReview(self.root, title="核对记忆修改").result
        if choice == "check":
            self.refresh(explicit=True)
        elif choice == "forget":
            for ident, text in retained.items():
                if ident not in self._unverified_memory_changes and self._retained_memory_edits.get(ident) == text:
                    self._retained_memory_edits.pop(ident, None)
            self._sync_memory_create_controls()

    @staticmethod
    def _matches_memory_create(pending, row):
        if (type(row) is not dict or set(row) != {"id", "text", "created_at"}
                or (row["id"], row["text"]) != pending):
            return False
        stamp = row["created_at"]
        try:
            return (isinstance(stamp, str) and stamp.endswith("+00:00")
                    and datetime.fromisoformat(stamp).isoformat(timespec="microseconds") == stamp)
        except ValueError:
            return False

    def _memory_create_result(self, pending, receipt, *, checked):
        if self._pending_memory_create is not pending:
            return
        self._memory_revision += 1
        matched = self._matches_memory_create(pending, receipt)
        if matched and self._memory_create_observed:
            current = [row for row in self.snapshot.get("memory", []) if row_id(row) == pending[0]]
            if current != [receipt]:
                # A real POST can commit, then another owner can edit/delete
                # before its response arrives. A read response can also lag
                # a newer overview. Keep the observed row and the original
                # request separate; do not reinsert an apparently old row.
                matched = False
        if matched:
            self._pending_memory_create = None
            self._memory_create_observed = False
            rows = self.snapshot.get("memory", [])
            if any(row_id(row) == pending[0] for row in rows):
                rows = [receipt if row_id(row) == pending[0] else row for row in rows]
            else:
                rows = [receipt, *rows]
            self.snapshot["memory"] = rows
            # A future current overview may legitimately show this row edited
            # or deleted. Only discard GETs begun before the exact receipt;
            # never keep a historic creation row over a fresher memory list.
            self.fill_panel("memory")
            self.status.set("已核对：原编号的记忆在读取时存在，正文一致。" if checked else "已收到记忆保存回执。")
        else:
            self.status.set("尚不能核实原记忆是否仍存在且正文一致。原文已保留，没有重新保存。")
        self._sync_memory_create_controls()
        self.refresh()

    def _review_pending_memory(self, pending):
        from tkinter import simpledialog, messagebox
        from tkinter.scrolledtext import ScrolledText

        class PendingReview(simpledialog.Dialog):
            def body(dialog, frame):
                self.ttk.Label(frame, text="当前窗口保留原文。只读取原编号的现有记忆；不存在或内容变更都不代表原文已保存。",
                               wraplength=440, justify="left").pack(anchor="w")
                self.ttk.Label(frame, text="原记忆编号：" + pending[0]).pack(anchor="w", pady=5)
                box = ScrolledText(frame, width=54, height=7, wrap="word", padx=6, pady=6)
                box.pack(fill="both", expand=True)
                box.insert("1.0", pending[1])
                box.configure(state="disabled")
                return box

            def buttonbox(dialog):
                bar = self.ttk.Frame(dialog, padding=8)
                def choose(choice):
                    if choice == "forget" and not messagebox.askyesno(
                            "停止本次核对？", "清除当前窗口保留的原文与编号，不会删除或重新保存任何记忆。"
                            "这不代表原请求未保存；请先复制所需原文并核对列表。", parent=dialog):
                        return
                    dialog.result = choice
                    dialog.cancel()
                self.ttk.Button(bar, text="仅核对原记忆", command=lambda: choose("check")).pack(side="left")
                self.ttk.Button(bar, text="停止本次核对…", command=lambda: choose("forget")).pack(side="left", padx=6)
                self.ttk.Button(bar, text="关闭", command=dialog.cancel).pack(side="right")
                bar.pack(fill="x")
                dialog.bind("<Escape>", dialog.cancel)

        return PendingReview(self.root, title="未确认的记忆").result

    def add_memory(self):
        if "change-memory" in self.active:
            return
        pending = self._pending_memory_create
        if pending is not None:
            choice = self._review_pending_memory(pending)
            if self._pending_memory_create is not pending or "change-memory" in self.active:
                return
            if choice == "check":
                self._memory_create_observed = False
                self.run("change-memory", lambda: self.api.request(BASE + "/memory/" + pending[0]),
                         lambda row: self._memory_create_result(pending, row, checked=True),
                         on_error=lambda _: self._memory_create_result(pending, None, checked=True),
                         notice="正在只读核对原记忆…")
            elif choice == "forget":
                self._pending_memory_create = None
                self._memory_create_observed = False
                self._memory_revision += 1
                self._sync_memory_create_controls()
                self.status.set("已停止核对；没有删除或重新保存记忆。")
                self.refresh()
            return
        epoch = self.snapshot.get("memory_create_epoch")
        request_id = uuid4().hex
        try:
            ident = memory_create_id(epoch, request_id)
        except ValueError:
            self.status.set("请刷新并连接支持精确记忆回执的本机服务。未新增记忆。")
            return
        value = self.prompt_memory_text("新增记忆", "希望助手长期记住什么？")
        if not value or self._pending_memory_create is not None or "change-memory" in self.active:
            return
        if epoch != self.snapshot.get("memory_create_epoch"):
            self.status.set("本机服务已变化，未新增记忆；请刷新后重新确认。")
            return
        if len(value) > 2048 or "\0" in value:
            self.status.set("记忆正文须为 1 至 2048 字，且不能包含空字符。未保存。")
            return
        pending = (ident, value)
        self._pending_memory_create = pending
        self._memory_create_observed = False
        self._memory_revision += 1
        self.run("change-memory", lambda: self.api.request(BASE + "/memory/once", {
                    "text": value, "request_id": request_id, "creation_epoch": epoch}),
                 lambda row: self._memory_create_result(pending, row, checked=False),
                 on_error=lambda _: self._memory_create_result(pending, None, checked=False),
                 notice="正在保存一条明确输入的本机记忆…")

    def _memory_action_allowed(self, row):
        if not row or "change-memory" in self.active:
            return False
        if self._memory_create_unconfirmed(row):
            self.status.set("请先核对此次记忆保存，不要编辑未确认的记录。")
            return False
        scope = self._followup_receipt_scope()
        if scope is None:
            self.status.set("暂未核实本机记忆服务，请刷新后重新选择。")
            return False
        if (scope, row_id(row)) in self._unverified_memory_changes:
            self.status.set("这条记忆的修改待核对。请先刷新原记录，不要重复提交。")
            return False
        return self._valid_memory_row(row)

    def edit_memory(self):
        r = self.require_selection("memory")
        if self._memory_action_allowed(r):
            key, old = row_id(r), row_text(r)
            scope = self._followup_receipt_scope()
            question = "修改这条本机记忆，已有聊天保持原样："
            # Equal bodies are indistinguishable in the text field. Carry the
            # list's existing copy cue into the editor; identity is still key.
            copy_cue = self.panels["memory"][2]._memory_copy_labels.get(key)
            if copy_cue:
                question = f"所选：{copy_cue}。{question}"
            value = self.prompt_memory_text("编辑记忆", question, old)
            if value and value != old:
                if scope != self._followup_receipt_scope() or not self._memory_action_allowed(r):
                    # The dialog's original edit is still available to copy;
                    # it cannot silently transfer to a newly observed service.
                    self._retained_memory_edits[(scope, key)] = value
                    self._sync_memory_create_controls()
                    self.status.set("记忆服务或操作已变化，原输入已保留但未提交。")
                    return
                self.mutate("memory", {"id": key, "text": value, "if_match": memory_match(key, old),
                                       "epoch": scope[0]}, original=r, scope=scope)

    def del_memory(self):
        from tkinter import messagebox
        r = self.require_selection("memory")
        if self._memory_action_allowed(r):
            key, old = row_id(r), row_text(r)
            scope = self._followup_receipt_scope()
            # Keep the same distinguishing words/copy number the owner just
            # selected. A plain 100-character prefix can be identical for
            # different records; the caption is display-only, never identity.
            box = self.panels["memory"][2]
            caption = box.get(box.curselection()[0])
            preview = brief(old, 100)
            if caption != brief(old):
                preview = f"所选：{caption}\n\n内容开头：{preview}"
            if messagebox.askyesno("删除记忆", f"从本机记忆中删除这条内容？已有聊天不会改变。\n\n{preview}",
                                   parent=self.root, default="no"):
                if scope != self._followup_receipt_scope() or not self._memory_action_allowed(r):
                    self.status.set("记忆服务或操作已变化，未删除。请重新选择。")
                    return
                self.mutate("memory", {"id": key, "delete": True, "if_match": memory_match(key, old),
                                       "epoch": scope[0]}, original=r, scope=scope)

    def _sync_reminder_create_controls(self):
        pending = self._pending_reminder_create is not None
        busy = "create-reminder" in self.active
        self._reminder_new_button.configure(
            text="查看并核对提醒…" if pending else "新建提醒", state="disabled" if busy else "normal")
        notice = self._reminder_create_notice
        if pending:
            other_service = self._followup_receipt_scope() != self._pending_reminder_scope
            notice.configure(text=("原提醒属于其他或暂未核实的服务。原文字仍保留；当前服务不能确认它，不会重发。"
                if other_service else ("正在核对原提醒，请勿重复创建。" if busy else
                "提醒保存尚未确认。该提醒可能已经生效；核对只读取原编号，不会重复创建。")))
            if not notice.winfo_manager():
                notice.pack(before=self.panels["reminders"][2], anchor="w", fill="x", pady=(0, 5))
        else:
            notice.pack_forget()

    @staticmethod
    def _matches_reminder_create(pending, receipt):
        if (not isinstance(receipt, dict)
                or set(receipt) != {"id", "text", "due_at", "created_at", "state", "cancelled_at"}
                or (receipt["id"], receipt["text"], receipt["due_at"]) != pending
                or receipt["state"] not in ("scheduled", "fired", "cancelled")):
            return False
        def canonical(stamp):
            try:
                return (isinstance(stamp, str) and stamp.endswith("+00:00")
                        and datetime.fromisoformat(stamp).isoformat(timespec="microseconds") == stamp)
            except ValueError:
                return False
        return (canonical(receipt["created_at"]) and
                (canonical(receipt["cancelled_at"]) if receipt["state"] == "cancelled"
                 else receipt["cancelled_at"] is None))

    def _reminder_create_result(self, pending, receipt, *, checked):
        if self._pending_reminder_create is not pending:
            return
        scope = self._followup_receipt_scope()
        if scope is None or scope != self._pending_reminder_scope:
            self.status.set("原提醒属于其他或暂未核实的服务，当前记录不能确认原保存请求；不会重发。")
            self.refresh()
            return
        self._reminder_revision += 1
        matches = self._matches_reminder_create(pending, receipt)
        terminal = self._pending_reminder_terminal
        if matches and (terminal is None or receipt == terminal):
            self._pending_reminder_create = None
            self._pending_reminder_scope = None
            self._pending_reminder_terminal = None
            self._confirmed_reminder_creates[pending[0]] = receipt
            rows = [row for row in self.snapshot.get("reminders", []) if row_id(row) != pending[0]]
            rows.append(receipt)
            rows.sort(key=lambda row: row.get("due_at") or "")
            self.snapshot["reminders"] = rows
            self.fill_panel("reminders")
            label = {"scheduled":"待触发", "fired":"已触发", "cancelled":"已撤回"}[receipt["state"]]
            self.status.set(("已核对原提醒" if checked else "提醒已保存") + f"（{label}）。")
        elif matches:
            self.status.set("回执与已看到的提醒状态不一致。请核对原记录，不要重复创建。")
        else:
            self.status.set("尚不能确认提醒是否保存。原内容已保留，请核对原记录，不要重复创建。")
        self._sync_reminder_create_controls()
        self.refresh()

    def _review_pending_reminder(self, pending):
        from tkinter import simpledialog, messagebox
        from tkinter.scrolledtext import ScrolledText

        class PendingReview(simpledialog.Dialog):
            def body(dialog, frame):
                self.ttk.Label(frame, text="这条提醒可能已经生效。原文与编号仅保留在本次窗口。"
                    "核对只读取原编号；关闭或停止核对不会撤回已保存的提醒。",
                    wraplength=440, justify="left").pack(anchor="w")
                self.ttk.Label(frame, text="请求编号：" + pending[0]).pack(anchor="w", pady=5)
                self.ttk.Label(frame, text="提醒时间：" + local_stamp(pending[2]) +
                    "（本机时间）\nUTC：" + pending[2]).pack(anchor="w", pady=5)
                body = ScrolledText(frame, width=54, height=7, wrap="word", padx=6, pady=6)
                body.pack(fill="both", expand=True)
                body.insert("1.0", pending[1])
                body.configure(state="disabled")
                return body

            def buttonbox(dialog):
                bar = self.ttk.Frame(dialog, padding=8)
                def choose(choice):
                    if choice == "forget" and not messagebox.askyesno(
                            "停止本次核对？", "仅清除当前窗口的编号与原文，不会删除或撤回已保存的提醒。"
                            "此后请先核对提醒与通知列表，避免重复创建。", parent=dialog, default="no"):
                        return
                    dialog.result = choice
                    dialog.cancel()
                self.ttk.Button(bar, text="仅核对保存状态", command=lambda: choose("check")).pack(side="left")
                self.ttk.Button(bar, text="停止本次核对…", command=lambda: choose("forget")).pack(side="left", padx=6)
                self.ttk.Button(bar, text="关闭", command=dialog.cancel).pack(side="right")
                bar.pack(fill="x")
                dialog.bind("<Escape>", dialog.cancel)

        return PendingReview(self.root, title="未确认的提醒").result

    def _fit_reminder_summary(self, _event=None):
        # Keep each complete local/UTC timestamp and its offset together.
        # Reflow only the already displayed groups; resizing never reads plans.
        label = self._reminder_summary
        width = label.winfo_width() - 2
        font = label.cget("font") or self.ttk.Style(label).lookup("TLabel", "font") or "TkDefaultFont"
        lines = []
        for group in self._reminder_overview_text.splitlines():
            line = ""
            for phrase in group.split(" · "):
                combined = f"{line} · {phrase}" if line else phrase
                if line and width > 0 and label.tk.call("font", "measure", font, combined) > width:
                    lines.append(line)
                    line = phrase
                else:
                    line = combined
            lines.append(line)
        text = "\n".join(lines)
        if label.cget("text") != text:
            label.configure(text=text)

    def _view_earliest_reminder(self):
        # Navigation in the already painted list, never a read, scheduling
        # operation or implicit re-selection when the overview changes.
        target = self._earliest_reminder_id
        self._sync_reminder_overview()
        frame, _, box, _ = self.panels["reminders"]
        ids = getattr(box, "_row_ids", ())
        if (not target or self._earliest_reminder_id != target or self.tabs.select() != str(frame)
                or ids != [row_id(row) for row in self.snapshot.get("reminders", ())] or target not in ids):
            return
        index = ids.index(target)
        box.selection_clear(0, "end")
        box.selection_set(index)
        box.selection_anchor(index)
        box.activate(index)
        box.see(index)
        self.panel_detail("reminders")
        box.focus_set()

    def _sync_reminder_overview(self):
        # The list is ordered oldest first, including history. Expose the
        # earliest *recorded pending* plan without reordering the exact rows
        # or interpreting the device clock as scheduler/delivery evidence.
        scope = self._followup_receipt_scope()
        observed = self._followup_plan_overview
        text = "提醒状态待核对 · 本机服务须保持运行"
        earliest_id = None
        if (self._intro_snapshot_ok and scope is not None and observed is not None
                and observed[0] == (scope, self._followup_revision, self._reminder_revision, self._alert_revision)
                and not ({"create-reminder", "change-reminders", "create-followup", "change-followups"} & self.active)
                and not (self._pending_reminder_create is not None and self._pending_reminder_scope == scope)
                and not (self._pending_followup_create is not None and self._pending_followup_scope == scope)
                and not any(owner == scope for owner, _ in self._unverified_reminders)
                and scope not in self._unverified_followup_scopes.values()):
            rows = observed[1]["reminders"]
            # Overview returns the complete local reminder list in the same
            # read transaction as notices/follow-ups, before receipt overlays.
            def canonical(stamp):
                try:
                    return (isinstance(stamp, str) and stamp.endswith("+00:00")
                            and datetime.fromisoformat(stamp).isoformat(timespec="microseconds") == stamp)
                except ValueError:
                    return False
            if (rows == self.snapshot.get("reminders")
                    and all(set(row) == {"id", "text", "created_at", "due_at", "state", "cancelled_at"}
                            and _history_identity(row["id"]) and canonical(row["created_at"])
                            and canonical(row["due_at"])
                            and (canonical(row["cancelled_at"]) if row["state"] == "cancelled" else
                                 row["state"] in ("scheduled", "fired") and row["cancelled_at"] is None)
                            for row in rows) and len({row["id"] for row in rows}) == len(rows)):
                pending = [row["due_at"] for row in rows if row["state"] == "scheduled"]
                prefix = f"待触发 {len(pending)} 条 / 共 {len(rows)} 条"
                if not pending:
                    text = prefix + " · 本机服务须保持运行"
                else:
                    earliest = min(pending)
                    local, utc_clock = reminder_plan_clock(earliest)
                    if local != "时间无法核对" and utc_clock != "时间无法核对":
                        text = (f"{prefix} · 最早计划（同刻 {pending.count(earliest)} 条） · 本机服务须保持运行"
                                f"\n本机 {local} · UTC {utc_clock}")
                        earliest_id = next(row["id"] for row in rows
                                           if row["state"] == "scheduled" and row["due_at"] == earliest)
        self._earliest_reminder_id = earliest_id
        self._earliest_reminder_button.configure(state="normal" if earliest_id else "disabled")
        self._reminder_overview_text = text
        self._fit_reminder_summary()

    def _sync_recurring_resume_cue(self):
        button = self._recurring_resume_button
        data = self.snapshot.get("recurring_status")
        text = ""
        if "recurring_status" in self.snapshot:
            valid = (self._intro_snapshot_ok and _history_identity(self.snapshot.get("memory_create_epoch"))
                     and type(data) is dict and set(data) == {"active", "inactive"}
                     and all(type(v) is int and 0 <= v <= 128 for v in data.values())
                     and sum(data.values()) <= 128)
            if not valid:
                text = "周期提醒状态待核对 · 查看规则…"
            elif data["inactive"]:
                text = f"{data['inactive']} 条周期提醒未启用，不会触发 · 查看规则…"
        if text:
            button.configure(text=text)
            if not button.winfo_manager():
                button.pack(before=self.tabs, anchor="w", pady=(0, 5))
        else:
            button.pack_forget()  # No empty badge or claim of active authority.

    def open_recurring_rules(self):
        if not hasattr(self, '_recurring_rules_view'):
            self._recurring_rules_view = _NativeRecurringRules(self)
        self._recurring_rules_view.open()

    def prompt_reminder_time(self, start, *, followup=False):
        """The final keyboard action belongs to the focused button, not always Save."""
        from tkinter import simpledialog, ttk

        class ReminderTimeDialog(simpledialog.Dialog):
            def body(dialog, frame):
                question = ("跟进提醒时间（本机时间）；留空则只保存跟进。" if followup
                            else "什么时候提醒你？（本机时间）")
                ttk.Label(frame, text=question).pack(anchor="w", pady=(0, 6))
                dialog.entry = ttk.Entry(frame, width=30)
                dialog.entry.pack(fill="x")
                dialog.entry.insert(0, start)
                dialog.entry.selection_range(0, "end")
                dialog.feedback = ttk.Label(frame, text="格式：年-月-日 时:分（24 小时制）。",
                                            wraplength=280, justify="left")
                dialog.feedback.pack(anchor="w", fill="x", pady=(6, 0))
                return dialog.entry

            def buttonbox(dialog):
                bar = ttk.Frame(dialog, padding=(8, 4))
                save = ttk.Button(bar, text="保存跟进" if followup else "保存提醒", command=dialog.ok, default="active")
                cancel = ttk.Button(bar, text="取消", command=dialog.cancel)
                save.pack(side="left", padx=4)
                cancel.pack(side="right", padx=4)
                bar.pack()

                # Return on a focused Cancel must not fall through to the
                # dialog's default action and create an unwanted reminder.
                def activate(event):
                    if event.widget is dialog.entry:
                        dialog.ok()
                    else:
                        event.widget.invoke()
                    return "break"

                for widget in (dialog.entry, save, cancel):
                    widget.bind("<Return>", activate)
                    widget.bind("<KP_Enter>", activate)
                dialog.bind("<Escape>", dialog.cancel)

            def validate(dialog):
                raw = dialog.entry.get()
                if followup:
                    # add_followup handles the optional time together with both
                    # preceding fields and retains the original form for correction.
                    dialog.result = raw
                    return True
                try:
                    local_to_utc(raw)
                except ValueError as exc:
                    dialog.feedback.configure(text=f"{exc} 提醒未保存，可在这里修改。")
                    return False
                dialog.result = raw
                return True

            def destroy(dialog):
                super().destroy()
                dialog.entry = dialog.feedback = None

        return ReminderTimeDialog(self.root, "提醒时间").result

    def add_reminder(self):
        if "create-reminder" in self.active:
            return
        pending = self._pending_reminder_create
        if pending is not None:
            choice = self._review_pending_reminder(pending)
            if self._pending_reminder_create is not pending or "create-reminder" in self.active:
                return
            if choice == "check":
                scope = self._pending_reminder_scope
                if scope is None or self._followup_receipt_scope() != scope:
                    self.status.set("本机提醒服务已变化，不能用当前服务核对原保存请求。")
                    return
                path = BASE + "/reminders/" + pending[0] + "/epoch/" + scope[0]
                self.run("create-reminder", lambda: self.api.request(path),
                         lambda receipt: self._reminder_create_result(pending, receipt, checked=True),
                         on_error=lambda _: self._reminder_create_result(pending, None, checked=True),
                         notice="正在读取原提醒，以核对保存状态…")
            elif choice == "forget":
                self._pending_reminder_create = None
                self._pending_reminder_scope = None
                self._pending_reminder_terminal = None
                self._reminder_revision += 1
                self.status.set("已停止本次核对。不会撤回提醒，请先检查原列表和通知。")
                self.refresh()
            self._sync_reminder_create_controls()
            return
        scope = self._followup_receipt_scope()
        if scope is None:
            self.status.set("暂未核实本机服务；请刷新后创建提醒。")
            return
        text = self.prompt_text("新建提醒", "提醒你做什么？最多 2048 字。")
        while text and (len(text) > 2048 or "\0" in text):
            if scope != self._followup_receipt_scope():
                self.status.set("本机服务已变化，未提交；请重新核对提醒。")
                return
            reason = (f"当前 {len(text)} 字，比 2048 字上限多 {len(text) - 2048} 字。"
                      if len(text) > 2048 else "正文包含空字符。")
            text = self.prompt_text("新建提醒", reason + "提醒未保存，请修改原文或取消。",
                                    initialvalue=text)
        if not text:
            return
        start = (datetime.now() + timedelta(hours=1)).strftime("%Y-%m-%d %H:%M")
        value = self.prompt_reminder_time(start)
        if value is None or self._pending_reminder_create is not None or "create-reminder" in self.active:
            return
        if scope != self._followup_receipt_scope():
            self.status.set("本机服务已变化，未提交；请重新核对提醒。")
            return
        try:
            due = datetime.fromisoformat(local_to_utc(value)).isoformat(timespec="microseconds")
        except ValueError as exc:
            self.status.set(str(exc))
            return
        pending = (uuid4().hex, text, due)
        self._pending_reminder_create = pending
        self._pending_reminder_scope = scope
        self._pending_reminder_terminal = None
        self._reminder_revision += 1
        self.run("create-reminder", lambda: self.api.request(BASE + "/reminders", {
                     "request_id": pending[0], "text": pending[1], "due_at": pending[2], "epoch": scope[0]}),
                 lambda receipt: self._reminder_create_result(pending, receipt, checked=False),
                 on_error=lambda _: self._reminder_create_result(pending, None, checked=False),
                 notice="正在保存提醒至本机…")
        self._sync_reminder_create_controls()

    def cancel_reminder(self):
        from tkinter import messagebox
        target = self.require_selection("reminders")
        scope = self._followup_receipt_scope()
        if not target or "change-reminders" in self.active:
            return
        if scope is None:
            self.status.set("暂未核实本机服务；请刷新后重新选择提醒。")
            return
        key = row_id(target)
        pending_key = (scope, key)
        if linked_pending := self._linked_reminder_status(target):
            self.status.set(linked_pending)
            return
        if pending_key in self._unverified_reminders:
            self.status.set(_REMINDER_UNCONFIRMED)
            self.refresh()
            return
        if target.get("state") != "scheduled":
            self.status.set("只有尚未触发的提醒可以撤回。")
            return
        local_clock, utc_clock = reminder_plan_clock(target.get("due_at"))
        cue = f"\n同名同刻 · 提醒编号：{key}" if key in _reminder_twin_ids(self.snapshot.get("reminders", ())) else ""
        description = _reminder_clipped_captions(self.snapshot.get("reminders", ())).get(key, brief(row_text(target), 100))
        if not messagebox.askyesno("撤回提醒", f"撤回这条提醒？{cue}\n\n{description}"
                                   f"\n\n本机计划时间：{local_clock}\nUTC：{utc_clock}",
                                   parent=self.root, default="no"):
            return
        current = [row for row in self.snapshot.get("reminders", []) if _same_reminder(target, row)]
        if (scope != self._followup_receipt_scope()
                or len(current) != 1 or current[0].get("state") != "scheduled"
                or self._linked_reminder_status(current[0]) or pending_key in self._unverified_reminders
                or "change-reminders" in self.active):
            self.status.set("提醒状态或本机服务已变化，未再次撤回。请重新选择。")
            return

        def resolved(receipt):
            matched = _same_reminder(target, receipt) and receipt.get("state") == "cancelled"
            if scope != self._followup_receipt_scope():
                # A real old receipt cannot cover the restored workspace; an
                # unknown old outcome also cannot be settled by the new list.
                if not matched:
                    self._unverified_reminders[pending_key] = target
                self.status.set("本机提醒服务已变化，原撤回结果不能确认当前计划。请重新核对。")
                self.fill_panel("reminders")
                self.panel_detail("followups")
                self.refresh()
                return
            self._reminder_revision += 1
            if matched:
                # A new explicit decision supersedes the older create receipt.
                self._confirmed_reminder_creates.pop(key, None)
                # The POST confirms only this plan, not any same-name sibling.
                self.snapshot["reminders"] = [
                    {**row, "state": "cancelled"} if _same_reminder(target, row) else row
                    for row in self.snapshot.get("reminders", [])]
                self.status.set("提醒已撤回。")
            else:
                self._unverified_reminders[pending_key] = target
                self.status.set(_REMINDER_UNCONFIRMED)
            self.fill_panel("reminders")
            self.panel_detail("followups")
            self.refresh()

        self.run("change-reminders", lambda: self.api.request(BASE + "/reminders",
                 {"id": key, "cancel": True, "epoch": scope[0]}),
                 resolved, on_error=lambda _: resolved(None), notice="正在撤回提醒…")
        self.panel_detail("followups")

    def _sync_followup_create_controls(self):
        pending = self._pending_followup_create is not None
        busy = "create-followup" in self.active
        self._followup_new_button.configure(
            text="查看并核对跟进…" if pending else "新建跟进", state="disabled" if busy else "normal")
        notice = self._followup_create_notice
        if pending:
            other_service = self._followup_receipt_scope() != self._pending_followup_scope
            notice.configure(text=("原跟进属于其他或暂未核实的服务。原文字仍保留；当前服务不能确认它，不会重发。"
                if other_service else ("正在核对原跟进，请勿重复创建。" if busy else
                "跟进保存尚未确认。关联提醒可能已经生效；核对只读取原编号，不会重复创建。")))
            if not notice.winfo_manager():
                notice.pack(before=self.panels["followups"][2], anchor="w", fill="x", pady=(0, 5))
        else:
            notice.pack_forget()

    @staticmethod
    def _matches_followup_create(pending, receipt):
        if not isinstance(receipt, dict) or set(receipt) != {"followup", "reminder"}:
            return False
        row, reminder = receipt["followup"], receipt["reminder"]
        if (not isinstance(row, dict)
                or set(row) != {"id", "text", "next_step", "due_at", "reminder_id",
                                "created_at", "state", "completed_at"}
                or (row["id"], row["text"], row["next_step"], row["due_at"]) != pending
                or row["state"] not in ("open", "done")):
            return False
        try:
            stamp = row["created_at"]
            if not (isinstance(stamp, str) and stamp.endswith("+00:00")
                    and datetime.fromisoformat(stamp).isoformat(timespec="microseconds") == stamp):
                return False
        except ValueError:
            return False
        if row["state"] == "done":
            if not _completed_followup_receipt(row, row):
                return False
        elif row["completed_at"] is not None:
            return False
        if pending[3] is None:
            return row["reminder_id"] is None and reminder is None
        ident = row["reminder_id"]
        if not isinstance(ident, str) or re.fullmatch(r"[0-9a-f]{32}", ident) is None:
            return False
        return (AssistantWindow._matches_reminder_create(
                    (ident, f"跟进：{pending[1]} · {pending[2]}", pending[3]), reminder)
                and reminder["created_at"] == stamp
                and not (row["state"] == "done" and reminder["state"] == "scheduled"))

    @classmethod
    def _followup_plan_pair(cls, row, snapshot):
        """Presentation-only validation of an already visible, exact pair."""
        ident = row.get("id")
        if not _history_identity(ident):
            return None
        lists = [snapshot.get(key) for key in ("followups", "reminders", "alerts")]
        if not all(isinstance(items, list) and all(isinstance(item, dict) for item in items)
                   for items in lists):
            return None
        followups, reminders, alerts = lists
        matches = [item for item in followups if item.get("id") == ident]
        if len(matches) != 1 or matches[0] != row:
            return None
        text, step, due, rid = (row.get(key) for key in ("text", "next_step", "due_at", "reminder_id"))
        if not all(isinstance(value, str) and value.strip() and len(value) <= limit and "\0" not in value
                   for value, limit in ((text, 160), (step, 2048))):
            return None
        plan = None
        if due is not None:
            try:
                if not (isinstance(due, str) and due.endswith("+00:00")
                        and datetime.fromisoformat(due).isoformat(timespec="microseconds") == due):
                    return None
            except ValueError:
                return None
            linked = [item for item in reminders if item.get("id") == rid]
            if len(linked) != 1 or sum(item.get("reminder_id") == rid for item in followups) != 1:
                return None
            plan = linked[0]
            if row.get("state") == "done" and any(item.get("reminder_id") == rid for item in alerts):
                return None
        pair = {"followup": row, "reminder": plan}
        return pair if cls._matches_followup_create((ident, text, step, due), pair) else None

    def _visible_followup_pair(self, row):
        """Only an exact pair from the same current, already displayed overview."""
        scope = self._followup_receipt_scope()
        observation = self._followup_plan_overview
        if (not self._intro_snapshot_ok or scope is None or observation is None
                or observation[0] != (scope, self._followup_revision, self._reminder_revision, self._alert_revision)
                or {"change-followups", "change-reminders"} & self.active
                or row_id(row) in self._unverified_followups
                or (scope, row.get("reminder_id")) in self._unverified_reminders):
            return None
        observed = self._followup_plan_pair(row, observation[1])
        if observed is None or self._followup_plan_pair(row, self.snapshot) != observed:
            return None
        return observed

    @staticmethod
    def _followup_plan_label(pair):
        if pair is None:
            return "状态待核对"
        plan = pair["reminder"]
        return ("未设置提醒" if plan is None else {
            "scheduled": "待触发 · 本机服务须保持运行",
            "fired": "已触发 · 不代表通知已读",
            "cancelled": "已撤回 · 不会触发",
        }[plan["state"]])

    def _open_followup_reminder(self):
        # Synchronous navigation between two rendered panels, not an action
        # on the reminder. Recheck identity at click time; never use captions.
        origin, _, source, _ = self.panels["followups"]
        dest, _, target, _ = self.panels["reminders"]
        selected = source.curselection()
        row = self.selected_record("followups")
        if self.tabs.select() != str(origin) or not selected or not row:
            return
        if (getattr(source, "_row_ids", ()) != [row_id(r) for r in self.snapshot.get("followups", ())]
                or getattr(source, "_focus_id", None) != row_id(row)):
            return
        pair = self._visible_followup_pair(row)
        if not pair or not pair["reminder"]:
            return
        ids = getattr(target, "_row_ids", ())
        if ids != [row_id(r) for r in self.snapshot.get("reminders", ())] or target.size() != len(ids):
            return
        idx = ids.index(pair["reminder"]["id"])
        self.tabs.select(dest)
        target.selection_clear(0, "end")
        target.selection_set(idx)
        target.activate(idx)
        target.selection_anchor(idx)
        target.see(idx)
        self.panel_detail("reminders")
        target.focus_set()

    def _observe_pending_followup(self, pending, row, reminders):
        # An overview cannot confirm a create. It can disqualify older
        # receipts: completion, firing and cancellation cannot be undone
        # for the same follow-up / linked plan.
        linked = None
        if pending[3] is not None:
            hits = [item for item in reminders if row_id(item) == row.get("reminder_id")]
            if len(hits) != 1:
                return
            linked = hits[0]
        if row.get("state") != "done" and (linked is None or linked.get("state") == "scheduled"):
            return
        observed = {"followup": row, "reminder": linked}
        if (self._matches_followup_create(pending, observed)
                and self._followup_not_older(self._pending_followup_terminal, observed)):
            self._pending_followup_terminal = observed

    @staticmethod
    def _followup_not_older(observed, receipt):
        if observed is None:
            return True
        before, after = observed["followup"], receipt["followup"]
        if not _same_followup(before, after) or (before["state"] == "done" and after != before):
            return False
        plan, current = observed["reminder"], receipt["reminder"]
        return (current is None if plan is None else
                _same_reminder(plan, current) and (plan["state"] == "scheduled" or current == plan))

    def _followup_receipt_scope(self):
        epoch = self.snapshot.get("memory_create_epoch")
        return ((epoch, self._alert_epoch_generation)
                if _history_identity(epoch) and epoch == self._alert_epoch else None)

    def _followup_create_result(self, pending, receipt, *, checked):
        if self._pending_followup_create is not pending:
            return
        scope = self._followup_receipt_scope()
        if scope is None or scope != self._pending_followup_scope:
            self.status.set("本机跟进服务已变化或暂未核实，当前记录不能确认原保存请求；不会重发。")
            self.refresh()
            return
        self._followup_revision += 1
        matched = self._matches_followup_create(pending, receipt)
        if matched and self._followup_not_older(self._pending_followup_terminal, receipt):
            row = receipt["followup"]
            self._pending_followup_terminal = None
            self._pending_followup_create = None
            self._pending_followup_scope = None
            self._pending_followup_link = None
            self._confirmed_followup_creates[pending[0]] = row
            reminder = receipt["reminder"]
            if reminder is not None:
                self._reminder_revision += 1
                rid = reminder["id"]
                self._confirmed_reminder_creates[rid] = reminder
                reminders = [old for old in self.snapshot.get("reminders", []) if row_id(old) != rid]
                reminders.append(reminder)
                reminders.sort(key=lambda old: old.get("due_at") or "")
                self.snapshot["reminders"] = reminders
                self.fill_panel("reminders")
                if row["state"] == "done":
                    # The exact backend receipt proved there is no unread
                    # notification left for this linked plan. No name/time
                    # match can unseat an unrelated reminder or its alert.
                    self._alert_revision += 1
                    self.snapshot["alerts"] = [alert for alert in self.snapshot.get("alerts", [])
                        if (alert.get("reminder_id"), alert.get("due_at")) != (rid, reminder["due_at"])]
                    self.fill_panel("alerts")
            rows = [row, *(old for old in self.snapshot.get("followups", []) if row_id(old) != pending[0])]
            rows.sort(key=lambda item: item.get("state") != "open")
            self.snapshot["followups"] = rows
            self.fill_panel("followups")
            label = "已完成" if row["state"] == "done" else "待完成"
            self.status.set(("已核对原跟进" if checked else "跟进已保存") + f"（{label}）。")
        elif matched:
            self.status.set("回执与已看到的跟进或提醒状态不一致。请核对原记录，不要重复创建。")
        else:
            self.status.set("尚不能确认跟进是否保存。原内容已保留，请核对原记录，不要重复创建。")
        self._sync_followup_create_controls()
        self.refresh()

    def _review_pending_followup(self, pending):
        from tkinter import simpledialog, messagebox
        from tkinter.scrolledtext import ScrolledText

        class PendingReview(simpledialog.Dialog):
            def body(dialog, frame):
                self.ttk.Label(frame, text="保存状态尚未确认；核对不会再次创建跟进或提醒。",
                               wraplength=540, justify="left").pack(anchor="w", pady=5)
                self.ttk.Label(frame, text="请求编号：" + pending[0]).pack(anchor="w", pady=5)
                timing = ("提醒时间：" + local_stamp(pending[3]) + "（本机时间）\nUTC：" + pending[3]
                          if pending[3] is not None else "不设提醒")
                self.ttk.Label(frame, text=timing).pack(anchor="w", pady=5)
                body = ScrolledText(frame, width=54, height=8, wrap="word", padx=6, pady=6)
                body.pack(fill="both", expand=True)
                body.insert("1.0", "跟进：\n" + pending[1] + "\n\n下一步：\n" + pending[2])
                body.configure(state="disabled")
                return body

            def buttonbox(dialog):
                bar = self.ttk.Frame(dialog, padding=8)
                def choose(choice):
                    if choice == "forget" and not messagebox.askyesno(
                            "停止本次核对？", "仅清除当前窗口的编号与原文，不会删除跟进或撤回提醒。"
                            "此后请先核对跟进、提醒与通知列表，避免重复创建。", parent=dialog, default="no"):
                        return
                    dialog.result = choice
                    dialog.cancel()
                self.ttk.Button(bar, text="仅核对保存状态", command=lambda: choose("check")).pack(side="left")
                self.ttk.Button(bar, text="停止本次核对…", command=lambda: choose("forget")).pack(side="left", padx=6)
                self.ttk.Button(bar, text="关闭", command=dialog.cancel).pack(side="right")
                bar.pack(fill="x")
                dialog.bind("<Escape>", dialog.cancel)
        return PendingReview(self.root, title="未确认的跟进").result

    def add_followup(self):
        if "create-followup" in self.active:
            return
        pending = self._pending_followup_create
        if pending is not None:
            choice = self._review_pending_followup(pending)
            if self._pending_followup_create is not pending or "create-followup" in self.active:
                return
            if choice == "check":
                scope = self._pending_followup_scope
                if scope is None or self._followup_receipt_scope() != scope:
                    self.status.set("本机跟进服务已变化，不能用当前服务核对原保存请求。")
                    return
                path = BASE + "/followups/" + pending[0] + "/epoch/" + scope[0]
                self.run("create-followup", lambda: self.api.request(path),
                         lambda receipt: self._followup_create_result(pending, receipt, checked=True),
                         on_error=lambda _: self._followup_create_result(pending, None, checked=True),
                         notice="正在读取原跟进，以核对保存状态…")
            elif choice == "forget":
                self._pending_followup_create = None
                self._pending_followup_scope = None
                self._pending_followup_link = None
                self._pending_followup_terminal = None
                self._followup_revision += 1
                self.status.set("已停止本次核对。不会删除跟进或撤回提醒，请先核对原列表。")
                self.refresh()
            self._sync_followup_create_controls()
            return
        # A rejected local time is a form error, not a reason to lose two
        # already-entered fields. Never persist this draft or treat it as a
        # request/receipt. Cancel, a fresh window or an observed service
        # epoch change discards it; actual submission still needs all dialogs.
        epoch = self.snapshot.get("memory_create_epoch")
        scope = self._followup_receipt_scope()
        if scope is None:
            self.status.set("暂未核实本机服务；请刷新后创建跟进。")
            return
        correction, self._followup_time_correction = self._followup_time_correction, None
        if correction is not None and correction[0] != epoch:
            correction = None
        def field(title, question, limit, initial=None):
            # Reject an overlong pasted excerpt before opening the next field.
            # Keep the user's text only in this form; never truncate it or
            # turn a correction/cancel into a create or reminder request.
            value = self.prompt_text(title, question, initialvalue=initial) if initial is not None else self.prompt_text(title, question)
            while value and (len(value) > limit or "\0" in value):
                if scope != self._followup_receipt_scope():
                    self.status.set("本机服务已变化，未提交。请重新核对跟进。")
                    return ""
                reason = (f"当前 {len(value)} 字，超过上限 {len(value) - limit} 字。"
                          if len(value) > limit else "内容包含空字符。")
                value = self.prompt_text(title, reason + "请修改原文；取消不会保存。",
                                         initialvalue=value)
            return value

        text = field("新建跟进", ("上次提醒时间无效。请核对事项；取消将丢弃这份草稿："
                              if correction else "跟进什么？最多 160 字。"),
                     160, correction[1] if correction else None)
        if not text:
            return
        step = field("下一步", "具体要做什么？最多 2048 字。", 2048,
                     correction[2] if correction else None)
        if not step:
            return
        when = self.prompt_reminder_time(correction[3] if correction else "", followup=True)
        if when is None or self._pending_followup_create is not None or "create-followup" in self.active:
            return
        if scope != self._followup_receipt_scope():
            self.status.set("本机服务已变化，未提交。请重新核对跟进。")
            return
        try:
            due = (datetime.fromisoformat(local_to_utc(when.strip())).isoformat(timespec="microseconds")
                   if when.strip() else None)
        except ValueError as exc:
            if isinstance(epoch, str) and re.fullmatch(r"[0-9a-f]{32}", epoch):
                self._followup_time_correction = (epoch, text, step, when if len(when) <= 128 else "请重新输入时间")
                self.status.set(f"{exc} 未保存。点「新建跟进」可修改原输入，取消则丢弃。")
            else:
                self.status.set(str(exc))
            return
        pending = (uuid4().hex, text, step, due)
        # The UI may not yet have seen a replacement service on the same
        # listener. Fence the actual POST to the scope captured before the
        # owner's three dialogs, not a later overview or the response ID.
        payload = {"request_id": pending[0], "text": text, "next_step": step, "epoch": scope[0]}
        if due is not None:
            payload["due_at"] = due
        self._pending_followup_create = pending
        self._pending_followup_scope = scope
        self._pending_followup_terminal = None
        self._pending_followup_link = None
        self._followup_revision += 1
        self.run("create-followup", lambda: self.api.request(BASE + "/followups", payload),
                 lambda receipt: self._followup_create_result(pending, receipt, checked=False),
                 on_error=lambda _: self._followup_create_result(pending, None, checked=False),
                 notice="正在保存跟进至本机…")
        self._sync_followup_create_controls()

    def complete_followup(self):
        from tkinter import messagebox
        r = self.require_selection("followups")
        if not r or r.get("state") != "open":
            return
        key = row_id(r)
        scope = self._followup_receipt_scope()
        if scope is None:
            self.status.set("暂未核实本机服务；未提交完成请求。")
            return
        if self._pending_followup_create is not None and self._pending_followup_create[0] == key:
            self.status.set("请先核对跟进保存状态。")
            return
        if key in self._unverified_followups:
            self.status.set(_FOLLOWUP_UNCONFIRMED if self._unverified_followup_scopes.get(key) == scope
                            else "原完成请求属于其他服务，不能用当前记录核对；不会再次提交。")
            self.refresh()
            return
        effect = ("此事项未设置关联提醒。" if r.get("reminder_id") is None and r.get("due_at") is None else
                  "未触发的关联提醒会撤回；如已触发，其未读通知会移出未读列表。")
        # The title and next step can be identical across appointments. Show
        # the exact linked time already verified by the current overview;
        # this is context for the existing confirmation, never another read.
        if r.get("due_at") is not None:
            pair = self._visible_followup_pair(r)
            if pair and pair["reminder"]:
                local, utc = reminder_plan_clock(pair["reminder"]["due_at"])
                effect += f"\n原计划时间（本机）：{local}\nUTC：{utc}"
            else:
                effect += "\n关联提醒时间待核对。"
        title, step = _followup_review_labels(r, self.snapshot.get("followups", ()))
        if "change-followups" in self.active or not messagebox.askyesno(
                "完成跟进", f"完成这条跟进？\n{effect}\n\n事项编号：{key}\n"
                f"{title}\n下一步：{step}",
                parent=self.root, default="no"):
            return
        # A native modal keeps processing events: the overview or selection
        # can change before Yes. Never act on an already superseded review.
        current = self.selected_record("followups")
        if (scope != self._followup_receipt_scope() or not _same_followup(r, current)
                or current.get("state") != "open" or current.get("completed_at") is not None or key in self._unverified_followups
                or (self._pending_followup_create is not None and self._pending_followup_create[0] == key)
                or "change-followups" in self.active):
            self.status.set("跟进已变化，未提交完成操作。请核对当前列表。")
            return

        def resolved(receipt):
            matched = _completed_followup_receipt(r, receipt)
            if scope != self._followup_receipt_scope():
                if not matched:
                    self._unverified_followups[key] = r
                    self._unverified_followup_scopes[key] = scope
                self.status.set("本机跟进服务已变化或暂未核实，原完成结果不能用于当前记录。")
                self.fill_panel("followups")
                self.fill_panel("reminders")
                self.refresh()
                return
            self._followup_revision += 1
            self._alert_revision += 1
            # An acknowledgement for a same-name sibling (or an unbound
            # success flag) cannot settle this operation.
            if not matched:
                self._unverified_followups[key] = r
                self._unverified_followup_scopes[key] = scope
                self.status.set(_FOLLOWUP_UNCONFIRMED)
            else:
                if key in self._confirmed_followup_creates:
                    self._confirmed_followup_creates[key] = receipt
                self.snapshot["followups"] = [
                    receipt if _same_followup(r, row) else row for row in self.snapshot.get("followups", [])]
                rid = r.get("reminder_id")
                if rid:
                    self.snapshot["alerts"] = [row for row in self.snapshot.get("alerts", [])
                                               if (row.get("reminder_id"), row.get("due_at")) != (rid, r["due_at"])]
                self.fill_panel("followups")
                self.fill_panel("alerts")
                self.status.set("跟进已完成。")
            # The completion receipt alone does not say whether its linked
            # reminder was cancelled or fired. Render the exact old scheduled
            # row as awaiting a fresh overview, without inventing a state.
            self.fill_panel("reminders")
            self.panel_detail("followups")
            self.refresh()

        self.run("change-followups", lambda: self.api.request(BASE + "/followups",
                 {"id": key, "complete": True, "epoch": scope[0]}),
                 resolved, on_error=lambda _: resolved(None), notice="正在完成跟进…")
        self.panel_detail("followups")

    def watch_settings(self):
        settings = self.snapshot.get("file_watch") or {}
        if not settings.get("enabled"):
            self.status.set("未启用文件跟进。可在私有 Linux 工作区使用 --enable-file-watch 启动。")
            return None
        return settings

    def prepare_file_watch(self):
        if self.watch_settings() is not None:
            self.mutate("file-watch", {"action": "prepare"})

    def arm_file_watch(self):
        from tkinter import messagebox, simpledialog
        settings = self.watch_settings()
        if settings is None:
            return
        if settings.get("active"):
            self.status.set("当前已在监视 " + settings["active"]["filename"] + "。请先停止，再换文件。")
            return
        filename = simpledialog.askstring(
            "监视一个文件",
            "先把 UTF-8 文本放入工作区的 dot-watch 目录，并设为 0600。\n输入准确的小写文件名（不带路径）：",
            parent=self.root)
        if filename and messagebox.askyesno(
                "确认文件跟进", f"只监视 dot-watch 中的 {filename}？初始版本不会通知。", parent=self.root):
            self.mutate("file-watch", {"action": "arm", "filename": filename, "confirm": True})

    def stop_file_watch(self):
        from tkinter import messagebox
        settings = self.watch_settings()
        if settings is None:
            return
        active = settings.get("active")
        if not active:
            self.status.set("没有启用文件监视。")
            return
        if messagebox.askyesno("停止监视", f"停止监视 {active['filename']}？已收到的通知仍可查看。",
                               parent=self.root):
            self.mutate("file-watch", {"action": "stop", "rule_id": active["rule_id"]})

    def _close_alert_reader(self):
        if self._alert_reader is not None or self._notice_plan_jump is not None:
            self._alert_reader = self._notice_plan_jump = None
            self.panel_detail("alerts")

    def _open_receipt_reader(self, target, *, watch):
        if self._alert_reader is not None:
            self._close_alert_reader()
            return
        frame = self.panels["alerts"][0]
        if self.tabs.select() != str(frame) or "change-alerts" in self.active:
            return
        if "alert-source-reader" in self.active:
            self.status.set("上一条通知仍在核对，请稍后再点查看。")
            return
        token = object()
        self._alert_reader = (token, target, None)
        self.panel_detail("alerts")

        def resolved(text):
            if self._alert_reader is None or self._alert_reader[0] is not token:
                return
            # Consult the live Tk row as well as the last rendered selection.
            # A queued ListboxSelect must not expose a previous row's text.
            if (self.tabs.select() != str(frame) or key(self.selected_record("alerts")) != target
                    or "change-alerts" in self.active):
                self._close_alert_reader()
                return
            self._alert_reader = (token, target, text) if text is not None else None
            self.panel_detail("alerts")
            noun = "变更回执" if watch else "原消息"
            self.status.set(f"仅查看{noun}，通知仍未读。" if text is not None
                            else f"未能核对{noun}，请刷新通知后再试。")

        key = _watch_alert_key if watch else _chat_alert_key
        read = _read_watch_alert_source if watch else _read_chat_alert_source
        self.run("alert-source-reader", lambda: read(self.api, target),
                 resolved, on_error=lambda _: resolved(None))

    def _notice_attachment_target(self):
        row = self.selected_record("alerts")
        box = self.panels["alerts"][2]
        if not row or row.get("state") != "unread" or row.get("outcome") != "complete":
            return None
        source = _alert_source(row, (), ())
        if not source or source[0] != "task":
            return None
        task = source[1]
        index = box.curselection()[0]
        ids = getattr(box, "_row_ids", ())
        revision = self._attachment_selection_revision
        if (row.get("id") != "task:" + task or index >= len(ids) or ids[index] != row["id"]
                or row.get("thread_id", self.chat_id) != self.chat_id
                or self.attachment_history_phase != "ready"
                or (task, "complete") not in self.attachment_history_rows
                or not self._thread_visit_current(self.chat_id, revision)):
            return None
        return self.chat_id, task, revision

    def _sync_notice_attachment(self):
        target = self._notice_attachment_target()
        self._notice_attachment_visit = target
        self._show_attachment_widget(self._notice_attachment_button, bool(target), anchor="w",
                                     after=self.panels["alerts"][2], pady=(6, 0))

    def _open_notice_attachment(self):
        target = self._notice_attachment_visit
        if target is None or self._notice_attachment_target() != target:
            self._sync_notice_attachment()
            return
        _, task, _ = target
        index = self.attachment_history_rows.index((task, "complete"))
        self.tabs.select(self.chat_tab)
        if not self.attachment_history_open:
            self.toggle_attachment_history()
        self.attachment_choice.current(index)
        self.reset_attachment_card()
        self.attachment_choice.focus_set()
        self.open_attachment_card()  # rechecks the scoped registration; never loads Word bytes

    def open_alert_source(self):
        source = _alert_source(self.selected_record("alerts"), self.snapshot.get("followups", []),
                               self.snapshot.get("reminders", []))
        if not source:
            return
        kind, target = source
        if kind in ("chat", "file-watch"):
            self._open_receipt_reader(target, watch=kind == "file-watch")
            return
        if kind == "task":
            self._open_workbench_task(target)
            return
        self._open_notice_plan()

    def _open_notice_plan(self):
        # The currently visible list may be stale after another local client
        # completes a follow-up or dismisses its notice. Verify by reading;
        # never apply a dashboard response over newer locally rendered rows.
        notice = self.selected_record("alerts")
        frame = self.panels["alerts"][0]
        if not notice or self.tabs.select() != str(frame) or "change-alerts" in self.active:
            return
        binding = _notice_plan_binding(self.snapshot, row_id(notice))
        if binding is None:
            self.status.set("无法确认原通知或关联记录，未打开。请刷新通知后再试。")
            return
        if "alert-source-reader" in self.active:
            self.status.set("上一条通知仍在核对，请稍后再点查看。")
            return
        token = object()
        self._notice_plan_jump = (token, binding)
        self.panel_detail("alerts")
        focus = self.root.focus_get()
        track_focus = focus is not None and str(focus).startswith(str(frame) + ".")

        def resolved(snapshot):
            if self._notice_plan_jump is None or self._notice_plan_jump[0] is not token:
                if self.status.get() == "正在核对原通知和关联记录…":
                    self.status.set("已停止本次来源核对，未切换。")
                return
            self._notice_plan_jump = None
            if (self.tabs.select() != str(frame) or "change-alerts" in self.active
                    or (track_focus and self.root.focus_get() != focus)):
                self.panel_detail("alerts")
                if self.status.get() == "正在核对原通知和关联记录…":
                    self.status.set("已停止本次来源核对，未切换。")
                return
            current = self.selected_record("alerts")
            self.panel_detail("alerts")
            if (not current or _notice_plan_binding(self.snapshot, row_id(current)) != binding
                    or _notice_plan_binding(snapshot, row_id(current)) != binding):
                self.status.set("无法确认原通知或关联记录，未打开。请刷新通知后再试。")
                return
            # The row may have moved as a new notice arrived. Resolve the
            # validated binding in the current displayed list, not an old index.
            kind, index = _alert_source(current, self.snapshot["followups"], self.snapshot["reminders"])
            panel = "followups" if kind == "followup" else "reminders"
            destination, _, box, _ = self.panels[panel]
            self.tabs.select(destination)
            box.selection_clear(0, "end")
            box.selection_set(index)
            box.activate(index)
            box.selection_anchor(index)
            box.see(index)
            self.panel_detail(panel)
            box.focus_set()
            self.status.set("已定位原记录。通知仍未读。")

        self.run("alert-source-reader", lambda: self.api.request(BASE),
                 resolved, on_error=lambda _: resolved(None), notice="正在核对原通知和关联记录…")

    def _open_workbench_task(self, task_id):
        url = f"http://127.0.0.1:{self.api.port}/#task={task_id}"
        try:
            opened = webbrowser.open(url, new=2)
        except (OSError, webbrowser.Error):
            opened = False
        if opened:
            self.status.set("已在本地浏览器打开任务。")
            return
        # A launch failure used to strand the only task link in the transient
        # status line. Keep this exact local destination selectable until the
        # owner closes it; do not read the task, retry or copy automatically.
        from tkinter import simpledialog
        self.status.set("未能自动打开任务。可在本机浏览器打开任务链接。")
        opener = self.root.focus_get()

        class TaskAddress(simpledialog.Dialog):
            def body(dialog, frame):
                dialog.hint = self.ttk.Label(frame, text="请复制链接，在这台电脑的浏览器中打开。", wraplength=400)
                dialog.hint.pack(anchor="w", pady=(0, 5))
                entry = self.ttk.Entry(frame, width=42, exportselection=False)
                entry.insert(0, url)
                entry.configure(state="readonly")
                entry.pack(fill="x")
                entry.selection_range(0, "end")
                return entry

            def buttonbox(dialog):
                bar = self.ttk.Frame(dialog, padding=8)
                def copy():
                    try:
                        self.root.clipboard_clear()
                        self.root.clipboard_append(url)
                    except self.tk.TclError:
                        dialog.hint.configure(text="未能复制；可直接选择并复制上面的链接。")
                    else:
                        dialog.hint.configure(text="已复制，可粘贴到这台电脑的浏览器。")
                copy_button = self.ttk.Button(bar, text="复制链接", command=copy)
                close_button = self.ttk.Button(bar, text="关闭", command=dialog.cancel)
                copy_button.pack(side="left")
                close_button.pack(side="right")

                # Do not make the address field a default copy or close action.
                def activate(event):
                    event.widget.invoke()
                    return "break"

                for button in (copy_button, close_button):
                    button.bind("<Return>", activate)
                    button.bind("<KP_Enter>", activate)
                bar.pack(fill="x")
                dialog.bind("<Escape>", dialog.cancel)

        TaskAddress(self.root, title="手动打开本机任务")
        try:
            if opener is not None and opener.winfo_exists() and opener.winfo_viewable():
                opener.focus_set()
        except self.tk.TclError:
            pass  # The main window may have closed along with the dialog.

    def _alert_dismiss_target(self):
        row = self.selected_record("alerts")
        epoch = self.snapshot.get("memory_create_epoch")
        if (not self._intro_snapshot_ok or not _history_identity(epoch) or epoch != self._alert_epoch
                or row is None or row.get("state") != "unread" or not row_id(row)
                or sum(row_id(item) == row_id(row) for item in self.snapshot.get("alerts", [])) != 1):
            return None
        return row_id(row), epoch

    def _sync_alert_dismiss_control(self):
        self._dismiss_alert_button.configure(
            state="normal" if "change-alerts" not in self.active and self._alert_dismiss_target() else "disabled")

    def dismiss_alert(self):
        selection = self._alert_dismiss_target()
        if selection is None or "change-alerts" in self.active:
            return
        target, epoch = selection
        generation = self._alert_epoch_generation
        self._close_alert_reader()

        def resolved(receipt):
            if (generation != self._alert_epoch_generation or epoch != self._alert_epoch
                    or self.snapshot.get("memory_create_epoch") != epoch):
                self.status.set("本机通知服务已变化或暂未核实；原已读结果不能确认当前记录。")
                self.refresh()
                return
            self._alert_revision += 1
            if isinstance(receipt, dict) and receipt.get("ok") is True:
                self.snapshot["alerts"] = [r for r in self.snapshot.get("alerts", []) if row_id(r) != target]
                self.fill_panel("alerts")
                self.status.set("通知已标记为已读。")
            else:
                self.status.set("已读操作未确认，请核对未读列表。")
            self.refresh()

        self.run("change-alerts", lambda: self.api.request(BASE + "/alerts",
                 {"id": target, "dismiss": True, "epoch": epoch}),
                 resolved, on_error=lambda _: resolved(None), notice="正在标记已读…")

    def _sync_draft_create_controls(self):
        button = self._draft_new_button
        pending = self._pending_draft_create is not None
        busy = "create-draft" in self.active
        button.configure(text="查看并核对草稿…" if pending else "新建草稿",
                         state="disabled" if busy else "normal")
        notice = self._draft_create_notice
        if pending:
            other_service = self._pending_draft_scope != self._followup_receipt_scope()
            notice.configure(text=("原草稿属于其他或暂未核实的服务。原文仍保留；当前服务不能确认它，不会重发。"
                if other_service else ("正在核对这一次保存；请勿重复提交。" if busy else
                "当前服务未找到原编号。原文仍保留；未重复提交，也不能证明原请求一定不会保存。"
                if self._pending_draft_absent else
                "草稿保存尚未确认。原文仍在本次窗口中；查看并核对只读取原记录，不会重发。")))
            if not notice.winfo_manager():
                notice.pack(before=self.panels["drafts"][2], anchor="w", fill="x", pady=(0, 5))
        else:
            notice.pack_forget()

    @staticmethod
    def _matches_draft_create(pending, row):
        if (not isinstance(row, dict) or set(row) != {"id", "text", "state", "created_at"}
                or row["id"] != pending[0] or row["text"] != pending[1]
                or row["state"] not in ("pending", "approved", "rejected")):
            return False
        stamp = row["created_at"]
        try:
            return (isinstance(stamp, str) and stamp.endswith("+00:00")
                    and datetime.fromisoformat(stamp).isoformat(timespec="microseconds") == stamp)
        except ValueError:
            return False

    def _draft_create_result(self, pending, receipt, *, checked):
        if self._pending_draft_create is not pending:
            return
        scope = self._followup_receipt_scope()
        if scope is None or scope != self._pending_draft_scope:
            self.status.set("本机草稿服务已变化或暂未核实；当前记录不能确认原保存请求。")
            self.refresh()
            return
        self._draft_create_revision += 1
        self._pending_draft_absent = (checked and type(receipt) is dict and receipt ==
            {"kind": "drafts", "id": pending[0], "epoch": scope[0], "status": "missing"})
        if self._matches_draft_create(pending, receipt):
            self._pending_draft_create = None
            self._pending_draft_scope = None
            self._confirmed_draft_creates[pending[0]] = receipt
            rows = self.snapshot.get("drafts", [])
            if any(row_id(row) == pending[0] for row in rows):
                rows = [receipt if row_id(row) == pending[0] else row for row in rows]
            else:
                rows = [receipt, *rows]
            self.snapshot["drafts"] = rows
            self.fill_panel("drafts")
            state = self.labels[receipt["state"]]
            self.status.set(("已核对：原草稿已经保存" if checked else "草稿已保存")
                            + f"（{state}）。本次未提交批准或拒绝。")
        elif self._pending_draft_absent:
            self.status.set("当前服务未找到原编号。原文仍保留；本次没有重发或提交批准。")
        else:
            self.status.set("尚不能确认草稿是否已保存；原文已保留。请核对原记录，不要重复新建。")
        self._sync_draft_create_controls()
        self.refresh()

    def _review_pending_draft(self, pending):
        from tkinter import simpledialog, messagebox
        from tkinter.scrolledtext import ScrolledText

        class PendingReview(simpledialog.Dialog):
            def body(dialog, frame):
                self.ttk.Label(frame, text="这份原文仅保留在当前窗口。核对只读取原编号，不会创建或批准草稿。",
                               wraplength=440, justify="left").pack(anchor="w")
                self.ttk.Label(frame, text="请求编号：" + pending[0]).pack(anchor="w", pady=5)
                box = ScrolledText(frame, width=54, height=7, wrap="word", padx=6, pady=6)
                box.pack(fill="both", expand=True)
                box.insert("1.0", pending[1])
                box.configure(state="disabled")
                return box

            def buttonbox(dialog):
                bar = self.ttk.Frame(dialog, padding=8)
                def choose(choice):
                    if choice == "forget" and not messagebox.askyesno(
                            "停止本次核对？", "将清除当前窗口保留的原文与编号，不会删除本机草稿。"
                            "这不代表原请求未保存；请先复制所需原文并核对列表。", parent=dialog):
                        return
                    dialog.result = choice
                    dialog.cancel()
                self.ttk.Button(bar, text="仅核对保存状态", command=lambda: choose("check")).pack(side="left")
                self.ttk.Button(bar, text="停止本次核对…", command=lambda: choose("forget")).pack(side="left", padx=6)
                self.ttk.Button(bar, text="关闭", command=dialog.cancel).pack(side="right")
                bar.pack(fill="x")
                dialog.bind("<Escape>", dialog.cancel)

        return PendingReview(self.root, title="未确认的草稿").result

    def add_draft(self):
        if "create-draft" in self.active:
            return
        pending = self._pending_draft_create
        if pending is not None:
            choice = self._review_pending_draft(pending)
            if self._pending_draft_create is not pending or "create-draft" in self.active:
                return
            if choice == "check":
                scope = self._pending_draft_scope
                if scope is None or scope != self._followup_receipt_scope():
                    self.status.set("本机草稿服务已变化，不能用当前服务核对原保存请求。")
                    return
                path = BASE + "/drafts/" + pending[0] + "/epoch/" + scope[0]
                self.run("create-draft", lambda: self.api.request(path),
                         lambda receipt: self._draft_create_result(pending, receipt, checked=True),
                         on_error=lambda _: self._draft_create_result(pending, None, checked=True),
                         notice="正在读取原草稿，以核对保存状态…")
            elif choice == "forget":
                self._pending_draft_create = None
                self._pending_draft_scope = None
                self._pending_draft_absent = False
                self._draft_create_revision += 1
                self._sync_draft_create_controls()
                self.status.set("已停止核对；没有删除或重新提交草稿。")
                self.refresh()
            return
        scope = self._followup_receipt_scope()
        if scope is None:
            self.status.set("暂未核实本机服务；请刷新后创建草稿。")
            return
        value = self._prompt_bounded_body("新建待确认草稿", "草稿内容：", "", label="草稿正文", limit=8000)
        if not value or self._pending_draft_create is not None or "create-draft" in self.active:
            return
        if len(value) > 8000 or "\0" in value:
            self.status.set("草稿须为 1 至 8000 字，且不能包含空字符。未保存。")
            return
        pending = (uuid4().hex, value)
        self._pending_draft_create = pending
        self._pending_draft_scope = scope
        self._pending_draft_absent = False
        self._draft_create_revision += 1
        if scope != self._followup_receipt_scope():
            self._sync_draft_create_controls()
            self.status.set("本机服务已变化，原文已保留但未提交。")
            return
        self.run("create-draft", lambda: self.api.request(BASE + "/drafts",
                 {"text": value, "request_id": pending[0], "epoch": scope[0]}),
                 lambda receipt: self._draft_create_result(pending, receipt, checked=False),
                 on_error=lambda _: self._draft_create_result(pending, None, checked=False),
                 notice="正在保存一份待确认草稿…")

    def _draft_action_allowed(self, row):
        if row is None:
            return False
        pending = self._pending_draft_create
        scope = self._followup_receipt_scope()
        if (pending is not None and row_id(row) == pending[0]
                and (scope is None or scope == self._pending_draft_scope)):
            self.status.set("这条草稿保存尚未核实，请先核对原记录。")
            return False
        if scope is None:
            self.status.set("暂未核实本机草稿服务，请刷新后重新选择。")
            return False
        if self._unverified_draft_decision(row) is not None:
            self.status.set("草稿决定尚未核对，请先只读核对原编号。")
            return False
        return True

    def _sync_preview_create_controls(self):
        pending = self._pending_preview_create is not None
        busy = "preview-write" in self.active
        self._preview_create_button.configure(text="查看并核对写入预览…" if pending else "生成写入预览",
                                              state="disabled" if busy else "normal")
        notice = self._preview_create_notice
        if pending:
            other_service = self._pending_preview_scope != self._followup_receipt_scope()
            notice.configure(text=("原预览属于其他或暂未核实的服务。原文仍保留；当前服务不能确认它，不会重发。"
                if other_service else ("正在核对原预览；未提交批准或写入。" if busy else
                "当前服务未找到原编号。原文仍保留；未重复生成，也不能证明原请求一定不会保存。"
                if self._pending_preview_absent else
                "预览创建尚未确认。原文仍在当前窗口；核对只读取原记录，不会重新生成。")))
            if not notice.winfo_manager():
                notice.pack(before=self.panels["drafts"][2], anchor="w", fill="x", pady=(0, 5))
        else:
            notice.pack_forget()

    def _preview_create_unconfirmed(self, ident):
        pending = self._pending_preview_create
        scope = self._followup_receipt_scope()
        return (pending is not None and ident == pending[0]
                and (scope is None or scope == self._pending_preview_scope))

    @staticmethod
    def _matches_preview_create(pending, row):
        if (type(row) is not dict or set(row) != {"id", "title", "text", "destination", "binding", "state",
                "created_at", "decided_at", "written_at", "kind", "content_sha256"}
                or tuple(row[k] for k in ("id", "title", "text")) != pending
                or row["kind"] != _MARKDOWN_KIND or type(row["destination"]) is not str):
            return False
        try:
            path = Path(row["destination"])
            # The local API owns the actual private root and validates it on
            # exact receipt reads. The client never opens it; it verifies the
            # absolute generated destination and its complete content binding.
            return (path.is_absolute() and str(path) == row["destination"] and ".." not in path.parts
                    and path.name == pending[0] + ".md" and path.parent.name.endswith(".artifacts")
                    and len(path.parent.name) > len(".artifacts")
                    and all(c.isprintable() for c in row["destination"])
                    and _markdown_text(row["title"], row["text"]) == pending[1:]
                    and _markdown_receipt_state(row)
                    and sha256(row["text"].encode("utf-8")).hexdigest() == row["content_sha256"]
                    and _markdown_binding(row) == row["binding"])
        except (TypeError, ValueError, OSError):
            return False

    @classmethod
    def _preview_progresses(cls, receipt, candidate):
        if (not cls._matches_preview_create(tuple(receipt[k] for k in ("id", "title", "text")), candidate)
                or any(candidate[k] != receipt[k] for k in ("destination", "binding", "created_at"))):
            return False
        if receipt["state"] == "pending":
            return True
        if receipt["state"] == "approved":
            return candidate["state"] in ("approved", "written") and candidate["decided_at"] == receipt["decided_at"]
        return candidate == receipt

    def _reconcile_preview_creates(self, observed, rows, *, scope):
        # Use the actual overview, not a row retained by the existing uncertain
        # decision checker, as evidence of a current matching creation receipt.
        for ident, receipt in (tuple(self._confirmed_preview_creates.items()) if scope is not None else ()):
            hits = [row for row in observed if row_id(row) == ident]
            if len(hits) == 1 and self._preview_progresses(receipt, hits[0]):
                del self._confirmed_preview_creates[ident]
            elif ident not in self._unverified_writes:
                rows = [receipt, *(row for row in rows if row_id(row) != ident)]
        if (self._pending_preview_create is not None and scope is not None
                and scope == self._pending_preview_scope):
            ident = self._pending_preview_create[0]
            rows = [row for row in rows if row_id(row) != ident]
        return rows

    def _preview_create_result(self, pending, receipt, *, source=None, checked=False):
        if self._pending_preview_create is not pending:
            return
        scope = self._followup_receipt_scope()
        if scope is None or scope != self._pending_preview_scope:
            self.status.set("本机预览服务已变化或暂未核实；当前记录不能确认原保存请求。")
            self.refresh()
            return
        self._write_revision += 1
        self._pending_preview_absent = (checked and type(receipt) is dict and receipt ==
            {"kind": "actions", "id": pending[0], "epoch": scope[0], "status": "missing"})
        if self._matches_preview_create(pending, receipt):
            self._pending_preview_create = None
            self._pending_preview_scope = None
            self._confirmed_preview_creates[pending[0]] = receipt
            rows = self.snapshot.get("actions", [])
            if any(row_id(row) == pending[0] for row in rows):
                rows = [receipt if row_id(row) == pending[0] else row for row in rows]
            else:
                rows = [receipt, *rows]
            self.snapshot["actions"] = rows
            frame, _, box, _ = self.panels["actions"]
            # Preserve the user's unrelated active tab and action selection.
            # Keep the old convenient jump only for a direct successful create
            # while the original draft is still selected and no modal is open.
            navigate = (source is not None and self.tabs.select() == str(self.panels["drafts"][0])
                        and self.selected_record("drafts") == source and self.root.grab_current() is None
                        and self._sending_write is None)
            if navigate:
                box._focus_id = pending[0]
            self.fill_panel("actions")
            if navigate:
                self.tabs.select(frame)
            state = receipt["state"]
            self.status.set("已核对原预览：" + self._write_label(receipt) + "。本次未提交决定或写入。"
                            if state != "pending" or source is None else "仅生成了预览，未写入文件。")
        elif self._pending_preview_absent:
            self.status.set("当前服务未找到原编号。原文仍保留；本次没有重发、批准或写入。")
        else:
            self.status.set("尚不能确认预览是否已生成；原文已保留。请核对原记录，不要重复生成。")
        self._sync_preview_create_controls()
        self.refresh()

    def _review_pending_preview(self, pending):
        from tkinter import simpledialog, messagebox
        from tkinter.scrolledtext import ScrolledText

        class PendingReview(simpledialog.Dialog):
            def body(dialog, frame):
                self.ttk.Label(frame, text="原始标题与正文只保留在当前窗口；核对只读取原编号，不会重新生成或批准写入。",
                               wraplength=440, justify="left").pack(anchor="w")
                self.ttk.Label(frame, text="请求编号：" + pending[0]).pack(anchor="w", pady=5)
                self.ttk.Label(frame, text="标题：" + pending[1], wraplength=440, justify="left").pack(anchor="w")
                box = ScrolledText(frame, width=54, height=7, wrap="word", padx=6, pady=6)
                box.pack(fill="both", expand=True)
                box.insert("1.0", pending[2])
                box.configure(state="disabled")
                return box

            def buttonbox(dialog):
                bar = self.ttk.Frame(dialog, padding=8)
                def choose(choice):
                    if choice == "forget" and not messagebox.askyesno(
                            "停止本次核对？", "将清除当前窗口保留的标题、正文与编号，不会删除本机预览。"
                            "这不代表原请求未保存；请先复制所需原文并核对记录。", parent=dialog):
                        return
                    dialog.result = choice
                    dialog.cancel()
                self.ttk.Button(bar, text="仅核对预览状态", command=lambda: choose("check")).pack(side="left")
                self.ttk.Button(bar, text="停止本次核对…", command=lambda: choose("forget")).pack(side="left", padx=6)
                self.ttk.Button(bar, text="关闭", command=dialog.cancel).pack(side="right")
                bar.pack(fill="x")
                dialog.bind("<Escape>", dialog.cancel)

        return PendingReview(self.root, title="未确认的写入预览").result

    def prompt_preview_title(self):
        from tkinter import simpledialog, ttk

        class PreviewTitle(simpledialog.Dialog):
            def body(dialog, frame):
                ttk.Label(frame, text="给这份交付物起个标题（不会作为路径）：").pack(anchor="w")
                dialog.entry = ttk.Entry(frame, width=42)
                dialog.entry.pack(fill="x", pady=6)
                dialog.feedback = ttk.Label(frame, text="请输入 1 至 120 个字符的单行标题。",
                                            wraplength=350, justify="left")
                dialog.feedback.pack(anchor="w", fill="x")
                return dialog.entry

            def buttonbox(dialog):
                bar = ttk.Frame(dialog, padding=(8, 4))
                save = ttk.Button(bar, text="生成待确认预览", command=dialog.ok, default="active")
                cancel = ttk.Button(bar, text="取消", command=dialog.cancel)
                save.pack(side="left", padx=4)
                cancel.pack(side="left", padx=4)
                bar.pack()
                # Return belongs to the focused control, including Cancel.
                def activate(event):
                    if event.widget is dialog.entry:
                        dialog.ok()
                    else:
                        event.widget.invoke()
                    return "break"
                for widget in (dialog.entry, save, cancel):
                    widget.bind("<Return>", activate)
                    widget.bind("<KP_Enter>", activate)
                dialog.bind("<Escape>", dialog.cancel)

            def validate(dialog):
                raw = dialog.entry.get()
                try:
                    dialog.result = markdown_title(raw)
                except ValueError as exc:
                    dialog.feedback.configure(text=f"{exc}。当前 {len(raw)} 个字符，可在此修改；未生成预览。")
                    return False
                return True

            def destroy(dialog):
                super().destroy()
                dialog.entry = dialog.feedback = None

        return PreviewTitle(self.root, "本机文件写入").result

    def preview_write(self):
        if "preview-write" in self.active:
            return
        pending = self._pending_preview_create
        if pending is not None:
            choice = self._review_pending_preview(pending)
            if self._pending_preview_create is not pending or "preview-write" in self.active:
                return
            if choice == "check":
                scope = self._pending_preview_scope
                if scope is None or scope != self._followup_receipt_scope():
                    self.status.set("本机预览服务已变化，不能用当前服务核对原保存请求。")
                    return
                path = BASE + "/actions/" + pending[0] + "/epoch/" + scope[0]
                self.run("preview-write", lambda: self.api.request(path),
                         lambda receipt: self._preview_create_result(pending, receipt, checked=True),
                         on_error=lambda _: self._preview_create_result(pending, None, checked=True),
                         notice="正在读取原预览，以核对状态…")
            elif choice == "forget":
                self._pending_preview_create = None
                self._pending_preview_scope = None
                self._pending_preview_absent = False
                self._write_revision += 1
                self._sync_preview_create_controls()
                self.status.set("已停止核对；没有删除、重新生成或批准预览。")
                self.refresh()
            return
        r = self.require_selection("drafts")
        scope = self._followup_receipt_scope()
        if scope is None or not self._draft_action_allowed(r):
            return
        title = self.prompt_preview_title()
        if (not title or self._pending_preview_create is not None or "preview-write" in self.active):
            return
        current_scope = self._followup_receipt_scope()
        if scope == current_scope and (not self._draft_action_allowed(r) or self.selected_record("drafts") != r):
            self.status.set("原草稿已变更，未生成预览。请重新核对。")
            return
        try:
            title, body = _markdown_text(title, r["text"])
        except (TypeError, ValueError) as exc:
            self.status.set(str(exc) or "标题或正文无效，未生成预览。")
            return
        pending = (uuid4().hex, title, body)
        self._pending_preview_create = pending
        self._pending_preview_scope = scope
        self._pending_preview_absent = False
        self._write_revision += 1
        if scope != current_scope:
            self._sync_preview_create_controls()
            self.status.set("本机服务已变化，原始标题与正文已保留但未提交。")
            return
        self.run("preview-write", lambda: self.api.request(BASE + "/actions",
                    {"title": title, "text": body, "request_id": pending[0], "epoch": scope[0]}),
                 lambda receipt: self._preview_create_result(pending, receipt, source=r),
                 on_error=lambda _: self._preview_create_result(pending, None, source=r),
                 notice="正在生成待确认的本机写入预览…")

    def _write_label(self, row):
        state = {"pending": "待核对", "approved": "已批准，等待写入回执",
                 "written": "已写入", "rejected": "已拒绝"}.get(row["state"], "未知")
        scope = self._followup_receipt_scope()
        if row["id"] == self._sending_write:
            return ("正在提交决定…" if scope is None or scope == self._sending_write_scope
                    else state + " · 原服务决定回执待核对")
        if row["id"] in self._unverified_writes:
            return ("回执待核对" if scope is None or self._unverified_write_scopes.get(row["id"]) == scope
                    else state + " · 原服务决定回执待核对")
        return state

    @classmethod
    def _matches_write(cls, preview, record):
        if not isinstance(record, dict):
            return False
        state = record.get("state")
        if cls._action_preview_key({**record, "state": preview["state"]}) != cls._action_preview_key(preview):
            return False
        if preview["state"] == "approved":
            if state not in ("approved", "written") or record.get("decided_at") != preview.get("decided_at"):
                return False
        decided, written = record.get("decided_at"), record.get("written_at")
        if state == "pending":
            return decided is None and written is None
        try:
            if datetime.fromisoformat(decided).tzinfo is None:
                return False
            if state == "written":
                return datetime.fromisoformat(written).tzinfo is not None
            return state in ("approved", "rejected") and written is None
        except (TypeError, ValueError):
            return False

    def _check_writes(self, rows, *, scope):
        # Reconcile only the original service and immutable preview. A
        # restored DB may contain an identical ID, binding and destination.
        # Its current rows remain visible but cannot settle an old decision.
        if scope is None:
            return list(self.snapshot.get("actions", []))
        rows = list(rows)
        for key, preview in list(self._unverified_writes.items()):
            if self._unverified_write_scopes.get(key) != scope:
                continue
            matching = [r for r in rows if r.get("id") == key]
            if len(matching) == 1 and self._matches_write(preview, matching[0]):
                del self._unverified_writes[key]
                self._unverified_write_scopes.pop(key, None)
                self.status.set("已核对本机记录：" + self._write_label(matching[0]) + "。")
            else:
                rows = [preview] + [r for r in rows if r.get("id") != key]
        return rows

    def decide_write(self, approve):
        from tkinter import messagebox
        r = self.require_selection("actions")
        scope = self._followup_receipt_scope()
        if (scope is None or not self._intro_snapshot_ok or not r or self._sending_write or self._preview_create_unconfirmed(r["id"])
                or r["id"] in self._unverified_writes
                or r["state"] not in (("pending", "approved") if approve else ("pending",))):
            return
        frame, _, box, _ = self.panels["actions"]
        shown = self._action_preview_key(r)
        revision = getattr(box, "_action_preview_revision", 0)

        def still_current():
            return (self.tabs.select() == str(frame)
                    and self._intro_snapshot_ok and scope == self._followup_receipt_scope()
                    and not self._sending_write and not self._preview_create_unconfirmed(r["id"])
                    and r["id"] not in self._unverified_writes
                    and getattr(box, "_action_preview_revision", 0) == revision
                    and getattr(box, "_action_preview", None) == shown
                    and self._action_preview_key(self.selected_record("actions")) == shown)

        changed = "文件预览已变更，未提交决定。请重新核对正文和路径。"
        if not still_current():
            self.status.set(changed)
            return
        prompt = ("批准将预览的完整正文写入下列位置？" if approve else "拒绝这项写入？")
        if not messagebox.askyesno("本机文件操作", f"{prompt}\n\n{r['title']}\n{r['destination']}",
                                   parent=self.root):
            return
        # The native message box dispatches Tk events while open. A late
        # preview response can replace the full body displayed behind it.
        if not still_current():
            self.status.set(changed)
            return

        def resolved(receipt):
            self._sending_write = None
            self._sending_write_scope = None
            matched = self._matches_write(r, receipt) and receipt["state"] == ("written" if approve else "rejected")
            if scope != self._followup_receipt_scope():
                if not matched:
                    self._unverified_writes[r["id"]] = r
                    self._unverified_write_scopes[r["id"]] = scope
                self.status.set("本机文件操作服务已变化，原决定结果不能确认当前记录。")
                self.fill_panel("actions")
                self.refresh()
                return
            self._write_revision += 1
            if matched:
                self._confirmed_preview_creates.pop(r["id"], None)
                self.snapshot["actions"] = [receipt if row["id"] == r["id"] else row
                                            for row in self.snapshot["actions"]]
                self.status.set("已收到文件写入回执。" if approve else "已拒绝，未写入。")
            else:
                self._unverified_writes[r["id"]] = r
                self._unverified_write_scopes[r["id"]] = scope
                self.status.set("还不能确认结果，请核对本机记录，不要重复提交。")
            self.fill_panel("actions")
            self.refresh()

        payload = {"id": shown[0], "binding": shown[1], "approve": approve, "epoch": scope[0]}
        if self.run("change-actions", lambda: self.api.request(BASE + "/actions", payload),
                    resolved, on_error=lambda _: resolved(None), notice="正在提交文件操作决定…"):
            self._sending_write = r["id"]
            self._sending_write_scope = scope
            self.fill_panel("actions")

    @staticmethod
    def _draft_review_key(row):
        return tuple(row.get(k) for k in ("id", "text", "created_at", "state")) if row else None

    @classmethod
    def _same_draft(cls, original, row):
        ident = original.get("id")
        return (type(ident) is str and _TASK_ID.fullmatch(ident) is not None
                and cls._matches_draft_create((ident, original["text"]), row)
                and row["created_at"] == original["created_at"])

    def _unverified_draft_decision(self, row):
        scope = self._followup_receipt_scope()
        return self._unverified_draft_decisions.get((scope, row_id(row))) if row and scope is not None else None

    def _sync_draft_decision_controls(self, row):
        waiting = self._pending_draft_create
        scope = self._followup_receipt_scope()
        if scope is not None and scope != self._pending_draft_scope:
            waiting = None
        unknown = self._unverified_draft_decision(row) is not None
        idle = scope is not None and "change-drafts" not in self.active
        allowed = (row and row.get("state") == "pending" and idle and not unknown
                   and not (waiting and row["id"] == waiting[0]))
        approve, reject = self._draft_decision_buttons
        approve.configure(text="核对决定" if unknown else "批准所选",
                          state="normal" if allowed or unknown and idle else "disabled")
        reject.configure(state="normal" if allowed else "disabled")

    def _draft_decision_result(self, original, desired, receipt, *, checked, scope):
        """Do not reopen a decided row from a captured overview or lost reply."""
        ident = original["id"]
        decision_key = (scope, ident)
        if scope != self._followup_receipt_scope():
            # Retain the original reviewed row without pinning it into a new
            # workspace or granting permission to re-submit its decision.
            self._unverified_draft_decisions[decision_key] = original
            self.fill_panel("drafts")
            if self.tabs.select() == str(self.panels["drafts"][0]):
                self.status.set("本机草稿服务已变化，原决定不能确认当前记录。请重新选择。")
            self.refresh()
            return
        self._draft_create_revision += 1
        rows = self.snapshot.get("drafts", [])
        current = [row for row in rows if row_id(row) == ident]
        matched = self._same_draft(original, receipt) and (checked or receipt["state"] == desired)
        # Draft decisions cannot be reversed. Even an apparently exact
        # pending or opposite terminal response cannot override a newer one.
        if matched and any(self._same_draft(original, row) and row["state"] != "pending"
                           and row["state"] != receipt["state"] for row in current):
            matched = False
        if matched:
            self._unverified_draft_decisions.pop(decision_key, None)
            self._confirmed_draft_creates[ident] = receipt
            self.snapshot["drafts"] = ([receipt if row_id(row) == ident else row for row in rows]
                                       if len(current) == 1 else
                                       [receipt, *(row for row in rows if row_id(row) != ident)])
            notice = ("已核对：这条草稿" if checked else "已收到决定回执：这条草稿") + self.labels[receipt["state"]] + "。"
        else:
            self._unverified_draft_decisions[decision_key] = original
            if len(current) != 1 or not self._same_draft(original, current[0]):
                self.snapshot["drafts"] = [original, *(row for row in rows if row_id(row) != ident)]
            notice = "草稿决定尚未确认。请核对原记录，不要重复提交。"
        self.fill_panel("drafts")
        if (self.tabs.select() == str(self.panels["drafts"][0])
                and row_id(self.selected_record("drafts")) == ident):
            self.status.set(notice)
        self.refresh()

    def approve(self, approved):
        from tkinter import messagebox
        r = self.require_selection("drafts")
        scope = self._followup_receipt_scope()
        original = self._unverified_draft_decision(r)
        if original is not None:
            if (approved and "change-drafts" not in self.active
                    and self.tabs.select() == str(self.panels["drafts"][0])):
                self.run("change-drafts", lambda: self.api.request(BASE + "/drafts/" + original["id"] + "/epoch/" + scope[0]),
                         lambda receipt: self._draft_decision_result(original, None, receipt, checked=True, scope=scope),
                         on_error=lambda _: self._draft_decision_result(original, None, None, checked=True, scope=scope),
                         notice="正在核对草稿原决定…")
            return
        if (not self._draft_action_allowed(r) or r.get("state") != "pending"
                or not self._same_draft(r, r) or "change-drafts" in self.active):
            return
        frame, _, box, _ = self.panels["drafts"]
        reviewed = self._draft_review_key(r)
        revision = getattr(box, "_draft_review_revision", 0)

        def current():
            return (scope is not None and scope == self._followup_receipt_scope()
                    and self.tabs.select() == str(frame) and "change-drafts" not in self.active
                    and getattr(box, "_draft_review_revision", 0) == revision
                    and getattr(box, "_draft_review", None) == reviewed
                    and self._draft_review_key(self.selected_record("drafts")) == reviewed
                    and self._draft_action_allowed(r))

        changed = "草稿预览已变更，未提交决定。请重新核对全文。"
        if not current():
            self.status.set(changed)
            return
        if not messagebox.askyesno("确认操作", ("批准" if approved else "拒绝") +
                                    f"这条草稿？\n\n{brief(row_text(r), 140)}", parent=self.root):
            return
        if not current():
            self.status.set(changed)
            return
        desired = "approved" if approved else "rejected"
        self.run("change-drafts", lambda: self.api.request(BASE + "/drafts",
                         {"id": row_id(r), "approve": approved, "epoch": scope[0]}),
                 lambda receipt: self._draft_decision_result(r, desired, receipt, checked=False, scope=scope),
                 on_error=lambda _: self._draft_decision_result(r, desired, None, checked=False, scope=scope),
                 notice="正在提交草稿决定…")

    def open_files(self):
        try:
            path = Path(__file__).resolve().with_name("desktop.py")
            subprocess.Popen([sys.executable, str(path), "--port", str(self.api.port)], cwd=path.parent)
            self.status.set("已启动独立的本地多文件工作台。")
        except OSError:
            self.status.set("无法启动文件工作台，请在项目目录运行 python desktop.py。")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Dottttt 本地个人助手桌面客户端")
    parser.add_argument("--port", type=int, default=8765, help="本机服务端口（默认 8765）")
    args = parser.parse_args(argv)
    try:
        api = AssistantAPI(args.port)
    except ValueError as exc:
        parser.error(str(exc))
    try:
        import tkinter as tk
    except ImportError:
        parser.exit(2, "此 Python 未安装 Tk，请使用带 Tcl/Tk 的 Python 或本地 Web 客户端。\n")
    try:
        root = tk.Tk()
    except tk.TclError:
        parser.exit(2, f"无法打开图形窗口；请在桌面运行，或浏览 http://127.0.0.1:{api.port}/ 。\n")
    AssistantWindow(root, api)
    root.mainloop()


if __name__ == "__main__":
    main()

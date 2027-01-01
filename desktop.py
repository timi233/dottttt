"""Native local client for Dottttt. Run the service, then: python desktop.py"""
import argparse
import base64
import hashlib
import http.client
import json
import os
import tempfile
import queue
import re
import threading
import unicodedata
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

from literal_fields import FIELD_LABEL, _unsafe
from openqa_publication import (ATTACHMENT_WITHHELD_LABEL, ATTACHMENT_WITHHELD_MODE,
                                ATTACHMENT_WITHHELD_TEXT)
from result_export import OFFLINE_ATTACHMENT_LABEL, SOURCE_RECORD_NOTE, SOURCE_RECORD_TITLE

EVIDENCE_EXAMPLE = "每份附件的负责人是谁？"
DATE_EXAMPLE = "按日期排序"
VERSION_EXAMPLE = "按版本号排序"
VERSION_CHANGE_EXAMPLE = "按版本比较这些附件的「负责人」"
WORD_EXAMPLE = "逐份查 Word 原文字段：负责人"
SHEET_EXAMPLE = "在工作表「项目」中筛选 B 列等于「通过」，列出 A 列"
LIMIT = 256 * 1024
EXTENSIONS = (".txt", ".md", ".csv", ".tsv", ".json", ".log")
STATES = {"collecting": "收件中", "queued": "已排队", "running": "处理中",
          "complete": "已完成", "failed": "失败"}


def incomplete_field_listing_label(result):
    """Presentation only, after the existing checked local result read."""
    if type(result) is not dict or result.get("mode") != "literal-fields" or type(result.get("text")) is not str:
        return ""
    head = result["text"].partition("\n")[0]
    # The numeric worker also completes when it publishes only a reason
    # for withholding the entire batch. Match its generated frame, never
    # a phrase inside a source value, filename or an ordinary answer.
    numeric = {
        "未合计：整批原件不满足条件，不显示部分值或小计。": "未能合计",
        "未比较数值：整批原件不满足条件，不显示部分值或排名。": "未能排名",
    }.get(head)
    if numeric:
        files = result.get("files")
        lines = result["text"].split("\n")
        if (type(files) is list and 2 <= len(files) <= 8 and len(lines) >= 3
                and all(type(f) is dict and type(f.get("filename")) is str for f in files)
                and lines[-1] == "未调用模型。" and all(lines[1:-1])):
            suffixes = {Path(f["filename"]).suffix.lower() for f in files}
            if len(suffixes) >= 2 and suffixes <= {".txt", ".docx", ".xlsx"}:
                return numeric
        return ""
    if re.fullmatch(r"[2-8] 份附件 · 部分核对（未完成全部字段请求） · 完整字段 [1-7]/[2-8]。", head):
        return "部分核对"
    if re.match(r"(?:[2-8] 份附件 · 未完成任何字段 · |未完成字段请求 · )完整字段 0/[1-8]。", head):
        return "未完成字段核对"
    # A mixed comparison (as opposed to a raw-value listing) reports a
    # disposition per field. Only inspect the generated disposition line:
    # the same words may legitimately appear in an original value.
    match = re.fullmatch(r"([2-8]) 份原件 · ([2-8]) 个原文字段逐份对照 · 未调用模型", head)
    if not match:
        return ""
    count, total = map(int, match.groups())
    files = result.get("files")
    sections = result["text"].split("\n\n")
    if type(files) is not list or len(files) != count or len(sections) != total + 1 or sections[0] != head:
        return ""
    missing, fields = 0, set()
    for index, section in enumerate(sections[1:], 1):
        lines = section.split("\n", 2)
        label = re.fullmatch(rf"字段 {index} · 「([\w][\w ./\-]{{0,63}})」", lines[0])
        if len(lines) != 3 or not label or label[1] in fields:
            return ""
        field = label[1]
        fields.add(field)
        if lines[1] == "证据不全，无法判定一致或冲突，不显示该字段的部分值。":
            missing += 1
        elif lines[1] != f"字段「{field}」记录的值不同，未选择其中任何一份作为答案。":
            agree = re.escape(f"已逐份核对字段「{field}」：{count} 份原件均记录为 ")
            if not re.fullmatch(agree + r'"(?:[^"\\]|\\.)*"。', lines[1]):
                return ""
    return "未完成字段核对" if missing == total else "部分核对" if missing else ""


def _task_display_state(task):
    state = task.get("state", "未知")
    # The worker finished receiving the batch; this does not mean it answered the question.
    if withheld_sources(task):
        return "未给出结论"
    partial = incomplete_field_listing_label(task.get("result")) if state == "complete" else ""
    return partial or STATES.get(state, state)


def _collecting_cue(task):
    # Show attachment receipts, not processing progress. Manual batches
    # have no target; never imply a count for a text-only task.
    ready, expected = task.get("ready"), task.get("expected")
    if task.get("state") != "collecting" or type(ready) is not int or ready < 0:
        return ""
    if expected is None:
        return f"已收{ready}份"
    if type(expected) is int and expected > 0 and ready <= expected:
        return f"{ready}/{expected}"
    return ""


class ClientError(Exception):
    pass


@dataclass(frozen=True, repr=False)
class _WordTableCitation:
    slot: int
    filename: str
    digest: str
    table: int
    row: int
    field: str
    value: str

    @property
    def location(self):
        return f"正文第 {self.table} 张表，第 {self.row} 行（字段第 1 列 / 值第 2 列）"

    @property
    def source_text(self):
        return f"{self.location}\n字段：{self.field}\n值：{self.value}"


def _positive_mixed_rank_report(answer, head, intent):
    """Check the exact heading and footer of a completed mixed ranking."""
    from attachment_numeric_comparison import _DURATION_RULE
    noun = "时长" if intent.duration else "数值"
    footer = (_DURATION_RULE if intent.duration else
              "仅比较原文数字及相同单位记号，不确认实际币种、报价口径或税费，不判断哪份有效或更值得选。未调用模型。")
    return (head.startswith(f"「{intent.field}」{intent.edge_label()}原文{noun}")
            and answer.endswith(footer))


def _word_table_citations(answer, manifest, instruction):
    """Discover only exact positive mixed-field lines; not an authorization."""
    from literal_fields import natural_field_intent
    suffixes = {Path(row["filename"]).suffix.lower() for row in manifest}
    if not (2 <= len(manifest) <= 8 and ".docx" in suffixes and len(suffixes) > 1
            and suffixes <= {".txt", ".docx", ".xlsx"} and type(instruction) is str):
        return ()
    from attachment_numeric_comparison import CountTotal, NumericComparison
    head, *lines = answer.split("\n")
    numeric = False
    try:
        if answer.endswith("仅比较所选原件中这个完整字段的字面值，不判断实际情况。未调用模型。"):
            intent = natural_field_intent(instruction)
            if intent is None:
                return ()
            field = intent.field
            if not (head.startswith(f"已逐份核对字段「{field}」：{len(manifest)} 份原件均记录为 ")
                    or head == f"字段「{field}」记录的值不同，未选择其中任何一份作为答案。"):
                return ()
        else:
            intent = NumericComparison.parse(instruction)
            if type(intent) is CountTotal:
                if not (answer.endswith("只合计原文数字，不判断不同原件是否涵盖同一批对象。未调用模型。")
                        and head.startswith(f"「{intent.field}」合计：")):
                    return ()
            elif type(intent) is NumericComparison:
                if not _positive_mixed_rank_report(answer, head, intent):
                    return ()
            else:
                return ()
            numeric, field = True, intent.field
    except ValueError:
        return ()
    if intent.source_count not in (None, len(manifest)):
        return ()
    out = []
    for slot, item in enumerate(manifest, 1):
        name = item["filename"]
        if Path(name).suffix.lower() != ".docx":
            continue
        prefix = f"附件 {slot} · {json.dumps(name, ensure_ascii=False)} · 正文第 "
        matches = [line[len(prefix):] for line in lines if line.startswith(prefix)]
        if len(matches) != 1:
            continue
        match = re.fullmatch(r"([1-9][0-9]{0,2}) 张表，第 ([1-9][0-9]{0,2}) 行（字段第 1 列 / 值第 2 列）：(.*)", matches[0])
        if match is None:
            continue
        table, row = int(match[1]), int(match[2])
        try:
            literal = match[3]
            if numeric:
                prefix = f"「{field}」 = "
                if not literal.startswith(prefix):
                    continue
                literal = literal[len(prefix):]
            value = json.loads(literal)
        except (ValueError, RecursionError):
            continue
        if (not 1 <= table <= 128 or not 2 <= row <= 128 or type(value) is not str
                or not value or not value.isprintable() or value != value.strip()
                or len(value.encode("utf-8")) > 256
                or json.dumps(value, ensure_ascii=False) != literal):
            continue
        out.append(_WordTableCitation(slot, name, item["sha256"], table, row, field, value))
    return tuple(out)


def _word_table_source_text(task, citation, record):
    """Accept one exact response, including typed physical coordinates, never arbitrary Word text."""
    issue = "未能核对当前 Word 表格引用，未显示原文。"
    locator = {"task_id": task, "attachment": citation.slot, "filename": citation.filename,
               "sha256": citation.digest, "table": citation.table, "row": citation.row,
               "field_column": 1, "value_column": 2}
    proof = record.get("word_table_locator") if type(record) is dict else None
    if (type(proof) is not dict or any(type(proof.get(key)) is not int for key in
                                     ("attachment", "table", "row", "field_column", "value_column"))
            or record != {"kind": "word_table", "text": citation.source_text,
                          "field": citation.field, "value": citation.value, "word_table_locator": locator}):
        raise ClientError(issue)
    return (f"附件 {citation.slot} · {citation.filename}\n"
            "已核对原始文件 SHA-256；仅显示本次核对字段所在的 Word 表格一行，不是排版预览。\n"
            f"{citation.source_text}\n\nSHA-256：{citation.digest}")


@dataclass(frozen=True, repr=False)
class _WorkbenchTableScope:
    instruction: str
    answer: str
    manifest: tuple
    tables: tuple


def _workbench_table_scope(task, key):
    """A completed current task with matching original and result slot order."""
    if (type(task) is not dict or task.get("batch_id") != key or type(key) is not str
            or not re.fullmatch("[a-f0-9]{32}", key) or task.get("state") != "complete"
            or "source" in task or "inline_collecting" in task):
        return None
    instruction, result = task.get("instruction"), task.get("result")
    files, expected = task.get("files"), task.get("expected")
    if (type(result) is not dict or result.get("mode") != "literal-fields"
            or type(expected) is not int or not 2 <= expected <= 8 or type(files) is not list
            or len(files) != expected or type(task.get("ready")) is not int or task["ready"] != expected
            or type(instruction) is not str or type(result.get("text")) is not str):
        return None
    answer = result["text"]
    if len(answer) > 64000 or _unsafe(answer.replace("\n", "")):
        return None
    from inbox import _filename
    manifest = []
    for item in files:
        if type(item) is not dict or item.get("status") != "ready":
            return None
        name, digest = item.get("filename"), item.get("sha256")
        if (type(name) is not str or _unsafe(name) or "\t" in name
                or type(digest) is not str or not re.fullmatch("[a-f0-9]{64}", digest)):
            return None
        try:
            _filename(name)
        except ValueError:
            return None
        manifest.append({"filename": name, "sha256": digest})
    if manifest != result.get("files"):
        return None
    citations = _word_table_citations(answer, manifest, instruction)
    if citations:
        return _WorkbenchTableScope(instruction, answer,
                                    tuple((m["filename"], m["sha256"]) for m in manifest), citations)
    return None


class LocalAPI:
    """No proxy, DNS, redirects, or non-loopback targets."""
    def __init__(self, port=8765):
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError("端口必须在 1 到 65535 之间")
        self.port = port

    def request(self, path, data=None, *, source_preview=False):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=12)
        try:
            body = None if data is None else json.dumps(data, ensure_ascii=False).encode("utf-8")
            headers = {"Content-Type": "application/json", "Accept": "application/json"}
            if source_preview:
                headers["Origin"] = f"http://127.0.0.1:{self.port}"
            conn.request("GET" if body is None else "POST", path, body=body, headers=headers)
            response = conn.getresponse()
            raw = response.read(8 * 1024 * 1024 + 1)
            if len(raw) > 8 * 1024 * 1024:
                raise ClientError("服务响应过大，未显示。")
            try:
                doc = json.loads(raw)
            except (ValueError, UnicodeError):
                raise ClientError(f"本机服务未返回 JSON（HTTP {response.status}）。") from None
            if not isinstance(doc, dict):
                raise ClientError("本机服务返回了意外的数据格式。")
            if not 200 <= response.status < 300:
                raise ClientError(str(doc.get("error") or f"HTTP {response.status}")[:500])
            return doc
        except (OSError, http.client.HTTPException) as exc:
            raise ClientError(f"未能连接或读取本机服务 127.0.0.1:{self.port}。请确认服务已启动，再刷新。") from exc
        finally:
            conn.close()

    @staticmethod
    def path(batch):
        if not isinstance(batch, str) or not batch or batch in (".", ".."):
            raise ClientError("任务编号无效。")
        return "/api/tasks/" + quote(batch, safe="")

    def tasks(self):
        items = self.request("/api/tasks").get("tasks")
        if not isinstance(items, list):
            raise ClientError("没有收到任务列表。")
        return items

    def create(self, instruction, expected):
        return self.request("/api/tasks", {"instruction": instruction, "expected": expected})

    def task(self, batch):
        return self.request(self.path(batch))

    def _source_record(self, batch, index):
        if (not isinstance(batch, str) or re.fullmatch(r"[a-f0-9]{32}", batch) is None
                or type(index) is not int or not 0 <= index < 32):
            raise ClientError("原文位置无效。")
        result = self.request(self.path(batch) + f"/sources/{index}", {}, source_preview=True)
        if not isinstance(result.get("text"), str):
            raise ClientError("未能核对原文。")
        return result

    def preview_source(self, batch, index):
        return self._source_record(batch, index)["text"]

    def word_paragraph_preview(self, batch, index, digest):
        """Bind the checked paragraph projection to the manifest slot selected in the UI."""
        if not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest):
            raise ClientError("无法核对当前 Word 原件的段号信息，未显示原文。")
        record = self._source_record(batch, index)
        proof = record.get("word_locator")
        text = record["text"]
        count = proof.get("paragraph_count") if isinstance(proof, dict) else None
        if (record.get("kind") != "docx" or type(count) is not int or not 0 <= count <= 512
                or proof.get("task_id") != batch or type(proof.get("attachment")) is not int
                or proof["attachment"] != index + 1 or proof.get("sha256") != digest):
            raise ClientError("无法核对当前 Word 原件的段号信息，未显示原文。")
        # Physical paragraphs, including blanks, not wrapped screen lines or
        # apparent paragraph numbers embedded in the document's own words.
        blocks = text.split("\n\n") if text else []
        if (len(blocks) != count or any(not block.startswith(f"正文第 {n} 段：")
                or "\n" in block or "\r" in block for n, block in enumerate(blocks, 1))):
            raise ClientError("无法核对当前 Word 原件的段号信息，未显示原文。")
        return text, count

    def word_table_preview(self, task, scope, citation):
        issue = "未能核对当前 Word 表格引用，未显示原文。"
        if citation not in scope.tables or _workbench_table_scope(self.task(task), task) != scope:
            raise ClientError(issue)
        record = self._source_record(task, citation.slot - 1)
        text = _word_table_source_text(task, citation, record)
        if _workbench_table_scope(self.task(task), task) != scope:
            raise ClientError(issue)
        return text

    def file_types(self):
        types = self.request("/api/config").get("file_types")
        return tuple(t for t in types if isinstance(t, str)) if isinstance(types, list) else ()

    def download_workbook(self, batch, index, digest):
        if (not isinstance(batch, str) or re.fullmatch(r"[a-f0-9]{32}", batch) is None
                or type(index) is not int or not 0 <= index < 32
                or not isinstance(digest, str) or re.fullmatch(r"[a-f0-9]{64}", digest) is None):
            raise ClientError("原始表格位置或校验值无效。")
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=12)
        try:
            conn.request("POST", self.path(batch) + f"/sources/{index}/download", body=b"{}", headers={
                "Origin": f"http://127.0.0.1:{self.port}",
                "Content-Type": "application/json", "Accept": "application/octet-stream",
            })
            response = conn.getresponse()
            if response.status != 200 or response.headers.get_content_type() != "application/octet-stream":
                raise ClientError("无法核对或下载原始表格。")
            data = response.read(LIMIT + 1)
            if not 0 < len(data) <= LIMIT or hashlib.sha256(data).hexdigest() != digest:
                raise ClientError("原始表格校验失败，未保存。")
            return data
        except (OSError, http.client.HTTPException) as exc:
            raise ClientError("无法读取本机原始表格。") from exc
        finally:
            conn.close()

    def start(self, batch):
        return self.request(self.path(batch) + "/start", {})

    @staticmethod
    def _prepare_upload(batch, path):
        p = Path(path)
        if p.suffix.lower() not in (*EXTENSIONS, ".xlsx", ".docx"):
            raise ClientError(f"{p.name} 不是支持的 UTF-8 文本、.xlsx 表格或 .docx 正文。")
        if not p.is_file():
            raise ClientError(f"不是可读取的文件：{p.name}")
        with p.open("rb") as f:
            raw = f.read(LIMIT + 1)
        if len(raw) > LIMIT:
            raise ClientError(f"{p.name} 超出每个文件 256 KiB 的限制。")
        # Stable across restarts/retries; no absolute path leaves the desktop.
        key = hashlib.sha256()
        for part in (batch.encode(), str(p.resolve()).encode("utf-8", "surrogatepass"), raw):
            key.update(len(part).to_bytes(8, "big"))
            key.update(part)
        return {"event_id": "desktop-" + key.hexdigest(), "filename": p.name,
                "data": base64.b64encode(raw).decode("ascii")}

    def upload(self, batch, path):
        return self.request(self.path(batch) + "/files", self._prepare_upload(batch, path))


def count_value(text):
    if not text.strip():
        return None
    try:
        value = int(text)
    except ValueError:
        value = 0
    if not 1 <= value <= 32:
        raise ClientError("预计文件数请填 1 至 32，或留空改为手动开始。")
    return value


def withheld_sources(task):
    """Only explicitly unverified outcomes expose the source-first view."""
    result = task.get("result") or {}
    if task.get("state") != "complete":
        return []
    if result.get("mode") in (ATTACHMENT_WITHHELD_MODE, "local-model"):
        # Old clients/DBs may still provide raw model drafts. Suppress them
        # here too; only the original attachment manifest is useful.
        return result.get("files") or []
    return []


def is_workbook(name):
    return isinstance(name, str) and name.lower().endswith(".xlsx")


def inspectable_sources(task):
    if task.get("state") != "complete":
        return []
    result = task.get("result") or {}
    if result.get("mode") in ("literal-fields", "offline", ATTACHMENT_WITHHELD_MODE, "local-model"):
        # Keep every retained manifest slot, including duplicate names in
        # an all-text task; opening an original still requires a separate read.
        return result.get("files") or []
    return []


def word_originals(files):
    return bool(files) and all(f["filename"].lower().endswith(".docx") for f in files)


def details(t, *, word_available=False, xlsx_available=False):
    return _details_with_result_line(t, word_available=word_available,
                                     xlsx_available=xlsx_available)[0]


def _details_with_result_line(t, *, word_available=False, xlsx_available=False):
    """Render the existing report and its structural result heading, if any."""
    result_line = None
    files = t.get("files") or []
    ready = t.get("ready", 0)
    target = t.get("expected")
    stage = _task_display_state(t)
    lines = [f"状态：{stage}    已收：{ready} / {target if target is not None else '未指定'}"]
    withheld = withheld_sources(t)
    if withheld:
        lines.extend(["", ATTACHMENT_WITHHELD_LABEL, ATTACHMENT_WITHHELD_TEXT,
                      "", SOURCE_RECORD_TITLE, SOURCE_RECORD_NOTE])
        lines.extend(f"  {f['filename']}  ·  SHA-256 {f.get('sha256', '')}" for f in withheld)
        if word_originals(withheld):
            next_step = (
                f"只核对一个正文里的明确字段，可以点「用 Word 例句」：{WORD_EXAMPLE}。\n"
                "请新建任务并重选全部原件；每份用单独一段“字段：值”。不判断哪份有效。"
                if word_available else "当前本机服务未声明支持添加 Word。可以打开这些原始附件核对。"
            )
        elif any(is_workbook(f["filename"]) for f in withheld):
            next_step = (
                "要筛选其中一份工作簿，可点「表格筛选」，按原表修改工作表名、列和筛选值。"
                "预计文件数填 1，新建任务后重新选择那一份 .xlsx。这不会回答整批附件的问题。"
                if xlsx_available else
                "当前本机服务未声明支持添加 Excel。可先在原件清单核对文件名和留存的 SHA-256。"
            )
        else:
            next_step = "也可以用上方的日期与版本例句。请新建任务并重新选择附件。"
        lines.extend(["", next_step, "", "任务说明", t.get("instruction", "")])
        return "\n".join(lines), 3 if t.get("state") == "complete" else None
    lines.extend(["", "任务说明", t.get("instruction", ""), "", "本批文件"])
    lines.extend(f"  {n}. {f['filename']}  " + ("✓" if f.get("status") == "ready" else "未就绪")
                 for n, f in enumerate(files, 1))
    if not files:
        lines.append("  纯文本任务，无需附件。" if target == 0 else "  尚未添加文件。可分多次选择，均归入本任务。")
    result = t.get("result") or {}
    if result:
        recorded = t.get("state") == "complete" and bool(result.get("files"))
        label = result.get("mode", "")
        if recorded:
            label = {"offline": OFFLINE_ATTACHMENT_LABEL, "literal-fields": FIELD_LABEL}.get(label, label)
        lines.append("")
        if t.get("state") == "complete":
            # Count physical lines in the rendered prefix, not matches inside
            # an instruction or filename that could mimic the heading.
            result_line = "\n".join(lines).count("\n") + 2
        lines.append(f"处理结果  ·  {label}")
        lines.append(str(result.get("text") or ""))
        if recorded:
            lines.extend(["", SOURCE_RECORD_TITLE, SOURCE_RECORD_NOTE])
            lines.extend(f"  {f['filename']}  ·  SHA-256 {f.get('sha256', '')}"
                         for f in result["files"])
    elif t.get("state") == "failed":
        lines.extend(["", "处理未完成：" + str(t.get("error") or "请查看本地服务的错误信息。")])
    return "\n".join(lines), result_line


def _publish_workbook(destination, content, directory_id, expected_digest):
    """Publish a fully written, verified download, never unlink an occupied destination."""
    stage = staged = None
    problem = None
    cleanup_warning = False
    parent = destination.parent
    if (not isinstance(content, bytes) or not 0 < len(content) <= LIMIT
            or hashlib.sha256(content).hexdigest() != expected_digest):
        return "原始表格校验失败，未保存。"
    try:
        if not os.path.samestat(directory_id, parent.stat()):
            raise OSError("destination folder changed")
        fd, stage = tempfile.mkstemp(prefix=".dot-sheet-", suffix=".tmp", dir=parent)
        with os.fdopen(fd, "w+b") as stream:
            staged = os.fstat(stream.fileno())
            if stream.write(content) != len(content):
                raise OSError("incomplete write")
            stream.flush()
            os.fsync(stream.fileno())
            stream.seek(0)
            if hashlib.sha256(stream.read(LIMIT + 1)).hexdigest() != expected_digest:
                raise OSError("incomplete staged file")
        if not os.path.samestat(directory_id, parent.stat()) or not os.path.samestat(staged, os.lstat(stage)):
            raise OSError("save location changed")
        # A late name collision (including a symlink) cannot overwrite its target.
        # In particular, do not fall back to writing the final name on a volume
        # without hard-link support.
        os.link(stage, destination, follow_symlinks=False)
    except FileExistsError:
        problem = "目标文件已存在，未覆盖。"
    except (OSError, ValueError, NotImplementedError):
        problem = "未保存表格。请检查磁盘空间和目录权限，或换一个保存位置后再试。"
    finally:
        if stage is not None:
            try:
                if staged is not None and os.path.samestat(staged, os.lstat(stage)):
                    os.unlink(stage)
                else:
                    cleanup_warning = True
            except FileNotFoundError:
                pass
            except OSError:
                cleanup_warning = True
    receipt = problem or "原始表格已核对并保存，未打开。"
    if cleanup_warning:
        receipt += "所选文件夹中可能有未清理的隐藏暂存文件。"
    return receipt


def _workbench_text_traversal(widget):
    """Tab moves to another control, never appending an invisible tab to a task."""
    def move(event, reverse=False):
        current = event.widget
        target = current.tk_focusPrev() if reverse else current.tk_focusNext()
        if target is not None:
            target.focus_set()
        return "break"

    widget.bind("<Tab>", move)
    widget.bind("<Shift-Tab>", lambda event: move(event, True))
    if widget.tk.call("tk", "windowingsystem") == "x11":
        widget.bind("<ISO_Left_Tab>", lambda event: move(event, True))


class Desktop:
    word_available = False
    _table_view = None
    _table_reading = None

    def __init__(self, root, api):
        import tkinter as tk
        from tkinter import ttk
        from tkinter.scrolledtext import ScrolledText

        self.win, self.tk, self.api = root, tk, api
        self.events, self.busy = queue.Queue(), False
        self._picking_for = None
        self.items, self.selected = {}, None
        self.xlsx_available = False
        root.title("Dottttt · 本地工作台")
        root.geometry("950x660")
        root.minsize(650, 480)
        wrap = ttk.Frame(root, padding=16)
        wrap.pack(expand=True, fill="both")
        header = ttk.Frame(wrap)
        header.pack(fill="x")
        ttk.Label(header, text="Dottttt   本地工作台", font=("TkDefaultFont", 16, "bold")).pack(side="left")
        self.refresh_btn = ttk.Button(header, text="刷新", command=self.refresh)
        self.refresh_btn.pack(side="right")
        self.jump_result_btn = ttk.Button(header, text="跳到处理结果", width=-1,
                                          command=self.jump_to_result)
        self.jump_result_btn.pack(side="right", padx=(0, 6))
        ttk.Label(wrap, text=f"127.0.0.1:{api.port}   ·   每份最多 256 KiB；支持的格式见文件选择器。收齐或手动开始后统一处理。").pack(anchor="w", pady=(4, 12))
        pane = ttk.Panedwindow(wrap, orient="horizontal")
        pane.pack(fill="both", expand=True)
        left, right = ttk.Frame(pane, padding=(0, 0, 8, 0)), ttk.Frame(pane, padding=(8, 0, 0, 0))
        pane.add(left, weight=1)
        pane.add(right, weight=3)
        ttk.Label(left, text="任务记录 · 查找已载入的任务").pack(anchor="w")
        search = ttk.Frame(left)
        search.pack(fill="x", pady=(4, 0))
        self.find_query = tk.StringVar(master=root)
        self.find_entry = ttk.Entry(search, width=10, textvariable=self.find_query)
        self.find_entry.pack(side="left", fill="x", expand=True)
        self.find_next = ttk.Button(search, text="下一项", width=-1, command=self._find_task)
        self.find_next.pack(side="left", padx=(3, 0))
        self.find_status = tk.StringVar(master=root, value="要求 / 文件名 / 状态 / 进度 / 编号")
        ttk.Label(left, textvariable=self.find_status).pack(anchor="w")
        self._find_index = {}
        self._find_progress = {}
        self._find_matches = ()
        self._find_excess = 0
        self.find_next.state(["disabled"])
        trace = self.find_query.trace_add("write", lambda *_: self._update_task_find())
        self.find_entry.bind("<Destroy>", lambda _: self.find_query.trace_remove("write", trace))
        self.find_entry.bind("<Return>", lambda _: self._find_task())
        self.find_entry.bind("<Down>", lambda _: self._find_task())
        self.find_entry.bind("<Up>", lambda _: self._find_task(-1))
        def clear_find(_):
            self.find_query.set("")
            return "break"
        self.find_entry.bind("<Escape>", clear_find)
        def focus_find(_):
            self.find_entry.focus_set()
            self.find_entry.selection_range(0, "end")
            return "break"
        root.bind("<Control-f>", focus_find, add="+")
        if root.tk.call("tk", "windowingsystem") == "aqua":
            root.bind("<Command-f>", focus_find, add="+")
        tree_box = ttk.Frame(left)
        tree_box.pack(fill="both", expand=True, pady=(5, 0))
        self.tree = ttk.Treeview(tree_box, show="tree", selectmode="browse", height=10)
        self.tree.column("#0", width=180, minwidth=95)
        self.tree.pack(side="left", fill="both", expand=True)
        sb = ttk.Scrollbar(tree_box, command=self.tree.yview)
        sb.pack(side="right", fill="y")
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.bind("<<TreeviewSelect>>", self.choose)
        form = ttk.LabelFrame(right, text=" 新建任务 · 点例句填入任务要求 ", padding=8)
        form.pack(fill="x")
        examples = ttk.Frame(form)
        examples.pack(fill="x")
        authoring = ttk.Frame(examples)
        authoring.pack(side="left", anchor="w")
        self.evidence_btn = ttk.Button(authoring, text=EVIDENCE_EXAMPLE, command=self.use_evidence)
        self.evidence_btn.pack(side="left", padx=(0, 4))
        self.sheet_btn = ttk.Button(authoring, text="表格筛选", width=-1,
                                    command=lambda: self.use_evidence(SHEET_EXAMPLE))
        self.date_btn = ttk.Button(examples, text=DATE_EXAMPLE, width=-1,
                                   command=lambda: self.use_evidence(DATE_EXAMPLE))
        self.version_btn = ttk.Button(examples, text=VERSION_EXAMPLE, width=-1,
                                      command=lambda: self.use_evidence(VERSION_EXAMPLE))
        self.version_change_btn = ttk.Button(examples, text="比较版本变化", width=-1,
                                             command=lambda: self.use_evidence(VERSION_CHANGE_EXAMPLE))
        buttons = (self.date_btn, self.version_btn, self.version_change_btn)
        for button in buttons:
            button.pack(side="left", padx=(0, 4), anchor="w")

        def fit_examples(_event):
            # Keep related actions together without crowding narrow panes.
            total = authoring.winfo_reqwidth() + sum(btn.winfo_reqwidth() + 4 for btn in buttons)
            side = "top" if examples.winfo_width() < total else "left"
            if authoring.pack_info()["side"] != side:
                authoring.pack_configure(side=side)

        examples.bind("<Configure>", fit_examples)
        authoring.bind("<Configure>", fit_examples)

        # Keep the draft's edit range independent of selections in saved results.
        self.prompt = tk.Text(form, height=3, width=20, wrap="word", undo=True, exportselection=False)
        _workbench_text_traversal(self.prompt)
        self.prompt.pack(fill="x", pady=4)
        self.text_only = tk.BooleanVar(value=False)
        ttk.Checkbutton(form, text="纯文本任务（需本地模型，不收附件）", variable=self.text_only,
                        command=self.toggle_mode).pack(anchor="w", pady=(0, 5))
        row = ttk.Frame(form)
        row.pack(fill="x")
        ttk.Label(row, text="预计文件数").pack(side="left")
        # Identical strings can belong to different drafts while a create
        # receipt is in flight. Track edits to the controls as well as the
        # Text widget's native modified bit; never store a second payload.
        self._form_controls_revision = 0
        def count_changed(old, new):
            if old != new:
                self._form_controls_revision += 1
            return True
        self.count = ttk.Entry(row, width=4, validate="key",
                               validatecommand=(row.register(count_changed), "%s", "%P"))
        self.count.pack(side="left", padx=4)
        ttk.Label(row, text="留空则手动开始").pack(side="left")
        self.new_btn = ttk.Button(row, text="新建任务", command=self.create)
        self.new_btn.pack(side="right")
        actions = self.upload_actions = ttk.Frame(right)
        actions.pack(fill="x", pady=10)
        self.sources = ttk.Frame(right)
        # Let the filename picker yield space before clipping either action.
        self.sources.columnconfigure(0, weight=1)
        self.source_selection = ttk.Combobox(self.sources, state="readonly", width=22)
        self.source_selection.grid(row=0, column=0, sticky="ew", padx=(0, 6))
        self.source_selection.bind("<<ComboboxSelected>>", self.choose_source)
        self.source_btn = ttk.Button(self.sources, text="查看原文", command=self.open_source)
        self.source_btn.grid(row=0, column=1)
        self.word_reask_btn = ttk.Button(self.sources, text="用 Word 例句",
                                         command=lambda: self.use_evidence(WORD_EXAMPLE))
        self._source_set, self._source_epoch = None, 0
        self.add_btn = ttk.Button(actions, text="添加文件（可多选）", command=self.add)
        self.add_btn.pack(side="left")
        self.start_btn = ttk.Button(actions, text="开始处理", command=self.start)
        self.start_btn.pack(side="left", padx=6)
        self.output = ScrolledText(right, wrap="word", height=8, width=20, padx=8, pady=8, takefocus=True)
        _workbench_text_traversal(self.output)
        self.output.pack(fill="both", expand=True)
        self._painted_output = None
        self._result_line = None
        self.status = tk.StringVar(value="正在连接本机服务…")
        ttk.Label(wrap, textvariable=self.status, wraplength=605).pack(anchor="w", pady=(8, 0))
        # The host previously only deiconified its existing Workbench.
        # An idle, already-settled list then never learned about tasks created
        # by the conversation window or another local client while it was hidden.
        self._mapped_once = bool(root.winfo_ismapped())
        self._revisit_pending = False
        root.bind("<Map>", self._revisit_map, add="+")
        root.bind("<Unmap>", self._dismiss_originals, add="+")
        self.paint()
        root.after(60, self.poll)
        root.after(5000, self.tick)
        root.after(0, self.refresh)

    def paint(self):
        t = self.items.get(self.selected)
        collecting = bool(t and t.get("state") == "collecting" and t.get("expected") != 0
                          and t.get("inline_collecting") is not True)
        sources = inspectable_sources(t) if t else []
        member = (self.selected, sources, _workbench_table_scope(t, self.selected)) if sources else None
        if member != self._source_set:
            self._source_epoch += 1
            self._source_set = member
            self._table_view = None
            if sources:
                self.source_selection.configure(values=[
                    f"{i}. {f['filename']}" for i, f in enumerate(sources, 1)])
                self.source_selection.current(0)
                self.sources.pack(fill="x", pady=(0, 6), before=self.output)
            else:
                self.source_selection.configure(values=[])
                self.source_selection.set("")
                self.sources.pack_forget()
        # Settled history cannot receive uploads or be started again. Leave
        # its short-window space for the reader instead of two disabled buttons.
        show_upload = not t or t.get("state") != "complete"
        if not show_upload and self.upload_actions.winfo_manager():
            self.upload_actions.pack_forget()
        elif show_upload and not self.upload_actions.winfo_manager():
            before = self.sources if self.sources.winfo_manager() else self.output
            self.upload_actions.pack(fill="x", pady=10, before=before)
        if t and self.word_available and word_originals(withheld_sources(t)):
            if not self.word_reask_btn.winfo_manager():
                # A completed Word task cannot receive more uploads. Reuse
                # that space instead of crowding out sources in short windows.
                self.source_selection.configure(width=15)
                self.word_reask_btn.grid(row=0, column=2, padx=(6, 0))
            self.word_reask_btn.configure(state="disabled" if self.busy else "normal")
        elif self.word_reask_btn.winfo_manager():
            self.word_reask_btn.grid_forget()
            self.source_selection.configure(width=22)
        self.paint_source_action()
        self.paint_output(t)
        for btn, allowed in [(self.refresh_btn, True), (self.jump_result_btn, self._result_line is not None),
                             (self.new_btn, True), (self.evidence_btn, True),
                             (self.date_btn, True), (self.version_btn, True), (self.version_change_btn, True),
                             (self.sheet_btn, self.xlsx_available), (self.add_btn, collecting),
                             (self.start_btn, collecting and t.get("expected") is None and t.get("ready", 0) > 0)]:
            btn.configure(state="normal" if allowed and not self.busy else "disabled")

    def paint_output(self, task):
        self._result_line = None
        if self._table_view is None:
            self._table_reading = None
        if task:
            body, self._result_line = _details_with_result_line(
                task, word_available=self.word_available, xlsx_available=self.xlsx_available)
        else:
            body = (
                "新建任务，或在左侧选择已有任务。\n\n"
                "逐份核对：点击上方例句，可修改字段名。\n"
                "排序：至少两份附件，按原文的日期或版本号排列，不判断哪份有效。\n"
                "版本变化：每份原文都写版本号和指定字段，只比较该字段。\n"
                "合并查找：输入「查原文字段：负责人、截止日期」。\n"
                "核对原文请使用按“字段：值”逐行书写的 TXT、LOG 或 MD。")
        if self._table_view is not None:
            body = self._table_view
            self._result_line = None
        if task and task.get("inline_collecting") is True:
            body += "\n请回到原会话续传这批附件。关过窗口的话，只需重新选择还没收齐的原件。"
        # Refreshing, including around an original-file read, must not
        # destroy the selection or scroll position of the same saved result.
        rendered = (self.selected if task else None, body)
        if rendered == self._painted_output:
            return
        self.output.configure(state="normal")
        self.output.delete("1.0", "end")
        self.output.insert("1.0", body)
        # Tk inserts with right gravity: scrolling alone leaves the keyboard
        # reader at the end, even though the first line is visible.
        self.output.mark_set("insert", "1.0")
        self.output.yview_moveto(0)
        self.output.configure(state="disabled")
        self._painted_output = rendered

    def jump_to_result(self):
        # An explicit navigation inside the report already on screen. No
        # source reads, task requests, or clipboard operation are involved.
        if (self.busy or self._result_line is None or not self._painted_output
                or self._painted_output[0] != self.selected):
            return
        index = f"{self._result_line}.0"
        # A jump starts a fresh selection at the result. Otherwise Tk extends
        # the next Shift+Arrow from the old selection in the task description.
        self.output.tag_remove("sel", "1.0", "end")
        self.output.mark_set("insert", index)
        self.output.yview(index)
        self.output.focus_set()

    def choose_source(self, _event):
        self._source_epoch += 1
        self._table_view = None
        self.paint_source_action()
        self.paint_output(self.items.get(self.selected))
        self.jump_result_btn.configure(state="normal" if self._result_line is not None and not self.busy else "disabled")

    def _table_citation(self, index):
        scope = self._source_set[2] if self._source_set else None
        return next((c for c in scope.tables if c.slot == index + 1), None) if scope else None

    def paint_source_action(self):
        index = self.source_selection.current()
        records = self._source_set[1] if self._source_set else []
        selected = records[index] if 0 <= index < len(records) else None
        workbook = selected and is_workbook(selected["filename"])
        action = ("返回任务结果" if self._table_view is not None else "核对引用行"
                  if self._table_citation(index) else "保存原始表格" if workbook else "查看原文")
        self.source_btn.configure(text=action,
                                  state="normal" if selected and not self.busy else "disabled")

    def open_source(self):
        from tkinter import ttk
        from tkinter.scrolledtext import ScrolledText

        bound = self._source_set
        index = self.source_selection.current()
        if self.busy or bound is None or not 0 <= index < len(bound[1]):
            return
        task_id, files, scope = bound
        name = files[index]["filename"]
        if is_workbook(name):
            self.save_workbook(task_id, index, files[index], bound)
            return
        epoch = self._source_epoch

        def still_selected():
            return (self._source_epoch == epoch and self._source_set == bound
                    and self.source_selection.current() == index)

        citation = self._table_citation(index)
        if citation:
            if self._table_view is not None:
                reading = self._table_reading
                self._table_view = None
                self.status.set("已返回任务结果。")
                self.paint()
                # Restore only an explicit return to the identical report;
                # refresh, task/file changes and stale replies never restore it.
                if reading is not None and self._painted_output == reading[0]:
                    _, caret, selected, anchor, top = reading
                    self.output.mark_set("insert", caret)
                    if selected:
                        self.output.tag_add("sel", *selected)
                        if anchor:
                            self.output.mark_set(*anchor)
                    self.output.yview(top)
                return

            def read_table():
                try:
                    return self.api.word_table_preview(task_id, scope, citation)
                except ClientError:
                    return None

            def show_table(text):
                if not still_selected() or self._visible_task() != task_id:
                    self.status.set("已切换附件或任务，未显示上一条引用。")
                elif text is None:
                    # A sibling file may have changed during this read. Update
                    # the task record, never refetch the original or replay it.
                    self.refresh(source_problem=True)
                    return
                else:
                    # Capture the latest position, not the one before the
                    # asynchronous read: the user may have kept reading.
                    out = self.output
                    selected = tuple(map(str, out.tag_ranges("sel")))
                    anchor = None
                    if selected and out.tk.call("info", "commands", "::tk::TextAnchor"):
                        # ScrolledText stringifies to its outer frame; Tk text
                        # bindings index anchors by the inner Text widget.
                        mark = out.tk.call("::tk::TextAnchor", out._w)
                        if str(mark) in out.mark_names():
                            anchor = (mark, out.index(mark))
                    self._table_reading = (self._painted_output, out.index("insert"), selected,
                                           anchor, out.index("@0,0"))
                    self._table_view = text
                    self.status.set("已核对这一行原文。")
                self.paint()

            self.async_call("正在核对 Word 引用行…", read_table, show_table)
            return

        def show(text, paragraph_count=None):
            # The picker remains usable while reading an original. If the
            # owner changes their mind, do not open a stale source popup.
            if not still_selected() or not self.win.winfo_viewable():
                self.status.set("已离开原任务或切换附件，未打开上一份原文。")
                self.paint()
                return
            popup = self.tk.Toplevel(self.win)
            popup.title("原始附件")
            popup.transient(self.win)
            popup.geometry("640x410")
            ttk.Label(popup, text=f"附件 {index + 1} / {len(files)} · {name}",
                      wraplength=560).pack(anchor="w", padx=10, pady=6)
            word = paragraph_count is not None
            ttk.Label(popup, text="已核对 SHA-256。这是 Word 主正文段落，不是排版预览。" if word
                      else "已核对原始字节的 SHA-256。").pack(anchor="w", padx=10)
            view = ScrolledText(popup, wrap="word", padx=6, pady=6, takefocus=True)
            _workbench_text_traversal(view)
            line_entry = None
            if text and (word or Path(name).suffix.lower() in (".txt", ".log", ".md")):
                # These are LF-delimited original records, not wrapped display
                # rows. Do not count the Text widget's implicit final newline.
                separators = text.count("\n")
                count = paragraph_count if word else separators + (not text.endswith("\n"))
                controls = ttk.Frame(popup)
                controls.pack(fill="x", padx=10, pady=(6, 0))
                ttk.Label(controls, text="Word 正文段号" if word else "原文行号").pack(side="left")
                line_entry = ttk.Entry(controls, width=7)
                line_entry.pack(side="left", padx=6)
                message = self.tk.StringVar(master=popup)
                ttk.Label(popup, textvariable=message, wraplength=560).pack(anchor="w", padx=10)
                view.tag_configure("source_line", background="#d3e9da", foreground="#172a1e")

                def jump(_event=None):
                    if not still_selected():
                        view.tag_remove("source_line", "1.0", "end")
                        message.set("已切换附件或任务，请重新打开原文。")
                        return "break"
                    raw = line_entry.get().strip()
                    if re.fullmatch(r"[1-9][0-9]{0,5}", raw) is None:
                        message.set("请输入有效的正文段号。" if word else "请输入有效的原文行号。")
                        return "break"
                    number = int(raw)
                    if number > count:
                        message.set(f"Word 正文只有 {count} 段。" if word else f"原文只有 {count} 行。")
                        return "break"
                    row = 2 * number - 1 if word else number
                    start, end = f"{row}.0", f"{row}.end"
                    if not word and number <= separators and view.compare(start, "<", end):
                        before_lf = f"{end} -1c"
                        if view.get(before_lf, end) == "\r":
                            end = before_lf
                    if view.compare(start, "==", end):
                        end = f"{start} +1c"
                    # Keep the last valid passage marked while a typo is corrected.
                    view.tag_remove("source_line", "1.0", "end")
                    view.tag_add("source_line", start, end)
                    # The visible locator and the next keyboard selection must
                    # start at the same original character.
                    view.tag_remove("sel", "1.0", "end")
                    view.mark_set("insert", start)
                    view.see(start)
                    message.set(f"已定位到 Word 正文第 {number} 段。" if word else f"已定位到原文第 {number} 行。")
                    return "break"

                ttk.Button(controls, text="跳到段" if word else "跳到行", command=jump).pack(side="left")
                line_entry.bind("<Return>", jump)
            view.pack(fill="both", expand=True, padx=10, pady=6)
            view.insert("1.0", text or ("这份 Word 没有正文段落。" if word else "这是空文件。"))
            view.mark_set("insert", "1.0")
            view.yview_moveto(0)
            view.configure(state="disabled")
            btn = ttk.Button(popup, text="关闭原文", command=popup.destroy)
            btn.pack(pady=(0, 6))
            popup.bind("<Escape>", lambda _event: popup.destroy())
            self.status.set("已打开本机原文。")
            self.paint()
            (line_entry or btn).focus_set()

        if Path(name).suffix.lower() == ".docx":
            self.async_call("正在核对原文…",
                            lambda: self.api.word_paragraph_preview(task_id, index, files[index].get("sha256")),
                            lambda checked: show(*checked))
        else:
            self.async_call("正在核对原文…", lambda: self.api.preview_source(task_id, index), show)

    def save_workbook(self, task_id, index, file, bound):
        from tkinter import filedialog

        epoch = self._source_epoch

        def still_selected():
            return (self._source_epoch == epoch and self._source_set == bound
                    and self.source_selection.current() == index)

        # A native picker runs a nested event loop. A cancellation, stale slot
        # or occupied name must not even fetch the original workbook bytes.
        if getattr(self, "_sheet_save_dialog", False):
            return
        self._sheet_save_dialog = True
        try:
            target = filedialog.asksaveasfilename(
                parent=self.win, title="保存原始表格（不打开）", initialfile=file["filename"],
                defaultextension=".xlsx", filetypes=[("Excel 工作簿", "*.xlsx")], confirmoverwrite=False)
        finally:
            self._sheet_save_dialog = False
        if not target or not still_selected():
            self.status.set("未保存表格。")
            return
        chosen = Path(target)
        if (not chosen.is_absolute() or not is_workbook(target) or ":" in chosen.name
                or any(ord(c) < 32 or ord(c) == 127 for c in chosen.name)):
            self.status.set("请选择一个新的 .xlsx 文件，未保存表格。")
            return
        try:
            destination = chosen.parent.resolve(strict=True) / chosen.name
            directory_id = destination.parent.stat()
            if os.path.lexists(destination):
                self.status.set("目标文件已存在，未覆盖。")
                return
        except (OSError, ValueError, RuntimeError):
            self.status.set("未保存表格。请重新选择目标文件夹。")
            return

        expected_digest = file["sha256"]

        def save(data):
            try:
                same_folder = os.path.samestat(directory_id, chosen.parent.stat())
            except (OSError, ValueError):
                same_folder = False
            if not still_selected() or not self.win.winfo_viewable():
                self.status.set("已离开原任务，未保存表格。")
            elif not same_folder:
                self.status.set("所选目录已变化，未保存表格。请重新选择。")
            else:
                self.status.set(_publish_workbook(destination, data, directory_id, expected_digest))
            self.paint()

        self.async_call("正在核对原始表格…",
                        lambda: self.api.download_workbook(task_id, index, expected_digest), save)

    def _update_task_find(self):
        raw = self.find_query.get()
        # Match the ordinary task instruction limit in Unicode code points.
        # Keep an overlong paste editable; never run a prefix or a stale match.
        self._find_excess = max(0, len(raw) - 8192)
        words = () if self._find_excess else tuple(dict.fromkeys(
            unicodedata.normalize("NFKC", raw).casefold().split()))
        self._find_matches = tuple(i for i, text in self._find_index.items()
                                   if all(w in text or w == self._find_progress.get(i) for w in words)) if words else ()
        self._show_find_count()

    def _show_find_count(self):
        matches = self._find_matches
        if self._find_excess:
            message = f"超出 {self._find_excess} 字，最多 8192 字"
        elif self.selected in matches:
            message = f"第 {matches.index(self.selected) + 1}/{len(matches)} 项"
        elif self.find_query.get().strip():
            message = f"{len(matches)} 项匹配"
        else:
            message = "要求 / 文件名 / 状态 / 进度 / 编号"
        self.find_status.set(message)
        self.find_next.state(["!disabled" if matches else "disabled"])

    def _find_task(self, step=1):
        # Typing never switches the reviewed task, even on a miss. Only an
        # explicit navigation takes effect; the original Treeview/selection
        # stays intact for pending receipts and uses only already loaded data.
        matches = self._find_matches
        if matches:
            active = self.tree.selection()
            i = (matches.index(active[0]) + step) % len(matches) if active and active[0] in matches else (
                0 if step > 0 else -1)
            target = matches[i]
            self.tree.focus(target)
            self.tree.selection_set(target)
            self.tree.see(target)
        return "break"

    def choose(self, _=None):
        selection = self.tree.selection()
        if self._picking_for and selection != (self._picking_for,):
            # Even switching away and back breaks this particular file choice.
            self._picking_for = None
        if selection:
            self.selected = selection[0]
        self._show_find_count()
        self.paint()

    def display(self, items, focus=None):
        old_ids = self.tree.get_children()
        reading_top = None
        if (focus is None and self.selected in old_ids and self.tree.winfo_ismapped()
                and self.tree.selection() == (self.selected,) and not self.tree.bbox(self.selected)):
            # The user scrolled the list away from the open receipt. Keep
            # the top batch, not its old numeric index: newer rows may arrive.
            top = round(self.tree.yview()[0] * len(old_ids))
            if 0 <= top < len(old_ids):
                reading_top = old_ids[top]
        self.items = {t["batch_id"]: t for t in items}
        for iid in old_ids:
            if iid not in self.items:
                self.tree.delete(iid)
        rows = [(i, _task_display_state(t), " ".join(t["instruction"].split()))
                for i, t in self.items.items()]
        # Put the identity cue first when labels share a narrow-pane prefix;
        # a trailing ID can itself be clipped. Keep the full title searchable.
        prefixes = Counter((stage, title[:8]) for i, stage, title in rows)
        suffixes = Counter(i[-8:] for i in self.items)
        self._find_index = {}
        self._find_progress = {}
        for n, (iid, stage, title) in enumerate(rows):
            suffix = iid[-8:]
            key = suffix if suffixes[suffix] == 1 else iid
            # Index only filenames already shown in this task's detail view.
            # Do not inspect original bytes, rendered answers or their digests.
            task = self.items[iid]
            visible_files = withheld_sources(task) or task.get("files") or ()
            names = " ".join(f["filename"] for f in visible_files
                             if isinstance(f, dict) and isinstance(f.get("filename"), str))
            self._find_index[iid] = unicodedata.normalize(
                "NFKC", f"{title} {stage} #{iid} #{suffix} {names}").casefold()
            prefix = f"#{key} · " if prefixes[stage, title[:8]] > 1 else ""
            cue = _collecting_cue(task)
            self._find_progress[iid] = cue
            stage_label = f"{cue} {stage}" if cue else stage
            label = f"{prefix}{stage_label}  ·  {title[:28]}{'…' if len(title) > 28 else ''}"
            if self.tree.exists(iid):
                self.tree.item(iid, text=label)
                self.tree.move(iid, "", n)
            else:
                self.tree.insert("", "end", iid=iid, text=label)
        if focus not in self.items:
            if self.selected not in self.items:
                reading_top = None
            focus = self.selected if self.selected in self.items else next(iter(self.items), None)
        self.selected = focus
        self._update_task_find()
        if focus:
            self.tree.focus(focus)
            self.tree.selection_set(focus)
            if reading_top in self.items:
                self.tree.yview_moveto(self.tree.index(reading_top) / len(self.items))
            else:
                self.tree.see(focus)
        self.paint()

    def async_call(self, label, work, done):
        if self.busy:
            return
        self.busy = True
        self.status.set(label)
        self.paint()
        def run():
            try:
                self.events.put(("done", done, work()))
            except Exception as exc:
                message = str(exc) if isinstance(exc, ClientError) else (
                    "无法读取所选文件，请检查文件权限。" if isinstance(exc, OSError) else "未能读取本机服务的数据。")
                self.events.put(("error", None, message))
        threading.Thread(target=run, daemon=True).start()

    def poll(self):
        try:
            while True:
                kind, fn, val = self.events.get_nowait()
                if kind == "progress":
                    self.status.set(val)
                else:
                    self.busy = False
                    if kind == "error":
                        self.status.set(val)
                        self.paint()
                    else:
                        fn(val)
        except queue.Empty:
            pass
        self._refresh_revisit()
        self.win.after(80, self.poll)

    def _dismiss_originals(self, event):
        # The installed Workbench is withdrawn, not destroyed, on Close.
        # A late checked read or save cannot resume on the next visit, even
        # when the task and file are still selected. Ignore child layout events.
        if event.widget is self.win and self.win.state() == "withdrawn":
            self._source_epoch += 1

    def _revisit_map(self, event):
        if event.widget is not self.win:
            return  # Mapping a child control is not another visit.
        if not self._mapped_once:
            self._mapped_once = True
            return  # The construction-time refresh already covers first map.
        self._revisit_pending = True
        self._refresh_revisit()

    def _refresh_revisit(self):
        if self._revisit_pending and not self.busy and self.win.winfo_viewable():
            # If an older operation or list read is held, several mappings
            # coalesce here after it settles. No extra polling while hidden,
            # no replay of that operation and no replacement of the draft.
            self.refresh()

    def tick(self):
        if not self.busy and any(t.get("state") in ("queued", "running") for t in self.items.values()):
            self.refresh()
        self.win.after(5000, self.tick)

    def refresh(self, *, source_problem=False):
        # An old projection must not survive a failed refresh or be fetched
        # automatically. The unchanged result still needs a new explicit read.
        if not self.busy:
            self._table_view = None
            if self.win.winfo_viewable():
                # Any real visible refresh (manual, existing timer or revisit)
                # consumes the coalesced request before starting its list read.
                self._revisit_pending = False
        def fetch():
            return self.api.file_types(), self.api.tasks()

        def done(data):
            types, items = data
            self.xlsx_available = ".xlsx" in types
            self.word_available = ".docx" in types
            if self.xlsx_available and not self.sheet_btn.winfo_manager():
                self.sheet_btn.pack(side="left", padx=(0, 4))
            if not self.xlsx_available:
                self.sheet_btn.pack_forget()
            self.display(items)
            self.status.set("未能核对当前 Word 表格引用，未显示原文。" if source_problem
                            else f"已连接 · 共 {len(items)} 个任务")
        self.async_call("正在刷新…", fetch, done)

    def _visible_task(self):
        # A queued TreeviewSelect may not yet have updated self.selected.
        selected = self.tree.selection()
        return selected[0] if selected else None

    def apply_task(self, task, message, origin):
        # A durable receipt belongs to the original task. It can update that
        # row, but must not switch the user away from a subsequent selection.
        current = self._visible_task()
        changed = current is not None and current != origin
        existing = [t for i, t in self.items.items() if i != task["batch_id"]]
        self.display([task] + existing, current if changed else task["batch_id"])
        self.status.set(("已保留当前选择。上一项任务：" if changed else "") + message)

    def toggle_mode(self):
        self._form_controls_revision += 1
        self.count.configure(state="disabled" if self.text_only.get() else "normal")

    def use_evidence(self, example=EVIDENCE_EXAMPLE):
        if self.busy:
            return
        self.prompt.focus_set()
        if self.prompt.get("1.0", "end-1c") not in ("", example):
            if example in (VERSION_CHANGE_EXAMPLE, SHEET_EXAMPLE, WORD_EXAMPLE):
                self.status.set(f"任务要求已有内容，未替换。例句：{example}")
            else:
                self.status.set("任务要求已有内容，未替换。可参照例句修改。")
            return
        self.prompt.delete("1.0", "end")
        self.prompt.insert("1.0", example)
        self.text_only.set(False)
        self.toggle_mode()
        if example in (DATE_EXAMPLE, VERSION_EXAMPLE):
            field = "「日期：2026-06-18」" if example == DATE_EXAMPLE else "「版本号：1.10」，各份段数相同"
            self.status.set(f"只填入例句。新建任务后请重选至少两份 TXT、LOG 或 MD。每行一个字段，如{field}。")
        elif example in (VERSION_CHANGE_EXAMPLE, SHEET_EXAMPLE):
            left, right = example.index("「") + 1, example.index("」")
            self.prompt.tag_add("sel", f"1.{left}", f"1.{right}")
            self.prompt.mark_set("insert", f"1.{right}")
            self.status.set("按原表修改工作表名、列字母和筛选值。创建后选择一份 .xlsx。"
                            if example == SHEET_EXAMPLE else
                            "可修改选中的字段名。每份文件需有版本号和这个字段；新建后重选附件。")
        elif example == WORD_EXAMPLE:
            self.status.set("只填入例句。可改字段名；新建任务后重选全部普通正文 .docx，不调用模型。")
        else:
            self.status.set("可改成其他字段。逐份核对 TXT、LOG 或纯文本 MD 的“字段：值”行，不调用模型。")

    def create(self):
        if self.busy:
            return
        def form():
            return self.prompt.get("1.0", "end-1c"), self.count.get(), bool(self.text_only.get())

        submitted = form()
        raw, count, text_only = submitted
        instruction = raw.strip()
        if not instruction or len(instruction) > 8192:
            self.prompt.focus_set()
            self.status.set(f"任务说明超出 {len(instruction) - 8192} 字，请缩短后重新提交。"
                            if instruction else "请填写任务说明（1 至 8192 字）。")
            return
        try:
            expected = 0 if text_only else count_value(count)
        except ClientError as exc:
            self.count.focus_set()
            self.count.selection_range(0, "end")
            self.status.set(str(exc))
            return
        origin = self._visible_task()
        revision = self._form_controls_revision
        self.prompt.edit_modified(False)
        def done(t):
            # The editable form can already describe the user's next task.
            # Clear only the exact raw form that this request submitted.
            if (form() == submitted and revision == self._form_controls_revision
                    and not self.prompt.edit_modified()):
                self.prompt.delete("1.0", "end")
                # This receipt closes the old draft. Undo in the new form
                # must not restore the old task without its file count/mode.
                self.prompt.edit_reset()
                self.text_only.set(False)
                self.toggle_mode()
                self.count.delete(0, "end")
                note = ""
            else:
                note = "表单里的新草稿已保留，尚未提交。"
            message = "已提交纯文本任务。" if expected == 0 else "已新建任务。可向该任务添加文件。"
            self.apply_task(t, message + note, origin)
        self.async_call("正在新建任务…", lambda: self.api.create(instruction, expected), done)

    def add(self):
        from tkinter import filedialog
        batch = self.selected
        text_patterns = tuple("*" + ext for ext in EXTENSIONS)
        filetypes = [("UTF-8 文本", text_patterns)]
        office = []
        if self.xlsx_available:
            office.append(("Excel 工作簿", "*.xlsx"))
        if self.word_available:
            office.append(("Word 正文", "*.docx"))
        if office:
            filetypes = [("支持的文件", (*text_patterns, *(pattern for _, pattern in office))), *office, *filetypes]
        if self.busy or not batch or self._visible_task() != batch:
            return
        # The native picker runs a nested event loop. Reserve the same work
        # slot *before* opening it, so a revisit/poll cannot silently consume
        # the one explicit selection when it returns. No upload is queued.
        self.busy, self._picking_for = True, batch
        try:
            self.paint()
            paths = filedialog.askopenfilenames(parent=self.win, title="添加到当前任务（每份最多 256 KiB）",
                                                 filetypes=filetypes)
            same = (self._picking_for == batch and self._visible_task() == batch
                    and self.win.winfo_viewable())
        finally:
            self.busy, self._picking_for = False, None
            self.paint()
        if not paths:
            return
        if not same:
            self.status.set("当前任务已改变，未添加任何附件。请在目标任务重新选择。")
            return
        # Chooser filters are hints, not validation. Check every name before
        # uploading even the first file: a valid prefix could fill the last
        # slot and start an irreversible, incomplete selection. Do not read
        # file contents here; LocalAPI.upload still validates the actual file.
        for path in paths:
            file = Path(path)
            suffix = file.suffix.lower()
            if suffix == ".docx" and not self.word_available:
                reason = "当前本机服务未声明支持添加 Word"
            elif suffix == ".xlsx" and not self.xlsx_available:
                reason = "当前本机服务未声明支持添加 Excel"
            elif suffix not in (*EXTENSIONS, ".xlsx", ".docx"):
                reason = f"不支持所选文件的格式：{file.name}"
            else:
                continue
            self.status.set(f"{reason}；本次没有发送任何附件。请重新选择。")
            return
        def work():
            from inbox import MAX_FILES
            t = self.api.task(batch)
            prepared = None
            if t["state"] == "collecting":
                # Check a fresh task receipt, not the cached Tk row. Distinct
                # unfamiliar names can prove overflow without opening any files.
                files = t["files"]
                remaining = (t["expected"] if t["expected"] is not None else MAX_FILES) - len(files)
                new_names = {Path(p).name for p in paths} - {f["filename"] for f in files}
                if len(new_names) > remaining:
                    return t, (f"此任务还能收 {remaining} 个新文件，本次至少选了 {len(new_names)} 个新文件。"
                               "本次没有发送任何附件。请重新选择。")
                if len(paths) > remaining:
                    # Same path/name is not a replay after an edit. Prepare the
                    # exact bytes once and use the normal path+content event ID,
                    # both for this capacity check and for the actual requests.
                    # The server still validates every receipt; concurrent
                    # external writers are not made atomic by this client check.
                    if len(paths) > MAX_FILES:
                        return t, f"一次最多选择 {MAX_FILES} 份；本次没有发送任何附件。请分次选择。"
                    try:
                        prepared = [self.api._prepare_upload(batch, path) for path in paths]
                    except (OSError, ClientError) as exc:
                        reason = str(exc) if isinstance(exc, ClientError) else "所选文件无法读取。"
                        return t, f"{reason} 本次没有发送任何附件。请重新选择。"
                    known = {f.get("event_id") for f in files}
                    new_count = len({p["event_id"] for p in prepared} - known)
                    if new_count > remaining:
                        return t, (f"此任务还能收 {remaining} 个新文件，本次有 {new_count} 个新文件。"
                                   "本次没有发送任何附件。请只选尚缺的原件。")
            for i, path in enumerate(paths, 1):
                self.events.put(("progress", None, f"正在添加 {i}/{len(paths)}：{Path(path).name}"))
                try:
                    t = (self.api.upload(batch, path) if prepared is None else
                         self.api.request(self.api.path(batch) + "/files", prepared[i - 1]))
                except (OSError, ClientError) as exc:
                    message = str(exc) if isinstance(exc, ClientError) else "文件无法读取。"
                    return t, f"已确认 {i-1}/{len(paths)} 个；在 {Path(path).name} 处停止。{message} 请刷新核对。"
            return t, f"已确认本次选择的 {len(paths)} 个文件。"
        self.async_call("正在添加文件…", work, lambda pair: self.apply_task(*pair, origin=batch))

    def start(self):
        batch = self.selected
        if batch:
            self.async_call("正在提交处理…", lambda: self.api.start(batch),
                            lambda t: self.apply_task(t, "已提交处理。", origin=batch))


def main(argv=None):
    p = argparse.ArgumentParser(description="Dottttt 本地桌面客户端；先启动本机服务。")
    p.add_argument("--port", type=int, default=8765, help="本机服务端口，默认 8765")
    args = p.parse_args(argv)
    try:
        api = LocalAPI(args.port)
    except ValueError as exc:
        p.error(str(exc))
    try:
        import tkinter as tk
    except ImportError:
        p.exit(2, "此 Python 未安装 Tk。请使用自带 Tcl/Tk 的 Python，或使用本机 Web 客户端。\n")
    try:
        root = tk.Tk()
    except tk.TclError:
        p.exit(2, f"无法打开桌面窗口；请在图形桌面运行，或浏览 http://127.0.0.1:{api.port}/ 。\n")
    Desktop(root, api)
    root.mainloop()


if __name__ == "__main__":
    main()

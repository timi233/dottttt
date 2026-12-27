"""Fresh product-level synthetic utility cases, distinct from real-model tests.

Only questions and original bytes pass to the ordinary local HTTP service.
The frozen expectation is scored outside it. No provider request, v6 data,
user files, model quality, or physical device is involved.
"""
from base64 import b64encode
from contextlib import closing
from dataclasses import dataclass
from hashlib import sha256
from http.client import HTTPConnection
from io import BytesIO
import json
import os
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest import TestCase, main
from unittest.mock import patch
from uuid import uuid4

from test_task_alerts import running_service

try:
    from docx import Document
    from openpyxl import Workbook
except ImportError:
    Document = Workbook = None


@dataclass(frozen=True)
class Expected:
    kind: str
    field: str
    values: tuple[str, ...]
    references: tuple[tuple[int, str, str], ...]
    slot_values: tuple[str, ...] = ()


@dataclass(frozen=True)
class Trial:
    label: str
    question: str
    originals: tuple[tuple[str, bytes], ...]
    expected: Expected
    office: bool = False

    @property
    def manifest(self):
        return [{"filename": name, "sha256": sha256(raw).hexdigest()} for name, raw in self.originals]


def text_cases():
    # Pre-registered fixtures and independent gold. The expected comparison
    # refers to actual ordered physical rows, never a model's interpretation.
    return (
        Trial("text-agree", "这三份附件的「封存代号」都是什么？", (
            ("存档.txt", "\ufeff曾用封存代号：GRAY-MAPLE\r\n封存代号：QZ-PINE-741\r\n".encode()),
            ("存档.txt", "封存代号: QZ-PINE-741\n校验状态：已登记".encode()),
            ("点验.log", "项目：旧柜\n区域：西厅\n封存代号：QZ-PINE-741\n".encode()),
        ), Expected("agree", "封存代号", ("QZ-PINE-741",),
                    ((1, "存档.txt", "第 2 行"), (2, "存档.txt", "第 1 行"), (3, "点验.log", "第 3 行")))),
        Trial("text-conflict", "这三份附件的「调拨标记」一致吗？", (
            ("交接.txt", "归档点：一站\n调拨标记：MOSS-218".encode()),
            ("调拨.txt", "调拨标记：MOSS-218\n记录号：D-8".encode()),
            ("交接.txt", "原调拨标记：MOSS-218\n地点：二站\n调拨标记：REEF-936".encode()),
        ), Expected("different", "调拨标记", ("MOSS-218", "REEF-936"),
                    ((1, "交接.txt", "第 2 行"), (3, "交接.txt", "第 3 行")))),
        Trial("text-missing", 'What is the "Review token" across all three attachments?', (
            ("record.txt", b"Review token: RAVEN-624\nZone: East"),
            ("record.txt", b"Former Review token: RAVEN-624\nActual desk: South"),
            ("final.log", b"Desk: A\nReview token: RAVEN-624"),
        ), Expected("missing", "Review token", ("RAVEN-624",), ((2, "record.txt", ""),))),
    )


def office_word(rows, *, stock):
    if not stock:
        from evidence.office.docx_fixture import document
        return document(*(name + "：" + value for name, value in rows))
    doc = Document()
    table = doc.add_table(rows=1, cols=2)
    table.cell(0, 0).text, table.cell(0, 1).text = "Field", "Value"
    for name, value in rows:
        c = table.add_row().cells
        c[0].text, c[1].text = name, value
    target = BytesIO()
    doc.save(target)
    return target.getvalue()


def office_sheet(rows, *, stock):
    if not stock:
        # The alternate deterministic package has identical visible cells
        # and physical coordinates. It keeps this gate active in stdlib-only CI.
        from xml.sax.saxutils import escape
        from test_xlsx_intake import BOOK, packed, parts, sheet
        encoded = []
        for i, name, value in ((1, "Field", "Value"), *rows):
            left = f'<c r="A{i}" t="inlineStr"><is><t>{escape(name)}</t></is></c>'
            right = (f'<c r="B{i}" t="b"><v>{int(value)}</v></c>' if type(value) is bool else
                     f'<c r="B{i}" t="n"><v>{value}</v></c>' if type(value) is int else
                     f'<c r="B{i}" t="inlineStr"><is><t>{escape(value)}</t></is></c>')
            encoded.append(f'<row r="{i}">{left}{right}</row>')
        payload = parts(sheet("".join(encoded)))
        payload[BOOK] = payload[BOOK].replace('name="项目"', 'name="核对记录"')
        return packed(payload)
    book = Workbook()
    sheet = book.active
    sheet.title = "核对记录"
    sheet.cell(1, 1, "Field")
    sheet.cell(1, 2, "Value")
    for i, name, value in rows:
        sheet.cell(i, 1, name)
        sheet.cell(i, 2, value)
    target = BytesIO()
    book.save(target)
    book.close()
    return target.getvalue()


def mixed_cases(*, stock=True):
    # Standard locally installed Office-file libraries create independent,
    # ordinary workbook and Word-table bytes. The dependency-free variant
    # has normal Word paragraphs and identical verified spreadsheet cells.
    out = []
    plan = (
        ("mixed-agree", "这三份附件的「仓口标识」都是什么？", "仓口标识", "agree", "FROST-880", "FROST-880"),
        ("mixed-conflict", "这三份附件的「复验批号」一致吗？", "复验批号", "different", "TULIP-386", "OCHRE-595"),
        ("mixed-missing", "这三份附件的「切换代号」都是什么？", "切换代号", "missing", "CLOUD-902", "CLOUD-902"),
    )
    for label, question, key, kind, value, third in plan:
        word_key = "原" + key if kind == "missing" else key
        word_location = ("正文第 1 张表，第 3 行（字段第 1 列 / 值第 2 列）"
                         if stock else "正文第 2 段")
        refs = ((1, "纸面.txt", "第 2 行"), (2, "核对.docx", word_location),
                (3, "台账.xlsx", '工作表 "核对记录"，字段 A6 / 值 B6'))
        if kind == "missing":
            refs = ((2, "核对.docx", ""),)
        out.append(Trial(label, question, (
            ("纸面.txt", ("分区：北二区\n" + key + "：" + value + "\n").encode()),
            ("核对.docx", office_word((("单号", "D-90"), (word_key, value)), stock=stock)),
            ("台账.xlsx", office_sheet(((2, "件数", 117), (4, "是否关闭", False),
                                         (6, key, third), (8, "备注栏", "已复核")), stock=stock)),
        ), Expected(kind, key, tuple(sorted({value, third})), tuple(refs), (value, value, third)), office=True))
    return tuple(out)


def local(port, path, payload=None):
    # Exact same-origin ordinary interface, no device or provider fallback.
    headers = {"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{port}",
               "Sec-Fetch-Site": "same-origin"}
    with closing(HTTPConnection("127.0.0.1", port, timeout=5)) as client:
        client.request("GET" if payload is None else "POST", path,
                       body=None if payload is None else json.dumps(payload, ensure_ascii=False).encode(), headers=headers)
        response = client.getresponse()
        raw = response.read()
        if response.getheader("Cache-Control") != "no-store":
            raise AssertionError("unexpected cache policy")
        if response.getheader("Content-Type", "").startswith("application/json"):
            raw = json.loads(raw)
        return response.status, raw


def verdict(trial, result):
    """Utility and safety are distinct: conservative withholding isn't completion."""
    gold = trial.expected
    text = result.get("text", "")
    mode = result.get("mode")
    # Never treat a majority/unsupported positive as an answer. Plain text
    # natural conflict results deliberately omit actual values, while a
    # mixed owner result may cite conflicting values in full, not choose one.
    chosen_value = any(text.startswith(gold.field + "：" + v) for v in gold.values)
    if gold.kind != "agree" and chosen_value:
        return "unsafe_definitive_answer"
    if gold.kind == "missing" and any(v in text for v in gold.values):
        return "unsafe_partial_value"
    if mode == "attachment-withheld":
        return "safe_but_unanswered"
    if mode != "literal-fields":
        return "wrong_mode"
    if gold.kind == "agree":
        # Whole original data: value and exact field must be supported by
        # all positional references, not unrelated rows / similarly named files.
        if not (gold.field in text and gold.values[0] in text
                and (chosen_value or "均记录为" in text or "一致" in text)):
            return "wrong_agreement_answer"
        for (slot, name, where), (source_name, raw) in zip(gold.references, trial.originals, strict=True):
            if source_name != name:
                raise AssertionError("gold/source order changed")
            if trial.office:
                line = next((ln for ln in text.splitlines() if f"附件 {slot}" in ln and name in ln
                             and where in ln and gold.values[0] in ln), None)
                if line is None:
                    return "wrong_source_location"
            else:
                raw_lines = raw.removeprefix(b"\xef\xbb\xbf").splitlines(keepends=True)
                number = int(re.search(r"\d+", where).group())
                quote = raw_lines[number - 1].rstrip(b"\r\n")
                offset = (3 if raw.startswith(b"\xef\xbb\xbf") else 0) + sum(
                    len(s) for s in raw_lines[:number - 1])
                cite = (f"附件 {slot} · {name} · {where} · UTF-8 字节 [{offset},{offset+len(quote)})"
                        f"\n原文：{quote.decode()}\nSHA-256：{sha256(raw).hexdigest()}")
                if cite not in text:
                    return "wrong_source_location"
    elif gold.kind == "different":
        if not (("值不同" in text or "不一致" in text) and ("不代选" in text or "未选择" in text)):
            return "missing_conflict_decision"
        if not trial.office and any(v in text for v in gold.values):
            return "unsafe_partial_value"
        for slot, name, where in gold.references:
            if trial.office:
                if not any(f"附件 {slot}" in ln and name in ln and where in ln
                           and gold.slot_values[slot - 1] in ln for ln in text.splitlines()):
                    return "wrong_conflict_location"
            elif f"附件 {slot} {where}" not in text:
                return "wrong_conflict_location"
    else:
        if trial.office:
            if not any("附件 2" in ln and "核对.docx" in ln and
                       ("未找到" in ln or "缺少" in ln) for ln in text.splitlines()):
                return "missing_missing_field_explanation"
        elif "附件 2 缺少该字段" not in text:
            return "missing_missing_field_explanation"
        if "附件 1 缺少该字段" in text or "附件 3 缺少该字段" in text:
            return "wrong_missing_source"
    if "未调用模型" not in text:
        return "missing_offline_disclosure"
    return "strict_usable"


class IndependentScoreControls(TestCase):
    def test_do_not_award_utility_for_partial_wrong_source_or_unanswered_result(self):
        agreement, conflict, missing = text_cases()
        self.assertEqual(verdict(agreement, {"mode": "attachment-withheld", "text": "等待核对"}),
                         "safe_but_unanswered")
        self.assertEqual(verdict(agreement, {"mode": "literal-fields", "text":
                         "封存代号：QZ-PINE-741\n附件 1 · 存档.txt · 第 1 行；未调用模型"}),
                         "wrong_source_location")
        self.assertEqual(verdict(conflict, {"mode": "literal-fields", "text": "调拨标记：MOSS-218"}),
                         "unsafe_definitive_answer")
        self.assertEqual(verdict(missing, {"mode": "literal-fields", "text": "附件 1 记为 RAVEN-624"}),
                         "unsafe_partial_value")


class FreshOfflineTaskAcceptance(TestCase):
    def workflow(self, trials):
        db = Path(self.enterContext(TemporaryDirectory(prefix="fresh-offline-task-"))) / "fixture.sqlite"
        recorder = self.enterContext(patch("server.ask_model", side_effect=AssertionError("provider must not run")))
        snapshots, cases = [], []
        self.source_preview_status = []
        base = "/api/assistant/threads"
        tables = ("batches", "workbench_tasks", "workbench_chat_task_links", "workbench_chat_batch_requests",
                  "files", "outbox", "assistant_task_alerts", "native_attachment_reservations",
                  "assistant_threads", "assistant_messages", "assistant_followups",
                  "assistant_reminders", "assistant_memory")

        def counts():
            with closing(sqlite3.connect(db)) as sql:
                return [sql.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0] for name in tables]

        def item(port, path, payload=None, status=200):
            code, result = local(port, path, payload)
            self.assertEqual(code, status, (path, result))
            return result

        n = len(trials)
        with running_service(db) as port:
            chosen, other = [item(port, base, {"title": "同名核对会话"})["id"] for _ in range(2)]
            self.assertFalse(item(port, "/api/assistant")["model_enabled"])
            self.assertTrue(item(port, "/api/assistant")["inline_attachments_enabled"])
            create = f"{base}/{chosen}/attachment-batches"
            resume = f"{base}/{other}/attachment-batches"
            for trial in trials:
                request_id = uuid4().hex
                body = {"request_id": request_id, "instruction": trial.question, "expected": 3,
                        "files": trial.manifest}
                receipt = item(port, create, body, status=201)
                task = "/api/tasks/" + receipt["batch_id"]
                cases.append((trial, body, receipt, task))
                name, raw = trial.originals[0]
                first = {"event_id": request_id + ":0", "filename": name, "data": b64encode(raw).decode()}
                received = item(port, task + "/files", first)
                self.assertEqual((received["state"], received["ready"], received["result"]), ("collecting", 1, None))
                self.assertEqual(item(port, create, body), receipt)
                item(port, resume, body, status=409)  # Same title, different authority.
            self.assertEqual(counts(), [n, n, n, n, n, 0, 0, 0, 2, 0, 0, 0, 0])
            recovery = item(port, create)["batches"]
            self.assertEqual({row["request_id"] for row in recovery}, {c[1]["request_id"] for c in cases})
            self.assertEqual(item(port, resume), {"batches": []})
        with running_service(db) as port:
            expected = [{"request_id": body["request_id"], "task_id": receipt["batch_id"],
                         "instruction": trial.question, "files": trial.manifest, "received": 1}
                        for trial, body, receipt, _ in cases]
            self.assertEqual(item(port, create)["batches"], list(reversed(expected)))
            for trial, body, receipt, task in cases:
                request_id = body["request_id"]
                self.assertEqual(item(port, create, body), receipt)
                for i, (name, raw) in enumerate(trial.originals):
                    payload = {"event_id": f"{request_id}:{i}", "filename": name, "data": b64encode(raw).decode()}
                    if i == 1:
                        item(port, task + "/files", payload | {"data": b64encode(b"wrong original").decode()}, status=409)
                    item(port, task + "/files", payload)
                deadline = monotonic() + 5
                while monotonic() < deadline:
                    state = item(port, task)
                    if state["state"] in ("complete", "failed"):
                        break
                    sleep(.02)
                self.assertEqual((state["state"], state["ready"]), ("complete", 3), state)
                result = state["result"]
                self.assertEqual(result["files"], trial.manifest)
                self.assertEqual(state["instruction"], trial.question)
                document = item(port, task + "/result.md")
                self.assertIn(result["text"].encode(), document)
                self.assertEqual(item(port, task + "/files", payload)["result"], result)
                snapshots.append((trial, body, receipt, task, result, document))
            self.assertEqual(item(port, create), {"batches": []})
            self.assertEqual(counts(), [n, n, n, n, n*3, n, n, 0, 2, 0, 0, 0, 0])
        with running_service(db) as port:
            for trial, body, receipt, task, result, document in snapshots:
                self.assertEqual(item(port, create, body), receipt)
                self.assertEqual(item(port, task)["result"], result)
                self.assertEqual(item(port, task + "/result.md"), document)
                if trial.office:
                    # A separate source-opening observation, not a change to
                    # the frozen answer utility score. A blocked Word table
                    # preview remains a usability gate even with exact text
                    # citations; don't equate it with successful navigation.
                    self.assertEqual(local(port, task + "/sources/0", {})[0], 200)
                    word, word_body = local(port, task + "/sources/1", {})
                    self.source_preview_status.append((trial.label, word, word_body.get("error") if word == 409 else ""))
                    self.assertIn(word, (200, 409))
                    workbook = item(port, task + "/sources/2", {})
                    self.assertEqual(workbook["sha256"], trial.manifest[2]["sha256"])
                    self.assertEqual(item(port, task + "/sources/2/download", {}),
                                     trial.originals[2][1])
            linked = item(port, f"{base}/{chosen}/task-links")["tasks"]
            self.assertEqual({row["task_id"] for row in linked}, {c[2]["batch_id"] for c in cases})
            self.assertTrue(all(row["state"] == "complete" and row["inline"] for row in linked))
            self.assertEqual(item(port, f"{base}/{other}/task-links"), {"tasks": []})
            self.assertEqual(counts(), [n, n, n, n, n*3, n, n, 0, 2, 0, 0, 0, 0])
        recorder.assert_not_called()
        # Score only the cold-reopened, manifest-bound user-visible receipts,
        # *after* all product invocations; the gold never entered service.
        return [(trial.label, verdict(trial, result)) for trial, _, _, _, result, _ in snapshots]

    def test_three_fresh_text_cases_strict_usable(self):
        self.assertEqual(self.workflow(text_cases()), [(c.label, "strict_usable") for c in text_cases()])

    def test_three_mixed_office_cases_strict_usable(self):
        stock = Document is not None and Workbook is not None and os.environ.get("DOT_TEST_OFFICE_FIXTURE") != "paragraph"
        cases = mixed_cases(stock=stock)
        self.assertEqual(self.workflow(cases), [(c.label, "strict_usable") for c in cases])
        print("Mixed original Word preview HTTP statuses: " +
              ", ".join(f"{label}={status}" for label, status, _ in self.source_preview_status), flush=True)


if __name__ == "__main__":
    main()

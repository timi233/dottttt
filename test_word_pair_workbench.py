"""Two separately downloadable documents from one sealed local conversation batch."""
from base64 import b64encode
from dataclasses import replace
from contextlib import closing
from hashlib import sha256
from http.client import HTTPConnection
import json
from pathlib import Path
import sqlite3
from shutil import which
from subprocess import run
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
from unittest import TestCase
from unittest.mock import patch

from docx_evidence import read_docx
from record_word_pair import WORD_PAIR_EXAMPLE, RecordedWordPair, WordPairRequest
from test_task_alerts import running_httpd, running_service

SAME_NAME = "同名.txt"
DOCS = tuple(s.encode("utf-8") for s in (
    "负责人：合成甲\n旁注：不得串入结果-A",
    "状态：尚未登记\n旁注：不得串入结果-B",
    "负责人：合成丙\n旁注：不得串入结果-C",
))
RID = "a" * 32


class WordPairWorkbench(TestCase):
    def setUp(self):
        self.db = Path(self.enterContext(TemporaryDirectory())) / "workbench.sqlite"
        self.inference = self.enterContext(patch("server.ask_model", side_effect=AssertionError("no model")))

    def call(self, port, path, body=None, **overrides):
        headers = {"Origin": f"http://127.0.0.1:{port}", "Sec-Fetch-Site": "same-origin",
                   "Content-Type": "application/json", **overrides}
        with closing(HTTPConnection("127.0.0.1", port, timeout=5)) as conn:
            conn.request("GET" if body is None else "POST", path, None if body is None else json.dumps(body), headers)
            response = conn.getresponse()
            raw = response.read()
            self.assertEqual(response.getheader("Cache-Control"), "no-store")
            if response.getheader("Content-Type").startswith("application/json"):
                raw = json.loads(raw)
            return response.status, raw, response.headers

    def thread(self, port):
        code, data, _ = self.call(port, "/api/assistant/threads", {"title": "同名会话"})
        self.assertEqual(code, 200)
        return data["id"]

    @staticmethod
    def scope(thread, suffix):
        return f"/api/assistant/threads/{thread}/{suffix}"

    def batch(self, port, thread, *, instruction=WORD_PAIR_EXAMPLE, rid=RID, docs=DOCS):
        manifest = [{"filename": SAME_NAME, "sha256": sha256(raw).hexdigest()} for raw in docs]
        code, data, _ = self.call(port, self.scope(thread, "attachment-batches"), {
            "request_id": rid, "instruction": instruction, "expected": len(docs), "files": manifest,
        })
        self.assertEqual(code, 201)
        return data["batch_id"], manifest

    def upload(self, port, task, i):
        code, data, _ = self.call(port, f"/api/tasks/{task}/files", {
            "event_id": f"{RID}:{i}", "filename": SAME_NAME, "data": b64encode(DOCS[i]).decode(),
        })
        self.assertEqual(code, 200)
        return data

    def slot(self, port, thread, task, i, **headers):
        return self.call(port, self.scope(thread, f"tasks/{task}/word-results/{i}.docx"), **headers)

    def links(self, port, thread):
        return self.call(port, self.scope(thread, "task-links"))[1]["tasks"]

    def result(self, port, task, state="complete"):
        deadline = monotonic() + 10
        while monotonic() < deadline:
            code, result, _ = self.call(port, f"/api/tasks/{task}")
            self.assertEqual(code, 200)
            if result["state"] in {"complete", "failed"}:
                self.assertEqual(result["state"], state, result)
                return result
            sleep(.02)
        self.fail("task did not reach its expected terminal state")

    def test_lost_receipt_original_slots_and_two_distinct_outputs_survive_restart(self):
        with running_service(self.db) as port:
            owner, wrong = self.thread(port), self.thread(port)
            task, sources = self.batch(port, owner)
            self.assertEqual(self.upload(port, task, 0)["ready"], 1)
            # Persist the second original over real HTTP; discard this response
            # at the caller, then restart and trust only the recovery receipt.
            self.upload(port, task, 1)
            self.assertEqual(self.slot(port, owner, task, 1)[0], 404)
            self.assertEqual(self.slot(port, owner, task, 2)[0], 404)
        side_question = "无关合成问题：手表什么颜色？"
        side_answer = "无关合成回答：蓝色。"
        with patch("assistant_api.AssistantAPI._answer", return_value=side_answer), running_service(
                self.db, model="synthetic-stub") as port:
            _, recovery, _ = self.call(port, self.scope(owner, "attachment-batches"))
            chat_code, chat, _ = self.call(port, f"/api/assistant/threads/{owner}", {"text": side_question})
            self.assertEqual(chat_code, 200)
            self.assertEqual([m["text"] for m in chat["messages"]], [side_question, side_answer])
            self.assertEqual(self.slot(port, owner, task, 1)[0], 404)
            self.assertEqual(self.slot(port, owner, task, 2)[0], 404)
            self.assertEqual([(r["task_id"], r["received"], r["files"]) for r in recovery["batches"]],
                             [(task, 2, sources)])
            self.assertEqual(self.upload(port, task, 2)["ready"], 3)
            result = self.result(port, task)
            self.assertEqual(result["result"]["files"], sources)
            # At-least-once receipt for an already sealed original is safe.
            self.assertEqual(self.upload(port, task, 2)["result"], result["result"])
            self.assertEqual(self.links(port, owner), [{"task_id": task, "state": "complete", "inline": True,
                                                        "word_pair": True}])
            self.assertEqual(self.links(port, wrong), [])
            outputs = []
            for i in (1, 2):
                code, raw, headers = self.slot(port, owner, task, i)
                self.assertEqual(code, 200)
                self.assertEqual(headers.get("Content-Disposition"), f"attachment; filename=document-{i}.docx")
                self.assertEqual(headers.get("Content-Type"),
                                 "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
                self.assertEqual(headers.get("X-Content-Type-Options"), "nosniff")
                outputs.append(raw)
                self.assertEqual(self.slot(port, wrong, task, i)[0], 404)
                self.assertEqual(self.slot(port, owner, task, i, **{"Sec-Fetch-Site": "same-site"})[0], 403)
                self.assertEqual(self.call(port, f"/api/tasks/{task}/word-results/{i}.docx")[0], 404)
            report, followup = map(read_docx, outputs)
            self.assertEqual((report[0], followup[0]), ("原文核对报告", "待复核清单"))
            self.assertIn("附件 1 · 同名.txt · 第 1 行 · 原文字段值：合成甲", report)
            self.assertIn("附件 3 · 同名.txt · 第 1 行 · 原文字段值：合成丙", report)
            self.assertIn("附件 2 · 同名.txt：请补齐原件中的字段。", followup)
            self.assertFalse(any("合成甲" in line or "合成丙" in line for line in followup))
            for text in ("不得串入结果", side_question, side_answer):
                self.assertFalse(any(text in line for line in (*report, *followup)))
            self.assertNotEqual(*outputs)
        with running_service(self.db) as port:
            for i, raw in enumerate(outputs, 1):
                self.assertEqual(self.slot(port, owner, task, i)[:2], (200, raw))
            self.assertEqual(self.slot(port, owner, task, 3)[0], 404)
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM workbench_word_pairs").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT outcome FROM assistant_task_alerts").fetchall(), [("complete",)])
            self.assertEqual(db.execute("SELECT event_id,filename,digest FROM files ORDER BY seq").fetchall(),
                             [(f"{RID}:{i}", f["filename"], f["sha256"]) for i, f in enumerate(sources)])
        self.inference.assert_not_called()

    def test_served_chat_recovers_when_detail_completes_before_link_projection(self):
        node = which("node")
        if not node:
            self.skipTest("Node is needed to execute the served linked-task script")
        entered, release = Event(), Event()
        original = WordPairRequest.outputs

        def delayed_output(request, *args, **kwargs):
            entered.set()
            if not release.wait(5):
                raise AssertionError("synthetic projection fixture did not release")
            return original(request, *args, **kwargs)

        with patch.object(WordPairRequest, "outputs", delayed_output), running_service(self.db) as port:
            owner, other = self.thread(port), self.thread(port)
            task, _ = self.batch(port, owner)
            try:
                for i in range(len(DOCS)):
                    self.upload(port, task, i)
                self.assertTrue(entered.wait(5))
                stale = self.links(port, owner)
                self.assertEqual(stale, [{"task_id": task, "state": "running", "inline": True}])
            finally:
                release.set()
            self.result(port, task)
            script = Path(__file__).parent / "evidence" / "browser" / "test_word_pair_link_projection.cjs"
            result = run([node, str(script), str(port), owner, other, task, json.dumps(stale)],
                         capture_output=True, text=True, encoding="utf-8", timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("terminal projection race checked", result.stdout)
        self.inference.assert_not_called()

    def test_failed_pair_insert_rolls_back_success_state_and_notice(self):
        with running_service(self.db) as port:
            owner = self.thread(port)
            task, _ = self.batch(port, owner)
            with closing(sqlite3.connect(self.db)) as db, db:
                db.execute("""CREATE TRIGGER block_pair BEFORE INSERT ON workbench_word_pairs
                              BEGIN SELECT RAISE(ABORT,'synthetic fault'); END""")
            for i in range(3):
                self.upload(port, task, i)
            self.assertIsNone(self.result(port, task, state="failed")["result"])
            self.assertEqual(self.links(port, owner), [{"task_id": task, "state": "failed", "inline": True}])
            for i in (1, 2):
                self.assertEqual(self.slot(port, owner, task, i)[0], 404)
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM workbench_word_pairs").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT outcome FROM assistant_task_alerts").fetchall(), [("failed",)])

    def test_corrupt_either_slot_and_swapped_pair_withhold_both(self):
        with running_service(self.db) as port:
            owner = self.thread(port)
            task, _ = self.batch(port, owner)
            for i in range(3):
                self.upload(port, task, i)
            self.result(port, task)
            with closing(sqlite3.connect(self.db)) as db:
                good = db.execute("SELECT first,second FROM workbench_word_pairs").fetchone()
                for wrong in ((good[0], b"corrupt slot"), (good[1], good[0])):
                    with db:
                        db.execute("UPDATE workbench_word_pairs SET first=?,second=?", wrong)
                    self.assertEqual(self.links(port, owner),
                                     [{"task_id": task, "state": "complete", "inline": True}])
                    for i in (1, 2):
                        self.assertEqual(self.slot(port, owner, task, i)[0], 404)

    def test_ordinary_workbench_and_plain_result_have_no_pair(self):
        with running_service(self.db) as port:
            owner = self.thread(port)
            self.assertEqual(self.call(port, "/api/tasks", {"expected": 3, "instruction": WORD_PAIR_EXAMPLE})[0], 400)
            task, _ = self.batch(port, owner, instruction="每份附件的「负责人」是谁？")
            for i in range(3):
                self.upload(port, task, i)
            self.result(port, task)
            self.assertEqual(self.links(port, owner), [{"task_id": task, "state": "complete", "inline": True}])
            self.assertEqual(self.slot(port, owner, task, 1)[0], 404)
            self.assertEqual(self.slot(port, owner, task, 2)[0], 404)

    def test_late_different_pair_cannot_overwrite_or_notify(self):
        original = WordPairRequest.outputs
        observed = []

        def record(request, task, *, expected):
            value = original(request, task, expected=expected)
            observed.append(value[0])
            return value

        with patch.object(WordPairRequest, "outputs", record), running_httpd(self.db) as app:
            port = app.server_port
            owner = self.thread(port)
            task, _ = self.batch(port, owner)
            for i in range(3):
                self.upload(port, task, i)
            self.result(port, task)
            wb = app.workbench
            with wb.lock:
                source, state, result, error = wb._word_pair_source(wb.db, task, thread=owner)
            first, second = observed[0]
            self.assertTrue(wb._settle_terminal(task, state, result, error, RecordedWordPair(source, (first, second))))
            self.assertFalse(wb._settle_terminal(task, state, result, error, RecordedWordPair(
                source, (first, replace(second, content=b"other package")))))
            self.assertEqual(self.slot(port, owner, task, 2)[1], second.content)
            with closing(sqlite3.connect(self.db)) as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM assistant_task_alerts").fetchone()[0], 1)

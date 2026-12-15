"""Portable task result export through the actual loopback Workbench."""
import base64
from contextlib import closing, contextmanager
from hashlib import sha256
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory
from threading import Thread
import time
import unittest

from desktop import LocalAPI, details
from feishu_intake import FeishuIntake
from openqa_publication import (ATTACHMENT_WITHHELD_LABEL, ATTACHMENT_WITHHELD_MODE,
                                ATTACHMENT_WITHHELD_TEXT, ATTACHMENT_WITHHELD_NOTE)
from result_export import InvalidExport, render_markdown
from test_feishu_bridge import ROUTE, fetch_fixture, message, service
from test_task_alerts import failing_model, running_service


FILES = (
    ("合成报告 [一].txt", "虚构附件。\n".encode()),
    ("空表.csv", b""),
    ("核对`条目`.md", b"fixture input only - not in model response"),
)
ANSWER = "核对完毕。引用：虚构来源.txt。\n```\n~~~\n<img src='https://fixture.invalid/image'>\n![External](https://fixture.invalid/a)"


@contextmanager
def fixture_model(calls):
    class Provider(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            calls.append(req)
            body = json.dumps({"choices": [{"finish_reason": "stop",
                                            "message": {"content": ANSWER}}]}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with ThreadingHTTPServer(("127.0.0.1", 0), Provider) as listener:
        thread = Thread(target=listener.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{listener.server_port}/v1/chat/completions"
        finally:
            listener.shutdown()
            thread.join(5)


class ResultExportTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "private-workspace.sqlite"

    def request(self, port, path, data=None, *, expected=200, extra_headers=None):
        headers = {"Content-Type": "application/json", **(extra_headers or {})}
        with closing(HTTPConnection("127.0.0.1", port, timeout=5)) as conn:
            conn.request("POST" if data is not None else "GET", path,
                         None if data is None else json.dumps(data).encode(), headers)
            reply = conn.getresponse()
            body = reply.read()
            self.assertEqual(expected, reply.status)
            return reply.headers, body

    def task(self, port, expected_files=3):
        headers, data = self.request(port, "/api/tasks", {
            "instruction": "synthetic private instruction -- not in export",
            "expected": expected_files,
        }, expected=201)
        return json.loads(data)["batch_id"]

    def upload(self, port, key, number):
        filename, data = FILES[number - 1]
        self.request(port, f"/api/tasks/{key}/files", {
            "filename": filename, "event_id": f"private-event-fixture-{number}",
            "data": base64.b64encode(data).decode(),
        })

    def outcome(self, port, key, state):
        until = time.monotonic() + 5
        while time.monotonic() < until:
            row = json.loads(self.request(port, f"/api/tasks/{key}")[1])
            if row["state"] in ("complete", "failed"):
                self.assertEqual(state, row["state"], row)
                return row
            time.sleep(.02)
        self.fail("task did not reach terminal state")

    def verify_sources(self, markdown, sources):
        lines = markdown.splitlines()
        position = -1
        for filename, raw in sources:
            line = f"{filename}\t{len(raw)}\t{sha256(raw).hexdigest()}"
            offset = lines.index(line)
            self.assertGreater(offset, position)
            position = offset

    def test_completed_three_file_result_downloaded_byte_identically_after_restart(self):
        calls = []
        with fixture_model(calls) as endpoint, running_service(
                self.db, model="mock-private-model-name", model_url=endpoint) as port:
            key = self.task(port)
            path = f"/api/tasks/{key}/result.md"
            self.upload(port, key, 1)
            self.upload(port, key, 2)
            self.request(port, path, expected=409)
            self.assertEqual([], calls)
            self.upload(port, key, 3)
            result = self.outcome(port, key, "complete")["result"]
            self.assertEqual(result["mode"], ATTACHMENT_WITHHELD_MODE)
            self.assertEqual(result["text"], ATTACHMENT_WITHHELD_TEXT)
            headers, body = self.request(port, path, extra_headers={"Sec-Fetch-Site": "same-origin"})
            self.assertEqual("text/markdown; charset=utf-8", headers["Content-Type"])
            self.assertEqual("attachment; filename=workbench-result.md", headers["Content-Disposition"])
            self.assertEqual("no-store", headers["Cache-Control"])
            self.assertEqual("nosniff", headers["X-Content-Type-Options"])
            self.assertEqual("no-referrer", headers["Referrer-Policy"])
            self.assertEqual(len(body), int(headers["Content-Length"]))
            text = body.decode()
            self.assertNotIn(ANSWER, text)
            answer, sources = text.split("## 原始附件（留存 SHA-256）", 1)
            self.assertIn(ATTACHMENT_WITHHELD_LABEL, answer)
            self.assertIn(ATTACHMENT_WITHHELD_NOTE, answer)
            self.assertIn(ATTACHMENT_WITHHELD_TEXT, answer)
            self.assertNotIn("虚构来源.txt", text)
            self.assertIn("此处展示留存值，未重新校验文件", sources)
            self.verify_sources(text, FILES)
            for private in (key, str(self.db), "mock-private-model-name", "synthetic private instruction",
                            "private-event-fixture-", "fixture input only - not in model response"):
                self.assertNotIn(private, text)
            self.assertEqual([], calls)
            self.assertEqual(body, self.request(port, path)[1])
            for index, (_, raw) in enumerate(FILES):
                _, preview = self.request(port, f"/api/tasks/{key}/sources/{index}", {},
                    extra_headers={"Origin": f"http://127.0.0.1:{port}"})
                self.assertEqual(json.loads(preview), {"text": raw.decode("utf-8-sig")})
            self.assertEqual([], calls, "preview and download must not call the model")
        # Restart without any model; the prior result is still downloaded unchanged.
        with running_service(self.db) as port:
            self.assertEqual(body, self.request(port, path)[1])
        self.assertEqual([], list(self.db.parent.glob("**/*.md")), "download must not create server files")

    def test_legacy_attachment_draft_redacted_on_every_read_without_changing_saved_row(self):
        calls = []
        with running_service(self.db) as port:
            key = self.task(port, 3)
            for number in (1, 2, 3):
                self.upload(port, key, number)
            checked = self.outcome(port, key, "complete")["result"]
        protected = {"mode": ATTACHMENT_WITHHELD_MODE, "text": ATTACHMENT_WITHHELD_TEXT,
                     "files": checked["files"]}
        old = {"mode": "local-model", "text": ANSWER, "files": checked["files"],
               "claim": "verified", "supplied_sources": ["FORGED-SOURCE-42"]}
        for saved in (old, {**old, "mode": ATTACHMENT_WITHHELD_MODE},
                      {**old, "files": []}, {**old, "files": list(reversed(checked["files"]))}):
            with closing(sqlite3.connect(self.db)) as conn, conn:
                encoded = json.dumps(saved, ensure_ascii=False)
                conn.execute("UPDATE workbench_tasks SET result=? WHERE id=?", (encoded, key))
            valid_manifest = saved["files"] == checked["files"]
            with fixture_model(calls) as endpoint, running_service(
                    self.db, model="fixture", model_url=endpoint) as port:
                route = f"/api/tasks/{key}"
                task = json.loads(self.request(port, route)[1])
                rows = json.loads(self.request(port, "/api/tasks")[1])["tasks"]
                self.assertEqual(rows, [task])
                replay = json.loads(self.request(port, route + "/files", {
                    "filename": FILES[-1][0], "event_id": "private-event-fixture-3",
                    "data": base64.b64encode(FILES[-1][1]).decode(),
                })[1])
                self.assertEqual(replay["result"], task["result"])
                if valid_manifest:
                    self.assertEqual(task["result"], protected)
                    self.assertEqual(task["state"], "complete")  # disposition saved, not a conclusion
                else:
                    self.assertIsNone(task["result"])
                    self.assertEqual(task["state"], "failed")
                doc = self.request(port, route + "/result.md", expected=200 if valid_manifest else 409)[1]
                code = 200 if valid_manifest else 409 if saved["files"] else 404
                _, preview = self.request(port, route + "/sources/0", {}, expected=code,
                    extra_headers={"Origin": f"http://127.0.0.1:{port}"})
                if valid_manifest:
                    self.assertIn(ATTACHMENT_WITHHELD_LABEL.encode(), doc)
                    self.assertEqual(json.loads(preview), {"text": FILES[0][1].decode()})
                for view in (json.dumps([task, rows, replay], ensure_ascii=False), doc.decode(), preview.decode()):
                    for unsafe in (ANSWER, "虚构来源.txt", "FORGED-SOURCE-42"):
                        self.assertNotIn(unsafe, view)
                self.assertEqual(calls, [])
            with closing(sqlite3.connect(self.db)) as conn:
                self.assertEqual(conn.execute("SELECT result FROM workbench_tasks WHERE id=?", (key,)).fetchone()[0],
                                 encoded, "read/export should not rewrite historical data")

    def test_blank_attachment_batch_withholds_draft_without_contacting_the_model(self):
        calls = []
        files = (("empty.txt", b""), ("space.md", "\ufeff\u3000\n\t".encode()),
                 ("format.log", "\u200b\u2060\r\n".encode()))
        with fixture_model(calls) as endpoint, running_service(
                self.db, model="fixture", model_url=endpoint) as port:
            api = LocalAPI(port)
            key = api.create("总结这批附件的风险，并列出出处。", 3)["batch_id"]
            for name, data in files:
                path = self.db.parent / name
                path.write_bytes(data)
                api.upload(key, path)
            row = self.outcome(port, key, "complete")
            self.assertEqual(calls, [], "an all-blank batch cannot support a model answer")
            self.assertEqual(row["result"]["mode"], "offline")
            self.assertEqual(api.upload(key, path)["result"], row["result"])
            url = api.path(key) + "/result.md"
            document = self.request(port, url)[1]
            self.verify_sources(document.decode(), files)
            for view in (row["result"]["text"], details(row), document.decode()):
                self.assertIn("3 份附件均无可供分析的正文", view)
                self.assertIn("未调用模型", view)
                self.assertNotIn(ANSWER, view)
            self.assertEqual(calls, [])
        with running_service(self.db) as port:
            self.assertEqual(self.request(port, url)[1], document)

    def test_origin_policy_and_exact_task_routing(self):
        with running_service(self.db) as port:
            key = self.task(port, 1)
            path = f"/api/tasks/{key}/result.md"
            self.upload(port, key, 1)
            self.outcome(port, key, "complete")
            for headers in ({"Sec-Fetch-Site": "cross-site"}, {"Sec-Fetch-Site": "same-site"},
                            {"Sec-Fetch-Site": "none"}, {"Origin": "http://127.0.0.1:42"},
                            {"Origin": "null"}):
                with self.subTest(headers=headers):
                    response, _ = self.request(port, path, expected=403, extra_headers=headers)
                    self.assertNotIn("Content-Disposition", response)
            self.request(port, path, extra_headers={
                "Origin": f"http://127.0.0.1:{port}", "Sec-Fetch-Site": "same-origin",
            })
            self.request(port, path, {}, expected=404)
            self.request(port, "/api/tasks/" + "0" * 32 + "/result.md", expected=404)
            self.request(port, path + "?anything=1", expected=404)

    def test_failed_task_or_corrupt_manifest_is_never_downloaded(self):
        with failing_model() as error_url, running_service(
                self.db, model="fixture", model_url=error_url) as port:
            failed = self.task(port, 0)
            self.outcome(port, failed, "failed")
            self.request(port, f"/api/tasks/{failed}/result.md", expected=409)
        with running_service(self.db) as port:
            key = self.task(port, 1)
            self.upload(port, key, 1)
            self.outcome(port, key, "complete")
            with closing(sqlite3.connect(self.db)) as conn, conn:
                conn.execute("UPDATE files SET digest=? WHERE batch_id=?", ("0" * 64, key))
            headers, body = self.request(port, f"/api/tasks/{key}/result.md", expected=409)
            self.assertNotIn("Content-Disposition", headers)
            self.assertNotIn(str(self.db).encode(), body)

    def test_registered_feishu_job_uses_its_scoped_sources_without_remote_ids(self):
        with FeishuIntake(self.db, ROUTE, fetch_fixture) as intake, service(self.db) as (httpd, wb):
            key = intake.submit_authenticated(message(0, count=3))["batch_id"]
            for n in (1, 2, 3):
                intake.submit_authenticated(message(n, anchor=0))
            self.assertEqual([key], wb.register_feishu_jobs(intake))
            task = self.outcome(httpd.server_port, key, "complete")
            text = self.request(httpd.server_port, f"/api/tasks/{key}/result.md")[1].decode()
            self.assertIn(task["result"]["text"], text)
            for landmark in (ROUTE.chat_id, ROUTE.owner_open_id, ROUTE.app_id, "om_bridge_"):
                self.assertNotIn(landmark, text)
            self.assertIn("## 原始附件（留存 SHA-256）", text)
            self.assertIn("离线核对与原文节选 · 未调用模型", text)
            self.assertNotIn("事实和引用未核验", text)

    def test_completed_text_only_result_identifies_no_sources(self):
        calls = []
        with fixture_model(calls) as endpoint, running_service(
                self.db, model="fixture", model_url=endpoint) as port:
            key = self.task(port, 0)
            self.outcome(port, key, "complete")
            doc = self.request(port, f"/api/tasks/{key}/result.md")[1].decode()
            self.assertIn("无附件：这是一项纯文本任务。", doc)
            self.assertNotIn("留存 SHA-256", doc)
            self.assertIn(ANSWER, doc)
            self.assertNotIn(ATTACHMENT_WITHHELD_LABEL, doc)
            first_fence = re.search(r"^([~`]{3,})text$", doc, re.M)[1]
            self.assertGreater(len(first_fence), 3)  # preserved prose cannot break the literal block
            self.assertEqual(1, len(calls))

    def test_renderer_rejects_non_basename_even_if_a_manifest_is_supplied(self):
        saved = {"mode": "offline", "text": "fixture result", "files": [
            {"filename": "C:\\Users\\fixture.txt", "sha256": "a" * 64}]}
        with self.assertRaises(InvalidExport):
            render_markdown(saved, [{**saved["files"][0], "size": 1}])


if __name__ == "__main__":
    unittest.main()

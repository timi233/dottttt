"""Actual stock Word table + TXT, real local SQLite and private phone TLS.

The new ordinary mixed-field evidence is a desktop-only benefit. It must
never widen phone task status, text-source candidate consent or host routes.
"""
from base64 import b64encode
from hashlib import sha256
import json
from time import monotonic, sleep
from unittest import TestCase, skipUnless
from unittest.mock import patch
from uuid import uuid4

from mobile_first_party_attachment_protocol import ATTACHMENT_RESULT_BOOTSTRAP_ROUTE
from mobile_first_party_host import open_first_party_mobile_host
from mobile_loopback_text_provider import LoopbackMobileTextProvider
from mobile_source_preview import LocalMobileSourcePreview
from server import Problem
from test_word_table_offline_field import DOCX_AVAILABLE, stock_table
import test_mobile_first_party_history_host as wire


@skipUnless(wire.OPENSSL and DOCX_AVAILABLE, "pinned stock Word writer and private TLS required")
class MixedWordSourceBoundary(TestCase):
    setUp = wire.NativeHistoryHostTest.setUp
    post = wire.NativeHistoryHostTest.post
    pair = wire.NativeHistoryHostTest.pair

    def test_desktop_word_table_result_never_grants_mobile_source_or_result(self):
        target, value, sentinel = "柜架", "西仓29", "隔离未授权桌面哨兵"
        rows = (("合成检查表.docx", stock_table((("字段","值"),(target,value),("其他",sentinel)))),
                ("合成交接.txt", (target+"："+value+"\n").encode()))
        request = uuid4().hex
        with patch("server.ask_model", side_effect=AssertionError("no model")):
            _, receipt = self.workbench.new_chat_batch(self.thread, {
                "request_id": request, "instruction": f"这两份附件的「{target}」是什么？",
                "expected": len(rows),
                "files": [{"filename": n, "sha256": sha256(raw).hexdigest()} for n,raw in rows]})
            task = receipt["batch_id"]
            for i,(name,raw) in enumerate(rows):
                self.workbench.upload(task, {"event_id": request+":"+str(i), "filename": name,
                                             "data": b64encode(raw).decode()})
            limit = monotonic()+5
            while monotonic()<limit and self.workbench.status(task)["state"] not in ("complete","failed"):
                sleep(.02)
            state = self.workbench.status(task)
            self.assertEqual(state["state"], "complete")
            result = state["result"]
            self.assertEqual(result["mode"], "literal-fields")
            self.assertIn(value, result["text"])
            self.assertIn("正文第 1 张表，第 2 行", result["text"])
            self.assertNotIn(sentinel, result["text"])
            # A completed desktop typed task never minted the native mobile
            # result projection, regardless of its exact native source row.
            with self.workbench.lock:
                self.assertIsNone(self.workbench.db.execute(
                    "SELECT 1 FROM workbench_mobile_literal_results WHERE task_id=?", (task,)).fetchone())
            host = self.enterContext(open_first_party_mobile_host(
                enabled=True, assistant=self.app, workbench=self.workbench, thread_id=self.thread,
                cert_file=self.cert, key_file=self.key, verify_private_directory=lambda _: True,
                local_model=LoopbackMobileTextProvider("unused", 1, enabled=True)))
            phone,cookie = self.pair(host)
            ws = host._workspace
            self.assertTrue(ws.replace_status_scope(phone.device_id, confirmed=True,
                                thread_ids=frozenset({self.thread}), task_ids=frozenset({task})))
            # Real projected status has only counts/indices, no field, name,
            # text, Word locator, digest, or result body.
            secret = cookie.split("=",1)[1]
            status = ws.transport.status("/api/tasks/"+task, session_secret=secret, origin_acceptable=True)
            self.assertIsNotNone(status)
            self.assertEqual(json.loads(status.body), {"batch_id":task, "state":"complete", "expected":2,
                             "ready":2, "files":[{"index":0,"status":"ready"},{"index":1,"status":"ready"}]})
            candidate = LocalMobileSourcePreview(ws._grants, assistant=self.app, workbench=self.workbench)
            # No path from the text-only candidate into desktop binary source
            # inspection, including an explicit owner request to share a Word
            # preview under the known exact text digest.
            with patch.object(self.workbench, "preview_desktop_source", side_effect=AssertionError) as desktop:
                self.assertFalse(candidate.approve(phone.device_id, task, 0,
                              sha256(value.encode()).hexdigest(), confirmed=True))
                self.assertIsNone(candidate.preview(secret, task, 0, trusted_origin=True))
                desktop.assert_not_called()
            with self.assertRaises(Problem) as rejected:
                self.workbench.preview_source(task,0)
            self.assertEqual(rejected.exception.status,415)
            # The actual paired phone TLS listener mounts no ordinary source
            # endpoint, even for this valid known desktop task.
            for suffix in ("", "/download", "/cell", "/cells", "/table"):
                self.assertEqual(self.post(host, "/api/tasks/"+task+"/sources/0"+suffix, {},
                                           cookie=cookie),(403, {"status":"denied"}, None))
            self.assertEqual(self.post(host, ATTACHMENT_RESULT_BOOTSTRAP_ROUTE, {}, cookie=cookie,
                extra={"x-dot-mobile-attachment-result-bootstrap":"v1"}),(403, {"status":"denied"}, None))

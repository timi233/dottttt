"""A normal document request must not silently become a generic completed task."""
from base64 import b64encode
from hashlib import sha256
from unittest import TestCase
from uuid import uuid4

from docx_evidence import read_docx
from record_word_pair import WordPairRequest
from test_task_alerts import running_service
from test_word_pair_workbench import WordPairWorkbench as _Workbench


class WordPairIntake(TestCase):
    setUp, call, thread = _Workbench.setUp, _Workbench.call, _Workbench.thread
    scope, slot, result = staticmethod(_Workbench.scope), _Workbench.slot, _Workbench.result

    def test_polite_document_request_rejects_wrong_format_before_upload_then_delivers_exactly_two(self):
        command = '请帮我生成两份 Word 文档：核对「Review ID」'
        raws = ["review id：不可取一\nReview ID：合成甲".encode(), "Review ID：合成乙".encode()]
        rid = uuid4().hex
        manifest = [{"filename": name, "sha256": sha256(raw).hexdigest()}
                    for name, raw in zip(("合成.log", "合成.md"), raws)]
        with running_service(self.db) as port:
            owner, other = self.thread(port), self.thread(port)
            route = self.scope(owner, "attachment-batches")
            payload = dict(request_id=rid, expected=2, instruction=command, files=manifest)
            # The manifest is the only thing admitted here; no original was sent.
            for ext in ("docx", "xlsx", "CSV", "json", "tsv"):
                wrong = [manifest[0], dict(manifest[1], filename="不支持." + ext)]
                status, error, _ = self.call(port, route, dict(payload, files=wrong))
                self.assertEqual(status, 400)
                self.assertIn("TXT、LOG 或 MD", str(error))
                self.assertEqual(self.call(port, route)[1]["batches"], [])
            self.assertEqual(self.call(port, "/api/tasks", {"instruction": command, "expected": 2})[0], 400)
            status, receipt, _ = self.call(port, route, payload)
            self.assertEqual(status, 201)
            key = receipt["batch_id"]
            for i, raw in enumerate(raws):
                body = {"event_id": f"{rid}:{i}", "filename": manifest[i]["filename"],
                        "data": b64encode(raw).decode()}
                self.assertEqual(self.call(port, f"/api/tasks/{key}/files", body)[0], 200)
            self.assertEqual(self.result(port, key)["result"]["files"], manifest)
            saved = []
            for n in (1, 2):
                code, doc, _ = self.slot(port, owner, key, n)
                self.assertEqual(code, 200)
                saved.append(doc)
            self.assertEqual(self.slot(port, owner, key, 3)[0], 404)
            report, checklist = map(read_docx, saved)
            self.assertNotIn("不可取一", "".join(report + checklist))
            for n, value in enumerate(("合成甲", "合成乙")):
                self.assertIn("原文字段值：" + value, "\n".join(report))
                self.assertIn("原件 SHA-256：" + manifest[n]["sha256"], report)
        with running_service(self.db) as port:
            for n, doc in enumerate(saved, 1):
                self.assertEqual(self.slot(port, owner, key, n)[:2], (200, doc))
                self.assertEqual(self.slot(port, other, key, n)[0], 404)
        self.inference.assert_not_called()

    def test_polite_words_do_not_expand_scopes_or_accept_other_actions(self):
        for intro in ("请", "帮我", "请帮我", ""):
            command = intro + "生成两份 Word文档：核对「Record２」"
            self.assertEqual(WordPairRequest.parse(command, 2).field, "Record２")
            for other in (command + "并转发", command.replace("Word文档", "Word和PDF"),
                          command.replace("「Record２」", "「Record２」和「状态」")):
                with self.assertRaises(ValueError):
                    WordPairRequest.parse(other, 2)
        for prefix in ("不要", "解释如何", "她说请帮我"):
            self.assertIsNone(WordPairRequest.parse(prefix + "生成两份 Word文档：核对「状态」", 2))


del _Workbench

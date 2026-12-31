"""Offline, all-clear review lists need a visible binding to their companion report."""
from base64 import b64encode
from hashlib import sha256
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4
import re

from docx_evidence import read_docx
from test_task_alerts import running_service
from test_word_pair_workbench import WordPairWorkbench as _Workbench


class DetachedBatchWord(TestCase):
    setUp = _Workbench.setUp
    call = _Workbench.call
    thread = _Workbench.thread
    scope = staticmethod(_Workbench.scope)
    slot = _Workbench.slot
    result = _Workbench.result

    def test_all_clear_downloads_identify_their_own_pair_after_restart(self):
        names = ["季度交接—Équipe—月次確認 " * 3 + tail + ".txt" for tail in ("甲", "乙")]
        saved = []
        with running_service(self.db) as port:
            owner = self.thread(port)
            # The third task intentionally repeats the first task's exact originals.
            for tag in ("早班", "晚班", "早班"):
                values = [tag + str(i) + " · Élodie" for i in (1, 2)]
                raws = [f"负责人：{value}\n旁注：不应披露".encode() for value in values]
                manifest = [{"filename": name, "sha256": sha256(raw).hexdigest()}
                            for name, raw in zip(names, raws)]
                rid = uuid4().hex
                code, batch, _ = self.call(port, self.scope(owner, "attachment-batches"), {
                    "request_id": rid, "expected": 2, "files": manifest,
                    "instruction": "生成两份 Word：核对「负责人」",
                })
                self.assertEqual(code, 201)
                task = batch["batch_id"]
                for index, (name, raw) in enumerate(zip(names, raws)):
                    code, _, _ = self.call(port, f"/api/tasks/{task}/files", {
                        "event_id": f"{rid}:{index}", "filename": name, "data": b64encode(raw).decode(),
                    })
                    self.assertEqual(code, 200)
                self.assertEqual(self.result(port, task)["result"]["files"], manifest)
                docs = []
                for slot in (1, 2):
                    code, raw, _ = self.slot(port, owner, task, slot)
                    self.assertEqual(code, 200)
                    docs.append(raw)
                saved.append((task, docs, values, manifest))
            self.assertEqual(len({docs[1] for _, docs, _, _ in saved}), len(saved),
                             "separate all-clear tasks produced indistinguishable checklists")

        codes = set()
        with patch("record_word_pair.WordPairRequest.outputs", side_effect=AssertionError("cold read re-rendered")), \
                running_service(self.db) as port:
            for task, docs, values, manifest in saved:
                seen = []
                for slot, expected in enumerate(docs, 1):
                    self.assertEqual(self.slot(port, owner, task, slot)[:2], (200, expected))
                    body = "\n".join(read_docx(expected))
                    matches = re.findall(r"原件 2 份；文档配对码：([0-9a-f]{8}(?: [0-9a-f]{8}){7})(?![0-9a-f])", body)
                    self.assertEqual(len(matches), 1)
                    seen.extend(matches)
                    self.assertNotIn(task, body)
                    self.assertNotIn("不应披露", body)
                    if slot == 1:
                        for index, (entry, value) in enumerate(zip(manifest, values), 1):
                            self.assertIn(f"附件 {index} · {entry['filename']} · 第 1 行 · 原文字段值：{value}", body)
                            self.assertIn(entry["sha256"], body)
                    else:
                        self.assertIn("本次没有发现需复核的项", body)
                        for private in (*names, *values, *(x["sha256"] for x in manifest)):
                            self.assertNotIn(private, body)
                self.assertEqual(seen[0], seen[1])
                codes.add(seen[0])
            self.assertEqual(len(codes), 3)
        self.inference.assert_not_called()


del _Workbench

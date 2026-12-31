"""A detached Word review list must still name the exact original to correct."""
from base64 import b64encode
from hashlib import sha256
from unittest import TestCase
from uuid import uuid4

from docx_evidence import read_docx
from test_task_alerts import running_service
from test_word_pair_workbench import WordPairWorkbench as _Workbench


class DetachedReviewSources(TestCase):
    setUp = _Workbench.setUp
    call = _Workbench.call
    thread = _Workbench.thread
    scope = staticmethod(_Workbench.scope)
    slot = _Workbench.slot
    result = _Workbench.result

    def test_same_named_conflicting_originals_remain_distinguishable_without_the_report(self):
        name = "现场交接 — dépôt.txt"
        okay = "负责人：周琪\n只读备注：Équipe-A".encode()
        a = "负责人：未定甲\n旁注：A区\n负责人：未定乙".encode()
        b = "旁注：B区\r\n负责人：未定丙\r\n负责人：未定丁".encode()
        answers = []
        with running_service(self.db) as port:
            for files in ((okay, a, b), (okay, b, a)):
                owner = self.thread(port)
                rid = uuid4().hex
                manifest = [{"filename": name, "sha256": sha256(raw).hexdigest()} for raw in files]
                code, data, _ = self.call(port, self.scope(owner, "attachment-batches"), {
                    "request_id": rid, "expected": len(files), "files": manifest,
                    "instruction": "生成两份 Word：核对「负责人」",
                })
                self.assertEqual(code, 201)
                task = data["batch_id"]
                for i, raw in enumerate(files):
                    code, _, _ = self.call(port, f"/api/tasks/{task}/files", {
                        "event_id": f"{rid}:{i}", "filename": name, "data": b64encode(raw).decode(),
                    })
                    self.assertEqual(code, 200)
                self.assertEqual(self.result(port, task)["result"]["files"], manifest)
                code, raw, _ = self.slot(port, owner, task, 2)
                self.assertEqual(code, 200)
                answers.append((owner, task, raw, files))
            # Under the old renderer both independent downloads are byte-identical.
            self.assertTrue(answers[0][2] != answers[1][2],
                            "two same-name originals traded slots but the offline review document is identical")
        with running_service(self.db) as port:
            for owner, task, last, files in answers:
                code, raw, _ = self.slot(port, owner, task, 2)
                self.assertEqual((code, raw), (200, last))
                lines = read_docx(raw)
                for i in (1, 2):
                    line = 1 if files[i] == a else 2
                    action = (f"附件 {i+1} · {name}：请复核原件内冲突；本次未代选。"
                              f"（冲突位于第 {line} 行和第 3 行）")
                    self.assertEqual(lines[lines.index(action)+1], "原件 SHA-256：" + sha256(files[i]).hexdigest())
                for forbidden in (sha256(okay).hexdigest(), "周琪", "未定甲", "未定乙", "未定丙", "未定丁", "旁注", "Équipe-A"):
                    self.assertNotIn(forbidden, "\n".join(lines))
        self.inference.assert_not_called()


del _Workbench  # Do not collect the imported fixture class.

"""Public example plumbing only. No hidden fixtures, inference, or model score.

From the repository root:
  python -B -m unittest discover -s evidence/local-model -p test_openqa_examples.py
"""
import base64
from contextlib import closing
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest import TestCase
from unittest.mock import patch

from server import Workbench


def examples(kind):
    path = Path(__file__).with_name(f"openqa_example_{kind}.json")
    return json.loads(path.read_text(encoding="utf-8"))["cases"]


class PublicExamples(TestCase):
    def test_public_examples_cover_distinct_failures(self):
        inputs = examples("inputs")
        rubric = examples("rubric")
        self.assertEqual([row["id"] for row in inputs], [row["id"] for row in rubric])
        self.assertEqual([row["status"] for row in rubric], ["answer", "missing", "conflict"])
        for case, key in zip(inputs, rubric, strict=True):
            self.assertEqual(set(case), {"id", "question", "files"})
            lines = {f["name"]: f["text"].splitlines() for f in case["files"]}
            self.assertEqual(len(lines), 3)
            for claim in key["claims"]:
                self.assertNotIn(claim["value"], case["question"])
                quoted = []
                for ref in claim["citations"]:
                    self.assertGreaterEqual(ref["line"], 1)
                    quoted.append(lines[ref["file"]][ref["line"] - 1])
                self.assertTrue(any(claim["value"] in line for line in quoted))
        self.assertEqual(rubric[0]["claims"][0]["value"], "8月16日")  # not the later proposal
        self.assertEqual(rubric[1]["claims"], [])  # no other banner or dimension
        self.assertEqual({c["value"] for c in rubric[2]["claims"]}, {"Maple Hall", "Cedar Hall"})
        for claim in rubric[2]["claims"]:
            self.assertEqual(len(claim["citations"]), 2)
            self.assertIn({"file": "dates.md", "line": 1}, claim["citations"])

    def check_workbench(self, cases):
        # A capture at the actual desktop boundary, not a call to the
        # experimental scoring prompt. Product drafts stay unverified.
        db = Path(self.enterContext(TemporaryDirectory())) / "examples.sqlite"
        self.enterContext(patch("socket.socket", side_effect=AssertionError("no network")))
        capture = self.enterContext(patch("server.ask_model", return_value="synthetic capture"))
        saved = []
        with closing(Workbench(db, model="capture-only")) as wb:
            for case in cases:
                capture.reset_mock()
                question = case["question"]
                key = wb.new({"expected": 3, "instruction": question})["batch_id"]
                docs = []
                for num, doc in enumerate(case["files"], 1):
                    docs.append({"文件名": doc["name"], "正文": doc["text"]})
                    packet = {"event_id": str(num), "filename": doc["name"],
                              "data": base64.b64encode(doc["text"].encode()).decode("ascii")}
                    state = wb.upload(key, packet)
                    if num < 3:
                        self.assertEqual(state["state"], "collecting")
                        capture.assert_not_called()
                deadline = monotonic() + 5
                while monotonic() < deadline:
                    state = wb.status(key)
                    if state["state"] in {"complete", "failed"}:
                        break
                    sleep(.01)
                self.assertEqual(state["state"], "complete", state.get("error"))
                self.assertEqual(state["result"]["mode"], "local-model")
                self.assertEqual(wb.upload(key, packet)["result"], state["result"])
                capture.assert_called_once_with(11434, "capture-only", question, docs)
                exported = wb.export_result(key)
                self.assertIn("事实和引用未核验", exported.decode())
                for doc in case["files"]:
                    digest = hashlib.sha256(doc["text"].encode()).hexdigest()
                    self.assertIn(digest, exported.decode())
                saved.append((key, exported, case["files"]))
        capture.reset_mock()
        with closing(Workbench(db)) as reopened:
            for key, exported, files in saved:
                self.assertEqual(reopened.export_result(key), exported)
                for idx, doc in enumerate(files):
                    self.assertEqual(reopened.preview_source(key, idx)["text"], doc["text"])
        capture.assert_not_called()

    def test_not_a_literal_query_or_a_verified_export(self):
        self.check_workbench(examples("inputs"))

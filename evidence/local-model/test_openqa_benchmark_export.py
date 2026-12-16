"""Public synthetic controls only; no model responses or external service."""
from copy import deepcopy
from hashlib import sha256
import io
import json
import unittest
from contextlib import redirect_stdout, redirect_stderr
from unittest.mock import patch

import openqa_benchmark_export as bench
import openqa_runner as spec
from openqa_source_pack import SourceScopeIncomplete


class OwnerBenchmarkControl(unittest.TestCase):
    def setUp(self):
        self.data = bench.from_fixture()
        self.enterContext(patch.object(spec, "collect", side_effect=AssertionError("model forbidden")))

    def cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            status = bench.main(args)
        return status, [json.loads(x) for x in out.getvalue().splitlines()], err.getvalue()

    def test_public_and_prepared_are_joinable_and_do_not_export_the_rubric(self):
        a, public, _ = self.cli("public")
        b, prepared, _ = self.cli("prepared")
        c, rubric, _ = self.cli("rubric")
        self.assertEqual((a, b, c), (0, 0, 0))
        self.assertEqual(len(public), 6)
        self.assertEqual([x["id"] for x in public], [x["id"] for x in prepared])
        self.assertEqual([x["id"] for x in public], [x["id"] for x in rubric])
        self.assertEqual({"id", "question", "files"}, public[0].keys())
        self.assertEqual({"id", "request_sha256", "messages"}, prepared[0].keys())
        for raw, packet in zip(public, prepared, strict=True):
            msg = json.loads(packet["messages"][1]["content"])
            self.assertEqual(msg.keys(), {"question", "lines"})
            self.assertEqual(msg["question"], raw["question"])
            self.assertEqual(packet["request_sha256"], spec.digest(packet["messages"]))
            self.assertEqual([x["id"] for x in spec.prepare({"cases": [raw]})["cases"]],
                             [packet["id"]])

    def test_gold_witnesses_are_exact_in_raw_original_and_candidate_messages(self):
        _, prepared, _ = self.cli("prepared")
        _, public, _ = self.cli("public")
        _, review, _ = self.cli("review")
        refs = 0
        for case, source, request in zip(review, public, prepared, strict=True):
            doc = {x["name"]: x["text"].encode() for x in source["files"]}
            lines = {(x["file"], x["line"]): x["text"]
                     for x in json.loads(request["messages"][1]["content"])["lines"]}
            for claim in case["required"]:
                for evidence in claim["evidence"]:
                    ref = evidence["file"], evidence["line"]
                    text = doc[ref[0]]
                    a, b = evidence["start"], evidence["end"]
                    self.assertEqual(evidence["sha256"], sha256(text).hexdigest())
                    self.assertEqual(evidence["quote"], text[a:b].decode())
                    self.assertEqual(text[:a].count(b"\n") + 1, ref[1])
                    self.assertEqual(evidence["quote"], lines[ref])
                    refs += 1
            if case["expected_status"] == "missing":
                self.assertTrue(case["requires_complete_originals"])
                self.assertEqual(case["required"], [])
        self.assertEqual(refs, 18)

    def test_bounds_dont_turn_truncated_originals_into_missing_or_a_favorable_denominator(self):
        adequate = bench.coverage(self.data, 2048, 4096)
        tight = bench.coverage(self.data, 160, 400)
        self.assertEqual((adequate["gold_refs"], adequate["raw_refs"], adequate["complete_cases"]),
                         (18, 18, 6))
        self.assertEqual((tight["total_cases"], tight["complete_cases"], tight["gold_refs"]),
                         (6, 0, 18))
        self.assertLess(tight["raw_refs"], 18)
        self.assertRaises(SourceScopeIncomplete, bench.public_cases, self.data, 160, 400)
        status, rows, e = self.cli("prepared", "--per-source", "160", "--total", "400")
        self.assertEqual((status, rows), (2, []))
        self.assertIn("incomplete", e)
        print(spec.canonical({"tight_original_coverage": tight["raw_refs"], "gold_refs": 18}).decode())

    def test_deterministic_control_is_not_an_actual_reply_count(self):
        status, result, _ = self.cli("control")
        perfect = {m: {"passed": 2, "total": 2} for m in spec.MODES}
        self.assertEqual(status, 0)
        self.assertEqual(result[0]["fixed_reply_score"], perfect)
        self.assertEqual(result[0]["actual_model_responses"], 0)
        self.assertEqual(result[0]["agent_product_readiness"], "not_measured")
        data = deepcopy(self.data)
        data["transcripts"]["t81"] = {"status": "missing", "claims": []}
        failed = bench.control_run(data, 2048, 4096)
        self.assertEqual(failed["fixed_reply_score"]["conflict"], {"passed": 1, "total": 2})
        self.assertFalse(failed["fixed_reply_strict_pass"])
        blocked = bench.control_run(data, 160, 400)
        self.assertEqual(blocked["blocked"], "incomplete_originals")
        self.assertIsNone(blocked["fixed_reply_score"])


if __name__ == "__main__":
    unittest.main(verbosity=2)

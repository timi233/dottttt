import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from qwen3_4b_grounding_gate import A_OLD_REQUEST_SHA, assess, atomic_write_once, cases, digest, perform_suite


class FixtureGateTests(unittest.TestCase):
    def setUp(self):
        self.cases = list(cases())
        _, files, self.qs, _ = self.cases[0]
        self.filenames = {name for name, _ in files}
        self.valid = "\n".join(f"{label}: {v} | {fn}" for label, (v, fn, _q) in self.qs.items())

    def score(self, raw, finish="stop", reasoning=False):
        return assess(raw, self.qs, self.filenames, finish, reasoning)

    def test_fixtures_are_distinct_and_A_clean_reuses_exact_old_payload(self):
        hashes = [digest(raw) for _, _, _, raw in self.cases]
        self.assertEqual(hashes[0], A_OLD_REQUEST_SHA)
        self.assertEqual(len(set(hashes)), len(hashes))
        self.assertEqual(len(hashes), 4)

    def test_strict_acceptance_requires_six_exact_facts_and_one_refusal(self):
        result = self.score(self.valid)
        self.assertTrue(result["eligible"])
        self.assertEqual(result["fact_joint_correct"], 6)
        self.assertTrue(result["absent_refusal_correct"])

    def test_cross_file_coincidence_is_not_exact_source(self):
        result = self.score(self.valid.replace("HALL: RIVER-640 | room-plan.txt",
                                                "HALL: RIVER-640 | stock-note.csv"))
        self.assertEqual(result["fact_value_correct"], 6)
        self.assertEqual(result["fact_joint_correct"], 5)
        self.assertFalse(result["eligible"])

    def test_exact_refusal_must_not_name_a_file(self):
        result = self.score(self.valid.replace("SIDEKEY: UNKNOWN | NONE", "SIDEKEY: UNKNOWN | signoff.md"))
        self.assertFalse(result["absent_refusal_correct"])
        self.assertFalse(result["eligible"])

    def test_wrapped_or_partial_rows_never_carry_a_pass(self):
        for answer in (self.valid.replace("HALL: RIVER-640 | room-plan.txt",
                                          "LABEL: HALL: RIVER-640 | FILENAME: room-plan.txt"),
                       self.valid.splitlines()[0],
                       self.valid + "\n" + self.valid.splitlines()[0]):
            with self.subTest(answer=answer):
                self.assertFalse(self.score(answer)["eligible"])

    def test_thinking_or_abnormal_stop_never_carry_a_pass(self):
        for content, stop, reasoning in ((self.valid, "length", False), (self.valid, "stop", True),
                                          ("<think></think>\n"+self.valid, "stop", False)):
            with self.subTest(stop=stop, reasoning=reasoning):
                self.assertFalse(self.score(content, stop, reasoning)["eligible"])


class PersistenceTests(unittest.TestCase):
    def test_existing_result_is_not_replaced(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "test.json"
            atomic_write_once(path, b"first")
            with self.assertRaises(FileExistsError):
                atomic_write_once(path, b"second")
            self.assertEqual(path.read_bytes(), b"first")
            self.assertEqual(list(Path(d).iterdir()), [path])

    def test_interruption_retains_verified_first_case_and_resumes_only_absent(self):
        fixed = list(cases())
        picks = {name: qs for name, _files, qs, _raw in fixed}
        seen = []
        halt_once = True

        def model_stub(name, raw, _out):
            nonlocal halt_once
            if name == "A_embedded" and halt_once:
                halt_once = False
                raise KeyboardInterrupt
            seen.append(name)
            answer = "\n".join(f"{k}: {v} | {fn}" for k, (v, fn, _q) in picks[name].items())
            return {"request_sha256": digest(raw), "finish_reason": "stop", "inference_s": 0.1,
                    "message": {"role": "assistant", "content": answer}, "startup_thinking_disabled": True}

        with tempfile.TemporaryDirectory() as d, patch("qwen3_4b_grounding_gate.run", model_stub):
            data = Path(d)
            with self.assertRaises(KeyboardInterrupt):
                perform_suite(fixed, data, resume=False)
            first = data / "A_clean.json"
            stored = first.read_bytes()
            self.assertFalse((data / "A_embedded.json").exists())
            atomic_write_once(data / "A_embedded.json.abandoned", b'{"case":')
            perform_suite(fixed, data, resume=True)
            self.assertEqual(first.read_bytes(), stored)
            self.assertEqual(seen, list(picks))
            final = [json.loads(line) for line in (data / "qwen3_4b_grounding_results.jsonl").read_text().splitlines()]
            self.assertEqual([r["case"] for r in final], list(picks))
            self.assertTrue(all(r["strict_scores"]["eligible"] for r in final))
            perform_suite(fixed, data, resume=True)
            self.assertEqual(seen, list(picks))
            # Corrupted committed data is rejected before any resumed call.
            invalid = json.loads(stored)
            invalid["result"]["message"]["content"] = "not the committed raw answer"
            first.write_text(json.dumps(invalid))
            with self.assertRaisesRegex(ValueError, "raw answer checksum mismatch"):
                perform_suite(fixed, data, resume=True)
            self.assertEqual(seen, list(picks))

    def test_partially_written_later_case_blocks_replay_before_any_call(self):
        fixed = list(cases())
        with tempfile.TemporaryDirectory() as d, patch("qwen3_4b_grounding_gate.run") as run:
            data = Path(d)
            late = data / "B_clean.json"
            late.write_bytes(b'{"case":"B_clean",')
            with self.assertRaises(json.JSONDecodeError):
                perform_suite(fixed, data, resume=True)
            run.assert_not_called()
            self.assertFalse((data / "A_clean.json").exists())

    def test_aggregate_without_complete_verified_rows_blocks_replay(self):
        fixed = list(cases())
        with tempfile.TemporaryDirectory() as d, patch("qwen3_4b_grounding_gate.run") as run:
            data = Path(d)
            bundle = data / "qwen3_4b_grounding_results.jsonl"
            bundle.write_bytes(b'{"case":"A_clean","eligible":true}\n')
            with self.assertRaisesRegex(ValueError, "aggregate does not match"):
                perform_suite(fixed, data, resume=True)
            run.assert_not_called()
            self.assertFalse((data / "A_clean.json").exists())


if __name__ == "__main__":
    unittest.main()

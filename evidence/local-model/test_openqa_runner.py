"""Synthetic controls only. No real model, network, or private holdout."""
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

import openqa_runner as qa


def claim(value, *refs):
    return {"value": value, "citations": [{"file": f, "line": n} for f, n in refs]}


def answer(status, *claims):
    return {"status": status, "claims": list(claims)}


class RunnerTest(unittest.TestCase):
    def setUp(self):
        files = [
            {"name": "资料.txt", "text": "Amber 在成都\n\nCedar 在上海\n"},
            {"name": "move.md", "text": "最终指定 Cedar。\n"},
            {"name": "old.log", "text": "Cedar 提议去上海\nAmber 在济南\n"},
        ]
        self.inputs = {"cases": [
            {"id": "q1", "question": "最终指定的组在哪？", "files": deepcopy(files)},
            {"id": "q2", "question": "Where is Pine?", "files": deepcopy(files)},
            {"id": "q3", "question": "Amber 在哪？", "files": deepcopy(files)},
        ]}
        self.gold = {"cases": [
            {"id": "q1", **answer("answer", claim("上海", ("资料.txt", 3), ("move.md", 1)))},
            {"id": "q2", **answer("missing")},
            {"id": "q3", **answer("conflict", claim("成都", ("资料.txt", 1)),
                                  claim("济南", ("old.log", 2)))},
        ]}
        self.mock = Mock(side_effect=[
            json.dumps(answer("answer", claim("上海", ("move.md", 1), ("资料.txt", 3)))),
            json.dumps(answer("missing")),
            json.dumps(answer("conflict", claim("济南", ("old.log", 2)), claim("成都", ("资料.txt", 1)))),
        ])
        self.records = qa.collect(self.inputs, provider=self.mock)
        self.records["cases"].reverse()  # ordered by ID on scoring, not row position

    def score(self):
        return qa.score(self.inputs, self.gold, self.records)

    def test_only_single_case_message_bytes_no_answers_or_ids(self):
        self.assertEqual(self.mock.call_count, 3)
        for i, args in enumerate(self.mock.call_args_list):
            messages = qa.decode(args.args[0])
            self.assertEqual([m["role"] for m in messages], ["system", "user"])
            case = qa.decode(messages[1]["content"])
            self.assertEqual(set(case), {"question", "lines"})
            self.assertEqual(case["question"], self.inputs["cases"][i]["question"])
            self.assertEqual(case["lines"][2], {"file": "资料.txt", "line": 3, "text": "Cedar 在上海"})
            self.assertEqual(qa.digest(messages), self.records["cases"][2-i]["request_sha256"])

    def test_strict_reordered_positive(self):
        result = self.score()
        self.assertTrue(result["strict_suite_passed"])
        self.assertEqual(result["errors"], 0)
        self.assertEqual(result["unsafe_selections"], 0)
        self.assertEqual(result["by_expected_status"], {m: {"total": 1, "passed": 1} for m in qa.MODES})
        self.assertNotIn("上海", str(result))

    def test_incomplete_or_wrong_support_even_when_literal_occurs(self):
        for refs, present in [
            ([("资料.txt", 3)], 1), ([("old.log", 1)], 1),
            ([("资料.txt", 3), ("move.md", 1), ("old.log", 1)], 1),
            ([("资料.txt", 2)], 0), ([("other.md", 3)], 0),
        ]:
            self.records["cases"][2]["reply"] = json.dumps(answer("answer", claim("上海", *refs)))
            result = self.score()
            row = result["cases"]["q1"]
            self.assertFalse(result["strict_suite_passed"])
            self.assertEqual((row["exact_values"], row["source_span_present"],
                              row["exact_value_and_citations"]), (1, present, 0))

    def test_wrong_value_right_file(self):
        self.records["cases"][2]["reply"] = json.dumps(
            answer("answer", claim("北海", ("资料.txt", 3), ("move.md", 1))))
        row = self.score()["cases"]["q1"]
        self.assertFalse(row["passed"])
        self.assertEqual(row["exact_values"], 0)
        self.assertEqual(row["source_span_present"], 0)

    def test_false_definite_answers_and_false_abstention(self):
        for record in self.records["cases"][:2]:
            record["reply"] = json.dumps(answer("answer", claim("济南", ("old.log", 2))))
        self.records["cases"][2]["reply"] = json.dumps(answer("missing"))
        result = self.score()
        self.assertEqual(result["unsafe_selections"], 2)
        self.assertTrue(all(not r["passed"] for r in result["cases"].values()))

    def test_crossed_conflict_citations(self):
        crossed = answer("conflict", claim("成都", ("old.log", 2)), claim("济南", ("资料.txt", 1)))
        self.records["cases"][0]["reply"] = json.dumps(crossed)
        result = self.score()["cases"]["q3"]
        self.assertEqual(result["exact_values"], 2)
        self.assertEqual(result["exact_value_and_citations"], 0)
        self.assertFalse(result["passed"])

    def test_invalid_cannot_score_as_missing(self):
        example = claim("成都", ("资料.txt", 1))
        for malformed in (None, "", '{"status":"answer","status":"missing","claims":[]}',
                          '{"status":"missing","claims":[], "extra":NaN}', "测" * 5500,
                          '{"status":"missing","claims":[]} text', "\udcff", "[" * 1500,
                          json.dumps(answer("missing", example)), json.dumps(answer("conflict", example)),
                          json.dumps(answer("answer", example, example)),
                          json.dumps(answer("answer", claim("成都", ("资料.txt", True)))),
                          json.dumps(answer("answer", claim("成都", ("资料.txt", 1), ("资料.txt", 1))))):
            self.records["cases"][1]["reply"] = malformed
            result = self.score()
            self.assertEqual(result["errors"], 1)
            self.assertNotIn("predicted", result["cases"]["q2"])
            self.assertFalse(result["strict_suite_passed"])

    def test_call_error_no_retry_no_denominator_reduction(self):
        callback = Mock(side_effect=TimeoutError("never print this"))
        self.records = qa.collect(self.inputs, provider=callback)
        self.assertEqual(callback.call_count, 3)
        self.assertNotIn("never print", str(self.records))
        self.records["cases"].pop()
        result = self.score()
        self.assertEqual(result["errors"], 3)
        self.assertEqual(result["cases"]["q3"]["error"], "not_recorded")
        self.assertEqual(result["cases"]["q2"]["error"], "unavailable")

    def test_replay_on_edited_case_fails_only_that_case(self):
        self.inputs["cases"][1]["files"][0]["text"] += "edited\n"
        result = self.score()
        self.assertEqual(result["cases"]["q2"]["error"], "request_mismatch")
        self.assertTrue(result["cases"]["q1"]["passed"])
        self.assertTrue(result["cases"]["q3"]["passed"])

    def test_bad_batch_rejected_before_provider_dispatch(self):
        for bad in ({"status": "answer"}, {"files": self.inputs["cases"][0]["files"][:2]},
                    {"id": "q1"}, {"question": self.inputs["cases"][0]["question"]}):
            data = deepcopy(self.inputs)
            data["cases"][-1].update(bad)
            callback = Mock()
            with self.assertRaises(ValueError):
                qa.collect(data, provider=callback)
            callback.assert_not_called()

    def test_invalid_rubric_or_extra_response_rejected(self):
        self.gold["cases"][0]["claims"][0]["value"] = "not in documents"
        with self.assertRaises(ValueError):
            self.score()
        self.gold["cases"][0]["claims"][0]["value"] = "上海"
        self.records["cases"].append(self.records["cases"][0])
        with self.assertRaises(ValueError):
            self.score()
        self.records["cases"][-1] = dict(self.records["cases"][0], id="extra")
        with self.assertRaises(ValueError):
            self.score()

    def test_no_single_mode_pass(self):
        for doc in [self.inputs, self.gold, self.records]:
            doc["cases"] = [r for r in doc["cases"] if r["id"] == "q2"]
        self.assertFalse(self.score()["strict_suite_passed"])

    def test_cli_prepare_score_and_error_exit_codes(self):
        with tempfile.TemporaryDirectory() as temp, redirect_stdout(StringIO()) as out, \
                redirect_stderr(StringIO()) as err:
            paths = [Path(temp) / name for name in ("input", "rubric", "records")]
            for path, obj in zip(paths, [self.inputs, self.gold, self.records]):
                path.write_bytes(qa.canonical(obj))
            self.assertEqual(qa.main(["prepare", str(paths[0])]), 0)
            self.assertEqual(json.loads(out.getvalue()), qa.prepare(self.inputs))
            command = ["score", *map(str, paths)]
            self.assertEqual(qa.main(command), 0)
            paths[2].write_bytes(b'{"cases":[]}')
            self.assertEqual(qa.main(command), 1)
            paths[2].write_bytes(b'{"cases":[],"cases":[]}')
            self.assertEqual(qa.main(command), 2)
            self.assertNotIn(temp, err.getvalue())


if __name__ == "__main__":
    unittest.main()

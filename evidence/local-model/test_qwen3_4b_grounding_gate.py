import unittest

from qwen3_4b_grounding_gate import A_OLD_REQUEST_SHA, assess, cases, digest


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


if __name__ == "__main__":
    unittest.main()

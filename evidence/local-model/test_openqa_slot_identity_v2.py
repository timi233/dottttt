"""Public synthetic calibration. No actual replies from a model."""
import copy
from hashlib import sha256
import json
import unittest

import openqa_runner as v1
import openqa_slot_identity_v2 as v2
from openqa_source_pack import SourceBytes, SourceReceipt, manifest_identity, SourceScopeIncomplete


NAME = "交接.txt"
TEXTS = ("代号 ORCHID\n\n方案 Maple\n", "代号 ORCHID\n\n方案 Cedar\n", "来源：例会归档\n")
ANSWER = {"status": "answer", "claims": [{"value": "ORCHID", "citations": [{"slot": 2, "line": 1}]}]}
MISSING = {"status": "missing", "claims": []}
CONFLICT = {"status": "conflict", "claims": [
    {"value": "Maple", "citations": [{"slot": 1, "line": 3}]},
    {"value": "Cedar", "citations": [{"slot": 2, "line": 3}]}]}


def sources(texts):
    blobs = tuple(SourceBytes(i, t.encode()) for i, t in enumerate(texts, 1))
    receipts = tuple(SourceReceipt(b.slot, NAME, len(b.payload), sha256(b.payload).hexdigest())
                     for b in blobs)
    return receipts, blobs, manifest_identity(receipts)


class SlotIdentityTest(unittest.TestCase):
    def setUp(self):
        self.args = sources(TEXTS)
        self.q = "只看第二份原件：代号是什么？"

    def pack(self, question):
        receipts, blobs, pin = self.args
        return v2.prepare_case(question, receipts, blobs, expected_manifest_sha256=pin)

    def score(self, wanted, proposed, *, question=None):
        q = self.q if question is None else question
        pin = self.pack(q)["request_sha256"]
        receipts, blobs, manifest_pin = self.args
        raw = json.dumps(proposed, ensure_ascii=False) if proposed is not None else None
        return v2.score_case(q, receipts, blobs, expected_manifest_sha256=manifest_pin,
                             rubric={"request_sha256": pin, "expected": wanted},
                             response={"request_sha256": pin, "reply": raw})

    def test_three_same_names_are_retained_and_v1_remains_disjoint(self):
        rows = self.pack(self.q)["request"]["originals"]
        self.assertEqual([(r["slot"], r["name"]) for r in rows], [(1, NAME), (2, NAME), (3, NAME)])
        self.assertEqual(rows[0]["lines"], ["代号 ORCHID", "", "方案 Maple"])
        with self.assertRaises(ValueError):
            v1.sources({"question": self.q, "files": [{"name": NAME, "text": t} for t in TEXTS]})

    def test_identical_literal_and_identical_line_in_wrong_slot_does_not_pass(self):
        self.assertTrue(self.score(ANSWER, ANSWER)["passed"])
        got = copy.deepcopy(ANSWER)
        got["claims"][0]["citations"][0]["slot"] = 1
        self.assertFalse(self.score(ANSWER, got)["passed"])

    def test_conflict_requires_both_alternatives_exactly(self):
        q = "两份对方案的记录是否有冲突？"
        self.assertTrue(self.score(CONFLICT, CONFLICT, question=q)["passed"])
        for proposed in (MISSING, {"status": "answer", "claims": CONFLICT["claims"][:1]},
                         dict(CONFLICT, claims=CONFLICT["claims"][:1])):
            self.assertFalse(self.score(CONFLICT, proposed, question=q)["passed"])
        wrong = copy.deepcopy(CONFLICT)
        wrong["claims"][1]["citations"][0]["line"] = 2
        self.assertFalse(self.score(CONFLICT, wrong, question=q)["passed"])

    def test_missing_requires_complete_originals_and_an_explicit_empty_answer(self):
        q = "这些材料写了负责人的手机号吗？"
        self.assertTrue(self.score(MISSING, MISSING, question=q)["passed"])
        for bad in (None, ANSWER, {"status": "missing", "claims": ANSWER["claims"]}):
            self.assertFalse(self.score(MISSING, bad, question=q)["passed"])
        # All fit individually, but exceed the complete three-file snapshot budget.
        self.args = sources(("A" * 6000,) * 3)
        with self.assertRaises(SourceScopeIncomplete):
            self.pack(q)

    def test_rubric_and_reply_are_bound_to_original_order_and_question(self):
        old = self.pack(self.q)["request_sha256"]
        receipts, blobs, pin = sources((TEXTS[1], TEXTS[0], TEXTS[2]))
        stale = {"request_sha256": old, "reply": json.dumps(ANSWER)}
        new = v2.prepare_case(self.q, receipts, blobs, expected_manifest_sha256=pin)["request_sha256"]
        self.assertNotEqual(old, new)
        def score_with_gold_pin(gold):
            return v2.score_case(self.q, receipts, blobs, expected_manifest_sha256=pin,
                                 rubric={"request_sha256": gold, "expected": ANSWER}, response=stale)

        with self.assertRaises(ValueError):
            score_with_gold_pin(old)
        self.assertEqual(score_with_gold_pin(new)["error"], "request_mismatch")
        self.assertNotEqual(old, self.pack(self.q + "（修改）")["request_sha256"])

    def test_reject_legacy_basename_boolean_slot_repeated_ref_and_wrong_line(self):
        for refs in ([{"file": NAME, "line": 1}], [{"slot": True, "line": 1}],
                     [{"slot": 2, "line": 1}] * 2, [{"slot": 2, "line": 3}]):
            got = {"status": "answer", "claims": [{"value": "ORCHID", "citations": refs}]}
            self.assertFalse(self.score(ANSWER, got)["passed"])


if __name__ == "__main__":
    unittest.main()

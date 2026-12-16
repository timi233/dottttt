"""Strict all-or-nothing synthetic acceptance and no-draft-leak controls."""
import copy
import json
import unittest

from openqa_negative_verifier import FILES
from openqa_slot_acceptance import FIXTURE, accept


def span(file, line, *, identifier=True):
    text = FILES[file][line - 1]
    start = text.index("HARBOR-17") if identifier else 0
    end = start + len("HARBOR-17") if identifier else len(text)
    return {"file": file, "line": line, "start": start, "end": end}


def reply():
    return {"fixture": FIXTURE, "answers": [
        {"slot": "rollout", "value_span": span("dispatch.txt", 2), "context_spans": []},
        {"slot": "transfer", "value_span": span("handoff.txt", 1),
         "context_spans": [span("handoff.txt", 2, identifier=False)]},
    ]}


class SlotAcceptanceTests(unittest.TestCase):
    def accept(self, obj):
        return accept(json.dumps(obj, ensure_ascii=False))

    def withheld(self, result):
        self.assertEqual(result, {
            "status": "withheld", "reason": "The complete answer could not be verified.",
        })
        self.assertNotIn("HARBOR-17", json.dumps(result))

    def test_both_answers_only_from_the_original_exact_spans(self):
        chosen = reply()
        chosen["answers"].reverse()
        result = self.accept(chosen)
        self.assertEqual(result, {"status": "verified_fixture", "answers": [
            {"slot": "rollout", "value": "HARBOR-17", "sources": [
                {"file": "dispatch.txt", "line": 2, "quote": FILES["dispatch.txt"][1]},
            ]},
            {"slot": "transfer", "value": "HARBOR-17", "sources": [
                {"file": "handoff.txt", "line": 1, "quote": FILES["handoff.txt"][0]},
                {"file": "handoff.txt", "line": 2, "quote": FILES["handoff.txt"][1]},
            ]},
        ]})

    def test_two_question_mock_one_valid_one_wrong_reference_yields_no_subanswer(self):
        selected = reply()
        self.assertEqual(self.accept(selected)["status"], "verified_fixture")
        partial = copy.deepcopy(selected)
        # Same value and a valid physical span, but from a different slot's
        # source. The untouched first subanswer is not released either.
        partial["answers"][1]["value_span"] = span("dispatch.txt", 2)
        self.assertEqual(partial["answers"][0], selected["answers"][0])
        self.withheld(self.accept(partial))

    def test_other_same_value_and_missing_context_do_not_get_repaired(self):
        for operation in ("archive", "draft", "missing_context", "sliced_context",
                          "duplicate_context", "swapped", "partial_identifier"):
            with self.subTest(operation=operation):
                chosen = reply()
                first, second = chosen["answers"]
                if operation == "archive":
                    first["value_span"] = span("archive.txt", 1)
                elif operation == "draft":
                    first["value_span"] = span("dispatch.txt", 1)
                elif operation == "missing_context":
                    second["context_spans"].clear()
                elif operation == "sliced_context":
                    second["context_spans"][0]["start"] += 1
                elif operation == "duplicate_context":
                    second["context_spans"] *= 2
                elif operation == "swapped":
                    first["value_span"], second["value_span"] = second["value_span"], first["value_span"]
                else:
                    second["value_span"]["end"] -= 1
                self.withheld(self.accept(chosen))

    def test_unknown_slot_source_scope_offset_and_inline_draft_fail_closed(self):
        for operation in ("wrong_fixture", "unknown_slot", "duplicate_slot",
                          "unknown_file", "boolean_offset", "extra_value", "candidate_quote"):
            with self.subTest(operation=operation):
                chosen = reply()
                first, second = chosen["answers"]
                if operation == "wrong_fixture":
                    chosen["fixture"] = "cross-fixture"
                elif operation == "unknown_slot":
                    first["slot"] = "unasked"
                elif operation == "duplicate_slot":
                    second["slot"] = "rollout"
                elif operation == "unknown_file":
                    first["value_span"]["file"] = "../secret.txt"
                elif operation == "boolean_offset":
                    first["value_span"]["start"] = True
                elif operation == "extra_value":
                    second["value"] = "UNVERIFIED_DRAFT"
                else:
                    second["value_span"]["quote"] = "UNVERIFIED_DRAFT"
                self.withheld(self.accept(chosen))

    def test_malformed_and_extra_output_receive_same_neutral_reason(self):
        good = json.dumps(reply())
        for text in (None, good + "}", good + " UNVERIFIED_DRAFT",
                     '{"fixture":"earlier",' + good[1:], "[" * 1400, "x" * 8193,
                     '{"fixture":NaN,"answers":[]}'):
            with self.subTest(text=str(text)[:48]):
                self.withheld(accept(text))


if __name__ == "__main__":
    unittest.main()

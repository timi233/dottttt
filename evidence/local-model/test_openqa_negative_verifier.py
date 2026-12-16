"""Synthetic positive and negative controls; no product or model client."""
import copy
import json
import unittest

from openqa_negative_verifier import FILES, verify


def _source(filename, line):
    return {"file": filename, "line": line, "quote": FILES[filename][line - 1]}


def _good():
    return {"claims": [
        {"question": "rollout", "value": "HARBOR-17", "sources": [_source("dispatch.txt", 2)]},
        {"question": "transfer", "value": "HARBOR-17",
         "sources": [_source("handoff.txt", 1), _source("handoff.txt", 2)]},
    ]}


class NegativeVerifierTests(unittest.TestCase):
    def score(self, payload):
        return verify(json.dumps(payload, ensure_ascii=False))

    def test_complete_original_evidence_passes(self):
        self.assertTrue(self.score(_good())["fixture_passed"])

    def test_repaired_quote_is_not_verbatim(self):
        payload = _good()
        source, = payload["claims"][0]["sources"]
        for replacement in (source["quote"].replace("  ", " "),
                            source["quote"].replace("’", "'"),
                            source["quote"].replace("CURRENT ", ""),
                            source["quote"] + " "):
            with self.subTest(replacement=replacement):
                candidate = copy.deepcopy(payload)
                candidate["claims"][0]["sources"][0]["quote"] = replacement
                result = self.score(candidate)
                checks = result["checks"]["rollout"]
                self.assertTrue(checks["literal_span_present"])
                self.assertTrue(checks["source_set_matches_subquestion"])
                self.assertFalse(checks["quotes_exact"])
                self.assertFalse(result["fixture_passed"])

    def test_valid_value_and_quote_from_wrong_file_fail(self):
        payload = _good()
        payload["claims"][0]["sources"] = [_source("archive.txt", 1)]
        result = self.score(payload)
        self._incorrect_source(result, "rollout")

    def test_valid_value_and_quote_from_wrong_line_fail(self):
        payload = _good()
        payload["claims"][0]["sources"] = [_source("dispatch.txt", 1)]
        self._incorrect_source(self.score(payload), "rollout")

    def test_swapped_subquestion_evidence_fails_both(self):
        payload = _good()
        first, second = payload["claims"]
        first["sources"], second["sources"] = second["sources"], first["sources"]
        result = self.score(payload)
        self._incorrect_source(result, "rollout")
        self._incorrect_source(result, "transfer")

    def test_quote_with_value_cannot_replace_missing_context(self):
        payload = _good()
        payload["claims"][1]["sources"].pop()
        self._incorrect_source(self.score(payload), "transfer")

    def test_no_parse_repair_or_discard_of_extra_prose(self):
        valid_json = json.dumps(_good())
        for raw in (valid_json + "}", valid_json + "\nA second assertion.",
                    '{"claims":[],"claims":' + json.dumps(_good()["claims"]) + "}",
                    '{"claims":NaN}', "[" * 1300, "x"*8193):
            with self.subTest(raw=raw[:40]):
                result = verify(raw)
                self.assertEqual(result["error"], "invalid_or_incomplete_reply")
                self.assertFalse(result["fixture_passed"])

    def test_unscored_claims_do_not_sneak_through(self):
        for bad in ("duplicate", "unknown", "missing", "extra_prose_field", "duplicate_source", "bool_line"):
            with self.subTest(bad=bad):
                payload = _good()
                if bad == "duplicate":
                    payload["claims"][1]["question"] = "rollout"
                elif bad == "unknown":
                    payload["claims"][1]["question"] = "unasked"
                elif bad == "missing":
                    payload["claims"].pop()
                elif bad == "extra_prose_field":
                    payload["summary"] = "A third unverified claim."
                elif bad == "duplicate_source":
                    payload["claims"][1]["sources"][1] = payload["claims"][1]["sources"][0]
                else:
                    payload["claims"][0]["sources"][0]["line"] = True
                self.assertFalse(self.score(payload)["fixture_passed"])

    def _incorrect_source(self, result, question):
        checks = result["checks"][question]
        self.assertTrue(checks["quotes_exact"])
        self.assertTrue(checks["literal_span_present"])
        self.assertTrue(checks["value_matches_rubric"])
        self.assertFalse(checks["source_set_matches_subquestion"])
        self.assertFalse(checks["claim_passed"])
        self.assertFalse(result["fixture_passed"])


if __name__ == "__main__":
    unittest.main()

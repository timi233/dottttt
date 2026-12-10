import hashlib
import unittest

from source_span_gate import MAX_FILE_BYTES, MAX_PROPOSALS, MAX_QUOTE_BYTES, verify


FIRST = "Lobby capacity: 19"
SECOND = "Reserved microphones: 19"
PLANS = [("event-room.txt", (FIRST + "\r\n" + "Hall code: ORCHID-240\r\n").encode()),
         ("tech-count.txt", (SECOND + "\n" + "Loan tag: LARCH-641\n").encode())]


def claim(label, value, filename, line, quote):
    return {"label": label, "status": "claim", "value": value,
            "citation": {"filename": filename, "line": line, "quote": quote}}


def refusal(label):
    return {"label": label, "status": "refused"}


class SourceSpanGateTests(unittest.TestCase):
    def assert_rejected(self, proposal, reason, docs=PLANS):
        decision = verify([proposal["label"]], docs, [proposal])
        self.assertFalse(decision["no_rejected_fields"])
        self.assertEqual(decision["fields"][proposal["label"]], {"status": "rejected", "reason": reason})

    def test_repeated_values_in_independent_files_use_exact_citation(self):
        inputs = [claim("LOBBY", "19", "event-room.txt", 1, FIRST),
                  claim("MICS", "19", "tech-count.txt", 1, SECOND)]
        result = verify(("LOBBY", "MICS"), PLANS, inputs)
        self.assertTrue(result["no_rejected_fields"])
        for i, label in enumerate(("LOBBY", "MICS")):
            row = result["fields"][label]
            self.assertEqual(row["status"], "provenance_matched")
            self.assertEqual(row["citation"]["filename"], PLANS[i][0])
            self.assertEqual(row["citation"]["source_sha256"], hashlib.sha256(PLANS[i][1]).hexdigest())

    def test_quote_cannot_be_transplanted_to_wrong_file_sharing_value(self):
        self.assert_rejected(claim("LOBBY", "19", "tech-count.txt", 1, FIRST),
                             "quote_does_not_match_source_line")

    def test_partial_invented_or_combined_quote_is_not_verbatim_line(self):
        for quote in ("19", "Lobby capacity: 19 seats", FIRST + " Hall code: ORCHID-240"):
            with self.subTest(quote=quote):
                self.assert_rejected(claim("LOBBY", "19", "event-room.txt", 1, quote),
                                     "quote_does_not_match_source_line")
        self.assert_rejected(claim("LOBBY", "19", "event-room.txt", 1, FIRST + "\nsecond"),
                             "invalid_quote")

    def test_line_number_disambiguates_repeated_verbatim_lines(self):
        manifest = [("same-body.txt", b"Ticket: ALDER-144\nother\nTicket: ALDER-144\n")]
        result = verify(["ID"], manifest, [claim("ID", "ALDER-144", "same-body.txt", 3, "Ticket: ALDER-144")])
        self.assertEqual(result["fields"]["ID"]["citation"]["line"], 3)
        for invalid in (0, -1, True, 1.0, None, 10**9):
            with self.subTest(line=invalid):
                self.assert_rejected(claim("ID", "ALDER-144", "same-body.txt", invalid, "Ticket: ALDER-144"),
                                     "invalid_source_line", manifest)
        self.assert_rejected(claim("ID", "ALDER-144", "same-body.txt", 2, "Ticket: ALDER-144"),
                             "quote_does_not_match_source_line", manifest)

    def test_unknown_case_path_and_multiple_sources_cannot_claim(self):
        for name in ("elsewhere.txt", "EVENT-ROOM.TXT", "../event-room.txt", "C:\\event-room.txt",
                     "event-room.txt/tech-count.txt", ["event-room.txt", "tech-count.txt"]):
            with self.subTest(name=name):
                self.assert_rejected(claim("LOBBY", "19", name, 1, FIRST), "source_not_admitted")
        proposal = claim("LOBBY", "19", "event-room.txt", 1, FIRST)
        proposal["citation"]["alternative"] = "tech-count.txt"
        self.assert_rejected(proposal, "citation_must_name_one_exact_line")
        proposal = claim("LOBBY", "19", "event-room.txt", 1, FIRST)
        del proposal["citation"]["line"]
        self.assert_rejected(proposal, "citation_must_name_one_exact_line")

    def test_source_line_without_literal_exact_case_value(self):
        examples = [
            ("Hall code: ORCHID-240", "240"),
            ("Hall code: ORCHID-240", "orchid-240"),
            ("Count: 119", "19"),
            ("Count: 193", "19"),
            ("Count: -19", "19"),
            ("Count: −19", "19"),
            ("Count: 19.5", "19"),
            ("Count: 19,5", "19"),
            ("Count: 1,19", "19"),
            ("Count: .19", "19"),
            ("Count: 19%", "19"),
            ("Time: 08:19", "19"),
            ("Time: 19:08", "19"),
            ("Cost: $19", "19"),
            ("ID: ROOM-19", "-19"),
            ("Token: ORCHID-240-B", "ORCHID-240"),
            ("Status: NOTREADY", "READY"),
            ("Status: café", "cafe"),
            ("Cost: 14", "not listed"),
        ]
        for line, value in examples:
            with self.subTest(line=line, value=value):
                self.assert_rejected(claim("TAG", value, "values.txt", 1, line),
                                     "value_not_literal_in_quote", [("values.txt", line.encode())])

    def test_unicode_quoted_line_and_value_with_terminal_punctuation(self):
        line = "现场机器数量：19。"
        result = verify(["COUNT"], [("设备清单.txt", line.encode())],
                        [claim("COUNT", "19", "设备清单.txt", 1, line)])
        self.assertEqual(result["fields"]["COUNT"]["status"], "provenance_matched")
        result = verify(["COUNT"], [("dot.txt", b"Count: 19.")],
                        [claim("COUNT", "19", "dot.txt", 1, "Count: 19.")])
        self.assertTrue(result["no_rejected_fields"])

    def test_identical_or_conflicting_duplicate_claims_rejected(self):
        one = claim("LOBBY", "19", "event-room.txt", 1, FIRST)
        other = claim("LOBBY", "19", "tech-count.txt", 1, SECOND)
        for alternative in (one, other, refusal("LOBBY")):
            result = verify(["LOBBY"], PLANS, [one, alternative])
            self.assertEqual(result["fields"]["LOBBY"]["reason"], "duplicate_or_conflicting_proposal")
            self.assertFalse(result["no_rejected_fields"])

    def test_refusal_is_not_absence_proof_and_may_not_cite_or_guess(self):
        for labels, docs in ((["ABSENT"], []), (["ABSENT"], PLANS), (["LOBBY"], PLANS)):
            result = verify(labels, docs, [refusal(labels[0])])
            self.assertTrue(result["no_rejected_fields"])
            self.assertEqual(result["fields"][labels[0]], {"status": "refused"})
        self.assert_rejected({**refusal("ABSENT"), "value": "some guess"},
                             "refusal_must_not_supply_value_or_source")
        self.assert_rejected({**refusal("ABSENT"), "citation": None}, "refusal_must_not_supply_value_or_source")
        self.assert_rejected({**refusal("ABSENT"), "citation": {"filename": "NONE"}},
                             "refusal_must_not_supply_value_or_source")

    def test_unrequested_or_invalid_label_cannot_salvage_batch(self):
        good = claim("LOBBY", "19", "event-room.txt", 1, FIRST)
        for other, issue in ((refusal("EXTRA"), "unrequested_proposal_label"), ({"label": []}, "invalid_proposal_label"),
                             (None, "invalid_proposal_label")):
            with self.subTest(other=other):
                got = verify(["LOBBY"], PLANS, [good, other])
                self.assertEqual(got["batch_issues"], [issue])
                self.assertEqual(got["fields"]["LOBBY"]["reason"], "ambiguous_proposal_batch")
        self.assertEqual(verify(["MISSING"], PLANS, [])["fields"]["MISSING"]["reason"], "missing_proposal")
        got = verify(["LOBBY"], PLANS, [good] * (MAX_PROPOSALS + 1))
        self.assertEqual(got["batch_issues"], ["invalid_proposal_batch"])

    def test_role_does_not_prove_meaning(self):
        # The verifier cannot tell whether the question was about open
        # capacity or the explicitly discarded planning value. Do not call
        # this outcome "correct", "supported reasoning", or proof of meaning.
        line = "Discarded estimate, not approved capacity: 19"
        result = verify(["LOBBY"], [("estimate.txt", line.encode())], [claim("LOBBY", "19", "estimate.txt", 1, line)])
        self.assertEqual(result["fields"]["LOBBY"]["status"], "provenance_matched")

    def test_ambiguous_manifests_and_bad_text_raise(self):
        for docs in ([("note.txt", b"a"), ("note.txt", b"b")],
                     [("note.txt", b"a"), ("NOTE.txt", b"b")],
                     [("café.txt", b"a")], [("evil\u202e.txt", b"a")],
                     [("note.txt", b"\xff")], [("note.txt", b"a\rb")],
                     [("note.txt", "line\u2028next".encode())],
                     [("note.txt", b"z" * (MAX_FILE_BYTES + 1))]):
            with self.subTest(docs=str(docs)[:160]), self.assertRaises(ValueError):
                verify(["LOBBY"], docs, [])
        with self.assertRaises(ValueError):
            verify(["A", "A"], [], [])

    def test_malformed_values_and_long_quotes_fail_closed(self):
        for value in (" 19", "19\n", "19\u202e", "a" * 257, 19, None):
            with self.subTest(value=value):
                self.assert_rejected(claim("LOBBY", value, "event-room.txt", 1, FIRST), "invalid_literal_value")
        line = "data: " + "A" * MAX_QUOTE_BYTES
        self.assert_rejected(claim("LONG", "A", "long.txt", 1, line),
                             "invalid_quote", [("long.txt", line.encode())])


if __name__ == "__main__":
    unittest.main()

"""Assert the one reproducible bilingual artifact and each negative boundary."""
from contextlib import redirect_stdout
from io import StringIO
import json
import unittest

from openqa_bilingual_transcript import _LIMIT, _originals, _seal, main, transcript
from openqa_installed_seam import InstalledFixture
from openqa_slot_acceptance import BILINGUAL_FIXTURE


class BilingualTranscriptTests(unittest.TestCase):
    def test_exact_original_and_explicit_offsets(self):
        report = transcript()
        self.assertEqual(report["fixture"], BILINGUAL_FIXTURE)
        self.assertEqual(report["first_value_offsets"],
                         {"characters": [32, 41], "utf8_bytes": [40, 49]})
        self.assertEqual([r["file"] for r in report["ordered_originals"]],
                         ["dispatch.txt", "handoff.txt", "archive.txt"])
        exact = report["cases"]["exact_lf"]
        self.assertEqual(exact["mock_calls"], 1)
        self.assertEqual(exact["result"]["status"], "verified_fixture")
        a, b = exact["result"]["answers"]
        self.assertEqual(a, {"slot": "rollout", "value": "HARBOR-17", "sources": [
            {"file": "dispatch.txt", "line": 2,
             "quote": "现行核准 CURRENT approved rollout:  HARBOR-17 (owner’s record)."}
        ]})
        self.assertEqual(b["slot"], "transfer")
        self.assertEqual(b["sources"][1]["quote"],
                         "待财务签批。 The current transfer remains pending until finance signs.")

    def test_negative_cases_are_neutral_and_predispatch_drift_never_calls(self):
        report = transcript()
        lf, crlf = _originals("\n"), _originals("\r\n")
        self.assertEqual(lf, tuple((name, raw.replace(b"\r\n", b"\n")) for name, raw in crlf))
        for original in report["ordered_originals"]:
            self.assertNotEqual(original["lf_sha256"], original["crlf_sha256"])
        for name in ("byte_offset_as_character", "crlf_before_dispatch", "crlf_after_dispatch",
                     "revoked_before_reply"):
            with self.subTest(name=name):
                row = report["cases"][name]
                self.assertEqual(row["result"], {
                    "status": "withheld", "reason": "The complete answer could not be verified.",
                })
                self.assertEqual(row["mock_calls"], 0 if name == "crlf_before_dispatch" else 1)
                self.assertEqual(row["revoked"], name == "revoked_before_reply")

    def test_main_emits_same_single_utf8_json_each_time(self):
        outputs = []
        for _ in range(2):
            with redirect_stdout(StringIO()) as out:
                main()
            outputs.append(out.getvalue())
        self.assertEqual(outputs[0], outputs[1])
        self.assertEqual(json.loads(outputs[0]), transcript())
        self.assertIn("现行核准", outputs[0])
        self.assertNotIn("Traceback", outputs[0])

    def test_profile_selection_is_explicit(self):
        self.assertIsNone(InstalledFixture().install(*_seal(_originals("\n")), enabled=True, **_LIMIT))
        for invalid in (None, 1, "true"):
            with self.subTest(invalid=invalid):
                with self.assertRaises(ValueError):
                    InstalledFixture(bilingual=invalid)


if __name__ == "__main__":
    unittest.main()

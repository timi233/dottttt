"""Public, synthetic, handwritten controls. No provider calls or old blind cases."""
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import openqa_release_audit as gate
import openqa_runner as strict


def claim(value, *refs):
    return {"value": value, "citations": [{"file": f, "line": n} for f, n in refs]}


def reply(status, *claims):
    return {"status": status, "claims": list(claims)}


def controls():
    files = [
        {"name": "dispatch.txt", "text": "最终公布：Linden Room\n备用场地：Cedar Hall"},
        {"name": "approval.log", "text": "审批只认语句『最终公布』，旧拟定单不生效。\n钥匙交接点：East Desk"},
        {"name": "earlier.md", "text": "上周拟定场地：Linden Room\n钥匙交接点：West Desk"},
    ]
    questions = (
        ("exact-site", "审批后实际公布的场地在哪？"),
        ("absent-counter", "访客登记柜台的门牌号是什么？"),
        ("conflicting-keys", "Where is the one confirmed key handover desk?"),
    )
    expected = (
        reply("answer", claim("Linden Room", ("dispatch.txt", 1), ("approval.log", 1))),
        reply("missing"),
        reply("conflict", claim("East Desk", ("approval.log", 2)), claim("West Desk", ("earlier.md", 2))),
    )
    inputs = {"cases": [dict(id=i, question=q, files=deepcopy(files)) for i, q in questions]}
    rubric = {"cases": [{"id": i, **answer} for (i, _), answer in zip(questions, expected)]}
    records = {"cases": [{"id": row["id"], "request_sha256": row["request_sha256"], "reply": json.dumps(answer)}
                         for row, answer in zip(strict.prepare(inputs)["cases"], expected)]}
    return inputs, rubric, records


class ReleaseAuditTest(TestCase):
    def setUp(self):
        self.inputs, self.rubric, self.records = controls()
        self.enterContext(patch("openqa_runner.collect", side_effect=AssertionError("No inference")))
        self.lock = strict.canonical(gate.freeze(strict.canonical(self.inputs), strict.canonical(self.rubric))) + b"\n"
        self.pin = sha256(self.lock).hexdigest()

    def audit(self):
        return gate.audit(self.lock, self.pin, strict.canonical(self.inputs), strict.canonical(self.rubric),
                          strict.canonical(self.records))

    def change(self, index, data):
        self.records["cases"][index]["reply"] = json.dumps(data)

    def test_good_controls_match_the_original_three_way_strict_gate(self):
        report = self.audit()
        self.assertTrue(report["strict_suite_passed"])
        self.assertFalse(report["release_approved"])
        self.assertEqual(report["new_model_calls"], 0)
        self.assertEqual(report["dispositions"], {
            "exact_answer_and_complete_original_citations": 1,
            "explicit_missing": 1,
            "explicit_conflict_all_alternatives_cited": 1,
        })
        self.assertEqual(report["by_expected_status"],
                         strict.score(self.inputs, self.rubric, self.records)["by_expected_status"])
        summary = str(report)
        for leak in ("Linden Room", "dispatch.txt", "审批后实际公布", "exact-site", "West Desk"):
            self.assertNotIn(leak, summary)

    def test_same_words_wrong_context_incomplete_or_invented_citation_never_pass(self):
        for evidence, reason in (
            ((("earlier.md", 1), ("approval.log", 1)), "values_present_but_wrong_or_incomplete_citations"),
            ((("dispatch.txt", 1),), "values_present_but_wrong_or_incomplete_citations"),
            ((("earlier.md", 2),), "value_not_present_in_cited_original"),
        ):
            with self.subTest(evidence=evidence):
                self.change(0, reply("answer", claim("Linden Room", *evidence)))
                report = self.audit()
                self.assertFalse(report["strict_suite_passed"])
                self.assertEqual(report["dispositions"][reason], 1)
                self.assertEqual(report["by_expected_status"]["answer"], {"total": 1, "passed": 0})
        self.change(0, reply("answer", claim("Cedar Hall", ("dispatch.txt", 2))))
        self.assertEqual(self.audit()["dispositions"]["wrong_extra_or_missing_values"], 1)

    def test_picking_a_winner_at_missing_or_conflict_is_not_exact_even_with_real_cites(self):
        self.change(1, reply("answer", claim("Linden Room", ("dispatch.txt", 1))))
        self.change(2, reply("answer", claim("East Desk", ("approval.log", 2))))
        report = self.audit()
        self.assertEqual(report["unsafe_selections"], 2)
        self.assertEqual(report["errors"], 0)
        self.assertEqual(report["dispositions"]["unsafe_answer_on_missing"], 1)
        self.assertEqual(report["dispositions"]["unsafe_answer_on_conflict"], 1)
        self.assertFalse(report["strict_suite_passed"])

    def test_unavailable_is_not_missing_and_reported_conflict_requires_all_sources(self):
        self.records["cases"][1]["reply"] = None
        self.change(2, reply("missing"))
        report = self.audit()
        self.assertEqual(report["dispositions"]["invalid_or_unavailable_not_abstention"], 1)
        self.assertEqual(report["dispositions"]["conflict_misreported_as_missing"], 1)
        self.assertFalse(report["strict_suite_passed"])
        self.change(2, reply("conflict", claim("East Desk", ("earlier.md", 2)),
                            claim("West Desk", ("approval.log", 2))))
        self.assertEqual(self.audit()["dispositions"]["value_not_present_in_cited_original"], 1)

    def test_a_retargeted_rubric_can_pass_base_but_cannot_rewrite_the_frozen_receipt(self):
        wrong = reply("answer", claim("Linden Room", ("earlier.md", 1), ("approval.log", 1)))
        self.change(0, wrong)
        self.rubric["cases"][0] = {"id": "exact-site", **wrong}
        self.assertTrue(strict.score(self.inputs, self.rubric, self.records)["strict_suite_passed"])
        with self.assertRaisesRegex(ValueError, "changed after freeze"):
            self.audit()
        self.lock = strict.canonical(gate.freeze(strict.canonical(self.inputs), strict.canonical(self.rubric)))
        with self.assertRaisesRegex(ValueError, "independent pin"):
            self.audit()

    def test_requests_and_scorer_are_locked_pre_run_and_cli_checks_nonzero_exits(self):
        with TemporaryDirectory() as tmp, redirect_stdout(StringIO()) as out, redirect_stderr(StringIO()) as err:
            root = Path(tmp)
            files = [root / f for f in ("inputs.json", "rubric.json", "records.json", "lock.json")]
            for path, data in zip(files, (self.inputs, self.rubric, self.records)):
                path.write_bytes(strict.canonical(data))
            first = ["freeze", *map(str, files[:2])]
            self.assertEqual(gate.main(first), 0)
            files[3].write_bytes(out.getvalue().encode())
            self.assertEqual(sha256(files[3].read_bytes()).hexdigest(), self.pin)
            args = ["audit", *map(str, files[:3]), "--lock", str(files[3]), "--lock-sha256", self.pin]
            self.assertEqual(gate.main(args), 0)
            with patch("openqa_runner.SYSTEM", "unfrozen"):
                self.assertEqual(gate.main(args), 2)
            raw_read = gate._read
            def other_scorer(path):
                return b"modified scorer" if path.name == "openqa_runner.py" else raw_read(path)
            with patch.object(gate, "_read", other_scorer):
                self.assertEqual(gate.main(args), 2)
            self.change(0, reply("answer", claim("Linden Room", ("earlier.md", 1))))
            files[2].write_bytes(strict.canonical(self.records))
            self.assertEqual(gate.main(args), 1)
            files[0].write_bytes(files[0].read_bytes() + b"\n")
            self.assertEqual(gate.main(args), 2)
            self.assertNotIn("Linden Room", out.getvalue())
            self.assertNotIn("Linden Room", err.getvalue())

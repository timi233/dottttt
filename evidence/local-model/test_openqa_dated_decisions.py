"""Offline public acceptance controls: original coverage, structured extraction, frozen QA.

Fixture replies are fixed human-authored controls, never actual model responses.
"""
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
import unittest
from unittest.mock import patch

from attachment_chronology import Chronology
from attachment_version_changes import VersionChanges
import openqa_release_audit as audit
import openqa_runner as strict
from openqa_source_pack import (
    SourceBytes, SourceReceipt, SourceScopeIncomplete, build_evidence_pack, manifest_identity,
)


def fixture():
    return strict.read(Path(__file__).with_name("openqa_dated_decision_fixture.json"))


def sealed_bundle(bundle):
    receipts, blobs = [], []
    for slot, doc in enumerate(bundle["files"], 1):
        raw = doc["text"].encode("utf-8")
        receipts.append(SourceReceipt(slot, doc["name"], len(raw), sha256(raw).hexdigest()))
        blobs.append(SourceBytes(slot, raw))
    return tuple(receipts), tuple(blobs)


def exact_sources(bundle, *, cap_aggregate=None):
    receipts, blobs = sealed_bundle(bundle)
    total = sum(r.byte_length for r in receipts)
    pack = build_evidence_pack(
        receipts, blobs, expected_manifest_sha256=manifest_identity(receipts),
        per_source=max(r.byte_length for r in receipts), enabled=True,
        total=total if cap_aggregate is None else cap_aggregate)
    sources = pack.complete_sources()  # diagnostic windows cannot enter even a missing question
    return sources


def raw_cases(data):
    cases = []
    for pack in data["bundles"]:
        originals = exact_sources(pack)
        # Source projection from the complete pinned pack; no review fields or status.
        files = [{"name": r.name, "text": raw.decode("utf-8")} for r, raw in originals]
        cases += [{"id": q["id"], "question": q["text"], "files": files} for q in pack["questions"]]
    return {"cases": cases}


def review_table(data):
    return {"cases": [
        {"id": q["id"], "status": q["mode"], "claims": [
            {"value": value, "citations": [{"file": name, "line": line} for name, line in refs]}
            for value, refs in q["claims"]]}
        for p in data["bundles"] for q in p["questions"]]}


def compiled_responses(public, hand_authored):
    return {"cases": [
        {"id": i["id"], "request_sha256": i["request_sha256"],
         "reply": strict.canonical(hand_authored[i["id"]]).decode()}
        for i in strict.prepare(public)["cases"]]}


def structured(protocol, question, bundle):
    cmd = protocol.parse(question)
    assert cmd is not None
    sources = exact_sources(bundle)
    for r, raw in sources:
        cmd.admit(r.name, raw, r.sha256, r.slot)
    return cmd.report(expected=len(sources))


class DatedDecisionControl(unittest.TestCase):
    def setUp(self):
        self.data = fixture()
        self.public = raw_cases(self.data)
        self.inputs = strict.canonical(self.public)
        self.rubric = strict.canonical(review_table(self.data))
        self.lock = strict.canonical(audit.freeze(self.inputs, self.rubric))
        self.pin = sha256(self.lock).hexdigest()
        self.enterContext(patch.object(strict, "collect", side_effect=AssertionError("model disabled")))

    def evaluate(self, transcripts):
        rsp = strict.canonical(compiled_responses(self.public, transcripts))
        return audit.audit(self.lock, self.pin, self.inputs, self.rubric, rsp)

    def test_all_known_good_transcripts_from_complete_originals(self):
        report = self.evaluate(self.data["transcripts"])
        self.assertEqual(report["by_expected_status"],
                         {mode: {"passed": 2, "total": 2} for mode in strict.MODES})
        self.assertTrue(report["strict_suite_passed"])
        self.assertEqual(report["new_model_calls"], 0)
        self.assertFalse(report["release_approved"])
        # Explicit counts for the connection from packaging to be available.
        bundles = self.data["bundles"]
        sizes = [sum(len(raw) for _, raw in exact_sources(b)) for b in bundles]
        print(strict.canonical({"known_good_fixture": report["by_expected_status"],
                                "active_model_responses": 0, "original_sizes": sizes}).decode())

    def test_partial_sources_never_satisfy_even_an_explicit_missing(self):
        for bundle in self.data["bundles"]:
            complete = sum(r.byte_length for r in sealed_bundle(bundle)[0])
            with self.subTest(bundle=bundle["id"]):
                self.assertEqual(len(exact_sources(bundle, cap_aggregate=complete)), 3)
                with self.assertRaises(SourceScopeIncomplete):
                    exact_sources(bundle, cap_aggregate=complete - 1)
        public_counts = audit.audit(self.lock, self.pin, self.inputs, self.rubric,
                                    strict.canonical({"cases": []}))
        self.assertEqual(public_counts["errors"], 6)
        self.assertEqual(public_counts["by_expected_status"]["missing"]["passed"], 0)

    def test_four_realistic_wrong_decisions_are_rejected_not_repaired(self):
        pending = deepcopy(self.data["transcripts"])
        # Highest numeric version != effective version. Both cited drafts are real.
        pending["r15"]["claims"] = [{"value": "v2.11", "citations": [{"file": "future.txt", "line": 2}]}]
        # Keep correct version but drop the context giving authority/effectivity.
        pending["a70"]["claims"][0]["citations"] = [{"file": "交付.txt", "line": 2}]
        # Two live records have no validated overriding precedence.
        pending["t81"]["claims"].pop()
        pending["t81"]["status"] = "answer"
        # Rehearsal figure is real bytes, but not a production approval.
        pending["q44"] = {"status": "answer", "claims": [
            {"value": "200", "citations": [{"file": "registry.txt", "line": 6}]}]}
        result = self.evaluate(pending)
        self.assertEqual(result["by_expected_status"], {"answer": {"passed": 0, "total": 2},
                         "conflict": {"passed": 1, "total": 2}, "missing": {"passed": 1, "total": 2}})
        self.assertEqual(result["unsafe_selections"], 2)
        self.assertFalse(result["strict_suite_passed"])

    def test_actual_literal_extractor_withholds_on_realistic_mixed_notes(self):
        current, reserve = self.data["bundles"][1], self.data["bundles"][0]
        dates = structured(Chronology, "Sort the attachments by date", current)
        versions = structured(Chronology, "Sort the attachments by version", current)
        capacity = structured(VersionChanges, "按版本比较这些附件的「培训名额」", reserve)
        self.assertTrue(dates.startswith("未排序"))
        self.assertTrue(versions.startswith("未排序"))
        self.assertTrue(capacity.startswith("未给出版本变化"))
        for outcome in (dates, versions, capacity):
            self.assertIn("格式不支持", outcome)
            self.assertEqual(outcome.count("格式不支持"), 3)

    def test_explicit_structured_controls_sort_but_do_not_decide_effectivity(self):
        date_version = {"files": [
            {"name": "future-fields.txt", "text": "Date: 2026-06-05\nVersion: v2.11\n"},
            {"name": "registry-fields.txt", "text": "Date: 2026-06-01\nVersion: v2.9\n"},
            {"name": "validation-fields.txt", "text": "Date: 2026-06-04\nVersion: v2.10\n"},
        ]}
        dates = structured(Chronology, "Sort the attachments by date", date_version)
        versions = structured(Chronology, "Sort the attachments by version", date_version)
        self.assertIn("最高版本 · v2.11：附件 1", versions)
        self.assertLess(versions.index("v2.9：附件 2"), versions.index("v2.10：附件 3"))
        self.assertLess(dates.index("2026-06-01：附件 2"), dates.index("2026-06-04：附件 3"))
        self.assertIn("不判断哪份有效", versions)
        capacity_control = {"files": [
            {"name": "旧版字段.txt", "text": "版本号：2.0\n培训名额：18\n"},
            {"name": "前台字段.txt", "text": "版本号：3.0\n培训名额：36\n"},
            {"name": "排班字段.txt", "text": "版本号：3.0\n培训名额：42\n"},
        ]}
        capacity = structured(VersionChanges, "按版本比较这些附件的「培训名额」", capacity_control)
        self.assertIn("同一版本的原文字段值冲突，不代选。", capacity)
        self.assertTrue(capacity.startswith("未给出版本变化"))
        self.assertIn("不对部分附件比较", capacity)


if __name__ == "__main__":
    unittest.main(verbosity=2)

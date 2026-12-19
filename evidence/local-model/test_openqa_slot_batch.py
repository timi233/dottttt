"""CLI calibration only: no inference, environment settings or downloads."""
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


class SlotBatchTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = Path(tmp.name)
        self.inputs = {"cases": [
            {"id": key, "question": key + "?", "files": [
                {"name": "重复.txt", "text": s} for s in ("NORTH\nALPHA", "NORTH\nBETA", "SEAL")]}
            for key in ("privateAnswer", "privateAbsent", "privateConflict")]}
        self.write("i", self.inputs)
        prep = self.run_cli("prepare", "i")
        self.assertEqual(prep.returncode, 0, prep.stderr)
        self.plan = json.loads(prep.stdout)["cases"]
        self.assertNotIn("expected", prep.stdout)
        self.assertTrue(all("id" not in r["request"] for r in self.plan))
        self.expected = [
            {"status": "answer", "claims": [self.claim("NORTH", 2, 1)]},
            {"status": "missing", "claims": []},
            {"status": "conflict", "claims": [self.claim("ALPHA", 1, 2), self.claim("BETA", 2, 2)]}]
        self.gold = {"cases": [dict(id=p["id"], request_sha256=p["request_sha256"], expected=e)
                               for p, e in zip(self.plan, self.expected, strict=True)]}
        self.rows = [dict(id=p["id"], request_sha256=p["request_sha256"], reply=json.dumps(e))
                     for p, e in zip(self.plan, self.expected, strict=True)]
        self.pin_i, self.pin_g = self.write("i", self.inputs), self.write("g", self.gold)

    @staticmethod
    def claim(value, slot, line):
        return {"value": value, "citations": [{"slot": slot, "line": line}]}

    def write(self, file, data):
        b = json.dumps(data, ensure_ascii=False).encode()
        (self.d / file).write_bytes(b)
        return sha256(b).hexdigest()

    def run_cli(self, *args):
        script = Path(__file__).resolve().with_name("openqa_slot_batch.py")
        return subprocess.run([sys.executable, "-BS", str(script), *args], cwd=self.d,
                              capture_output=True, text=True, check=False, timeout=10)

    def check(self, rows):
        self.write("r", {"cases": rows})
        out = self.run_cli("audit", "i", "g", "r", "--inputs-sha256", self.pin_i,
                           "--rubric-sha256", self.pin_g)
        for private in ("NORTH", "privateAnswer", "重复.txt", "SEAL", self.plan[0]["request_sha256"]):
            self.assertNotIn(private, out.stdout + out.stderr)
        return out

    def test_strict_full_success_is_only_saved_reply_score(self):
        got = self.check(self.rows[::-1])
        self.assertEqual(got.returncode, 0, got.stderr)
        data = json.loads(got.stdout)
        self.assertTrue(all(v == {"total": 1, "passed": 1} for v in data["by_expected_status"].values()))
        self.assertFalse(data["model_identity_verified"])
        self.assertFalse(data["release_approved"])

    def test_missing_receipt_and_wrong_slot_remain_in_denominator(self):
        self.expected[0]["claims"][0]["citations"][0]["slot"] = 1
        self.rows[0]["reply"] = json.dumps(self.expected[0])
        got = self.check([self.rows[0], self.rows[2]])
        self.assertEqual(got.returncode, 1, got.stderr)
        data = json.loads(got.stdout)
        self.assertEqual(data["errors"], {"not_recorded": 1})
        self.assertEqual([data["by_expected_status"][k]["passed"] for k in ("answer","missing","conflict")],
                         [0, 0, 1])

    def test_posthoc_gold_and_changed_inputs_refuse_a_report(self):
        self.expected[0]["claims"][0]["citations"][0]["slot"] = 1
        self.write("g", self.gold)
        got = self.check(self.rows)
        self.assertEqual((got.returncode, got.stdout), (2, ""))
        self.expected[0]["claims"][0]["citations"][0]["slot"] = 2
        self.write("g", self.gold)
        self.inputs["cases"][0]["files"].reverse()
        self.write("i", self.inputs)
        got = self.check(self.rows)
        self.assertEqual((got.returncode, got.stdout), (2, ""))

    def test_extra_or_duplicate_case_cannot_replace_a_missing_case(self):
        got = self.check(self.rows[:1] * 2)
        self.assertEqual((got.returncode, got.stdout), (2, ""))
        self.rows[0]["id"] = "extra"
        got = self.check(self.rows)
        self.assertEqual((got.returncode, got.stdout), (2, ""))

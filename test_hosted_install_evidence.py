from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from evidence.desktop import hosted_install_evidence as host

COMMIT, TREE = "a" * 40, "b" * 40


def controls():
    runs = []
    for i, (role, expectations) in enumerate(host.ROLE_STEPS.items(), 1):
        jobs = []
        for j, (name, required) in enumerate(expectations.items(), 1):
            jobs.append({"id": 1000 + i * 10 + j, "run_id": i, "name": name, "checkout_commit": COMMIT,
                         "status": "completed", "conclusion": "success",
                         "steps": [{"name": step, "status": "completed", "conclusion": "success"}
                                   for step in required]})
        runs.append({"id": i, "name": role, "status": "completed", "conclusion": "success",
                     "queried_commit": COMMIT, "jobs": jobs})
    return {"version": 1, "repository": host.REPO, "event": "push", "commit": COMMIT, "tree": TREE, "workflows": runs}


class HostedInstallEvidence(unittest.TestCase):
    def check(self, packet):
        return host.assess(packet, expected_commit=COMMIT, expected_tree=TREE)

    def test_all_four_hosted_checks_never_claim_release(self):
        packet = controls()
        packet["release_ready"] = True
        packet["signed"] = True
        report = self.check(packet)
        self.assertTrue(report["hosted_checks_passed"])
        self.assertFalse(report["release_ready"])
        self.assertEqual(report["not_certified"], list(host.OUTSIDE_THIS_CHECK))

    def test_green_summary_cannot_override_missing_or_skipped_native_steps(self):
        good = controls()
        bad = (
            lambda p: p["workflows"].pop(),
            lambda p: p["workflows"][0]["jobs"].pop(),
            lambda p: p["workflows"][-1]["jobs"][0]["steps"].pop(),
            lambda p: p["workflows"][-1]["jobs"][0]["steps"][0].update(conclusion="skipped"),
            lambda p: p["workflows"][0]["jobs"][1].update(status="in_progress"),
        )
        for mutate in bad:
            with self.subTest(mutate=mutate):
                packet = deepcopy(good)
                mutate(packet)
                self.assertFalse(self.check(packet)["hosted_checks_passed"])

    def test_green_installed_smoke_does_not_replace_staging_and_default_off_records(self):
        archive = Path(__file__).resolve().with_name("evidence") / "desktop" / "HOSTED_B06B099.json"
        good = json.loads(archive.read_text(encoding="utf-8"))
        bindings = {"expected_commit": good["commit"], "expected_tree": good["tree"]}
        self.assertTrue(host.assess(good, **bindings)["hosted_checks_passed"])
        for name in ("Build the per-user installer (bundled Tcl/Tk, no Python prerequisite)",
                     "Stage only the versioned Windows test installer (no upload)",
                     "Verify installed phone readiness stays local and closes cleanly"):
            for conclusion in (None, "skipped", "failure"):
                with self.subTest(step=name, conclusion=conclusion):
                    packet = deepcopy(good)
                    windows = next(run for run in packet["workflows"]
                                   if run["name"] == "Windows local assistant regression")
                    steps = next(job["steps"] for job in windows["jobs"] if job["name"] == "installed_app")
                    target = next(step for step in steps if step["name"] == name)
                    if conclusion is None:
                        steps.remove(target)
                    else:
                        target["conclusion"] = conclusion
                    report = host.assess(packet, **bindings)
                    self.assertFalse(report["hosted_checks_passed"])
                    app = report["checks"][windows["name"]]["jobs"]["installed_app"]
                    self.assertEqual(app["unverified_steps"], [name])
                    self.assertFalse(app["hosted_check_passed"])
                    self.assertFalse(report["release_ready"])

    def test_cannot_combine_old_commit_swapped_runs_or_duplicate_proofs(self):
        for mutate in (
            lambda p: p.update(commit="c" * 40),
            lambda p: p.update(tree="c" * 40),
            lambda p: p["workflows"][0].update(queried_commit="c" * 40),
            lambda p: p["workflows"][0]["jobs"][0].update(checkout_commit="c" * 40),
            lambda p: p["workflows"][0]["jobs"][0].update(run_id=2),
            lambda p: p["workflows"][0]["jobs"][0].update(run_id=True),
            lambda p: p["workflows"][0]["jobs"][1].update(id=p["workflows"][0]["jobs"][0]["id"]),
            lambda p: p["workflows"][0]["jobs"][0]["steps"].append(p["workflows"][0]["jobs"][0]["steps"][0]),
        ):
            with self.subTest(mutate=mutate), self.assertRaises(ValueError):
                packet = controls()
                mutate(packet)
                self.check(packet)

    def test_record_for_one_exact_historical_commit_is_checkable(self):
        historical = Path(__file__).resolve().with_name("evidence") / "desktop" / "HOSTED_7D93962.json"
        report = host.assess(json.loads(historical.read_text(encoding="utf-8")),
                             expected_commit="7d93962c89642f6cb7de5f47c9649a8b0c0b2852",
                             expected_tree="fbc980d315c4b7626c9840403140076ee52a984c")
        self.assertTrue(report["hosted_checks_passed"])
        self.assertFalse(report["release_ready"])

    def test_cli_never_echoes_invalid_content_or_accepts_oversized_file(self):
        with TemporaryDirectory() as root:
            packet = Path(root) / "evidence.json"
            argv = [str(packet), "--expected-commit", COMMIT, "--expected-tree", TREE]
            good = controls()
            incomplete = controls()
            incomplete["workflows"].pop()
            duplicate = '{"repository":"hidden text","repository":"duplicated"}'
            for value, code in ((json.dumps(good), 0), (json.dumps(incomplete), 1),
                                (duplicate, 2), ("x" * (256 * 1024 + 1), 2)):
                packet.write_text(value, encoding="utf-8")
                out, err = StringIO(), StringIO()
                with redirect_stdout(out), redirect_stderr(err):
                    self.assertEqual(host.main(argv), code)
                self.assertNotIn("hidden text", out.getvalue() + err.getvalue())
                if code < 2:
                    self.assertFalse(json.loads(out.getvalue())["release_ready"])


if __name__ == "__main__":
    unittest.main()

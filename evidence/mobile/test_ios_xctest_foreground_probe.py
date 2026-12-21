"""Sealed, synthetic Xcode records and guarded lifecycle; no Simulator commands run."""
import json
import os
from pathlib import Path
import signal
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from . import ios_xctest_foreground_probe as p


COMMIT = "a" * 40
PARENT = p._APPROVED_PARENT
PRESENT = "81000000-0000-4000-9000-000000000000"
FRESH = "82000000-0000-4000-9000-000000000000"
CASE = "Test Case '-[RunnerUITests.RunnerUITests testForegroundFixture]'"
START = CASE + " started."
PASS = CASE + " passed (1.234 seconds)."
MARKS = ["PA_XCTEST_FOREGROUND:" + stage for stage in ("entry", "foreground", "visible")]
VALID = "\n".join(["Test Suite 'RunnerUITests.xctest' started at synthetic", START, *MARKS, PASS])


def event():
    row = {"id": COMMIT, "message": p._TITLE}
    return {"ref": p._REF, "before": PARENT, "after": COMMIT, "created": False, "deleted": False,
            "forced": False, "head_commit": row, "commits": [row],
            "repository": {"full_name": p._REPO, "private": False, "default_branch": "main"}}


class CaseEvidence(unittest.TestCase):
    def test_one_selected_case_start_entry_foreground_visible_and_pass(self):
        self.assertEqual(p._case_evidence(VALID), {
            "case_started": True, "entered": True, "foreground": True, "visible": True,
            "case_passed": True, "scope_valid": True,
        })

    def test_missing_one_of_entry_foreground_visible_or_pass_never_promotes(self):
        for n in range(5):
            partial = p._case_evidence("\n".join([START, *MARKS, PASS][:n]))
            with self.subTest(n=n):
                self.assertFalse(all(partial.values()))
        self.assertFalse(p._case_evidence(START + "\n" + MARKS[0])["visible"])
        self.assertFalse(p._case_evidence(START + "\n" + "\n".join(MARKS))["case_passed"])

    def test_no_stitching_other_case_suite_duplicate_or_out_of_order_markers(self):
        other = "Test Case '-[RunnerUITests.RunnerUITests anotherCase]' started."
        for lines in ([START, MARKS[0], other, *MARKS[1:], PASS],
                      [START, MARKS[0], "Test Suite 'different' started at synthetic", *MARKS[1:], PASS],
                      [START, MARKS[0], START, *MARKS, PASS],
                      [START, MARKS[1], MARKS[0], MARKS[2], PASS],
                      [*MARKS, START, *MARKS, PASS], [START, *MARKS, PASS, other],
                      [START, *MARKS, "PA_XCTEST_FOREGROUND:dirty", PASS]):
            with self.subTest(lines=lines):
                self.assertFalse(p._case_evidence("\n".join(lines))["scope_valid"])

    def test_real_staged_fixture_compares_pinned_scaffold_and_only_local_source(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            target = p._stage_project(folder)
            self.assertEqual(target.name, "RunnerProbe.xcodeproj")
            files = {path.relative_to(folder).as_posix() for path in folder.rglob("*") if path.is_file()}
            self.assertEqual(files, {"Harness.swift", "RunnerUITests.swift",
                                     "RunnerProbe.xcodeproj/project.pbxproj",
                                     "RunnerProbe.xcodeproj/xcshareddata/xcschemes/RunnerProbe.xcscheme"})
            swift = [(folder / name).read_text() for name in ("Harness.swift", "RunnerUITests.swift")]
            content = "\n".join(swift)
            for disallowed in ("Safari", "WKWebView", "https://", "URLSession", "simctl", "XCTAttachment"):
                self.assertNotIn(disallowed, content)
            self.assertEqual(content.count("Local XCTest foreground ready"), 2)
            self.assertIn('let app = XCUIApplication()', swift[1])
            self.assertIn('marker.isHittable', swift[1])
            data = (target / "project.pbxproj").read_text()
            self.assertIn("org.example.RunnerForegroundHarness", data)
            self.assertIn("RunnerUITests.swift", data)
            self.assertNotIn("Safari", data)

    def test_xcode_never_selects_booted_device_or_another_project(self):
        with patch.object(p.subprocess, "Popen") as launch:
            for device, project in (("booted", "RunnerProbe.xcodeproj"), (FRESH, "Other.xcodeproj")):
                with self.subTest(device=device, project=project), self.assertRaises(ValueError):
                    p._xcode(Path(project), device, test=True)
            launch.assert_not_called()

    def test_private_xcode_record_emits_partial_but_no_pass_on_deadline(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            process = Mock(pid=9392)
            process.wait.side_effect = [subprocess.TimeoutExpired(["private-path"], 120), -9]
            process.poll.return_value = None

            def spawn(argv, **options):
                self.assertEqual(argv[0], p._XCODEBUILD)
                options["stdout"].write((START + "\n" + MARKS[0] + "\nprivate-path").encode())
                self.assertEqual(argv[-2:],
                                 ("-only-testing:RunnerUITests/RunnerUITests/testForegroundFixture", "test-without-building"))
                self.assertEqual(argv[argv.index("-destination") + 1], "platform=iOS Simulator,id=" + FRESH)
                self.assertIn("-disableAutomaticPackageResolution", argv)
                self.assertIn("-skipPackageUpdates", argv)
                self.assertIs(options["start_new_session"], True)
                return process

            with patch.object(p.subprocess, "Popen", side_effect=spawn) as command, \
                 patch.object(p.os, "killpg") as kill:
                result = p._xcode(folder / "RunnerProbe.xcodeproj", FRESH, test=True)
            self.assertEqual(result["status"], "deadline")
            self.assertTrue(result["case_started"] and result["entered"])
            self.assertFalse(result["visible"] or result["case_passed"])
            self.assertNotIn("private-path", repr(result))
            command.assert_called_once()
            kill.assert_called_once_with(9392, signal.SIGKILL)
            self.assertEqual([item.kwargs for item in process.wait.call_args_list], [{"timeout": 120}, {"timeout": 10}])
            self.assertEqual(list(folder.iterdir()), [])  # raw output folder is private scratch


class Lifecycle(unittest.TestCase):
    def setUp(self):
        self.temp = Path(self.enterContext(TemporaryDirectory()))
        self.event = self.temp / "event.json"
        self.event.write_text(json.dumps(event()))
        self.args = []
        self.failing = set()
        self.cached = True
        self.delta = {"A\t" + path for path in p._ALLOWED_ADDITIONS}
        self.paths = {"xcodebuild": p._XCODEBUILD, "swift": p._SWIFT, "swiftc": p._SWIFTC,
                      "simctl": p._DEV + "/usr/bin/simctl"}
        self.fresh = FRESH
        self.survives = {PRESENT}
        self.xc = {"build": {"status": "ok"}, "test": {"status": "ok", **p._case_evidence(VALID)}}
        self.env = {
            "GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted", "GITHUB_REPOSITORY": p._REPO,
            "GITHUB_EVENT_NAME": "push", "GITHUB_REF": p._REF, "GITHUB_RUN_ATTEMPT": "1", "GITHUB_JOB": p._JOB,
            "RUNNER_OS": "macOS", "RUNNER_ARCH": "ARM64", "DEVELOPER_DIR": p._DEV, "GITHUB_SHA": COMMIT,
            "GITHUB_WORKFLOW_REF": f"{p._REPO}/{p._FLOW}@{p._REF}", "GITHUB_WORKSPACE": str(p._ROOT),
            "RUNNER_TEMP": str(self.temp), "GITHUB_EVENT_PATH": str(self.event), "ImageVersion": "20261215.0602",
        }
        self.enterContext(patch.dict(os.environ, self.env, clear=True))
        self.enterContext(patch.object(p.platform, "system", return_value="Darwin"))
        self.enterContext(patch.object(p.platform, "machine", return_value="arm64"))
        self.enterContext(patch.object(p, "_call", side_effect=self.stock))
        self.enterContext(patch.object(p, "_xcode", side_effect=self.xcode))
        self.usable = self.enterContext(patch.object(p, "_inside_bundle", return_value=True))

    def stock(self, *args, seconds):
        self.args.append((args, seconds))
        if args == ("git", "cat-file", "commit", "HEAD"):
            return f"tree {'c' * 40}\nparent {PARENT}\nauthor Synthetic\n\n{p._TITLE}"
        if args == ("git", "rev-parse", "--verify", "HEAD"):
            return COMMIT
        if args[:2] == ("git", "diff-tree"):
            return "\n".join(sorted(self.delta))
        if args[0] == "git":
            return ""
        if args[0] == "/usr/bin/sw_vers":
            return "26.3.1"
        if args == (p._XCODEBUILD, "-version"):
            return "Xcode 26.4.1\nBuild version 17E202"
        if args[:2] == (p._XCRUN, "--sdk"):
            return "26.4"
        if args[:2] == (p._XCRUN, "--find"):
            return self.paths[args[2]]
        if args in ((p._SWIFT, "--version"), (p._SWIFTC, "--version")):
            return "Apple Swift version 6.3.1 (synthetic)\nTarget: arm64-apple-macosx26.0"
        self.assertEqual(args[:2], p._SIM)
        command = args[2]
        if command in self.failing:
            raise subprocess.TimeoutExpired(args, seconds)
        if args[2:] == ("list", "-j"):
            return json.dumps({"devicetypes": [{"name": "iPhone 17", "identifier": p._KIND}],
                               "runtimes": [{"isAvailable": self.cached, "name": "iOS 26.4",
                                             "identifier": p._RUNTIME, "version": "26.4.1"}],
                               "devices": {p._RUNTIME: [{"udid": PRESENT, "name": "Existing"}]}})
        if command == "create":
            self.assertEqual(args[3:], (p._NAME, p._KIND, p._RUNTIME))
            return self.fresh
        if args[2:] == ("list", "devices", "-j"):
            return json.dumps({"devices": {p._RUNTIME: [{"udid": item, "name": "Remaining"}
                                                        for item in sorted(self.survives)]}})
        self.assertEqual(args[3], FRESH)
        self.assertIn(command, ("boot", "bootstatus", "shutdown", "delete"))
        return ""

    def xcode(self, project, owned, *, test):
        self.assertEqual(owned, FRESH)
        self.assertTrue(project.is_dir())
        action = "test" if test else "build"
        self.args.append(((action,), None))
        return self.xc[action]

    def simulator_steps(self):
        return [(argv[2:], turn) for argv, turn in self.args if argv[:2] == p._SIM]

    def test_exact_guarded_fresh_order_build_run_and_owned_cleanup(self):
        result = p.run(COMMIT, PARENT)
        self.assertIs(result["verified_runner_fixture"], True)
        self.assertEqual(result["stage"], "verified_runner_fixture_only")
        self.assertEqual(result["toolchain"]["image_version"], "20261215.0602")  # independent of old tag
        self.assertEqual(result["toolchain"]["xcodebuild"], p._XCODEBUILD)
        self.assertEqual(result["toolchain"]["swift"], p._SWIFT)
        self.assertEqual(self.simulator_steps(), [
            (("list", "-j"), 30), (("create", p._NAME, p._KIND, p._RUNTIME), 60),
            (("boot", FRESH), 60), (("bootstatus", FRESH, "-b"), 150), (("shutdown", FRESH), 40),
            (("delete", FRESH), 40), (("list", "devices", "-j"), 20),
        ])
        filtered = [argv[2] if argv[:2] == p._SIM else argv[0]
                    for argv, _ in self.args if len(argv) == 1 or argv[:2] == p._SIM]
        self.assertEqual(filtered, ["list", "create", "build", "boot", "bootstatus", "test", "shutdown", "delete", "list"])
        self.assertNotIn(FRESH, repr(result))
        self.assertNotIn(PRESENT, repr(result))

    def test_wrong_context_or_event_refused_before_any_tool(self):
        for change in ({"GITHUB_RUN_ATTEMPT": "2"}, {"DEVELOPER_DIR": "wrong"},
                       {"GITHUB_JOB": "safari_simulator"}, {"GITHUB_WORKFLOW_REF": "old-workflow"},
                       {"GITHUB_WORKSPACE": ""}, {"RUNNER_ENVIRONMENT": "self-hosted"}):
            with self.subTest(change=change), patch.dict(os.environ, change):
                self.assertEqual(p.run(COMMIT, PARENT)["stage"], "guard")
                self.assertEqual(self.args, [])
        for change in ({"forced": True}, {"created": True}, {"deleted": True},
                       {"before": "c" * 40}, {"head_commit": {"id": COMMIT, "message": "no opt-in"}},
                       {"commits": [event()["head_commit"]] * 2}):
            with self.subTest(change=change):
                self.event.write_text(json.dumps({**event(), **change}))
                self.assertEqual(p.run(COMMIT, PARENT)["stage"], "guard")
                self.assertEqual(self.args, [])

    def test_wrong_exact_parent_or_extra_delta_refuses_before_provenance(self):
        self.assertEqual(p.run(COMMIT, "f" * 40)["stage"], "guard")
        self.assertEqual(self.args, [])
        self.delta.add("M\t.github/workflows/iphone-safari-probe.yml")
        result = p.run(COMMIT, PARENT)
        self.assertEqual(result["stage"], "guard")
        self.assertIsNone(result["toolchain"])
        self.assertEqual(self.simulator_steps(), [])
        self.assertNotIn((p._XCRUN, "--find", "xcodebuild"), [args for args, _ in self.args])

    def test_forged_tool_path_or_missing_executable_stops_without_any_simulator_operation(self):
        for name in ("xcodebuild", "swift", "swiftc", "simctl"):
            original = self.paths[name]
            self.paths[name] = "/tmp/unreviewed/" + name
            with self.subTest(name=name):
                result = p.run(COMMIT, PARENT)
                self.assertEqual(result["stage"], "toolchain")
                self.assertIsNone(result["toolchain"])
                self.assertEqual(self.simulator_steps(), [])
            self.paths[name] = original
        self.usable.return_value = False
        result = p.run(COMMIT, PARENT)
        self.assertEqual(result["stage"], "toolchain")
        self.assertEqual(self.simulator_steps(), [])

    def test_absent_cached_runtime_or_ambiguous_create_never_operates_existing_devices(self):
        self.cached = False
        self.assertEqual(p.run(COMMIT, PARENT)["stage"], "inventory")
        self.assertEqual(self.simulator_steps(), [(("list", "-j"), 30)])
        self.cached = True
        for ambiguous in (PRESENT.lower(), "booted", FRESH + "\n" + PRESENT):
            self.args.clear()
            self.fresh = ambiguous
            result = p.run(COMMIT, PARENT)
            self.assertEqual((result["stage"], result["created"], result["delete"]), ("create", False, None))
            self.assertEqual([args[0] for args, _ in self.simulator_steps()], ["list", "create"])

    def test_build_success_boot_success_and_runner_failure_are_distinct(self):
        old = self.xc["test"]
        self.xc["test"] = {"status": "child_exit", **p._case_evidence(START + "\n" + MARKS[0])}
        result = p.run(COMMIT, PARENT)
        self.assertEqual((result["build"], result["boot_ready"], result["verified_runner_fixture"]), ("ok", True, False))
        self.assertTrue(result["test"]["entered"] and not result["test"]["visible"])
        self.assertIs(result["deleted_absent"], True)
        self.xc["test"] = old
        self.xc["build"] = {"status": "deadline"}
        self.args.clear()
        result = p.run(COMMIT, PARENT)
        self.assertEqual((result["stage"], result["build"], result["test"]), ("build", "deadline", None))
        self.assertEqual([args[0] for args, _ in self.simulator_steps()], ["list", "create", "delete", "list"])

    def test_cleanup_must_succeed_even_when_case_passed_and_marker_visible(self):
        for failed in ("shutdown", "delete"):
            self.args.clear()
            self.failing = {failed}
            result = p.run(COMMIT, PARENT)
            self.assertTrue(result["test"]["visible"])
            self.assertFalse(result["verified_runner_fixture"])
            self.assertIn((("delete", FRESH), 40), self.simulator_steps())
        self.failing.clear()
        for remaining in ({PRESENT, FRESH}, set()):
            self.survives = remaining
            result = p.run(COMMIT, PARENT)
            self.assertFalse(result["deleted_absent"] or result["verified_runner_fixture"])


if __name__ == "__main__":
    unittest.main()

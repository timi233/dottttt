"""Harness tests only. No Xcode, simulator, browser, model, or OS trust-store changes."""
import http.client
import json
import os
import subprocess
import ssl
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

from evidence.mobile import ios_safari_boot_probe as probe


def pinned_inventory():
    return {"devicetypes": [{"name": "iPhone 17", "identifier":
                             "com.apple.CoreSimulator.SimDeviceType.iPhone-17"}],
            "runtimes": [{"isAvailable": True, "name": "iOS 26.4", "version": "26.4.1",
                          "identifier": "com.apple.CoreSimulator.SimRuntime.iOS-26-4"}]}


class StockInventoryTests(unittest.TestCase):
    def test_exact_stock_pair_does_not_consume_existing_devices(self):
        inventory = pinned_inventory()
        inventory["devices"] = {"unrelated": [{"name": "iPhone 17", "state": "Booted"}]}
        self.assertEqual(probe.select(inventory), ("com.apple.CoreSimulator.SimDeviceType.iPhone-17",
                         "com.apple.CoreSimulator.SimRuntime.iOS-26-4", "iPhone 17", "26.4.1"))

    def test_no_fallback_or_ambiguous_selection(self):
        for field, key, changed in (
                ("runtimes", "isAvailable", False), ("runtimes", "name", "iOS 26.2"),
                ("runtimes", "identifier", "com.apple.CoreSimulator.SimRuntime.iOS-26-2"),
                ("runtimes", "version", "26.4"), ("devicetypes", "name", "iPhone 17 Pro"),
                ("devicetypes", "identifier", "com.apple.CoreSimulator.SimDeviceType.iPhone-17-Pro")):
            with self.subTest(field=field, key=key, changed=changed):
                inventory = pinned_inventory()
                inventory[field][0][key] = changed
                with self.assertRaises(RuntimeError):
                    probe.select(inventory)
        for field in ("devicetypes", "runtimes"):
            for records in ([], pinned_inventory()[field] * 2):
                with self.subTest(field=field, count=len(records)):
                    inventory = pinned_inventory()
                    inventory[field] = records
                    with self.assertRaises(RuntimeError):
                        probe.select(inventory)


class ProbeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        scratch = TemporaryDirectory()
        cls.addClassCleanup(scratch.cleanup)
        root = Path(scratch.name)
        cls.tls = probe.certificates(root)
        cls.client = ssl.create_default_context(cafile=str(root / "ca.pem"))

    def setUp(self):
        logger = patch.object(probe, "log")
        logger.start()
        self.addCleanup(logger.stop)

    def test_no_local_or_wrong_branch_execution(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(probe, "sim") as sim, \
                patch.object(probe, "run", return_value="a" * 40):
            with self.assertRaises(RuntimeError):
                probe.main()
            sim.assert_not_called()

    def test_each_failure_stays_failed_and_deletes_only_created_simulator(self):
        for scenario in ("build_timeout", "boot_timeout", "http_timeout", "http_missing_marker",
                         "trust_timeout", "full_timeout"):
            with self.subTest(scenario=scenario):
                self.check_failure_order(scenario)

    def check_failure_order(self, scenario):
        fake = "deadbeef-0000-4000-8000-000000000001"
        env = {"GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted",
               "GITHUB_EVENT_NAME": "push", "GITHUB_REPOSITORY": "timi233/dottttt",
               "GITHUB_REF": "refs/heads/feat/dot-benchmark", "GITHUB_SHA": "a" * 40}
        machine = pinned_inventory()
        ordered = []
        bound = None
        workspace = probe.project
        first_target = None

        def project(folder, port):
            nonlocal bound
            bound = port
            return workspace(folder, port)

        def simulator(op, *_a, **_kw):
            ordered.append(op)
            if op == "keychain" and scenario == "trust_timeout":
                raise subprocess.TimeoutExpired("simctl keychain", 40)
            if op == "boot" and scenario == "boot_timeout":
                raise subprocess.TimeoutExpired("simctl boot", 60)
            return {"list": json.dumps(machine), "create": fake}.get(op)

        def xcode_driver(folder, target, udid, action, timeout, *, test=None):
            nonlocal first_target
            ordered.append(test or action)
            self.assertEqual(udid, fake)
            self.assertIn(f"http://127.0.0.1:{bound}/", (target.parent / "SafariUITests.swift").read_text())
            if test is None:
                self.assertEqual((action, timeout), ("build-for-testing", 180))
                first_target = (folder, target)
                # The same socket pins the compiled port but the HTTP-only gate
                # must not be observed before the successful simulator boot.
                conn = http.client.HTTPConnection("127.0.0.1", bound, timeout=5)
                try:
                    conn.request("GET", "/preflight", headers={
                        "User-Agent": "iPhone AppleWebKit/Fixture Safari/Fixture"})
                    self.assertEqual(conn.getresponse().status, 404)
                finally:
                    conn.close()
                if scenario == "build_timeout":
                    raise subprocess.TimeoutExpired("xcodebuild", timeout)
                return []
            self.assertEqual((folder, target), first_target)
            self.assertEqual((action, timeout),
                             ("test-without-building", 220 if test == "testDeniedBootstrap" else 120))
            if test == "testDeniedBootstrap" or scenario == "http_timeout":
                raise subprocess.TimeoutExpired("xcodebuild", 120)
            # Mock native UI only: successful preflight must still hit the real HTTP fixture.
            if scenario != "http_missing_marker":
                conn = http.client.HTTPConnection("127.0.0.1", bound, timeout=5)
                try:
                    conn.request("GET", "/preflight", headers={
                        "User-Agent": "iPhone AppleWebKit/Fixture Safari/Fixture"})
                    reply = conn.getresponse()
                    self.assertEqual(reply.status, 200)
                    self.assertIn(b"Probe HTTP preflight ready", reply.read())
                finally:
                    conn.close()
            return probe.UI_PREFLIGHT

        with patch.dict(os.environ, env), patch.object(probe.platform, "system", return_value="Darwin"), \
                patch.object(probe, "sim", side_effect=simulator) as sim, \
                patch.object(probe, "xcode", side_effect=xcode_driver) as xcode, \
                patch.object(probe, "run", return_value=env["GITHUB_SHA"]), \
                patch.object(probe, "certificates", return_value=self.tls) as certs, \
                patch.object(probe, "project", side_effect=project), \
                patch.object(probe, "log") as logger:
            error = RuntimeError if scenario == "http_missing_marker" else subprocess.TimeoutExpired
            with self.assertRaises(error):
                probe.main()
        expected = ["list", "create", "build-for-testing"]
        if scenario != "build_timeout":
            expected.append("boot")
        if scenario not in ("build_timeout", "boot_timeout"):
            expected += ["bootstatus", "testHTTPPreflight"]
        if scenario in ("trust_timeout", "full_timeout"):
            expected.append("keychain")
            certs.assert_called_once()
        else:
            certs.assert_not_called()
        if scenario == "full_timeout":
            expected.append("testDeniedBootstrap")
        self.assertEqual(ordered, expected + ["shutdown", "delete"])
        calls = [c.args for c in sim.call_args_list]
        self.assertTrue(all(args[1] == fake for args in calls[2:]))
        self.assertFalse(xcode.call_args.args[0].exists())
        notes = [call.args[0] for call in logger.call_args_list]
        self.assertEqual("http_preflight_observed" in notes, "keychain" in expected)
        self.assertNotIn("verified", notes)

    def test_cli_failure_reports_stage_and_class_without_paths_or_command(self):
        private = "/tmp/disposable-simulator/722131d0-8174-4ea4-8382-d4d562b63200"
        cases = (
            (subprocess.TimeoutExpired(["simctl", "keychain", private], 40), "deadline"),
            (subprocess.CalledProcessError(1, ["xcodebuild", private], stderr=private), "child-exit"),
            (OSError(private), "os-error"),
            (RuntimeError(private), "invariant"),
        )

        def simulated_runner(exc):
            with probe.step("testHTTPPreflight"):
                raise exc

        for exc, kind in cases:
            with self.subTest(kind=kind), patch.object(probe, "log") as logger, \
                    patch.object(probe, "main", side_effect=lambda: simulated_runner(exc)):
                self.assertEqual(probe.cli(), 1)
                rows = logger.call_args_list
                self.assertEqual([row.args[0] for row in rows], ["testHTTPPreflight", "testHTTPPreflight", "probe.failed"])
                self.assertEqual(rows[1].kwargs["error"], kind)
                self.assertEqual(rows[1].kwargs["status"], "failed")
                self.assertEqual(rows[2].kwargs, {"reason": kind})
                self.assertNotIn(private, repr(rows))

    def test_failed_verification_is_named_and_reports_only_first_missing_proof(self):
        observations = probe.Observations()
        with patch.object(probe, "log") as logger:
            with self.assertRaises(RuntimeError):
                observations.verify_preflight(["launch", "wrong-untrusted-marker"])
            logger.assert_called_once_with("fixture.verify", scope="http-preflight", first_failure="safari-ui")
        observations.observe("http_preflight")
        with patch.object(probe, "log") as logger:
            with self.assertRaises(RuntimeError):
                observations.verify(probe.UI_PHASES)
            logger.assert_called_once_with("fixture.verify", scope="https-denial", first_failure="tls")

    def test_build_diagnostic_reports_only_final_allowlisted_marker(self):
        private = "fixture private path"

        def xcode_subprocess(_args, *, stdout, **_kwargs):
            stdout.write(f"SwiftCompile normal arm64 {private}\n"
                         f"  CodeSign {private}\n"
                         f"unclassified output {private}\n")
            proc = unittest.mock.Mock(returncode=1)
            proc.poll.return_value = 1
            return proc

        with TemporaryDirectory() as tmp, patch.object(probe.subprocess, "Popen", xcode_subprocess), \
                patch.object(probe, "log") as logger:
            folder = Path(tmp)
            with self.assertRaisesRegex(RuntimeError, "build-for-testing exited 1"):
                probe.xcode(folder, folder / "Probe.xcodeproj", "fixture", "build-for-testing", 180)
        logger.assert_any_call("xcode.build.last_stage", marker="CodeSign")
        self.assertNotIn(private, repr(logger.call_args_list))

    def test_template_and_scheme(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for bad in ("8080", 80, 65536, -1, None):
                with self.assertRaises(ValueError):
                    probe.project(folder, bad)
            project = probe.project(folder, 56011)
            source = (project.parent / "SafariUITests.swift").read_text()
            self.assertIn('let url = "http://127.0.0.1:56011/" + path', source)
            self.assertIn('XCUIApplication(bundleIdentifier: "com.apple.mobilesafari")', source)
            scheme = ET.parse(project / "xcshareddata/xcschemes/SafariProbe.xcscheme")
            bundle = scheme.find("./TestAction/Testables/TestableReference/BuildableReference")
            self.assertEqual(bundle.attrib["BuildableName"], "SafariUITests.xctest")
            self.assertIn(bundle.attrib["BlueprintIdentifier"] + " = {",
                          (project / "project.pbxproj").read_text())

    def test_order_and_completeness(self):
        obs = probe.Observations()
        events = ["entry", "safariinit", "launch", "foreground", "address", "entered",
                  "submitted", "http", "https", "denied"]
        log = "\n".join(f"PA_SAFARI_UI:{event}:{index}.125" for index, event in enumerate(events))
        start = "Test Case '-[SafariUITests.SafariUITests testDeniedBootstrap]' started."
        log = start + "\n" + log
        ui = probe.ui_evidence(log, "testDeniedBootstrap")
        self.assertEqual(ui, events)
        with self.assertRaises(RuntimeError):
            probe.ui_evidence(log + "\nPA_SAFARI_UI:launch:0.1", "testDeniedBootstrap")
        with self.assertRaises(RuntimeError):
            obs.verify(ui)  # Native test output alone is insufficient.
        with self.assertRaises(RuntimeError):
            obs.verify_preflight(probe.UI_PREFLIGHT)
        obs.observe("http_preflight")
        obs.verify_preflight(probe.UI_PREFLIGHT)
        with self.assertRaises(RuntimeError):
            obs.verify_preflight(ui)
        with self.assertRaises(RuntimeError):
            obs.verify(probe.UI_PREFLIGHT)
        for phase in ("http_marker", "tls", "https_marker", "product", "denied_bootstrap"):
            obs.observe(phase)
        with self.assertRaises(RuntimeError):
            obs.verify(ui)  # Missing assets.
        for path in probe.ASSETS:
            obs.observe(path)
        obs.verify(ui)
        for wrong in ([], ui[:-1], ui[::-1], ui + ["denied"]):
            with self.assertRaises(RuntimeError):
                obs.verify(wrong)
        obs.observe("denied_bootstrap")
        with self.assertRaises(RuntimeError):
            obs.verify(ui)

    def request(self, server, path, body=None, **headers):
        if isinstance(server, probe.TLSProbeServer):
            conn = http.client.HTTPSConnection(server.authority, timeout=5, context=self.client)
        else:
            conn = http.client.HTTPConnection(server.authority, timeout=5)
        try:
            headers.setdefault("User-Agent", "iPhone AppleWebKit/Fixture Safari/Fixture")
            if body is not None:
                headers.setdefault("Origin", "https://" + server.authority)
                headers["Content-Type"] = "application/json"
                headers["X-Dot-Mobile-Chat-Bootstrap"] = "v1"
            conn.request("GET" if body is None else "POST", path, body, headers)
            reply = conn.getresponse()
            self.assertEqual(reply.getheader("Content-Security-Policy"), probe.CSP)
            self.assertIsNone(reply.getheader("Set-Cookie"))
            return reply.status, reply.read()
        finally:
            conn.close()

    def test_literal_markers_real_assets_and_denied_bootstrap(self):
        with probe.http_fixture() as http:
            obs = http.observations
            status, body = self.request(http, "/preflight")
            self.assertEqual(status, 200)
            self.assertIn(b"Probe HTTP preflight ready", body)
            self.assertNotIn(b"href", body)
            self.assertEqual(self.request(http, "/")[0], 404)
            obs.verify_preflight(probe.UI_PREFLIGHT)
            http.preflight_open = False
            self.assertEqual(self.request(http, "/preflight")[0], 404)
            with probe.trusted_fixture(http, self.tls) as https:
                self.check_trusted_fixture(http, https)
        self.assertEqual(obs.host, probe.HOST_PHASES)
        self.assertFalse(obs.bad)
        self.assertTrue(obs.tls)
        with self.assertRaises(RuntimeError):
            obs.verify([])  # No Safari UI in this test.

    def check_trusted_fixture(self, http, https):
        self.assertEqual(http.server_address[0], "127.0.0.1")
        self.assertEqual(https.server_address[0], "127.0.0.1")
        self.assertIn(f'href="https://{https.authority}/fixture">Probe HTTP ready'.encode(),
                      self.request(http, "/")[1])
        self.assertIn(f'href="https://{https.authority}/mobile/chat/">Probe HTTPS ready'.encode(),
                      self.request(https, "/fixture")[1])
        for path, (name, _) in probe.ASSETS.items():
            self.assertEqual(self.request(https, path), (200, (probe.ROOT / name).read_bytes()))
        self.assertEqual(self.request(https, probe.BOOT, b"{}"), (403, b"{}"))

    def test_fail_closed(self):
        with probe.http_fixture() as http, probe.trusted_fixture(http, self.tls) as https:
            obs = http.observations
            self.assertEqual(self.request(http, probe.PAGE)[0], 404)
            self.assertEqual(self.request(http, probe.BOOT, b"{}")[0], 403)
            self.assertEqual(self.request(https, "/api/mobile/chat/send", b"{}")[0], 403)
            self.assertEqual(self.request(https, probe.BOOT, b"[]")[0], 403)
            for wrong in ({"Origin": "null"}, {"Host": "127.0.0.1"}, {"User-Agent": "fixture"},
                          {"Cookie": "synthetic"}, {"Authorization": "synthetic"}):
                self.assertEqual(self.request(https, probe.BOOT, b"{}", **wrong)[0], 403)
        self.assertTrue(obs.bad)
        self.assertEqual(obs.host, [])
        self.assertEqual(obs.assets, set())


class ProbeControllerEvidenceTests(unittest.TestCase):
    """Pure reporting and acceptance checks; no trust, socket or simulator setup."""

    def test_xcode_timeout_records_separate_sanitized_controller_milestones(self):
        private = "simulator-private-path-or-identifier"

        def xcode_subprocess(_args, *, stdout, **_kwargs):
            stdout.write(f"Testing started {private}\n"
                         "Test Suite 'SafariUITests.xctest' started at 2026-12-17 10:30:00.000.\n"
                         "Test Case '-[SafariUITests.SafariUITests testDeniedBootstrap]' started.\n"
                         f"    t = 0.10s Open {private}\n"
                         "Test Case '-[SafariUITests.SafariUITests testHTTPPreflight]' started.\n"
                         "    t = 0.20s Open com.apple.mobilesafari\n"
                         "PA_SAFARI_UI:entry:10.002\n")
            process = unittest.mock.Mock(returncode=-9, pid=123)
            process.poll.side_effect = [None]
            process.wait.side_effect = [subprocess.TimeoutExpired(private, 120), -9]
            return process

        with TemporaryDirectory() as tmp, patch.object(probe.subprocess, "Popen", xcode_subprocess), \
                patch.object(probe.os, "killpg") as kill, patch.object(probe, "log") as logger:
            folder = Path(tmp)
            with self.assertRaises(subprocess.TimeoutExpired):
                probe.xcode(folder, folder / "Probe.xcodeproj", "fixture", "test-without-building",
                            120, test="testHTTPPreflight")
        kill.assert_called_once_with(123, probe.signal.SIGKILL)
        logger.assert_any_call("xcode.test.spawned", selection="testHTTPPreflight")
        logger.assert_any_call("xcode.test.controller", selection="testHTTPPreflight",
                               observed=["bundle-start", "case-start", "safari-activity"],
                               forced_stop=True)
        logger.assert_any_call("xcui.entry", ui_elapsed_s=0.0, since_previous_s=0.0)
        self.assertNotIn(private, repr(logger.call_args_list))
        self.assertNotIn("testDeniedBootstrap", repr(logger.call_args_list))

    def test_xcode_does_not_borrow_a_complete_swift_sequence(self):
        # Diagnostics remain useful even when the selected case has not finished.
        selected = "testHTTPPreflight"
        start = "Test Case '-[SafariUITests.SafariUITests testHTTPPreflight]' started."
        other = start.replace(selected, "testDeniedBootstrap")
        marks = [f"PA_SAFARI_UI:{name}:{i}.25" for i, name in enumerate(probe.UI_PREFLIGHT)]
        for transcript, expected in [
            ([*marks], []),  # child started, selected test did not
            ([other, *marks], []),
            ([start, *marks[:2], other, *marks[2:]], probe.UI_PREFLIGHT[:2]),
            ([start, *marks[:2], start.replace("started.", "passed (0.1 seconds)."),
              *marks[2:]], probe.UI_PREFLIGHT[:2]),
            ([start, *marks[:2], "Test Suite 'SafariUITests' finished at 10:31.",
              *marks[2:]], probe.UI_PREFLIGHT[:2]),
            ([start, *marks[:2], start, *marks[2:]], []),
            ([start, *marks, "PA_SAFARI_UI:privatelabel:7.5"], []),
            ([other, *marks, start, *marks, other, *marks], probe.UI_PREFLIGHT),
        ]:
            with self.subTest(transcript=transcript), patch.object(probe, "log") as logger:
                # Partial marker history is diagnostic, not permission to pass.
                self.assertEqual(probe.ui_evidence("\n".join(transcript), selected), expected)
                self.assertNotIn("privatelabel", repr(logger.call_args_list))

    def test_completed_case_required_even_with_full_ui_and_zero_process_exit(self):
        for selected, phases in (("testHTTPPreflight", probe.UI_PREFLIGHT),
                                 ("testDeniedBootstrap", probe.UI_PHASES)):
            begin = f"Test Case '-[SafariUITests.SafariUITests {selected}]' started."
            passed = begin.replace("started.", "passed (0.12 seconds).")
            alternate = passed.replace("SafariUITests.SafariUITests", "SafariUITests")
            other = begin.replace(selected, "otherTest")
            marks = [f"PA_SAFARI_UI:{name}:{i}.25" for i, name in enumerate(phases)]
            for label, transcript, accepted in (
                    ("matching", [begin, *marks, passed], True),
                    ("unqualified", [begin.replace("SafariUITests.", ""), *marks, alternate], True),
                    ("truncated", [begin, *marks], False),
                    ("skipped", [begin, *marks, passed.replace("passed", "skipped")], False),
                    ("failed", [begin, *marks, passed.replace("passed", "failed")], False),
                    ("other passed", [begin, *marks, passed.replace(selected, "otherTest")], False),
                    ("mixed label", [begin, *marks, alternate], False),
                    ("suite closed", [begin, *marks, "Test Suite 'scope' finished at 10:00.", passed], False),
                    ("retry", [begin, *marks, passed, begin, *marks, passed], False),
                    ("other started", [other, begin, *marks, passed], False),
                    ("duplicate pass", [begin, *marks, passed, passed], False)):
                def child(_args, *, stdout, **_kwargs):
                    stdout.write("\n".join(transcript) + "\n")
                    return unittest.mock.Mock(returncode=0)

                with self.subTest(selected=selected, shape=label), TemporaryDirectory() as tmp, \
                        patch.object(probe.subprocess, "Popen", child), patch.object(probe, "log"):
                    folder = Path(tmp)
                    def collect():
                        return probe.xcode(folder, folder / "Probe.xcodeproj", "fixture",
                                           "test-without-building", 120, test=selected)
                    if accepted:
                        self.assertEqual(collect(), phases)
                    else:
                        with self.assertRaisesRegex(RuntimeError, "selected XCTest"):
                            collect()

    def test_safari_activity_belongs_only_to_the_active_selected_case(self):
        selected = "testHTTPPreflight"
        begin = "Test Case '-[SafariUITests.SafariUITests testHTTPPreflight]' started."
        launch = "    t = 0.20s Launch com.apple.mobilesafari"
        for boundary in (
            begin.replace("started.", "failed (0.16 seconds)."),
            begin.replace("started.", "passed (0.16 seconds)."),
            begin.replace(selected, "testDeniedBootstrap"),
            "Test Suite 'SafariUITests' finished at 2026-12-17 10:30:00.000.",
        ):
            with self.subTest(boundary=boundary):
                stream = "\n".join((begin, boundary, launch))
                self.assertEqual(probe.xcode_controller_evidence(stream, selected), ["case-start"])
                # If this exact case is later started again, attribution opens anew.
                self.assertEqual(probe.xcode_controller_evidence(stream + "\n" + begin + "\n" + launch,
                                                               selected),
                                 ["case-start", "safari-activity"])

    def test_controller_milestones_are_not_safari_or_host_proof(self):
        obs = probe.Observations()
        controller = probe.xcode_controller_evidence(
            "Test Suite 'SafariUITests.xctest' started at 2026-12-17 10:30:00.000.\n"
            "Test Case '-[SafariUITests.SafariUITests testHTTPPreflight]' started.\n"
            "    t = 0.20s Launch com.apple.mobilesafari\n", "testHTTPPreflight")
        self.assertEqual(controller, ["bundle-start", "case-start", "safari-activity"])
        self.assertEqual(probe.xcode_controller_evidence(
            "Testing started\n"
            "Test Case '-[SafariUITests.SafariUITests testDeniedBootstrap]' started.\n"
            "    t = 0.20s Launch com.apple.mobilesafari\n", "testHTTPPreflight"), [])
        for ui in (controller, ["entry", "safariinit"], probe.UI_PREFLIGHT):
            with self.assertRaises(RuntimeError):
                obs.verify_preflight(ui)
        self.assertEqual(obs.host, [])
        self.assertFalse(obs.tls)

    def test_swift_marker_order_before_any_safari_controller_access(self):
        source = (Path(probe.__file__).with_name("ios_safari") / "SafariUITests.swift").read_text()
        for test in ("testHTTPPreflight", "testDeniedBootstrap"):
            self.assertIn(f'func {test}() throws {{\n        mark("entry")', source)
        self.assertEqual(source.count('mark("entry")'), 2)
        self.assertIn('mark("safariinit")\n        let safari = XCUIApplication', source)
        self.assertIn('mark("launch")\n        safari.launch()', source)

    def test_complete_evidence_requires_both_streams_and_only_exact_events(self):
        # Deliberate synthetic transcripts to test the acceptance rule only.
        # This constructs no TLS context, process, device or network fixture.
        with patch.object(probe, "log"):
            app_only = probe.Observations()
            with self.assertRaises(RuntimeError):
                app_only.verify_preflight(probe.UI_PREFLIGHT)
            with self.assertRaises(RuntimeError):
                app_only.verify(probe.UI_PHASES)
            for extra in (None, "unexpected", "denied_bootstrap"):
                observations = probe.Observations()
                observations.observe("http_preflight")
                with self.assertRaises(RuntimeError):
                    observations.verify_preflight(["entry", "safariinit", "launch"])
                observations.verify_preflight(probe.UI_PREFLIGHT)
                observations.observe("tls")
                for phase in probe.HOST_PHASES[1:]:
                    observations.observe(phase)
                for route in probe.ASSETS:
                    observations.observe(route)
                if extra is not None:
                    observations.observe(extra)
                with self.assertRaises(RuntimeError):
                    observations.verify(["entry", "safariinit", "launch", "foreground"])
                if extra is None:
                    observations.verify(probe.UI_PHASES)
                else:
                    with self.assertRaises(RuntimeError):
                        observations.verify(probe.UI_PHASES)

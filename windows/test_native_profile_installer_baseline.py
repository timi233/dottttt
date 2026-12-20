"""Portable guards and orchestration only; never launches a Windows process."""
from contextlib import contextmanager, redirect_stdout
from copy import deepcopy
import io
import json
from pathlib import Path
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from windows import native_profile_installer_baseline as baseline


_COMMIT = "a" * 40
_DIGEST = "b" * 64


class Admission(unittest.TestCase):
    def test_missing_dedicated_job_stops_before_checkout_and_native_profile(self):
        with patch.object(baseline, "os", SimpleNamespace(name="nt", environ={})), \
             patch.object(baseline.platform, "machine", return_value="AMD64"), \
             patch.object(baseline.subprocess, "run") as cmd, patch.object(baseline, "_AppNative") as native:
            with self.assertRaisesRegex(baseline.Refusal, "blocked_dedicated_runner"):
                baseline.run(_COMMIT, _DIGEST)
            cmd.assert_not_called()
            native.assert_not_called()

    def test_raw_known_folder_mismatch_stops_before_directory_work(self):
        with patch.object(baseline, "os", SimpleNamespace(environ={"LOCALAPPDATA": "C:/synthetic/alternate"})), \
             patch.object(baseline, "_known_local_data", return_value="C:/synthetic/expected"), \
             patch.object(baseline.preflight, "local_directory") as path:
            with self.assertRaisesRegex(baseline.Refusal, "blocked_profile_mismatch"):
                baseline._actual_profile(Mock())
            path.assert_not_called()

    def test_existing_targets_refused_without_install_or_artifact_open(self):
        with TemporaryDirectory() as scratch:
            root = Path(scratch)
            profile = baseline._Profile(root / "local", root / "programs", root)
            profile.local.mkdir()
            profile.programs.mkdir()
            for target in (profile.vendor, profile.installed, profile.group):
                with self.subTest(target=target.relative_to(root)), patch.object(baseline, "_admit"), \
                     patch.object(baseline, "_AppNative"), patch.object(baseline, "_actual_profile", return_value=profile), \
                     patch.object(baseline.preflight, "is_present", side_effect=lambda path: path == target), \
                     patch.object(baseline, "_pinned_candidate") as artifact, patch.object(baseline, "_own") as launch:
                    with self.assertRaisesRegex(baseline.Refusal, "blocked_existing_target"):
                        baseline.run(_COMMIT, _DIGEST)
                    artifact.assert_not_called()
                    launch.assert_not_called()

    def test_child_inherits_profile_values_without_secrets_or_opt_in_flags(self):
        profile = {"SystemRoot": "C:/Windows", "LOCALAPPDATA": "unchanged-local",
                   "APPDATA": "unchanged-roaming", "USERPROFILE": "unchanged-home",
                   "ACTION_TOKEN": "never forwarded", "DOT_USER_MODE": "never forwarded"}
        with patch.object(baseline, "os", SimpleNamespace(environ=profile)), \
             patch.object(baseline.preflight, "fixed_windows_path", return_value=Path("trusted-system")):
            child = baseline._child_env()
        self.assertEqual({k: child[k] for k in ("LOCALAPPDATA", "APPDATA", "USERPROFILE")},
                         {k: profile[k] for k in ("LOCALAPPDATA", "APPDATA", "USERPROFILE")})
        self.assertNotIn("ACTION_TOKEN", child)
        self.assertNotIn("DOT_USER_MODE", child)

    def test_main_redacts_unknown_errors_and_labels_baseline_not_release(self):
        for result, expected in ((OSError("do not echo private path"), "blocked_native_baseline"),
                                 ("native_profile_installer_baseline", "native_profile_installer_baseline")):
            out = io.StringIO()
            args = ["--commit", _COMMIT, "--expected-sha256", _DIGEST]
            effect = result if isinstance(result, Exception) else None
            with patch.object(baseline, "run", return_value=result, side_effect=effect), redirect_stdout(out):
                code = baseline.main(args)
            data = json.loads(out.getvalue())
            self.assertEqual(data["result"], expected)
            self.assertNotIn("private", out.getvalue() if effect else "")
            if not effect:
                self.assertEqual(code, 0)
                self.assertFalse(any(data[key] for key in ("release_ready", "standard_user",
                                                           "private_custody", "phone")))
            else:
                self.assertEqual(code, 2)


class OneTimeOptIn(unittest.TestCase):
    def event(self):
        head = {"id": _COMMIT, "message": baseline._OPT_IN}
        return {"before": baseline._PARENT, "after": _COMMIT, "ref": baseline._REF,
                "created": False, "deleted": False, "forced": False,
                "repository": {"full_name": baseline._REPO, "default_branch": "main"},
                "head_commit": head.copy(), "commits": [head.copy()]}

    def test_requires_literal_opt_in_single_fast_forward_and_matches_head_metadata(self):
        valid = self.event()
        self.assertTrue(baseline._matching_push(valid, _COMMIT))
        mutations = (
            {"before": "c" * 40}, {"after": "c" * 40}, {"ref": "refs/heads/main"},
            {"created": True}, {"deleted": True}, {"forced": True}, {"forced": None},
            {"head_commit": None}, {"head_commit": {"id": "c" * 40, "message": baseline._OPT_IN}},
            {"repository": {"full_name": "other/fork", "default_branch": "main"}},
            {"commits": []}, {"commits": [valid["commits"][0]] * 2},
            {"commits": [{"id": _COMMIT, "message": "different first line"}]},
        )
        for mutation in mutations:
            with self.subTest(mutation=mutation):
                self.assertFalse(baseline._matching_push({**valid, **mutation}, _COMMIT))
        self.assertFalse(baseline._matching_push(valid, "c" * 40))
        no_opt_in = deepcopy(valid)
        for row in (no_opt_in["head_commit"], no_opt_in["commits"][0]):
            row["message"] = baseline._OPT_IN + " later"
        self.assertFalse(baseline._matching_push(no_opt_in, _COMMIT))

    def test_rerun_manual_dispatch_or_wrong_workflow_do_not_read_event(self):
        expected = {"GITHUB_RUN_ATTEMPT": "1", "GITHUB_EVENT_NAME": "push",
                    "GITHUB_WORKFLOW_REF": f"{baseline._REPO}/{baseline._WORKFLOW}@{baseline._REF}"}
        for change in ({"GITHUB_RUN_ATTEMPT": "2"}, {"GITHUB_EVENT_NAME": "workflow_dispatch"},
                       {"GITHUB_WORKFLOW_REF": "old-workflow"}, {"GITHUB_RUN_ATTEMPT": "01"}):
            with self.subTest(change=change), patch.object(baseline, "os",
                    SimpleNamespace(environ={**expected, **change})), \
                 patch.object(baseline.preflight, "fixed_windows_path") as path:
                with self.assertRaisesRegex(baseline.Refusal, "blocked_one_time_context"):
                    baseline._check_opt_in(_COMMIT)
                path.assert_not_called()

    def test_exact_git_parent_head_opt_in_delta_and_clean_tree(self):
        hashes = f"{_COMMIT} {baseline._PARENT}\n"
        title = baseline._OPT_IN + "\n"
        delta = "\n".join(sorted(baseline._ALLOWED_DELTA)) + "\n"
        with patch.object(baseline.subprocess, "check_output", side_effect=[hashes, title, delta, ""]):
            baseline._checkout_state(_COMMIT)
        invalid = (([hashes.strip() + (" " + "c" * 40)], "blocked_checkout"),
                   ([hashes, "Reviewed without explicit opt-in\n"], "blocked_checkout"),
                   ([hashes, title, delta + "windows_launcher.py\n"], "blocked_one_time_diff"),
                   ([hashes, title, delta.replace(baseline._WORKFLOW, ".github/workflows/ordinary-data-native-once.yml")],
                    "blocked_one_time_diff"),
                   ([hashes, title, delta, " M windows_launcher.py\n"], "blocked_checkout"))
        for log, reason in invalid:
            with self.subTest(reason=reason, log=log), \
                 patch.object(baseline.subprocess, "check_output", side_effect=log):
                with self.assertRaisesRegex(baseline.Refusal, reason):
                    baseline._checkout_state(_COMMIT)

    def test_after_drain_review_binding_excludes_all_three_archived_attempts(self):
        self.assertEqual(baseline._PARENT, "243b668b70ef7caed5c27d67ef38c6f58ddbcce3")
        self.assertEqual(baseline._JOB, "native_profile_installer_after_drain")
        self.assertEqual(baseline._WORKFLOW, ".github/workflows/native-profile-drain-once-243b668.yml")
        self.assertEqual(baseline._OPT_IN, "Run native-profile installer after listener drain fix once")
        archived = (
            ("581e2b0367d775a59c0bf69dca5687b08ffe8c20", "native-profile-baseline-once-581e2b0.yml",
             "Run native-profile installer baseline once"),
            ("4dd614a931ec9c8690bbef8245ebbe6e6d450e47", "native-profile-stages-once-4dd614a.yml",
             "Run native-profile installer stage diagnosis once"),
            ("b2eccfadb056d0ded01a34e268a1fd2849e341ac", "native-profile-shortcut-once-b2eccfa.yml", "Run native-profile installer after shortcut fix once"),
        )
        for parent, workflow, title in archived:
            with self.subTest(workflow=workflow):
                path = f".github/workflows/{workflow}"
                self.assertNotIn(path, baseline._ALLOWED_DELTA)
                event = self.event()
                event["before"] = parent
                for row in (event["head_commit"], event["commits"][0]):
                    row["message"] = title
                self.assertFalse(baseline._matching_push(event, _COMMIT))
                with patch.object(baseline, "os", SimpleNamespace(environ={
                        "GITHUB_RUN_ATTEMPT": "1", "GITHUB_EVENT_NAME": "push",
                        "GITHUB_WORKFLOW_REF": f"{baseline._REPO}/{path}@{baseline._REF}",
                })), patch.object(baseline.preflight, "fixed_windows_path") as checked:
                    with self.assertRaisesRegex(baseline.Refusal, "blocked_one_time_context"):
                        baseline._check_opt_in(_COMMIT)
                    checked.assert_not_called()

    def test_reader_and_drain_fixtures_are_pinned_base_not_opt_in_delta(self):
        hashes = f"{_COMMIT} {baseline._PARENT}\n"
        title = baseline._OPT_IN + "\n"
        delta = "\n".join(sorted(baseline._ALLOWED_DELTA)) + "\n"
        for path in ("windows/read_default_shortcut.py", "windows/test_read_default_shortcut.py",
                     "windows/native_profile_listener_drain.py", "windows/test_native_profile_listener_drain.py"):
            with self.subTest(path=path), patch.object(baseline.subprocess, "check_output",
                    side_effect=[hashes, title, delta + path + "\n"]):
                with self.assertRaisesRegex(baseline.Refusal, "blocked_one_time_diff"):
                    baseline._checkout_state(_COMMIT)

    def test_early_native_profile_preflight_cannot_install(self):
        args = ["--commit", _COMMIT, "--preflight-only"]
        with patch.object(baseline, "_profile_admit") as admit, \
             patch.object(baseline, "run", side_effect=AssertionError("no install on preflight")) as install, \
             redirect_stdout(io.StringIO()) as out:
            self.assertEqual(baseline.main(args), 0)
        admit.assert_called_once_with(_COMMIT)
        install.assert_not_called()
        self.assertEqual(json.loads(out.getvalue()), {"result": "native_profile_preflight_only", "installed": False})


class BaselineCommands(unittest.TestCase):
    def test_inno_default_parameters_exact_and_postsetup_vendor_absence(self):
        calls = []

        @contextmanager
        def owned(argv, env, cwd):
            calls.append((argv, env, cwd))
            yield SimpleNamespace(pid=2500, wait=lambda timeout: 0)

        profile = baseline._Profile(Path("real-local"), Path("real-programs"), Path("real-home"))
        artifact, env, identity = Path("staged-package.exe"), {"LOCALAPPDATA": "real-local"}, ("fixture", 1, True)
        with patch.object(baseline, "_own", new=owned), patch.object(baseline, "_identity", return_value=identity), \
             patch.object(baseline, "_same_profile"), patch.object(baseline.preflight, "is_present", return_value=False):
            baseline._run_setup(artifact, profile, identity, object(), env)
        self.assertEqual(calls, [((artifact, "/VERYSILENT", "/SP-", "/SUPPRESSMSGBOXES", "/NORESTART"),
                                 env, profile.home)])

    def test_default_two_launches_keep_original_synthetic_thread_without_model_or_override(self):
        calls = []
        pids = iter((200, 201))

        @contextmanager
        def own(argv, env, cwd):
            calls.append((argv, env, cwd))
            yield SimpleNamespace(pid=next(pids), wait=lambda timeout: 0)

        profile = baseline._Profile(Path("real-local"), Path("real-programs"), Path("real-home"))
        app, env, ident = Path("default/Dottttt.exe"), {"LOCALAPPDATA": "real-local"}, ("fixture", 1, True)
        states = [{"model_enabled": False, "threads": []},
                  {"model_enabled": False, "threads": [{"title": "synthetic", "id": "id"}]}]
        with patch.object(baseline, "_own", new=own), patch.object(baseline, "_same_profile"), \
             patch.object(baseline, "_identity", return_value=ident), \
             patch.object(baseline.preflight, "port_collision", return_value="no_overlap_observed") as strict, \
             patch.object(baseline.drain, "after_exit", return_value=baseline.drain.Result.TIME_WAIT) as after_exit, \
             patch.object(baseline.smoke, "until"), patch.object(baseline.smoke, "close_owned_window") as close, \
             patch.object(baseline.smoke, "verify_only_ordinary_listener") as listener, \
             patch.object(baseline.smoke, "api", side_effect=states), patch.object(baseline, "_thread", return_value="id") as add:
            first = baseline._cycle(app, profile, object(), ident, env, "synthetic")
            second = baseline._cycle(app, profile, object(), ident, env, "synthetic", prior=first)
        strict.assert_called_once_with(8765)
        self.assertEqual(first.thread, second.thread)
        observed = [item.args for item in after_exit.call_args_list]
        self.assertEqual(observed, [(first.process, 8765), (first.process, 8765), (second.process, 8765)])
        self.assertIs(observed[0][0], observed[1][0])
        self.assertEqual(calls, [((app,), env, profile.home)] * 2)
        self.assertEqual([c.args for c in listener.call_args_list], [(200, 8765), (201, 8765)])
        self.assertEqual([c.args[0] for c in close.call_args_list], [200, 200, 201, 201])
        add.assert_called_once_with("synthetic")


class RedactedStages(unittest.TestCase):
    def run_diagnostic(self, callable_under_test):
        out = io.StringIO()
        with patch.object(baseline, "run", side_effect=lambda *_: callable_under_test()), redirect_stdout(out):
            exit_code = baseline.main(["--commit", _COMMIT, "--expected-sha256", _DIGEST])
        self.assertIsNone(baseline._DIAGNOSTIC.get())
        self.assertNotIn("private-fixture", out.getvalue())
        return exit_code, [json.loads(line) for line in out.getvalue().splitlines()]

    def test_setup_timeout_reports_its_last_stage_without_delays_or_raw_error(self):
        @contextmanager
        def own(*_):
            yield fake

        fake = Mock(pid=500)
        fake.wait.side_effect = subprocess.TimeoutExpired(["private-fixture/setup.exe"], 120)
        profile = baseline._Profile(Path("real-local"), Path("real-programs"), Path("real-home"))
        identity = ("private-fixture-sid", 1, True)
        with patch.object(baseline, "_own", new=own), patch.object(baseline, "_identity", return_value=identity):
            code, rows = self.run_diagnostic(lambda: baseline._run_setup(
                Path("private-fixture/setup.exe"), profile, identity, object(), {}))
        self.assertEqual(code, 2)
        self.assertEqual([row["phase"] for row in rows],
                         ["setup_launch", "setup_identity", "setup_wait", "setup_wait"])
        self.assertEqual(rows[-1]["failure_kind"], "timeout")
        self.assertEqual(rows[-1]["result"], "blocked_native_baseline")
        fake.wait.assert_called_once_with(timeout=120)

    def test_shortcut_child_has_fixed_command_and_same_twenty_second_deadline(self):
        @contextmanager
        def registry(hive, *_args, **_kwargs):
            if hive == 2:
                raise FileNotFoundError("private-fixture registry owner")
            yield object()

        profile = baseline._Profile(Path("real-local"), Path("real-programs"), Path("real-home"))
        winreg = SimpleNamespace(KEY_WOW64_64KEY=64, KEY_WOW64_32KEY=32,
                                 HKEY_LOCAL_MACHINE=2, HKEY_CURRENT_USER=1, KEY_READ=8, OpenKey=registry)
        env = {"SystemRoot": "valid", "USERPROFILE": str(profile.home)}
        deadline = subprocess.TimeoutExpired(["private-fixture/native shortcut"], 20)
        cases = ((deadline, "timeout", "blocked_native_baseline"),
                 (None, "refused", "blocked_shortcut_verification"))
        for failure, kind, result in cases:
            with self.subTest(kind=kind), patch.dict(sys.modules, {"winreg": winreg}), \
                 patch.object(baseline.preflight, "safe_paths", return_value=SimpleNamespace(st_mode=stat.S_IFREG)), \
                 patch.object(baseline.subprocess, "run", return_value=SimpleNamespace(returncode=2),
                              side_effect=failure) as child:
                code, rows = self.run_diagnostic(lambda: baseline._installed_target(profile, env))
            self.assertEqual(code, 2)
            self.assertEqual([row["phase"] for row in rows],
                             ["installed_paths", "installed_registration", "shortcut", "shortcut"])
            self.assertEqual(rows[-1]["failure_kind"], kind)
            self.assertEqual(rows[-1]["result"], result)
            child.assert_called_once_with(
                [sys.executable, "-I", "-S", "-B",
                 str(baseline.installer_identity.ROOT / "windows" / "read_default_shortcut.py")],
                env=env, cwd=profile.home, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, close_fds=True, timeout=20)

        with patch.dict(sys.modules, {"winreg": winreg}), \
             patch.object(baseline.preflight, "safe_paths", return_value=SimpleNamespace(st_mode=stat.S_IFREG)), \
             patch.object(baseline.subprocess, "run", return_value=SimpleNamespace(returncode=0)):
            self.assertEqual(baseline._installed_target(profile, env), profile.installed / "Dottttt.exe")

    def test_owned_cleanup_diagnostics_preserve_first_service_failure_kind(self):
        fake = Mock(pid=624)
        fake.poll.return_value = None
        fake.wait.side_effect = subprocess.TimeoutExpired("private-fixture", 15)
        profile = baseline._Profile(Path("real-local"), Path("real-programs"), Path("real-home"))
        identity = ("private-fixture", 1, True)
        with patch.object(baseline, "_same_profile"), patch.object(baseline, "_identity", return_value=identity), \
             patch.object(baseline.preflight, "port_collision", return_value="no_overlap_observed"), \
             patch.object(baseline.subprocess, "Popen", return_value=fake), patch.object(baseline.smoke, "until"), \
             patch.object(baseline.smoke, "verify_only_ordinary_listener",
                          side_effect=AssertionError("private-fixture original service error")):
            code, rows = self.run_diagnostic(lambda: baseline._cycle(
                Path("Dottttt.exe"), profile, object(), identity, {}, "private-fixture"))
        self.assertEqual(code, 2)
        self.assertEqual([row["phase"] for row in rows if row.get("event") == "native_baseline_phase"],
                         ["initial_launch", "initial_identity", "initial_window", "initial_local_service"])
        self.assertEqual([(row["scope"], row["status"]) for row in rows
                          if row.get("event") == "native_baseline_teardown"],
                         [("initial", "attempted"), ("initial", "failed")])
        self.assertEqual(rows[-1]["phase"], "initial_local_service")
        self.assertEqual(rows[-1]["failure_kind"], "timeout")
        self.assertEqual(rows[-1]["teardown"]["prior_failure_kind"], "assertion")
        fake.terminate.assert_called_once_with()
        fake.wait.assert_called_once_with(timeout=15)

    def test_close_and_reopen_have_distinct_stages_and_keep_same_pid_and_timeout_checks(self):
        calls = []
        pids = iter((310, 311))

        @contextmanager
        def own(*_):
            process = Mock(pid=next(pids))
            process.wait.return_value = 0
            calls.append(process)
            yield process

        profile = baseline._Profile(Path("real-local"), Path("real-programs"), Path("real-home"))
        args = (Path("Dottttt.exe"), profile, object(), ("private-fixture", 1, True), {}, "fixture-title")
        states = [{"model_enabled": False, "threads": []},
                  {"model_enabled": False, "threads": [{"id": "first", "title": "fixture-title"}]}]

        def cycles():
            first = baseline._cycle(*args)
            baseline._cycle(*args, prior=first)
            return "native_profile_installer_baseline"

        with patch.object(baseline, "_same_profile"), patch.object(baseline, "_identity", return_value=args[3]), \
             patch.object(baseline.preflight, "port_collision", return_value="no_overlap_observed"), \
             patch.object(baseline, "_own", new=own), patch.object(baseline.smoke, "until"), \
             patch.object(baseline.drain, "after_exit", return_value=baseline.drain.Result.CLEAR), \
             patch.object(baseline.smoke, "verify_only_ordinary_listener"), \
             patch.object(baseline.smoke, "api", side_effect=states), patch.object(baseline, "_thread", return_value="first"), \
             patch.object(baseline.smoke, "close_owned_window") as close:
            code, rows = self.run_diagnostic(cycles)
        self.assertEqual(code, 0)
        self.assertEqual([row["phase"] for row in rows if row.get("event") == "native_baseline_phase"],
                         ["initial_launch", "initial_identity", "initial_window", "initial_local_service",
                          "initial_thread", "initial_stop", "initial_drain", "reopen_prelaunch_drain",
                          "reopen_launch", "reopen_identity", "reopen_window", "reopen_local_service",
                          "reopen_thread", "reopen_stop", "reopen_drain"])
        self.assertEqual([(row["phase"], row["outcome"]) for row in rows
                          if row.get("event") == "native_baseline_listener_drain"],
                         [(phase, "clear_and_rebindable")
                          for phase in ("initial_drain", "reopen_prelaunch_drain", "reopen_drain")])
        for proc in calls:
            proc.wait.assert_called_once_with(timeout=25)
        self.assertEqual([call.args[0] for call in close.call_args_list], [310, 310, 311, 311])
        self.assertFalse(rows[-1]["private_custody"])
        self.assertFalse(rows[-1]["release_ready"])


    def test_reopen_refuses_fresh_listener_conflict_before_launch(self):
        retained = Mock(pid=310)
        previous = baseline._ExitedCycle("private-fixture-thread", retained)
        profile = baseline._Profile(Path("real-local"), Path("real-programs"), Path("real-home"))
        with patch.object(baseline, "_same_profile"), patch.object(baseline, "_own") as launch, \
             patch.object(baseline.preflight, "port_collision") as strict, \
             patch.object(baseline.drain, "after_exit", return_value=baseline.drain.Result.LISTENER) as drain:
            code, rows = self.run_diagnostic(lambda: baseline._cycle(
                Path("Dottttt.exe"), profile, object(), ("private-fixture", 1, True), {}, "fixture", prior=previous))
        self.assertEqual(code, 2)
        self.assertEqual(rows, [
            {"event": "native_baseline_phase", "phase": "reopen_prelaunch_drain"},
            {"event": "native_baseline_listener_drain", "phase": "reopen_prelaunch_drain",
             "outcome": "overlapping_listener"},
            {"result": "blocked_listener_drain", "phase": "reopen_prelaunch_drain", "failure_kind": "refused"},
        ])
        drain.assert_called_once_with(retained, 8765)
        launch.assert_not_called()
        strict.assert_not_called()

    def test_first_run_never_uses_post_exit_relaxation(self):
        profile = baseline._Profile(Path("real-local"), Path("real-programs"), Path("real-home"))
        with patch.object(baseline, "_same_profile"), patch.object(baseline, "_own") as launch, \
             patch.object(baseline.drain, "after_exit") as after_exit, \
             patch.object(baseline.preflight, "port_collision", return_value="overlap_observed") as strict:
            code, rows = self.run_diagnostic(lambda: baseline._cycle(
                Path("Dottttt.exe"), profile, object(), ("private-fixture", 1, True), {}, "fixture"))
        self.assertEqual(code, 2)
        self.assertEqual(rows[-1], {"result": "blocked_default_port", "phase": "initial_launch",
                                   "failure_kind": "refused"})
        strict.assert_called_once_with(8765)
        after_exit.assert_not_called()
        launch.assert_not_called()

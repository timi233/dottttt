"""Portable guards and orchestration only; never launches a Windows process."""
from contextlib import contextmanager, redirect_stdout
from copy import deepcopy
import io
import json
from pathlib import Path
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
                   ([hashes, title, delta, " M windows_launcher.py\n"], "blocked_checkout"))
        for log, reason in invalid:
            with self.subTest(reason=reason, log=log), \
                 patch.object(baseline.subprocess, "check_output", side_effect=log):
                with self.assertRaisesRegex(baseline.Refusal, reason):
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
             patch.object(baseline.preflight, "port_collision", return_value="no_overlap_observed"), \
             patch.object(baseline.smoke, "until"), patch.object(baseline.smoke, "close_owned_window") as close, \
             patch.object(baseline.smoke, "verify_only_ordinary_listener") as listener, \
             patch.object(baseline.smoke, "api", side_effect=states), patch.object(baseline, "_thread", return_value="id") as add:
            first = baseline._cycle(app, profile, object(), ident, env, "synthetic")
            self.assertEqual(baseline._cycle(app, profile, object(), ident, env, "synthetic", prior=first), first)
        self.assertEqual(calls, [((app,), env, profile.home)] * 2)
        self.assertEqual([c.args for c in listener.call_args_list], [(200, 8765), (201, 8765)])
        self.assertEqual([c.args[0] for c in close.call_args_list], [200, 200, 201, 201])
        add.assert_called_once_with("synthetic")

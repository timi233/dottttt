"""Admission, cancellation and portable ordering controls for the native source gate."""
from contextlib import redirect_stderr, redirect_stdout
import copy
import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from evidence.desktop import native_fresh_owned_runtime as candidate
from evidence.desktop import test_windows_ordinary_fresh_storage as sibling
from windows.installed_fresh_workspace_acceptance import _Facts


class NativeSourceAdmission(unittest.TestCase):
    def test_matches_only_dedicated_single_push_and_exact_revision(self):
        commit = "9" * 40
        head = {"id": commit, "message": candidate._SUBJECT + "\n"}
        push = {"ref": candidate._REF, "before": candidate._PARENT, "after": commit,
                "created": False, "deleted": False, "forced": False,
                "repository": {"full_name": candidate._REPO}, "head_commit": head, "commits": [dict(head)]}
        self.assertTrue(candidate._matches_event(push, commit))
        for name, value in (("forced", True), ("created", True), ("deleted", None), ("after", "8" * 40),
                            ("before", "7" * 40), ("ref", "refs/heads/main"), ("commits", [head] * 2),
                            ("repository", {"full_name": "different/repository"})):
            with self.subTest(name=name):
                altered = copy.deepcopy(push)
                altered[name] = value
                self.assertFalse(candidate._matches_event(altered, commit))
        self.assertFalse(candidate._matches_event(push, candidate._PARENT))
        self.assertFalse(candidate._matches_event(push, "not-a-sha"))

    def test_host_or_profile_refusal_never_starts_runtime_and_is_redacted(self):
        commit = "9" * 40
        for stage in ("admission", "protected_parent", "internal_path_must_not_print"):
            out = io.StringIO()
            with (patch.object(candidate, "_admit", side_effect=candidate.Refusal(stage)),
                  patch.object(candidate, "_native_profile") as profile,
                  patch.object(candidate, "_run") as start, redirect_stdout(out)):
                self.assertEqual(candidate.main(["--commit", commit]), 2)
            profile.assert_not_called()
            start.assert_not_called()
            verdict = json.loads(out.getvalue())
            self.assertEqual(verdict["result"], "blocked")
            self.assertEqual(verdict["stage"], stage if stage in candidate._CODES else "unexpected")
            for claim in ("same_call_workspace_custody", "restart_custody", "installed",
                          "phone", "release_ready", "standard_user"):
                self.assertIs(verdict[claim], False)
            self.assertNotIn("internal_path_must_not_print", out.getvalue())

    def test_unapproved_native_profile_parent_stops_before_storage_creation(self):
        profile, native = SimpleNamespace(local=Path("synthetic-placeholder")), object()
        out = io.StringIO()
        with (patch.object(candidate, "_admit"),
              patch.object(candidate, "_AppNative", return_value=native),
              patch.object(candidate, "_actual_profile", return_value=profile),
              patch.object(candidate, "_require_unoccupied") as previously_unused,
              patch.object(candidate.preflight, "current_process_context", return_value="elevated"),
              patch.object(candidate, "_held_creation_parent", side_effect=ValueError("raw_detail_not_printed")) as hold,
              patch.object(candidate, "_run") as start, redirect_stdout(out)):
            self.assertEqual(candidate.main(["--commit", "9" * 40]), 2)
        previously_unused.assert_called_once_with(profile)
        hold.assert_called_once_with(native, profile.local, checked_close=True, create_right=4)
        start.assert_not_called()
        self.assertEqual(json.loads(out.getvalue())["stage"], "protected_parent")
        self.assertNotIn("raw_detail_not_printed", out.getvalue())

    def test_preflight_has_no_service_and_argument_cannot_supply_a_profile(self):
        out, err, host = io.StringIO(), io.StringIO(), object()
        with (patch.object(candidate, "_admit"),
              patch.object(candidate, "_native_profile", return_value=(host, host)),
              patch.object(candidate, "_run") as start, redirect_stdout(out), redirect_stderr(err)):
            self.assertEqual(candidate.main(["--commit", "9" * 40, "--preflight-only"]), 0)
            with self.assertRaises(SystemExit):
                candidate.main(["--commit", "9" * 40, "--profile", "unexpected_profile_value"])
        start.assert_not_called()
        self.assertNotIn("unexpected_profile_value", err.getvalue())
        self.assertEqual(json.loads(out.getvalue())["result"], "preflight_only")
        self.assertIs(json.loads(out.getvalue())["same_call_workspace_custody"], False)


@unittest.skipUnless(os.name == "posix", "portable stand-ins do not attest Windows KnownFolder or NTFS")
class PortableSourceOrdering(unittest.TestCase):
    _anchor = sibling.FreshOrdinaryLifetime._portable_anchor
    sid = sibling._SID

    def setUp(self):
        tmp = Path(self.enterContext(TemporaryDirectory(prefix="native-source-ordering-"))).resolve()
        profile = tmp / "profile"
        profile.mkdir(mode=0o700)
        self.profile = SimpleNamespace(local=profile, vendor=profile / "Dottttt")

        class PortableFacts(sibling._PortableOperations):
            def user_sid(self):
                return sibling._SID

        self.native = PortableFacts()
        self.addCleanup(lambda: self.assertEqual(self.native.paths, {}))
        for target, name, value in (
            (candidate.runtime, "os", SimpleNamespace(name="nt")),
            (candidate.storage, "os", SimpleNamespace(name="nt", getpid=os.getpid)),
            (candidate.storage, "_NativeCreation", self.native_factory),
            (candidate.storage, "_local_vendor", lambda: self.profile.vendor),
            (candidate.storage, "_local_shape", lambda _path: None),
            (candidate.storage, "_held_creation_parent", self._anchor),
            (candidate.storage, "_held_vendor", self._anchor),
            (candidate, "_same_profile", lambda profile, native: None),
            (candidate, "_require_unoccupied", self.unoccupied),
            (candidate, "_facts", self.facts),
            (candidate, "_no_delete", self.held),
        ):
            self.enterContext(patch.object(target, name, value))

    def native_factory(self):
        return self.native

    def unoccupied(self, profile):
        self.assertIs(profile, self.profile)
        self.assertFalse(profile.vendor.exists())

    @staticmethod
    def facts(native, path, sid, *, directory):
        item = path.stat()
        return _Facts((item.st_dev, item.st_ino), (sid, directory, item.st_mode), not item.st_mode & 0o077)

    def held(self, native, paths, *, present):
        self.assertIs(native, self.native)
        self.assertEqual([path in native.paths.values() for path in paths], [present] * 3)

    def test_original_source_runtime_exact_receipt_and_checked_release(self):
        candidate._run(self.native, self.profile)

    def test_refuse_before_first_sql_when_initial_native_observation_fails(self):
        def denied(_native, _paths, *, present):
            self.assertTrue(present)
            raise candidate.Refusal("preopen_custody")

        with (patch.object(candidate, "_no_delete", denied),
              patch.object(candidate, "_receipt", side_effect=AssertionError("must not serve"))):
            with self.assertRaisesRegex(candidate.Refusal, "^preopen_custody$"):
                candidate._run(self.native, self.profile)
        self.assertFalse((self.profile.vendor / "data").exists())

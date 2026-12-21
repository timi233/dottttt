"""One-time native admission and portable real SQLite/HTTP evidence controls."""
from contextlib import closing, redirect_stderr, redirect_stdout
import copy
import io
import json
import os
import sqlite3
import unittest
from unittest.mock import patch

from evidence.desktop import native_ordinary_backup as candidate
import test_native_fresh_owned_runtime as prior_tests


_REAL_CONNECT = sqlite3.connect


class NativeBackupAdmission(unittest.TestCase):
    def test_first_push_has_exact_parent_subject_and_single_commit(self):
        commit = "a" * 40
        head = {"id": commit, "message": candidate._SUBJECT}
        event = {"ref": candidate._REF, "before": candidate._PARENT, "after": commit,
                 "created": False, "deleted": False, "forced": False,
                 "repository": {"full_name": candidate._REPO}, "head_commit": head, "commits": [dict(head)]}
        self.assertTrue(candidate._matches_event(event, commit))
        for key, value in (("before", "b" * 40), ("forced", True), ("after", "b" * 40),
                           ("deleted", True), ("created", None), ("ref", "refs/heads/main"),
                           ("repository", {"full_name": "not/owner"}), ("commits", [head, head])):
            with self.subTest(key=key, value=value):
                altered = copy.deepcopy(event)
                altered[key] = value
                self.assertFalse(candidate._matches_event(altered, commit))
        changed = copy.deepcopy(event)
        changed["head_commit"]["message"] += " something else"
        changed["commits"][0]["message"] = changed["head_commit"]["message"]
        self.assertFalse(candidate._matches_event(changed, commit))
        self.assertFalse(candidate._matches_event(event, candidate._PARENT))

    def test_refused_admission_and_profile_never_activate_runtime(self):
        for phase, admission, profile in (
                ("admission", candidate.prior.Refusal("admission"), None),
                ("profile", None, candidate.prior.Refusal("profile")),
                ("unexpected", None, OSError("redact-raw-local-path"))):
            output = io.StringIO()
            with (patch.object(candidate, "_admit", side_effect=admission) as check,
                  patch.object(candidate.prior, "_native_profile", side_effect=profile) as resolve,
                  patch.object(candidate, "_run") as execute,
                  redirect_stdout(output)):
                self.assertEqual(candidate.main(["--commit", "a" * 40]), 2)
            check.assert_called_once()
            self.assertEqual(resolve.call_count, int(admission is None))
            execute.assert_not_called()
            receipt = json.loads(output.getvalue())
            self.assertEqual(receipt["stage"], phase)
            self.assertIs(receipt["source_backup_copy"], False)
            for field in ("standard_user", "installed", "restorable", "restart_custody", "phone", "release_ready"):
                self.assertIs(receipt[field], False)
            self.assertNotIn("redact-raw-local-path", output.getvalue())

    def test_cli_has_no_profile_destination_or_operator_switch(self):
        for flag in ("--profile", "--destination", "--enable-restore", "--preflight-only"):
            err = io.StringIO()
            with patch.object(candidate, "_admit") as admission, redirect_stderr(err):
                with self.assertRaises(SystemExit):
                    candidate.main(["--commit", "a" * 40, flag, "raw-unapproved-value"])
            admission.assert_not_called()
            self.assertNotIn("raw-unapproved-value", err.getvalue())


@unittest.skipUnless(os.name == "posix", "portable controls cannot attest Windows ACL or KnownFolder")
class PortableOrdinaryBackup(unittest.TestCase):
    setup = prior_tests.PortableSourceOrdering
    _anchor = setup._anchor
    _facts = setup.facts
    sid = setup.sid
    native_factory = setup.native_factory
    unoccupied = setup.unoccupied
    facts = staticmethod(setup.facts)
    held = setup.held

    def setUp(self):
        self.setup.setUp(self)
        self.enterContext(patch.object(candidate.backup, "_local_shape"))

    def test_exact_real_runtime_copy_and_native_ordering_observer(self):
        candidate._run(self.native, self.profile)
        self.assertEqual({p.name for p in self.profile.vendor.iterdir()},
                         {"data", candidate._COPY, "backup-control-source", "backup-control-occupied"})

    def test_unreviewed_schema_never_reports_actual_copy(self):
        original = candidate._conversation_receipts

        def unexpected_schema(port):
            receipts = original(port)
            path = self.profile.vendor / "data" / candidate._APP
            with closing(_REAL_CONNECT(path)) as database:
                database.execute("CREATE TABLE unreviewed_local_metadata (placeholder INTEGER)")
            return receipts

        with patch.object(candidate, "_conversation_receipts", new=unexpected_schema):
            with self.assertRaisesRegex(candidate.prior.Refusal, "^copy_not_proved$"):
                candidate._run(self.native, self.profile)
        self.assertEqual({p.name for p in self.profile.vendor.iterdir()}, {"data"})

    def test_copy_receipt_does_not_suppress_native_replacement_failure(self):
        original = self.native.publish

        def wrongly_replacing(staged, final):
            if str(final).endswith("backup-control-occupied"):
                from pathlib import Path
                # Portable benign control only; never call Windows or a user path.
                Path(staged).replace(final)
            else:
                original(staged, final)

        with patch.object(self.native, "publish", new=wrongly_replacing):
            with self.assertRaisesRegex(candidate.prior.Refusal, "^nonreplace$"):
                candidate._run(self.native, self.profile)

    def test_unrelated_access_denial_does_not_establish_destination_collision(self):
        original = self.native.publish

        def access_denied(staged, final):
            if str(final).endswith("backup-control-occupied"):
                raise PermissionError("synthetic unrelated denial")
            original(staged, final)

        with patch.object(self.native, "publish", new=access_denied):
            with self.assertRaisesRegex(candidate.prior.Refusal, "^nonreplace$"):
                candidate._run(self.native, self.profile)

    def test_last_write_timestamp_settling_does_not_replace_byte_evidence(self):
        file = self.profile.local / "synthetic-snapshot"
        file.write_bytes(b"before")
        first = candidate._bytes_unchanged((file,))
        info = file.stat()
        os.utime(file, ns=(info.st_atime_ns, info.st_mtime_ns + 2_000_000_000))
        self.assertEqual(candidate._bytes_unchanged((file,)), first)
        file.write_bytes(b"after!")
        self.assertNotEqual(candidate._bytes_unchanged((file,)), first)

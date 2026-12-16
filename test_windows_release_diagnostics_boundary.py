"""Release-report and real runtime negative tests; no usable role is issued."""
from contextlib import closing, redirect_stdout
from dataclasses import asdict
from io import StringIO
import json
import os
import platform
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import acceptance_replay
from assistant_store import AssistantStore
from evidence.mobile.run_windows_inherited_control_acceptance import Observed
import mobile_desktop_phone_setup as setup
import mobile_enrolled_conversation_scope as owners
import mobile_enrolled_pairing_listener as pairing
from mobile_enrolled_relay_text import _EnrolledMailboxText, open_enrolled_mailbox_text_channel
from mobile_native_child_supervisor import NativeChildChannels
from mobile_windows_app_preflight import SelectedAppStorage
import test_mobile_windows_owned_sqlite_scope as storage
from windows_launcher import _InstalledMobileOwner


class ReleaseDiagnosticsTests(unittest.TestCase):
    def test_passing_actual_portable_writer_is_not_platform_or_release_verification(self):
        script = (Path(__file__).resolve().parent / "evidence" / "mobile"
                  / "run_selected_app_writer_scope_acceptance.py")
        completed = []

        def portable_component_only(_report, _db, target_port, _model):
            self.assertIsNone(target_port)
            # Real independent processes and SQLite fixture, not a claimed pass.
            # Substitute only the replay runner, so it cannot start its usual
            # synthetic HTTP services or provider. Use the report/CLI as-is.
            result = subprocess.run(
                [sys.executable, "-I", "-S", "-B", str(script), "-v",
                 "SelectedAppWriterEvidence.test_one_cooperating_writer_and_a_new_launch_after_restart"],
                capture_output=True, text=True, timeout=35)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("Ran 1 test", result.stderr)
            self.assertNotIn("skipped", result.stderr)
            completed.append(True)

        output = StringIO()
        with patch.object(acceptance_replay, "replay", side_effect=portable_component_only):
            with redirect_stdout(output):
                self.assertEqual(acceptance_replay.main([]), 0)
        self.assertEqual(completed, [True])
        report = json.loads(output.getvalue())
        self.assertIs(report["fixture_only_inputs"], True)
        self.assertEqual(report["replay_status"], "passed")
        self.assertEqual(report["dot_parity"], "unverified")
        self.assertEqual(report["runner_system"], platform.system())
        self.assertEqual(report["unverified"]["owners_target_windows_machine_and_install"], "unverified")
        self.assertEqual(report["unverified"]["real_messaging_account_and_channel"], "unverified")
        self.assertEqual(report["scenarios"], {})
        for key in ("workspace_owner", "authenticated_role", "release_authorization", "platform_capability"):
            self.assertNotIn(key, report)

    def test_win32_without_split_platform_support_cannot_try_owner_or_tls(self):
        # Exact listener class for the early platform guard, not an enrolled
        # object. If the guard falls through, fail on any private probe.
        native_type_only = object.__new__(pairing._EnrolledPairingListener)
        pairing_type_only = object.__new__(pairing._EnrolledPairing)
        pairing_type_only._pid = os.getpid()
        pairing_type_only._listener = object()
        with patch.object(sys, "platform", "win32"), \
                patch.object(pairing._EnrolledPairingListener, "_current",
                             side_effect=AssertionError("unsupported Win32 read owner state")), \
                patch.object(owners, "_pin", side_effect=AssertionError("unsupported Win32 pinned App")), \
                patch.object(pairing, "_exact_phone_sni",
                             side_effect=AssertionError("unsupported Win32 inspected TLS scope")), \
                patch.object(pairing, "verify_enrolled_loopback_endpoint",
                             side_effect=AssertionError("unsupported Win32 probed TLS")):
            self.assertIsNone(owners.open_split_enrolled_conversation_owner(
                enabled=True, confirmed=True, listener=native_type_only,
                workspace_db=object(), confirmed_thread_id="a" * 32))
            self.assertIsNone(pairing.open_enrolled_pairing_listener(
                enabled=True, confirmed=True, listener=native_type_only, pairing=pairing_type_only))


class RuntimeReportTypeTests(unittest.TestCase):
    setUp = storage.OwnedSQLiteScopeTests.setUp
    privatize = storage.OwnedSQLiteScopeTests.privatize

    def test_local_scope_and_all_positive_ownership_diagnostics_are_not_role_or_owner(self):
        before = self.app.read_bytes()
        with closing(AssistantStore(self.app)) as app:
            context = setup.DesktopPhoneContext(app, self.app, self.thread, None, "")
            readiness = setup.check_desktop_phone_readiness(enabled=True, context=context,
                                                            confirmed_thread_id=self.thread)
        self.assertEqual(readiness.workspace_state, "local_scope_only")
        self.assertIn("配对：未启动", readiness.detail)
        self.assertIn("还没有能连接真机的入口", readiness.detail)

        # Existing fixture report types and a deliberately all-positive report.
        # None of them is an authenticated child lease or actual workspace owner.
        handle_report = Observed(True, True, True, "drain-frame+eof")
        selected = SelectedAppStorage(self.stamp, self.title)
        combined = asdict(handle_report) | asdict(readiness) | {"workspace_stamp": self.stamp.hex()}
        bare_relay = object.__new__(_EnrolledMailboxText)
        bare_relay._split = True
        bare_relay._owner = SimpleNamespace(_local=lambda: True)
        channels_type_only = object.__new__(NativeChildChannels)
        diagnostics = (readiness, selected, handle_report, asdict(handle_report), combined)
        with patch.object(sqlite3, "connect", side_effect=AssertionError("diagnostics opened SQLite")), \
                patch.object(socket, "socket", side_effect=AssertionError("diagnostics opened socket")), \
                patch.object(owners, "_pin", side_effect=AssertionError("diagnostics pinned workspace")):
            for diagnostic in diagnostics:
                with self.subTest(diagnostic=type(diagnostic).__name__):
                    self.assertIsNone(owners.open_enrolled_conversation_owner(
                        enabled=True, confirmed=True, listener=diagnostic))
                    self.assertIsNone(owners.open_split_enrolled_conversation_owner(
                        enabled=True, confirmed=True, listener=diagnostic, workspace_db=self.app,
                        confirmed_thread_id=self.thread))
                    self.assertIsNone(open_enrolled_mailbox_text_channel(
                        enabled=True, confirmed=True, owner=diagnostic, scope=combined))
                    self.assertFalse(bare_relay.bind_inherited_operations(diagnostic, diagnostic,
                                                                         confirmed=True))
                    self.assertFalse(bare_relay.bind_inherited_operations(channels_type_only, diagnostic,
                                                                         confirmed=True))
                    with self.assertRaisesRegex(ValueError, "approved native conversation and TLS"):
                        _InstalledMobileOwner(None, self.app, diagnostic)
        self.assertEqual(self.app.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()

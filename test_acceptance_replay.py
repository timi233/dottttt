"""Public acceptance CLI and evidence assertions; all data/providers are synthetic."""
from hashlib import sha256
from http.server import BaseHTTPRequestHandler
import json
from pathlib import Path
import subprocess
import sys
from threading import Thread
import unittest
from unittest.mock import patch

import acceptance_replay as replay
from server import ThreadingHTTPServer


SCRIPT = Path(replay.__file__)


class AcceptanceReplayTests(unittest.TestCase):
    def test_cli_replays_combined_scenario_with_sanitized_json(self):
        result = subprocess.run([sys.executable, "-B", str(SCRIPT)],
                                capture_output=True, text=True, timeout=35)
        self.assertEqual(0, result.returncode, result.stdout)
        evidence = json.loads(result.stdout)
        self.assertEqual("passed", evidence["replay_status"])
        self.assertEqual("synthetic_loopback_model", evidence["inference"])
        self.assertEqual("unverified", evidence["dot_parity"])
        self.assertEqual({"unverified"}, set(evidence["unverified"].values()))
        self.assertIn("owners_target_windows_machine_and_install", evidence["unverified"])
        self.assertIn("real_messaging_account_and_channel", evidence["unverified"])
        conv = evidence["scenarios"]["conversation_and_memory"]
        self.assertEqual((2, 5), (conv["threads"], conv["requests"]))
        self.assertEqual(["saved", "edited", "revoked"], conv["memory_next_request"])
        attachments = evidence["scenarios"]["attachment_restart"]
        self.assertEqual((2, 3, 0, 1), (attachments["files_before_restart"], attachments["resource_fetches"],
                                        attachments["attachment_model_requests"], attachments["notices"]))
        self.assertEqual("offline", attachments["result_mode"])
        self.assertTrue(attachments["dismissal_survived_restart"])
        self.assertEqual([sha256(data).hexdigest() for data in replay.FILES.values()],
                         [f["sha256"] for f in attachments["files_in_result"]])
        actions = evidence["scenarios"]["approval_and_delivery"]
        self.assertEqual(("written", "rejected", 1),
                         (actions["approved_state"], actions["rejected_state"], actions["files_written"]))
        self.assertTrue(actions["receipt_replayed"])
        self.assertEqual("passed", evidence["scenarios"]["post_restart_evidence"]["status"])
        for marker in (replay.OLD, replay.NEW, replay.ALPHA, replay.BETA, replay.FIXTURE_REPLY,
                       "om_fixture_", "dot-acceptance-synthetic-", "http://", "fixture.sqlite3"):
            self.assertNotIn(marker, result.stdout)

    def test_local_model_arguments_fail_closed_without_explicit_attestation_and_literal_loopback(self):
        cases = [("--local-model", "fixture", "--local-model-url", "http://127.0.0.1:9011" + replay.MODEL_PATH)]
        for base in ("https://127.0.0.1:9011", "http://localhost:9011", "http://example.invalid:9011"):
            cases.append(("--local-model", "fixture", "--local-model-url", base + replay.MODEL_PATH,
                          "--confirm-isolated-model"))
        for args in cases:
            with self.subTest(args=args):
                p = subprocess.run([sys.executable, "-B", str(SCRIPT), *args], capture_output=True,
                                   text=True, timeout=5)
                self.assertEqual(2, p.returncode)
                self.assertEqual("", p.stdout)
                self.assertNotIn("Local Assistant:", p.stderr)

    def test_numeric_probe_serves_without_reverse_dns(self):
        with patch("socket.getfqdn", side_effect=AssertionError("reverse DNS must not run")) as lookup:
            with replay.model_probe() as (port, calls, manifests):
                messages = [{"role": "user", "content": "synthetic numeric probe"}]
                answer = replay.request(port, replay.MODEL_PATH, {"messages": messages})
                self.assertEqual(replay.FIXTURE_REPLY, answer["choices"][0]["message"]["content"])
                self.assertEqual([(["synthetic numeric probe"], [])], calls)
                self.assertEqual([], manifests)
            lookup.assert_not_called()

    def test_offline_loopback_model_override_uses_same_gate_without_printing_responses(self):
        # Exercise the opted-in relay with a second synthetic local listener,
        # not with a machine/account model or network provider.
        with replay.model_probe() as (port, notes, manifests):
            p = subprocess.run([sys.executable, "-B", str(SCRIPT), "--local-model", "fixture",
                                "--local-model-url", f"http://127.0.0.1:{port}{replay.MODEL_PATH}",
                                "--confirm-isolated-model"], capture_output=True, text=True, timeout=35)
        self.assertEqual(0, p.returncode, p.stdout)
        self.assertEqual((5, 0), (len(notes), len(manifests)))
        doc = json.loads(p.stdout)
        self.assertEqual("operator_declared_offline_loopback", doc["inference"])
        self.assertEqual("unverified", doc["dot_parity"])
        self.assertNotIn(replay.FIXTURE_REPLY, p.stdout + p.stderr)

    def test_failed_provider_response_reports_fixed_gate_without_echoing_body(self):
        sentinel = b"nonfixture-model-diagnostics-not-for-output"

        class RejectedModel(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(503)
                self.send_header("Content-Length", str(len(sentinel)))
                self.end_headers()
                self.wfile.write(sentinel)

        with ThreadingHTTPServer(("127.0.0.1", 0), RejectedModel) as server:
            t = Thread(target=server.serve_forever, daemon=True)
            t.start()
            try:
                p = subprocess.run([sys.executable, "-B", str(SCRIPT), "--local-model", "fixture",
                                    "--local-model-url", f"http://127.0.0.1:{server.server_port}{replay.MODEL_PATH}",
                                    "--confirm-isolated-model"], capture_output=True, text=True, timeout=15)
            finally:
                server.shutdown()
                t.join(5)
        self.assertEqual(1, p.returncode)
        failure = json.loads(p.stdout)
        self.assertEqual(("failed", "conversation_and_memory", "native_first_answer"),
                         (failure["replay_status"], failure["stage"], failure["failed_check"]))
        self.assertEqual("unverified", failure["dot_parity"])
        self.assertNotIn(sentinel.decode(), p.stdout + p.stderr)

    def test_assistant_echo_is_not_counted_as_reinjected_memory(self):
        got = replay.prompt_context([{"role": "user", "content": replay.ALPHA},
                                     {"role": "assistant", "content": replay.OLD},
                                     {"role": "user", "content": "Revoked context"}])
        self.assertEqual(([replay.ALPHA, "Revoked context"], []), got)


if __name__ == "__main__":
    unittest.main()

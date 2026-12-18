"""Synthetic validator tests only. No target, model, device, or authority."""
import json
from pathlib import Path
import subprocess
import sys
import unittest

from evidence.mobile.real_pairing_acceptance import inspect_trace


_PENDING = "needs_independent_target_witness"
_ENTRY = Path(__file__).with_name("real_pairing_acceptance.py")


def _invented():
    # Deliberately claim physical hardware to prove that claims alone never pass.
    phases = [
        "unpaired_denied", "paired_before_grant_denied", "current_turn_granted",
        "committed_receipt_lost", "phone_disconnected", "same_grant_reconnected",
        "original_reply_checked", "duplicate_delivery_checked", "other_thread_denied",
        "other_device_denied", "owner_revoked", "revoked_replay_denied", "reopened_replay_denied",
    ]
    steps = []
    refusals = 0
    for i, phase in enumerate(phases):
        refusals += int(phase.endswith("_denied"))
        saved = int(i >= 3)
        steps.append(dict(phase=phase, user_rows=saved, model_calls=saved, reply_rows=saved,
                          phone_rows=int(i >= 6), denied_reads=refusals, denied_sends=refusals,
                          ui_turn_send_requests=saved, controlled_replay_receipts=int(i >= 7)))
    return dict(scenario="first-party-current-turn-v2", phone="physical-iphone-safari",
                host="target-windows", transport="outbound-first-party-trusted-https",
                provider="real-desktop-local-model", data="synthetic-current-message",
                checks=dict(owner_confirmed_pairs=1, owner_granted_scopes=1,
                            distinct_accepted_scopes=1, distinct_accepted_operations=1,
                            verified_current_only_model_inputs=1, matching_phone_and_desktop_replies=1,
                            matching_reopened_turns=1, cleared_views_after_denial=1,
                            scope_mismatches=0, unauthorized_deliveries=0, unexpected_side_effects=0,
                            tls_bypasses=0, external_model_calls=0), steps=steps)


def _encode(record):
    return json.dumps(record).encode()


class TracePreflight(unittest.TestCase):
    def test_untrusted_cli_never_passes_or_echoes(self):
        secret = "do-not-echo-test-canary"
        for code, raw, args in (
                (3, _encode(_invented()), []),
                (2, b"", []),
                (2, _encode(dict(_invented(), domain=secret)), []),
                (2, _encode(_invented()), ["--approve", secret])):
            run = subprocess.run([sys.executable, "-IB", str(_ENTRY), *args],
                                 input=raw, capture_output=True, timeout=10)
            self.assertEqual(run.returncode, code)
            self.assertEqual(run.stderr, b"")
            self.assertNotIn(secret.encode(), run.stdout)
            result = json.loads(run.stdout)
            self.assertIs(result["target_verified"], False)
            self.assertIs(result["release_approved"], False)
            self.assertEqual(result["status"] == _PENDING, code == 3)

    def test_rejects_synthetic_or_unapproved_profiles(self):
        for key, value in (("phone", "ios-simulator"), ("phone", "chromium-390"),
                           ("host", "hosted"), ("host", "target-arm64"),
                           ("transport", "loopback"), ("provider", "fixture"),
                           ("data", "personal")):
            self.assertEqual(inspect_trace(_encode(dict(_invented(), **{key: value}))),
                             "unsupported_profile")
        for host in ("target-windows", "target-macos", "target-ubuntu", "target-arch-x86_64"):
            for phone in ("physical-iphone-safari", "physical-android-chrome"):
                self.assertEqual(inspect_trace(_encode(dict(_invented(), host=host, phone=phone))), _PENDING)

    def test_deduped_ui_resend_and_missing_controlled_replay_are_not_valid_evidence(self):
        # Neither case changes user rows, model executions or the reply. The two
        # observation points, not a phase label, distinguish them from success.
        for key, at, delta in (("ui_turn_send_requests", "same_grant_reconnected", 1),
                               ("controlled_replay_receipts", "duplicate_delivery_checked", -1)):
            with self.subTest(key=key):
                record = _invented()
                start = next(i for i, row in enumerate(record["steps"]) if row["phase"] == at)
                for row in record["steps"][start:]:
                    row[key] += delta
                self.assertEqual(inspect_trace(_encode(record)), "counter_mismatch")

    def test_v1_cannot_upgrade_without_new_observations(self):
        trace = _invented()
        trace["scenario"] = "first-party-current-turn-v1"
        for row in trace["steps"]:
            del row["ui_turn_send_requests"], row["controlled_replay_receipts"]
        self.assertEqual(inspect_trace(_encode(trace)), "unsupported_profile")
        trace["scenario"] = "first-party-current-turn-v2"
        self.assertEqual(inspect_trace(_encode(trace)), "counter_mismatch")

    def test_missing_extra_duplicate_bad_encoding_and_limits(self):
        raw = _encode(_invented())
        for data in (b"", b"null", b"{}", b"\xff", raw + raw, raw + b" " * 8192, b"[" * 4096,
                     b'{"host":"hosted",' + raw[1:], b'{"release_approved":true,' + raw[1:],
                     raw.replace(b'"scope_mismatches": 0', b'"scope_mismatches":1,"scope_mismatches":0'),
                     raw.replace(b'"user_rows": 0', b'"user_rows":false'),
                     raw.replace(b'"user_rows": 1', b'"user_rows":1.0')):
            self.assertNotEqual(inspect_trace(data), _PENDING)
        for key in ("device_id", "domain", "chat", "grant", "cookie"):
            record = _invented()
            record["steps"][0][key] = "not accepted"
            self.assertEqual(inspect_trace(_encode(record)), "counter_mismatch")

    def test_every_check_mandatory_and_exact(self):
        for key, count in _invented()["checks"].items():
            for value in (1 - count, bool(count), float(count), None):
                record = _invented()
                record["checks"][key] = value
                self.assertEqual(inspect_trace(_encode(record)), "scope_or_effect_check_failed")
            record = _invented()
            del record["checks"][key]
            self.assertEqual(inspect_trace(_encode(record)), "scope_or_effect_check_failed")

    def test_dropped_reordered_and_duplicate_steps(self):
        for i in range(len(_invented()["steps"])):
            for operation in ("drop", "reorder", "duplicate"):
                record = _invented()
                rows = record["steps"]
                if operation == "drop":
                    del rows[i]
                elif operation == "duplicate":
                    rows.insert(i, rows[i])
                else:
                    rows[i], rows[i-1] = rows[i-1], rows[i]
                self.assertNotEqual(inspect_trace(_encode(record)), _PENDING)

    def test_duplicate_model_call_or_storage_and_unseen_denials_fail_at_every_phase(self):
        for i, row in enumerate(_invented()["steps"]):
            for key in row.keys() - {"phase"}:
                record = _invented()
                record["steps"][i][key] += 1
                self.assertEqual(inspect_trace(_encode(record)), "counter_mismatch")
                del record["steps"][i][key]
                self.assertEqual(inspect_trace(_encode(record)), "counter_mismatch")


if __name__ == "__main__":
    unittest.main()

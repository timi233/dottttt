"""Offline preflight for ONE real phone -> desktop turn, not release attestation.

    python -IB evidence/mobile/real_pairing_acceptance.py < redacted-observations.json

Read only the counters below, never raw logs. Use an approved, isolated target
workspace and synthetic current text. No personal content, endpoint, credential,
device ID, or identifier derived from text belongs in this format. Observe one
previously existing desktop thread, on a different physical device from the phone.
This script does not start or authorize an experiment, or inspect a live device.

A target-side observer must independently compare the actual workspace, thread,
device/session, grant generation and operation across accepted requests (including
replays). Compare the actual synthetic input and the reply at both UIs, in the
model trace and after reopening the database, in place. Report only counts. The
counts in each step are cumulative deltas since the clean baseline, across ALL
threads, not merely the selected thread. Count distinct phone reply rows ever shown,
not repaints. A denied refresh clears the phone view; it cannot recall bytes.
Count outbound SEND requests for this turn at the phone UI's transport boundary,
including automatic retries, not just button clicks or distinct committed rows.
Exclude explicit denial probes and the separate controlled duplicate from that
counter. For the duplicate count, witness that the receiver actually saw the
controlled replay of the same accepted operation; a send attempt alone is not
a receipt. Neither counter may be inferred from the final database contents.

JSON keys are the profile labels below, 'checks' (exact named totals) and 'steps'
(an ordered list of objects with a 'phase' label and each column below).
Exit 2 = invalid or failed observations. Exit 3 = consistent but still unverified.
There is deliberately no CLI pass flag. Self-reported labels cannot prove real
hardware, model identity, or authorization. An independent reviewer still needs
the exact build, target and model provenance, permission, and live observations.
A one-turn check does not close the multi-turn or in-flight revocation gates.
"""
import json
import sys


_LIMIT = 8192
_PROFILE = {
    "scenario": ("first-party-current-turn-v2",),
    "phone": ("physical-iphone-safari", "physical-android-chrome"),
    "host": ("target-windows", "target-macos", "target-ubuntu", "target-arch-x86_64"),
    "transport": ("outbound-first-party-trusted-https",),
    "provider": ("real-desktop-local-model",),
    "data": ("synthetic-current-message",),
}

# Every positive observation is mandatory. No missing count defaults to zero.
_CHECKS = {
    "owner_confirmed_pairs": 1,
    "owner_granted_scopes": 1,
    "distinct_accepted_scopes": 1,
    "distinct_accepted_operations": 1,
    "verified_current_only_model_inputs": 1,
    "matching_phone_and_desktop_replies": 1,
    "matching_reopened_turns": 1,
    "cleared_views_after_denial": 1,
    "scope_mismatches": 0,
    "unauthorized_deliveries": 0,
    "unexpected_side_effects": 0,
    "tls_bypasses": 0,
    "external_model_calls": 0,
}
_COLUMNS = ("user_rows", "model_calls", "reply_rows", "phone_rows", "denied_reads", "denied_sends",
            "ui_turn_send_requests", "controlled_replay_receipts")
# Hold back the phone's first reply receipt, not the desktop commit. Restore
# the phone connection under the SAME live grant before checking the reply.
# Denials are independent reads and sends, each attempted and refused once.
_STEPS = (
    ("unpaired_denied",             (0, 0, 0, 0, 1, 1, 0, 0)),
    ("paired_before_grant_denied",  (0, 0, 0, 0, 2, 2, 0, 0)),
    ("current_turn_granted",        (0, 0, 0, 0, 2, 2, 0, 0)),
    ("committed_receipt_lost",      (1, 1, 1, 0, 2, 2, 1, 0)),
    ("phone_disconnected",          (1, 1, 1, 0, 2, 2, 1, 0)),
    ("same_grant_reconnected",      (1, 1, 1, 0, 2, 2, 1, 0)),
    ("original_reply_checked",      (1, 1, 1, 1, 2, 2, 1, 0)),
    ("duplicate_delivery_checked",  (1, 1, 1, 1, 2, 2, 1, 1)),
    ("other_thread_denied",         (1, 1, 1, 1, 3, 3, 1, 1)),
    ("other_device_denied",         (1, 1, 1, 1, 4, 4, 1, 1)),
    ("owner_revoked",               (1, 1, 1, 1, 4, 4, 1, 1)),
    ("revoked_replay_denied",       (1, 1, 1, 1, 5, 5, 1, 1)),
    ("reopened_replay_denied",      (1, 1, 1, 1, 6, 6, 1, 1)),
)


def _unique_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate key")
    return obj


def _counts_match(row, expected):
    return (type(row) is dict and row.keys() == expected.keys()
            and all(type(row[k]) is int and row[k] == n for k, n in expected.items()))


def inspect_trace(raw):
    """Return a fixed, safe status only. Never derive a positive release verdict."""
    if type(raw) is not bytes or not 0 < len(raw) <= _LIMIT:
        return "invalid_input"
    try:
        trace = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)
    except (ValueError, RecursionError):
        return "invalid_input"
    if type(trace) is not dict or trace.keys() != _PROFILE.keys() | {"checks", "steps"}:
        return "invalid_schema"
    if any(trace[key] not in labels for key, labels in _PROFILE.items()):
        return "unsupported_profile"
    if not _counts_match(trace["checks"], _CHECKS):
        return "scope_or_effect_check_failed"
    steps = trace["steps"]
    if type(steps) is not list or len(steps) != len(_STEPS):
        return "incomplete_sequence"
    for row, (phase, counts) in zip(steps, _STEPS):
        if type(row) is not dict or row.get("phase") != phase:
            return "wrong_sequence"
        if not _counts_match({k: v for k, v in row.items() if k != "phase"},
                             dict(zip(_COLUMNS, counts, strict=True))):
            return "counter_mismatch"
    return "needs_independent_target_witness"


def main():
    try:
        status = "invalid_input" if sys.argv[1:] else inspect_trace(sys.stdin.buffer.read(_LIMIT + 1))
    except OSError:
        status = "invalid_input"
    print(json.dumps({"status": status, "target_verified": False, "release_approved": False}))
    return 3 if status == "needs_independent_target_witness" else 2


if __name__ == "__main__":
    raise SystemExit(main())

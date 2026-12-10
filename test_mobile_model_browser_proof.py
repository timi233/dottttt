"""Offline proof format and scope regressions; no real requests or credentials."""
from base64 import urlsafe_b64decode, urlsafe_b64encode
from dataclasses import replace
from unittest.mock import patch
import unittest

from mobile_model_browser_proof import (
    BrowserModelProofScope, BrowserModelProofs, MAX_BROWSER_MODEL_PROOF_S, ModelProofPurpose,
)
from mobile_readonly_protocol import TrustedMobileEndpoint


NOW = 1700000000
PURPOSE = ModelProofPurpose.SUBMIT


class BrowserModelProofTests(unittest.TestCase):
    def setUp(self):
        self.endpoint = TrustedMobileEndpoint("https://127.0.0.1:4443")
        self.scope = BrowserModelProofScope(workspace_scope="synthetic-proof-workspace",
            endpoint=self.endpoint, device_id="a" * 32, session_digest=b"R" * 32,
            thread_id="b" * 32, consent_generation=3,
            session_expires_at=NOW + 600, consent_expires_at=NOW + 400)

    def policy(self, *, enabled=True, endpoint=None, workspace=None):
        return BrowserModelProofs(workspace_scope=workspace or self.scope.workspace_scope,
                                  endpoint=endpoint or self.endpoint, enabled=enabled)

    def test_default_and_non_boolean_opt_in_hard_off(self):
        proof = self.policy().issue(self.scope, purpose=PURPOSE, now=NOW)
        with patch("mobile_model_browser_proof.token_bytes",
                   side_effect=AssertionError("disabled policy requested entropy")):
            for flag in (False, 0, 1, None, "enabled"):
                policy = self.policy(enabled=flag)
                self.assertIsNone(policy.issue(self.scope, purpose=PURPOSE, now=NOW))
                self.assertFalse(policy.verify(proof, self.scope, purpose=PURPOSE, now=NOW))

    def test_same_exact_purpose_and_scope_only(self):
        policy = self.policy()
        proof = policy.issue(self.scope, purpose=PURPOSE, now=NOW)
        self.assertIsInstance(proof, str)
        self.assertEqual(len(proof), 66)
        self.assertTrue(policy.verify(proof, self.scope, purpose=PURPOSE, now=NOW))
        for modified in (
                replace(self.scope, workspace_scope="other"),
                replace(self.scope, endpoint=TrustedMobileEndpoint(self.endpoint.origin)),
                replace(self.scope, endpoint=TrustedMobileEndpoint("https://127.0.0.1:4444")),
                replace(self.scope, device_id="c" * 32), replace(self.scope, session_digest=b"S" * 32),
                replace(self.scope, thread_id="d" * 32), replace(self.scope, consent_generation=4),
                None):
            self.assertFalse(policy.verify(proof, modified, purpose=PURPOSE, now=NOW))
        for other in (ModelProofPurpose.CONTINUE, ModelProofPurpose.STATUS, ModelProofPurpose.READ_REPLY):
            self.assertNotEqual(proof, policy.issue(self.scope, purpose=other, now=NOW))
            self.assertFalse(policy.verify(proof, self.scope, purpose=other, now=NOW))
        self.assertIsNone(policy.issue(self.scope, purpose="submit", now=NOW))

    def test_runtime_rekey_restart_and_inherited_pid_fail_closed(self):
        first, restarted = self.policy(), self.policy()
        proof = first.issue(self.scope, purpose=PURPOSE, now=NOW)
        self.assertNotEqual(proof, restarted.issue(self.scope, purpose=PURPOSE, now=NOW))
        self.assertFalse(restarted.verify(proof, self.scope, purpose=PURPOSE, now=NOW))
        with patch("mobile_model_browser_proof.getpid", return_value=first._pid + 1):
            self.assertFalse(first.verify(proof, self.scope, purpose=PURPOSE, now=NOW))
            self.assertIsNone(first.issue(self.scope, purpose=PURPOSE, now=NOW))

    def test_short_expiry_capped_to_current_session_and_consent(self):
        policy = self.policy()
        proof = policy.issue(self.scope, purpose=PURPOSE, now=NOW)
        self.assertFalse(policy.verify(proof, self.scope, purpose=PURPOSE, now=NOW - 1))
        self.assertTrue(policy.verify(proof, self.scope, purpose=PURPOSE,
                                      now=NOW + MAX_BROWSER_MODEL_PROOF_S - 1))
        self.assertFalse(policy.verify(proof, self.scope, purpose=PURPOSE,
                                       now=NOW + MAX_BROWSER_MODEL_PROOF_S))
        for short in (replace(self.scope, session_expires_at=NOW + 5),
                      replace(self.scope, consent_expires_at=NOW + 5)):
            issued = policy.issue(short, purpose=PURPOSE, now=NOW)
            self.assertTrue(policy.verify(issued, short, purpose=PURPOSE, now=NOW + 4))
            self.assertFalse(policy.verify(issued, short, purpose=PURPOSE, now=NOW + 5))
            self.assertFalse(policy.verify(proof, short, purpose=PURPOSE, now=NOW))
        self.assertIsNone(policy.issue(replace(self.scope, consent_expires_at=NOW),
                                       purpose=PURPOSE, now=NOW))
        self.assertIsNone(policy.issue(replace(self.scope, session_expires_at=NOW),
                                       purpose=PURPOSE, now=NOW))

    def test_tampered_time_mac_and_noncanonical_alias_are_rejected(self):
        policy = self.policy()
        proof = policy.issue(self.scope, purpose=PURPOSE, now=NOW)
        raw = urlsafe_b64decode(proof + "==")
        def encoded(v):
            return urlsafe_b64encode(v).decode("ascii").rstrip("=")
        self.assertEqual(raw[1:9], NOW.to_bytes(8, "big"))
        self.assertEqual(raw[9:17], (NOW + MAX_BROWSER_MODEL_PROOF_S).to_bytes(8, "big"))
        self.assertNotIn(self.scope.session_digest, raw)
        self.assertNotIn(self.scope.device_id.encode(), raw)
        # With 49 bytes, the last sextet has four unused low bits.
        alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
        alias = proof[:-1] + alphabet[alphabet.index(proof[-1]) | 1]
        self.assertNotEqual(alias, proof)
        self.assertEqual(urlsafe_b64decode(alias + "=="), raw)
        for malformed in (
                None, b"x" * 66, "", proof + "=", proof + " ", " " + proof, proof[:-1], alias,
                encoded(b"\x02" + raw[1:]),
                encoded(raw[:9] + (NOW + 20).to_bytes(8, "big") + raw[17:]),
                encoded(raw[:-1] + bytes([raw[-1] ^ 1])),
                "A" * 4096):
            self.assertFalse(policy.verify(malformed, self.scope, purpose=PURPOSE, now=NOW))

    def test_invalid_scope_and_time_never_issue(self):
        policy = self.policy()
        for invalid in (
                replace(self.scope, device_id="A" * 32), replace(self.scope, thread_id=" b" * 16),
                replace(self.scope, session_digest=bytearray(32)), replace(self.scope, session_digest=b""),
                replace(self.scope, consent_generation=True), replace(self.scope, consent_generation=0),
                replace(self.scope, consent_generation=1 << 63), replace(self.scope, session_expires_at=True),
                replace(self.scope, consent_expires_at=float("inf"))):
            self.assertIsNone(policy.issue(invalid, purpose=PURPOSE, now=NOW))
        for invalid_now in (None, True, -1, float("nan"), NOW + .5, 1 << 63, str(NOW)):
            self.assertIsNone(policy.issue(self.scope, purpose=PURPOSE, now=invalid_now))
        with self.assertRaises(ValueError):
            self.policy(workspace="../noncanonical")

    def test_no_session_mutation_store_or_network_side_effect(self):
        policy = self.policy()
        original = (self.scope.session_expires_at, self.scope.consent_expires_at)
        with patch("sqlite3.connect", side_effect=AssertionError("store opened")), \
             patch("socket.socket", side_effect=AssertionError("socket opened")), \
             patch("mobile_sessions.MobileSessionStore._checked_time",
                   side_effect=AssertionError("session clock touched")):
            proof = policy.issue(self.scope, purpose=PURPOSE, now=NOW)
            self.assertTrue(policy.verify(proof, self.scope, purpose=PURPOSE, now=NOW))
            self.assertFalse(policy.verify(proof, None, purpose=PURPOSE, now=NOW))
        self.assertEqual(original, (self.scope.session_expires_at, self.scope.consent_expires_at))
        self.assertNotIn(proof, repr(policy))
        self.assertNotIn(self.scope.session_digest.hex(), repr(self.scope))


if __name__ == "__main__":
    unittest.main()

"""Real headful/source prestart UI; no real private interface asserted.

Loopback and certificate/registry checks use actual sealed native fixtures.
The positive private interface *review shape* is a synthetic presentation
witness only; no kernel private interface, binding or remote phone is claimed.
"""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import gc
from time import monotonic
import tkinter as tk
import unittest
from unittest.mock import patch

import mobile_enrolled_phone_loopback as proof
from mobile_native_enrolled_pairing import open_native_enrolled_private_endpoint_review
from mobile_native_enrolled_desktop import open_enrolled_desktop_pilot
import test_mobile_enrolled_pairing_listener as fixture
import test_mobile_native_enrolled_desktop as native_fixture


class NativePrivatePrestart(fixture.RealEnrolledPairing):
    def setUp(self):
        self.addCleanup(gc.collect)
        super().setUp()
        previous = tk._default_root
        try:
            self.root = tk.Tk()
        except tk.TclError:
            self.skipTest("private Tk display unavailable")
        self.addCleanup(self.close_root, previous)
        self.root.geometry("850x600")
        self.root.update()
        self.config = proof.EnrolledPrivateEndpoint("dot-e2e-d", 701, "192.168.231.1/30", "192.168.231.2")
        # Certificate identities in the positive UI fixture still come from
        # actual verified loopback contexts. Only the private interface
        # readback portion is substituted for this presentation-only test.
        self.assertTrue(proof.verify_enrolled_loopback_endpoint(
            enabled=True, confirmed=True, listener=self.listener, endpoint=self.endpoint,
            phone=self.phone, fixed_port=self.port, trusted_name_binding=(self.host, ("127.0.0.1",)),
            desktop_tls=self.desk_tls, probe_tls=self.probe,
            expected_server_leaf_sha256=self.digest("primary"),
            expected_server_issuer_sha256=self.digest("server")))
        self.witness = proof.EnrolledPrivateEndpointReview(
            self.config.interface_name, self.config.interface_index, self.config.interface_cidr,
            self.config.peer_ipv4, self.endpoint.origin, self.port, self.digest("primary"),
            self.digest("server"), self.pin.client_sha256, self.pin.issuer_sha256,
            (101, 102, 103), (self.endpoint, self.phone, self.desk_tls, self.probe))

    def close_root(self, previous):
        try:
            if self.root.winfo_exists():
                self.root.destroy()
        except tk.TclError:
            pass
        self.root = None
        gc.collect()
        self.assertIs(tk._default_root, previous)

    def open_review(self, **overrides):
        return open_native_enrolled_private_endpoint_review(**(dict(
            enabled=True, parent=self.root, pairing=self.pairer, listener=self.listener,
            private_endpoint=self.config, fixed_port=self.port,
            trusted_name_binding=(self.host, ("192.168.231.1",)), probe_tls=self.probe,
            expected_server_leaf_sha256=self.digest("primary"),
            expected_server_issuer_sha256=self.digest("server")) | overrides))

    def take(self, view, **overrides):
        return view.take_confirmation(**(dict(pairing=self.pairer, listener=self.listener,
                                            private_endpoint=self.config) | overrides))

    def assert_unmounted(self):
        self.assertIsNone(self.pairer._transport)
        self.assertIsNone(self.pairer._scope_owner)
        self.assertIsNone(self.pairer._candidate)
        self.assertEqual(self.listener.getsockname(), ("127.0.0.1", self.port))

    def test_actual_loopback_rejected_as_private_no_window_or_network_changes(self):
        with patch("socket.getaddrinfo", side_effect=AssertionError("no DNS discovery")), \
             patch("mobile_enrolled_pairing_listener.open_enrolled_pairing_listener",
                   side_effect=AssertionError("must not activate listener")):
            self.assertIsNone(self.open_review())
        self.assertEqual(self.root.winfo_children(), [])
        self.assert_unmounted()
        with patch.object(proof, "review_enrolled_private_endpoint", side_effect=AssertionError("no probe")):
            self.assertIsNone(self.open_review(enabled=False))

    def test_actual_tk_displays_exact_review_and_one_shot_same_handle_native_receipt(self):
        with patch.object(proof, "review_enrolled_private_endpoint", return_value=self.witness) as verify, \
             patch("mobile_enrolled_pairing_listener.open_enrolled_pairing_listener",
                   side_effect=AssertionError("must not activate listener")), \
             patch("socket.getaddrinfo", side_effect=AssertionError("must not query DNS")):
            view = self.open_review()
            self.assertIsNotNone(view)
            self.addCleanup(view.close)
            self.root.update()
            self.assertEqual(view.window.title(), "核对指定私有连接（源码试点）")
            self.assertEqual(view._copy.cget("state"), "disabled")
            shown = view._copy.get("1.0", "end-1c")
            for value in (self.config.interface_name, self.config.interface_cidr, self.config.peer_ipv4,
                          str(self.config.interface_index), self.endpoint.origin, self.pin.desktop,
                          self.pin.handset, self.witness.server_leaf_sha256, self.witness.server_issuer_sha256,
                          self.witness.phone_leaf_sha256, self.witness.phone_issuer_sha256):
                self.assertIn(value, shown)
            self.assertEqual(verify.call_count, 1)
            self.assertIsNone(self.open_review())  # No parallel review for same pairing.
            self.assert_unmounted()
            view.window.geometry("385x290")
            self.root.update()
            for button in (view._cancel, view._approve):
                self.assertTrue(button.winfo_viewable())
                self.assertLessEqual(button.winfo_rooty() + button.winfo_height(),
                                     view.window.winfo_rooty() + view.window.winfo_height())
            view._approve.invoke()
            self.assertIsNone(view.window)
            self.assertEqual(verify.call_count, 2)
            self.assertIsNone(self.open_review())  # Confirmed but not yet taken.
            self.assert_unmounted()
            with ThreadPoolExecutor(max_workers=1) as worker:
                self.assertFalse(worker.submit(self.take, view).result(2))
            self.assertTrue(self.take(view))
            self.assertEqual(verify.call_count, 3)
            self.assertFalse(self.take(view))
            self.assertIsNone(view._shown)
            new_view = self.open_review()
            self.assertIsNotNone(new_view)
            new_view.close()
            self.assert_unmounted()

    def test_stale_socket_or_context_evidence_before_or_after_confirmation_is_not_accepted(self):
        old = self.witness
        for changed, late in ((replace(old, _identity=(1, 2, 3)), False),
                              (replace(old, _contexts=(object(), *old._contexts[1:])), True)):
            with self.subTest(late=late):
                outcomes = (old, old, changed) if late else (old, changed)
                with patch.object(proof, "review_enrolled_private_endpoint", side_effect=outcomes):
                    view = self.open_review()
                    self.assertIsNotNone(view)
                    self.addCleanup(view.close)
                    view._approve.invoke()
                    self.assertFalse(self.take(view))
                    self.assertIsNone(view._shown)
                    self.assert_unmounted()

    def test_exact_config_and_cancellation_deadline_and_replaced_handle_are_not_approval(self):
        with patch.object(proof, "review_enrolled_private_endpoint",
                          return_value=replace(self.witness, peer_ipv4="192.168.231.3")):
            self.assertIsNone(self.open_review())
        with patch.object(proof, "review_enrolled_private_endpoint", return_value=self.witness):
            view = self.open_review()
            view._cancel.invoke()
            self.assertFalse(self.take(view))
            view = self.open_review()
            view._limit = monotonic() - 1
            view._approve.invoke()
            self.assertFalse(self.take(view))
            view = self.open_review()
            view._approve.invoke()
            # An equal value is not the original caller-owned object.
            self.assertFalse(self.take(view, private_endpoint=replace(self.config)))
            self.assertFalse(self.take(view))
            self.assert_unmounted()

    def test_enrollment_revoke_during_review_rejects_even_identical_presentation(self):
        from mobile_enrolled_phone_identity import revoke_phone_certificate
        with patch.object(proof, "review_enrolled_private_endpoint", return_value=self.witness) as verify:
            view = self.open_review()
            self.assertIsNotNone(view)
            self.addCleanup(view.close)
            self.assertTrue(revoke_phone_certificate(directory=self.phone_dir, expected=self.phone_pin,
                                                    confirmed=True))
            view._approve.invoke()
            self.assertFalse(self.take(view))
            # Real SQLite enrollment fence denies before invoking the mocked
            # renderer witness for a second time.
            self.assertEqual(verify.call_count, 1)
            self.assert_unmounted()


class PrivateCandidateNativeMountDenied(native_fixture.EnrolledDesktopPilotNative):
    def test_source_private_candidate_never_mounts_original_loopback_pilot(self):
        from mobile_native_enrolled_pairing import open_native_enrolled_pairing_dialog
        root = self.make_root()
        try:
            # This test substitutes only the mode marker, not native TLS or
            # network authority. Existing source pilot must stop at that fence.
            with patch.object(self.listener_handle, "_private_binding", object(), create=True):
                with self.assertRaisesRegex(ValueError, "本机服务与待用"):
                    open_enrolled_desktop_pilot(enabled=True, root=root, service=self.service,
                                                 owner=self.owner)
                with self.assertRaisesRegex(ValueError, "私有直连候选尚未通过真机验收"):
                    open_native_enrolled_pairing_dialog(enabled=True, parent=root, owner=self.owner,
                                                         listener=self.listener_handle)
            self.assertEqual(root.winfo_children(), [])
            self.assertIsNone(self.owner._grant)
        finally:
            self.clean(root, None)


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(cls(name) for cls in (NativePrivatePrestart, PrivateCandidateNativeMountDenied)
                              for name in cls.__dict__ if name.startswith("test_"))


if __name__ == "__main__":
    unittest.main()

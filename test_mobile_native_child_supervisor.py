"""Linux lifecycle and FD transfer tests, NOT an executable/bootstrap proof."""
from contextlib import ExitStack, closing
import os
from select import select
import signal
import socket
from subprocess import DEVNULL, PIPE, Popen
import sys
import unittest
from unittest.mock import patch

from mobile_native_child_supervisor import (
    NativeChildClose, _pidfds_supported, own_prelaunched_native_child, prepare_native_child_channels,
)


_CHILD = '''
import os, signal, sys
if len(sys.argv) == 2:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
os.write(1, b"READY")
while True:
    signal.pause()
'''


class DisabledNativeChild(unittest.TestCase):
    def test_default_not_process_or_descriptor_provisioning(self):
        with patch("mobile_native_child_supervisor._pidfds_supported", side_effect=AssertionError):
            self.assertIsNone(own_prelaunched_native_child())
            self.assertIsNone(own_prelaunched_native_child(enabled=True))
            self.assertIsNone(prepare_native_child_channels())
            self.assertIsNone(prepare_native_child_channels(confirmed=True))


@unittest.skipUnless(_pidfds_supported(), "Linux pidfd and anonymous seqpacket required")
class OwnedNativeChildTests(unittest.TestCase):
    def setUp(self):
        self.stack = self.enterContext(ExitStack())

    def pair(self, seq=True):
        left, right = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET if seq else socket.SOCK_STREAM)
        return self.stack.enter_context(closing(left)), self.stack.enter_context(closing(right))

    def launch(self, endpoints=(), *, ignore=False):
        proc = Popen([sys.executable, "-I", "-B", "-S", "-c", _CHILD, *(["ignore"] if ignore else [])],
                     close_fds=True, pass_fds=tuple(endpoint.fileno() for endpoint in endpoints),
                     stdin=DEVNULL, stdout=PIPE, stderr=DEVNULL)
        self.addCleanup(self.clear_test_child, proc)
        self.assertTrue(select((proc.stdout,), (), (), 6)[0], "test child did not start")
        self.assertEqual(os.read(proc.stdout.fileno(), 5), b"READY")
        return proc

    @staticmethod
    def clear_test_child(proc):
        # Fixture owns this exact stdlib Popen, and only uses its PID fallback
        # when ownership was never transferred. The product uses pidfd only.
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
        proc.stdout.close()

    def test_fd_transfer_pidfd_reap_and_no_sibling_signal(self):
        gen, inherited_gen = self.pair()
        op, inherited_op = self.pair()
        ends = inherited_gen, inherited_op
        other = self.launch()
        proc = self.launch(ends)
        pid = proc.pid
        child = own_prelaunched_native_child(enabled=True, confirmed=True, process=proc, child_endpoints=ends)
        self.assertIsNotNone(child)
        self.addCleanup(child.close)
        self.assertEqual(child.pid, pid)
        self.assertEqual([end.fileno() for end in ends], [-1, -1])
        self.assertFalse(select((gen, op), (), (), 0)[0], "child still owns both inherited endpoints")
        report = child.close()
        self.assertEqual(report, NativeChildClose("not_attached", "terminated_owned", -signal.SIGTERM))
        self.assertIs(child.close(), report)
        self.assertEqual(proc.returncode, -signal.SIGTERM)
        self.assertIsNone(other.poll())
        for endpoint in (gen, op):
            endpoint.settimeout(2)
            self.assertEqual(endpoint.recv(1), b"")

    def test_preexisting_process_without_exact_inheritance_is_never_adopted(self):
        _, inherited_gen = self.pair()
        _, inherited_op = self.pair()
        other = self.launch()
        self.assertIsNone(own_prelaunched_native_child(enabled=True, confirmed=True, process=other,
                            child_endpoints=(inherited_gen, inherited_op)))
        self.assertGreaterEqual(inherited_gen.fileno(), 3)
        self.assertGreaterEqual(inherited_op.fileno(), 3)
        self.assertIsNone(other.poll())

    def test_unexpected_inheritable_pidfd_does_not_transfer_or_signal(self):
        _, gen = self.pair()
        _, op = self.pair()
        proc = self.launch((gen, op))
        original = os.pidfd_open

        def inherited(pid, flags):
            descriptor = original(pid, flags)
            os.set_inheritable(descriptor, True)
            return descriptor

        with patch("mobile_native_child_supervisor.os.pidfd_open", side_effect=inherited), \
             patch("mobile_native_child_supervisor.signal.pidfd_send_signal", side_effect=AssertionError):
            self.assertIsNone(own_prelaunched_native_child(enabled=True, confirmed=True, process=proc,
                                child_endpoints=(gen, op)))
        self.assertGreaterEqual(gen.fileno(), 3)
        self.assertGreaterEqual(op.fileno(), 3)
        self.assertIsNone(proc.poll())

    def test_wrong_socket_shape_and_aliased_descriptors_remain_caller_owned(self):
        _, gen = self.pair()
        _, wrong = self.pair(seq=False)
        proc = self.launch((gen, wrong))
        for ends in ((gen, wrong), (gen, gen)):
            self.assertIsNone(own_prelaunched_native_child(enabled=True, confirmed=True, process=proc,
                                child_endpoints=ends))
        self.assertGreaterEqual(gen.fileno(), 3)
        self.assertGreaterEqual(wrong.fileno(), 3)
        self.assertIsNone(proc.poll())

    def test_grace_expiry_signals_only_the_owned_pidfd(self):
        _, gen = self.pair()
        _, op = self.pair()
        proc = self.launch((gen, op), ignore=True)
        child = own_prelaunched_native_child(enabled=True, confirmed=True, process=proc,
                                             child_endpoints=(gen, op))
        self.assertIsNotNone(child)
        self.addCleanup(child.close)
        with patch("mobile_native_child_supervisor._TERM_SECONDS", .08):
            self.assertEqual(child.close(),
                             NativeChildClose("not_attached", "killed_owned", -signal.SIGKILL))

    def test_foreign_wait_status_cannot_be_recovered_by_numeric_pid(self):
        _, gen = self.pair()
        _, op = self.pair()
        proc = self.launch((gen, op))
        child = own_prelaunched_native_child(enabled=True, confirmed=True, process=proc,
                                             child_endpoints=(gen, op))
        self.assertIsNotNone(child)
        # Deliberately break the exclusive-transfer contract. Prove the
        # lifecycle refuses to infer status or signal the old numeric PID.
        proc.kill()
        proc.wait(timeout=5)
        with patch("mobile_native_child_supervisor.signal.pidfd_send_signal", side_effect=AssertionError):
            self.assertEqual(child.close(), NativeChildClose("not_attached", "unconfirmed", None))


# A lifecyle-only fixture, using the genuine two controls with proof/route
# projected by the test. No HTTP, TLS asset, model or executable provenance.
_BOUND_CHILD = """
import json, os, signal, sys
from mobile_local_operation_ipc import adopt_local_operation_control
from mobile_local_stage_ipc import adopt_local_desktop_stage
from mobile_outbound_client import _ApprovedRoute
from mobile_outbound_owner import DesktopOutboundPeer, _StoreRetirement

os.write(1, b"WAIT")
scope, origin, expiry, generation = json.loads(sys.stdin.readline())
stage_fd, operation_fd = map(int, sys.argv[1:])
stage = adopt_local_desktop_stage(enabled=True, confirmed=True, inherited_fd=stage_fd,
                                 scope=scope, coordinator=origin, expires=expiry)
assert stage is not None
control = adopt_local_operation_control(enabled=True, confirmed=True, inherited_fd=operation_fd,
                                        scope=scope, coordinator=origin, expires=expiry, stage=stage)
assert control is not None
peer = DesktopOutboundPeer(**{k: scope[k] for k in ("deployment", "desktop", "device", "session")})
route = _ApprovedRoute(peer, scope["workspace"], scope["thread_id"], generation, expiry)
assert stage.activate(route, expires=expiry)
assert control.bind_route(route, retirement=_StoreRetirement())
os.write(1, b"BOUND")
while True:
    signal.pause()
"""


@unittest.skipUnless(_pidfds_supported(), "Linux pidfd and anonymous seqpacket required")
class BoundChannelOwnershipTests(unittest.TestCase):
    def setUp(self):
        from contextlib import nullcontext
        from time import monotonic
        from types import SimpleNamespace
        from mobile_coordinator_inherited_review import open_inherited_operation_review
        from mobile_coordinator_proposals import open_quarantined_operations
        from mobile_coordinator_service import LoopbackCoordinator
        from mobile_native_operation_authority import open_native_operation_authority

        self.labels = dict(deployment="synthetic", desktop="owned", device="a" * 32, session="local",
                           workspace="workspace", thread_id="b" * 32)
        self.origin, self.expiry, self.generation = "https://coordinator.invalid:34033", monotonic() + 20, "c" * 32
        proof = SimpleNamespace(handle=object(), activity=lambda: nullcontext(True))
        pin = SimpleNamespace(deployment="synthetic", desktop="owned", workspace="workspace")
        service = LoopbackCoordinator(pin, proof)
        service._desktop_server = SimpleNamespace(authority=self.origin.removeprefix("https://"))
        service._pairing = SimpleNamespace(device_live=lambda value: value == self.labels["device"])
        self.addCleanup(service.revoke)
        self.operator = open_native_operation_authority(enabled=True)
        gate = open_quarantined_operations(enabled=True, resolve=service.resolve, operator=self.operator)
        stage = service.stage_scope(self.labels, expires=self.expiry, derive_authorize=gate.derive_authorize, confirmed=True)
        finalized = prepare_native_child_channels(enabled=True, confirmed=True, stage=stage)
        self.assertIsNotNone(finalized)
        self.channels = self.enterContext(finalized)
        self.review = open_inherited_operation_review(enabled=True, confirmed=True, quarantine=gate,
            authority=self.operator, control=self.channels.operation_control, origin=self.origin)
        self.assertIsNotNone(self.review)

    def _read(self, proc, expected):
        self.assertTrue(select((proc.stdout,), (), (), 5)[0])
        self.assertEqual(os.read(proc.stdout.fileno(), len(expected)), expected)

    def _launch(self):
        import json
        endpoints = tuple(fd.fileno() for fd in self.channels.child_endpoints)
        proc = Popen([sys.executable, "-I", "-B", "-S", "-c",
                      "import sys;sys.path.insert(0," + repr(os.path.dirname(__file__)) + ")\n" + _BOUND_CHILD,
                      *map(str, endpoints)], close_fds=True, pass_fds=endpoints, stdin=PIPE, stdout=PIPE, stderr=DEVNULL)
        self.addCleanup(OwnedNativeChildTests.clear_test_child, proc)
        self.addCleanup(proc.stdin.close)
        self._read(proc, b"WAIT")
        # Without the typed channel pair, the same reviewer is not enough to
        # attach a DRAINED receipt to a child. Nothing was closed on rejection.
        self.assertIsNone(own_prelaunched_native_child(enabled=True, confirmed=True, process=proc,
            child_endpoints=self.channels.child_endpoints, inherited_review=self.review))
        owned = own_prelaunched_native_child(enabled=True, confirmed=True, process=proc,
                                             channels=self.channels, inherited_review=self.review)
        self.assertIsNotNone(owned)
        self.addCleanup(owned.close)
        proc.stdin.write((json.dumps([self.labels, self.origin, self.expiry, self.generation]) + "\n").encode())
        proc.stdin.flush()
        self._read(proc, b"BOUND")
        # Create a genuinely approved and installed synthetic capsule, but
        # deliberately do not queue a message/provider call in this suite.
        scope = self.labels | {"generation": self.generation}
        review = self.operator.propose(scope=scope, operation_id="01234567-89ab-4cde-8f01-234567890abc",
                                       prompt="isolated lifecycle fixture")
        grant = self.operator.confirm(review, confirmed=True, allow_send=True, allow_original_reply=True)
        control = self.channels.operation_control
        capsule = grant.export_exact_operation(review, scope, origin=self.origin, expires=control.deadline())
        self.assertTrue(control.arm(grant, capsule))
        return owned, proc

    def test_exact_drained_receipt_precedes_teardown_of_owned_child(self):
        owned, proc = self._launch()
        self.channels.close()  # Must use the same DRAINED-first ordering on context close.
        report = owned.close()
        self.assertEqual(report.operation_drain, "drained")
        self.assertEqual(report.process, "terminated_owned")
        self.assertEqual(proc.returncode, -signal.SIGTERM)

    def test_abrupt_eof_does_not_imply_operation_drained(self):
        owned, proc = self._launch()
        # In the fixture only: simulate abrupt failure of this exact pidfd
        # before the production close sequence has obtained a peer receipt.
        signal.pidfd_send_signal(owned._pidfd, signal.SIGKILL)
        self.assertTrue(select((owned._pidfd,), (), (), 5)[0])
        report = owned.close()
        self.assertEqual(report, NativeChildClose("unconfirmed", "exited", -signal.SIGKILL))
        self.assertEqual(proc.returncode, -signal.SIGKILL)

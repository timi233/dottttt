"""Real anonymous inherited Linux endpoints; no HTTP, certificates or model."""
from contextlib import closing, nullcontext
import json
import os
from select import select
from subprocess import PIPE, Popen
import sys
from threading import Event, Thread
from time import monotonic
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from mobile_coordinator_service import LoopbackCoordinator
from mobile_local_operation_ipc import (
    _ARM, _CTL, _INSTALL, _encode, adopt_local_operation_control, open_local_operation_channel,
)
from mobile_local_stage_ipc import _supported, open_local_stage_channel
from mobile_native_operation_authority import open_native_operation_authority


_OPERATION = "01234567-89ab-4cde-8f01-234567890abc"
_TEXT = "核对这条原文。\n第二行"
_GENERATION = "a" * 32
_ORIGIN = "https://coordinator.invalid:31415"
_EXPECTED = dict(deployment="fixture", desktop="desk", device="d" * 32, session="only",
                 workspace="work", thread_id="b" * 32)


_CHILD = '''
import json, sys
from mobile_local_operation_ipc import adopt_local_operation_control
from mobile_local_stage_ipc import LocalDesktopStage, _labels
from mobile_outbound_client import _ApprovedRoute
from mobile_outbound_owner import DesktopOutboundPeer, _StoreRetirement
from threading import Event
from time import monotonic

from test_mobile_local_operation_ipc import _TEXT
scope, origin, expiry, operation, generation = json.loads(sys.stdin.readline())
prompt = _TEXT
# A private lifetime fixture only: generation native wiring is proven by
# the separate v2 suite. No GEN payload, network configuration or credentials.
from socket import socketpair, AF_UNIX, SOCK_SEQPACKET
stage_left, stage_fd = socketpair(AF_UNIX, SOCK_SEQPACKET)
with stage_left, stage_fd:
    stage = LocalDesktopStage(stage_fd, _labels(scope), origin, expiry)
    control = adopt_local_operation_control(enabled=True, confirmed=True,
        inherited_fd=int(sys.argv[1]), scope=scope, coordinator=origin, expires=expiry, stage=stage)
    assert control is not None
    retirement = _StoreRetirement()
    peer = DesktopOutboundPeer(**{key: scope[key] for key in ("deployment", "desktop", "device", "session")})
    route = _ApprovedRoute(peer, scope["workspace"], scope["thread_id"], generation, expiry)
    assert control.bind_route(route, retirement=retirement)
    assert control.verify_delivery(route, operation, prompt) is None
    print("READY", flush=True)
    try:
        for line in sys.stdin:
            if line.strip() == "verify":
                permit = control.verify_delivery(route, operation, prompt)
                assert permit is not None
                assert control.verify_delivery(route, operation, prompt+" ") is None
                # Nested gates are a fixture only. Hold each through its own
                # checkpoint; product code never nests these short fences.
                with permit._egress:
                    with retirement.gate:
                        print("HELD", flush=True)
                        limit = monotonic() + 5
                        while permit.live() and monotonic() < limit:
                            Event().wait(.01)
                        assert not permit.live()
                        assert control.verify_delivery(route, operation, prompt) is None
                        print("STOPPED", flush=True)
                        assert sys.stdin.readline().strip() == "release store"
                    print("STORE_DRAINABLE", flush=True)
                    assert sys.stdin.readline().strip() == "release egress"
                print("RELEASED", flush=True)
            elif line.strip() == "cutoff":
                control._worker.join(5)
                assert not control._worker.is_alive()
                assert control.verify_delivery(route, operation, prompt) is None
                print("ENDED", flush=True)
            elif line.strip() == "quit":
                break
    finally:
        control.close()
'''


class OperationDefaultTests(unittest.TestCase):
    def test_disabled_paths_do_not_open_fds(self):
        with patch("mobile_local_operation_ipc.socket.socketpair", side_effect=AssertionError), \
             patch("mobile_local_operation_ipc.os.get_inheritable", side_effect=AssertionError):
            self.assertIsNone(open_local_operation_channel())
            self.assertIsNone(adopt_local_operation_control())


@unittest.skipUnless(_supported(), "Linux same-launch endpoint required")
class OperationControlTests(unittest.TestCase):
    def setUp(self):
        # Real scope/activation and operator objects; fake previously proven
        # identity only for this no-network IPC suite. No TLS material.
        proof = SimpleNamespace(handle=object(), activity=lambda: nullcontext(True))
        service = LoopbackCoordinator(SimpleNamespace(deployment="fixture", desktop="desk", workspace="work"), proof)
        service._desktop_server = SimpleNamespace(authority=_ORIGIN.removeprefix("https://"))
        service._pairing = SimpleNamespace(device_live=lambda device: device == _EXPECTED["device"])
        self.addCleanup(service.revoke)
        self.expiry = monotonic() + 30.0
        self.authority = open_native_operation_authority(enabled=True)
        stage = service.stage_scope(_EXPECTED, expires=self.expiry,
            derive_authorize=lambda _: lambda *_: False, confirmed=True)
        self.assertIsNotNone(stage)
        gen, inherited = open_local_stage_channel(enabled=True, confirmed=True, stage=stage)
        self.addCleanup(inherited.close)
        self.addCleanup(gen.close)
        self.assertTrue(service._activate_local_generation(stage, _GENERATION, self.expiry, control=gen))
        self.control, self.peer = open_local_operation_channel(enabled=True, confirmed=True, stage=stage)
        self.addCleanup(self.peer.close)
        self.assertFalse(os.get_inheritable(self.peer.fileno()))
        self.enterContext(self.control)
        self.assertIsNone(open_local_operation_channel(enabled=True, confirmed=True, stage=stage))
        self.assertEqual(self.control.deadline(), self.expiry)
        self.scope = _EXPECTED | {"generation": _GENERATION}

    def launch_child(self):
        fd = self.peer.fileno()
        proc = Popen([sys.executable, "-B", "-c", _CHILD, str(fd)], stdin=PIPE, stdout=PIPE, stderr=PIPE,
                     pass_fds=(fd,), close_fds=True, bufsize=0)
        self.addCleanup(self.close_child, proc)
        self.peer.close()
        # Only test launch metadata, not text (fixture imports it locally).
        proc.stdin.write((json.dumps([_EXPECTED, _ORIGIN, self.expiry, _OPERATION, _GENERATION]) + "\n").encode())
        self.line(proc, b"READY")
        return proc

    @staticmethod
    def close_child(proc):
        if proc.poll() is None:
            proc.kill()
        proc.communicate(timeout=5)

    def line(self, proc, content):
        self.assertTrue(select((proc.stdout,), (), (), 6)[0], "child did not respond")
        self.assertEqual(proc.stdout.readline(), content + b"\n")

    def project(self, expires=None):
        review = self.authority.propose(scope=self.scope, operation_id=_OPERATION, prompt=_TEXT)
        self.assertIsNotNone(review)
        grant = self.authority.confirm(review, confirmed=True, allow_send=True, allow_original_reply=True)
        self.assertIsNotNone(grant)
        actual = grant.export_exact_operation(
            review, self.scope, origin=_ORIGIN, expires=self.expiry if expires is None else expires)
        self.assertIsNotNone(actual)
        return grant, actual

    def test_native_approved_capsule_acks_then_cutoff_and_drained_ack(self):
        proc = self.launch_child()
        grant, actual = self.project()
        self.assertNotIn(_TEXT.encode(), _encode(actual, self.expiry))
        self.assertTrue(self.control.arm(grant, actual))
        self.assertTrue(self.control.allows(actual))
        proc.stdin.write(b"verify\n")
        self.line(proc, b"HELD")

        result, finished = [], Event()
        def retire():
            result.append(self.control.retire())
            finished.set()
        worker = Thread(target=retire, daemon=True)
        worker.start()
        try:
            self.line(proc, b"STOPPED")
            self.assertFalse(self.control.allows(actual))
            self.assertFalse(finished.is_set(), "must not ACK while child store/egress remain held")
        finally:
            proc.stdin.write(b"release store\n")
        try:
            self.line(proc, b"STORE_DRAINABLE")
            self.assertFalse(finished.is_set(), "a drained ACK also needs the child egress fence")
        finally:
            proc.stdin.write(b"release egress\n")
        self.line(proc, b"RELEASED")
        self.assertTrue(finished.wait(5))
        self.assertEqual(result, [True])
        self.assertFalse(self.control.retire())
        self.assertFalse(self.control.arm(grant, actual))

    def test_wrong_native_projection_not_send_and_child_eof_denies(self):
        from dataclasses import replace
        proc = self.launch_child()
        grant, actual = self.project()
        self.assertFalse(self.control.arm(grant, replace(actual)))
        self.assertFalse(self.control.allows(actual))
        proc.stdin.write(b"cutoff\n")
        self.line(proc, b"ENDED")
        self.assertFalse(self.control.retire())

    def test_child_crash_revocation_is_unconfirmed_not_success(self):
        proc = self.launch_child()
        grant, actual = self.project()
        self.assertTrue(self.control.arm(grant, actual))
        proc.kill()
        proc.wait(5)
        self.assertFalse(self.control.retire())
        self.assertFalse(self.control.allows(actual))

    def test_wrong_scope_frame_is_rejected_before_install(self):
        proc = self.launch_child()
        grant, actual = self.project()
        fields = list(_ARM.unpack(_encode(actual, self.expiry)))
        fields[1] = b"z" * 32
        self.assertEqual(self.control._sock.send(_ARM.pack(*fields)), _ARM.size)
        proc.stdin.write(b"cutoff\n")
        self.line(proc, b"ENDED")
        self.assertFalse(self.control.allows(actual))
        self.assertFalse(self.control.retire())

    def test_wrong_ack_cannot_authorize_dispatch_or_drained_confirmation(self):
        grant, actual = self.project()
        seen = Event()
        self.peer.settimeout(3)
        def corrupt_ack():
            frame = self.peer.recv(_ARM.size + 1)
            if len(frame) == _ARM.size:
                self.peer.send(_CTL.pack(_INSTALL, b"z" * 32))
                seen.set()
        child = Thread(target=corrupt_ack, daemon=True)
        child.start()
        self.assertFalse(self.control.arm(grant, actual))
        child.join(4)
        self.assertTrue(seen.is_set())
        self.assertFalse(self.control.allows(actual))
        self.assertFalse(self.control.retire())

    def test_expiry_is_a_cutoff_without_remote_drained_ack(self):
        proc = self.launch_child()
        grant, actual = self.project(expires=monotonic() + 1.5)
        self.assertTrue(self.control.arm(grant, actual))
        proc.stdin.write(b"cutoff\n")
        self.line(proc, b"ENDED")
        self.assertFalse(self.control.allows(actual))
        self.assertFalse(self.control.retire())

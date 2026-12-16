"""Same-launch control tests with a separate desktop process and exact native UI."""
from contextlib import closing
import json
import os
import socket
from subprocess import PIPE, Popen
import sys
from time import monotonic
import unittest
from unittest.mock import patch

from mobile_local_stage_ipc import (
    _ACCEPT, _ACTIVATE, _FRAME, _NS, _commitment, _supported, LocalDesktopStage, adopt_local_desktop_stage,
    open_local_stage_channel,
)
from mobile_outbound_client import _ApprovedRoute
from mobile_outbound_owner import DesktopOutboundPeer
import test_mobile_outbound_staged_desktop as fixture


# A private test launch constructs approved LOCAL settings on each side; the
# supervised generation control endpoint itself never receives these settings.
_CHILD = """
import json, ssl, sys, tkinter as tk
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from contextlib import closing
from time import monotonic
from mobile_local_stage_ipc import adopt_local_desktop_stage
from mobile_outbound_identity import AuthenticatedChannel, OutboundIdentityPin, bind_outbound_identity
from mobile_outbound_owner import DesktopOutboundPeer
from mobile_outbound_https import open_loopback_desktop_https
from mobile_outbound_runtime import DesktopOutboundLaunch, select_local_outbound_workspace
from mobile_outbound_owner_dialog import open_native_outbound_review
from windows_launcher import Backend

cfg = json.loads(sys.stdin.readline())
scope, origin, port = cfg["scope"], cfg["origin"], cfg["coordinator_port"]
desktop = adopt_local_desktop_stage(enabled=True, confirmed=True, inherited_fd=int(sys.argv[1]),
    scope=scope, coordinator=f"{origin}:{port}", expires=cfg["expires"])
assert desktop is not None
assets, db = Path(cfg["assets"]), Path(cfg["db"])
peer = DesktopOutboundPeer(**{k: scope[k] for k in ("deployment","desktop","device","session")})
der = ssl.PEM_cert_to_DER_cert((assets/"primary.pem").read_text())
pin = OutboundIdentityPin(peer, scope["workspace"], origin, sha256(der).hexdigest(), port=port)
channel = AuthenticatedChannel(replace(peer), scope["workspace"], origin, monotonic()+60, der, port=port)
identity = bind_outbound_identity(enabled=True, expected=pin, channel=channel)
transport = open_loopback_desktop_https(enabled=True, identity=identity, channel=channel, port=port,
    ca_pem=(assets/"server.pem").read_text(), certfile=assets/"desktop.pem", keyfile=assets/"desktop.key",
    verify_delivery=lambda _route, _op, _text: False)  # Activation can never grant an operation.
launch = select_local_outbound_workspace(enabled=True, db=db, thread_id=scope["thread_id"],
    confirmed_thread_id=scope["thread_id"], launch=DesktopOutboundLaunch(
        scope["workspace"], identity.peer, transport.endpoint, transport,
        "synthetic", cfg["model_port"], staged_scope=desktop))
with closing(Backend(db, 0, desktop_outbound=launch)) as backend:
    backend.start()
    parent = tk.Tk()
    try:
        parent.update()
        runtime = backend.desktop_outbound_owner
        dialog = open_native_outbound_review(enabled=True, parent=parent, runtime=runtime,
            thread_id=scope["thread_id"], scope_current=lambda r: r.thread_id == scope["thread_id"])
        print("PENDING", flush=True)
        command = sys.stdin.readline().strip()
        assert command in ("allow", "decline")
        (dialog._approve if command == "allow" else dialog._decline).invoke()
        print("DECIDED", flush=True)
        sys.stdin.readline()
    finally:
        parent.destroy()
"""


class DisabledControl(unittest.TestCase):
    def test_no_default_socket_or_descriptor_read(self):
        with patch("mobile_local_stage_ipc.socket.socketpair", side_effect=AssertionError), \
             patch("mobile_local_stage_ipc.os.get_inheritable", side_effect=AssertionError):
            self.assertIsNone(open_local_stage_channel())
            self.assertIsNone(open_local_stage_channel(enabled=True))
            self.assertIsNone(adopt_local_desktop_stage())
            self.assertIsNone(adopt_local_desktop_stage(enabled=True))


@unittest.skipUnless(_supported(), "Linux anonymous packet socketpair only")
class SeparateDesktop(unittest.TestCase):
    # Reuse setup/helper methods without collecting the other fixture's tests.
    setUpClass = classmethod(fixture.StagedDesktopTests.setUpClass.__func__)
    setUp = fixture.StagedDesktopTests.setUp
    stage = fixture.StagedDesktopTests.stage
    confirm_operations = fixture.StagedDesktopTests.confirm_operations
    until = fixture.StagedDesktopTests.until

    def launch_child(self, peer, stage, approve):
        try:
            import tkinter as tk
        except ImportError:
            self.skipTest("actual native Tk display required")
        try:
            display = tk.Tk()
            display.destroy()
        except tk.TclError:
            self.skipTest("actual native Tk display required")
        # Flush the genuine Tk application's stdin/stdout as test control only.
        fd = peer.fileno()
        proc = Popen([sys.executable, "-B", "-c", _CHILD, str(fd)], stdin=PIPE, stdout=PIPE, stderr=PIPE,
                     pass_fds=(fd,), close_fds=True, bufsize=0)
        peer.close()
        self.addCleanup(self.close_child, proc)
        # No browsing, downloads, or user inputs. This channel is test harness
        # provisioning only; it is not the generation-control socketpair.
        proc.stdin.write((json.dumps({"scope": self.staged, "origin": "https://" + fixture._HOST,
            "coordinator_port": self.coordinator.port, "expires": stage.expires,
            "assets": str(self.assets), "db": str(self.db), "model_port": self.launch.model_port}) + "\n").encode())
        proc.stdin.flush()
        self.assertTrue(self.await_line(proc, "PENDING"))
        self.assertIsNone(self.coordinator.resolve(self.context))
        self.assertIsNone(self.coordinator._box)
        self.assertEqual(self.authorized_generations, [])
        proc.stdin.write(b"allow\n" if approve else b"decline\n")
        proc.stdin.flush()
        self.assertTrue(self.await_line(proc, "DECIDED"))
        return proc

    @staticmethod
    def close_child(proc):
        if proc.poll() is None:
            proc.kill()
        proc.communicate(timeout=5)

    def await_line(self, proc, expected):
        from select import select
        deadline = monotonic() + 6
        while monotonic() < deadline:
            if not select((proc.stdout,), (), (), max(0, deadline - monotonic()))[0]:
                return False
            line = proc.stdout.readline()
            if line.strip() == expected.encode():
                return True
            if not line:
                self.fail("native child exited before " + expected)
        return False

    def test_named_scope_activation_after_actual_native_click_and_abrupt_child_eof(self):
        stage = self.stage()
        control, peer = open_local_stage_channel(enabled=True, confirmed=True, stage=stage)
        self.assertFalse(os.get_inheritable(peer.fileno()))
        with control, closing(peer):
            proc = self.launch_child(peer, stage, True)
            thread, generation, box, phone = self.until(lambda: self.coordinator.resolve(self.context))
            self.assertEqual(thread, self.thread)
            self.assertEqual(self.authorized_generations, [self.staged | {"generation": generation}])
            self.assertEqual(self.calls(), ())
            # The actual child intentionally has no operation authority, even
            # though the coordinator provisioned one. No control packet can
            # supply it. Use hostile-looking text outside the allowlist.
            self.assertIsNone(box.submit(phone, self.operation, "unreviewed"))
            proc.kill()
            proc.wait(5)
            self.until(lambda: not stage.live())
            self.assertIsNone(self.coordinator.resolve(self.context))

    def test_coordinator_operation_approval_cannot_supply_child_authority(self):
        stage = self.stage()
        control, peer = open_local_stage_channel(enabled=True, confirmed=True, stage=stage)
        with control, closing(peer):
            self.launch_child(peer, stage, True)
            _, _, box, phone = self.until(lambda: self.coordinator.resolve(self.context))
            self.assertEqual(box.submit(phone, self.operation, self.prompt), "waiting")
            self.until(lambda: not stage.live())
            self.assertEqual(self.calls(), ())
            with closing(fixture.AssistantStore(self.db)) as store:
                self.assertEqual(store.history(self.thread), [])
            self.assertIsNone(box.read(phone, self.operation))

    def test_decline_closes_channel_before_any_generation_or_poll(self):
        stage = self.stage()
        control, peer = open_local_stage_channel(enabled=True, confirmed=True, stage=stage)
        with control, closing(peer):
            self.launch_child(peer, stage, False)
            self.until(lambda: not stage.live())
            self.assertEqual(self.authorized_generations, [])
            self.assertIsNone(self.coordinator.resolve(self.context))

    def test_malformed_frame_or_second_pair_cannot_arm_scope(self):
        stage = self.stage()
        control, peer = open_local_stage_channel(enabled=True, confirmed=True, stage=stage)
        with control, closing(peer):
            self.assertIsNone(open_local_stage_channel(enabled=True, confirmed=True, stage=stage))
            self.assertFalse(stage.activate(None, expires=stage.expires))
            self.assertTrue(stage.live())
            peer.send(b"x" * 80)
            self.until(lambda: not stage.live())
            self.assertEqual(self.authorized_generations, [])
            self.assertIsNone(self.coordinator.resolve(self.context))

    def test_valid_scope_lifetime_does_not_wait_for_inherited_peer_to_close(self):
        stage = self.coordinator.stage_scope(
            self.staged, expires=monotonic() + .4, derive_authorize=self.confirm_operations, confirmed=True)
        self.assertIsNotNone(stage)
        control, peer = open_local_stage_channel(enabled=True, confirmed=True, stage=stage)
        with control, closing(peer):
            self.until(lambda: not stage.live())
            self.assertEqual(self.authorized_generations, [])
            self.assertIsNone(self.coordinator.resolve(self.context))

    def test_wrong_scope_commitment_prevents_any_mailbox_activation(self):
        stage = self.stage()
        control, peer = open_local_stage_channel(enabled=True, confirmed=True, stage=stage)
        with control, closing(peer):
            wrong = (*stage._labels[:-1], self.other)
            proof = _commitment(wrong, stage._origin)
            peer.send(_FRAME.pack(_ACTIVATE, bytes.fromhex("b" * 32), int(stage.expires * _NS), proof))
            self.until(lambda: not stage.live())
            self.assertEqual(self.authorized_generations, [])
            self.assertIsNone(self.coordinator._box)


@unittest.skipUnless(_supported(), "Linux anonymous packet socketpair only")
class InvalidAcknowledgement(unittest.TestCase):
    def test_wrong_generation_ack_is_terminal(self):
        left, right = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        with closing(left), closing(right):
            labels = ("deployment", "desktop", "device", "session", "workspace", "a" * 32)
            end = monotonic() + 5
            stage = LocalDesktopStage(right, labels, "https://coordinator.invalid:1234", end)
            route = _ApprovedRoute(DesktopOutboundPeer(*labels[:4]), *labels[4:], "b" * 32, end)
            # Pre-queue a bounded, syntactically correct ACK for the wrong generation.
            proof = _commitment(labels, "https://coordinator.invalid:1234")
            left.send(_FRAME.pack(_ACCEPT, bytes.fromhex("c" * 32), int(end * _NS), proof))
            self.assertFalse(stage.activate(route, expires=end))
            self.assertFalse(stage.live())
            self.assertFalse(stage.activate(route, expires=end))

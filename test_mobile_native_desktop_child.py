"""Synthetic tests for backend-ready evidence, not launcher/BOOT provenance."""
from contextlib import closing
from hashlib import sha256
from pathlib import Path
import os
import shutil
import socket
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic
import unittest
from unittest.mock import patch

from assistant_store import AssistantStore
from evidence.mobile.test_outbound_transport_acceptance import _HOST, _certificates, _der
from mobile_local_operation_ipc import LocalDesktopOperationControl
from mobile_local_stage_ipc import LocalDesktopStage
from mobile_native_desktop_child import NativeBackendReady, prepare_native_desktop_child
from mobile_outbound_https import open_loopback_desktop_https
from mobile_outbound_identity import AuthenticatedChannel, OutboundIdentityPin, bind_outbound_identity
from mobile_outbound_owner import DesktopOutboundPeer


class InertNativeChild(unittest.TestCase):
    def test_default_off_does_not_prepare_workspace(self):
        with patch("mobile_native_desktop_child.select_local_outbound_workspace", side_effect=AssertionError):
            self.assertIsNone(prepare_native_desktop_child())
            self.assertIsNone(prepare_native_desktop_child(enabled=True))
            self.assertIsNone(prepare_native_desktop_child(enabled=1, confirmed=True))


@unittest.skipUnless(sys.platform.startswith("linux") and hasattr(socket, "SOCK_SEQPACKET")
                     and shutil.which("openssl"), "disposable Linux native child fixture required")
class PreparedBackend(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.assets = Path(cls.enterClassContext(TemporaryDirectory()))
        _certificates(cls.assets)

    def setUp(self):
        self.db = Path(self.enterContext(TemporaryDirectory())) / "app.sqlite"
        with closing(AssistantStore(self.db)) as store:
            self.thread = store.new_thread("空白合成对话")["id"]
            self.other = store.new_thread("另一个合成对话")["id"]
        self.db.chmod(0o600)
        self.workspace = "separate"
        self.origin, self.port = "https://" + _HOST, 8430
        self.peer = DesktopOutboundPeer("lab", "selected-desktop", "selected-phone", "session")
        self.labels = (self.peer.deployment, self.peer.desktop, self.peer.device, self.peer.session,
                       self.workspace, self.thread)
        self.stage = self.native_stage()
        child, parent = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.addCleanup(parent.close)
        child.setblocking(False)
        self.operation = LocalDesktopOperationControl(child, self.labels, f"{self.origin}:{self.port}",
                                                      self.stage.expires, self.stage)
        self.operation._worker.start()
        self.addCleanup(self.close_operation)
        self.transport = self.native_transport(operation=self.operation)

    def close_operation(self):
        self.operation.close()
        self.operation._worker.join(2)

    def native_stage(self):
        # This test's owned pair stands in for already-adopted native controls.
        # Adoption and fixed launch provenance must be proven separately.
        child, parent = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.addCleanup(parent.close)
        child.setblocking(False)
        stage = LocalDesktopStage(child, self.labels, f"{self.origin}:{self.port}", monotonic() + 45.)
        self.addCleanup(stage.cancel)
        return stage

    def native_transport(self, *, operation):
        der = _der(self.assets / "primary.pem")
        pin = OutboundIdentityPin(self.peer, self.workspace, self.origin, sha256(der).hexdigest(), port=self.port)
        channel = AuthenticatedChannel(self.peer, self.workspace, self.origin, monotonic() + 50.,
                                       der, port=self.port)
        identity = bind_outbound_identity(enabled=True, expected=pin, channel=channel)
        transport = open_loopback_desktop_https(
            enabled=True, identity=identity, channel=channel, port=self.port,
            ca_pem=(self.assets / "server.pem").read_text(encoding="ascii"),
            certfile=self.assets / "desktop.pem", keyfile=self.assets / "desktop.key",
            operation_control=operation, verify_delivery=None if operation is not None else (lambda *_: True))
        self.addCleanup(transport.close)
        return transport

    def prepare(self, **opts):
        return prepare_native_desktop_child(**{
            "enabled": True, "confirmed": True, "transport": self.transport, "stage": self.stage,
            "operation": self.operation, "workspace_db": self.db, "thread_id": self.thread,
            "confirmed_thread_id": self.thread, "model_name": "offline-fixture", "model_port": 4123,
            **opts,
        })

    def backend(self, prepared):
        from server import LoopbackPortUnavailable, serve
        from unix_launcher import _OwnedService
        backend = _OwnedService(prepared.db, 0, serve, LoopbackPortUnavailable,
                                desktop_outbound=prepared.launch)
        self.addCleanup(backend.close)
        backend.worker.start()
        self.assertTrue(backend.available.wait(4))
        return backend

    def test_real_unix_backend_gives_only_one_readiness_observation_without_an_operation(self):
        # Preparing the existing transport/controls performs no outbound dial.
        prepared = self.prepare()
        self.assertIsNotNone(prepared)
        self.assertIsNone(prepared.take_backend_ready(object()))
        with self.assertRaises(ValueError):
            prepared.launch.on_owner_ready(object())
        backend = self.backend(prepared)
        self.assertIsNotNone(backend.server)
        self.assertIsNone(backend.desktop_outbound_owner._selection)
        self.assertFalse(self.stage._started)
        self.assertIsNone(self.operation._route)
        self.assertIsNone(self.operation._permit)

        no_worker_receipt = []
        wrong_thread = Thread(target=lambda: no_worker_receipt.append(prepared.take_backend_ready(backend.server)))
        wrong_thread.start()
        wrong_thread.join(2)
        self.assertEqual(no_worker_receipt, [None])
        ready = prepared.take_backend_ready(backend.server)
        self.assertIs(type(ready), NativeBackendReady)
        self.assertEqual((ready.port, ready.thread_id), (backend.server.server_port, self.thread))
        self.assertIsNone(prepared.take_backend_ready(backend.server))
        self.assertIsNone(backend.desktop_outbound_owner._selection)
        self.assertFalse(self.stage._started)

    def test_mismatched_stage_scope_or_callback_based_authority_cannot_prepare(self):
        self.assertIsNone(self.prepare(stage=self.native_stage()))  # same labels, wrong native object
        self.assertIsNone(self.prepare(thread_id=self.other, confirmed_thread_id=self.other))
        self.assertIsNone(self.prepare(confirmed_thread_id=self.other))
        self.assertIsNone(self.prepare(transport=self.native_transport(operation=None)))
        self.assertIsNone(self.prepare(model_port=self.port))
        self.stage.signal_cancel()
        self.assertIsNone(self.prepare())

    def test_denies_if_workspace_changes_before_backend_or_before_receipt(self):
        prepared = self.prepare()
        self.assertIsNotNone(prepared)
        backend = self.backend(prepared)
        self.assertIsNotNone(backend.server)
        alias = self.db.with_name("alias.sqlite")
        os.link(self.db, alias)
        try:
            self.assertIsNone(prepared.take_backend_ready(backend.server))
        finally:
            alias.unlink()
        # Permission drift never creates a transferable READY outside the
        # selected existing runtime; the exact launch can still stop normally.
        self.stage.signal_cancel()
        self.assertIsNone(prepared.take_backend_ready(backend.server))

    def test_selected_thread_removed_before_backend_does_not_emit_ready(self):
        prepared = self.prepare()
        self.assertIsNotNone(prepared)
        with closing(AssistantStore(self.db)) as store, store._tx():
            store._db.execute("DELETE FROM assistant_threads WHERE id=?", (self.thread,))
        backend = self.backend(prepared)
        self.assertIsNone(backend.server)
        self.assertIsNone(prepared.take_backend_ready(backend.server))

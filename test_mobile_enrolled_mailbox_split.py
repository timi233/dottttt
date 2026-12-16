"""Real Linux child with the existing enrolled coordinator and GEN/OP controls.

The fixed fixture child validates sealed BOOT, independently checks mTLS,
then uses the installed desktop Backend/runtime. Its only application file
has one writer. Test stdin/stdout only model native consent and report
observations; they never carry operation authority or model text.
"""
from contextlib import ExitStack, closing
from dataclasses import asdict, replace
from hashlib import sha256
import json
import os
from pathlib import Path
import select
import shutil
import sqlite3
import ssl
from subprocess import PIPE, Popen
import sys
from tempfile import TemporaryDirectory
from time import monotonic
import unittest
from unittest.mock import patch
from uuid import uuid4

from assistant_store import AssistantStore
from evidence.mobile.run_enrolled_pairing_provisional_wire import decode_complete, fixture_certs
from evidence.mobile.test_outbound_owner_process_ipc import _isolated
from evidence.mobile.test_outbound_transport_acceptance import _HOST, _der
from mobile_coordinator_operator import _verify_loopback_server
from mobile_enrolled_conversation_scope import open_split_enrolled_conversation_owner
from mobile_enrolled_pairing import CONFIRM_ROUTE
from mobile_enrolled_relay_text import open_enrolled_mailbox_text_channel
from mobile_local_stage_ipc import adopt_local_desktop_stage
from mobile_native_child_bootstrap import (
    NativeChildBootstrap, consume_native_child_bootstrap, seal_native_child_bootstrap,
)
from mobile_native_child_supervisor import own_prelaunched_native_child, prepare_native_child_channels
from mobile_outbound_https import open_loopback_desktop_https
from mobile_outbound_identity import AuthenticatedChannel, OutboundIdentityPin, bind_outbound_identity
from mobile_outbound_owner import DesktopOutboundPeer
from mobile_readonly_protocol import REDEEM_ROUTE
import test_mobile_enrolled_mailbox as same_host
from test_mobile_enrolled_mailbox import JoinedPairFixture, _REPLY, _SEND, _TEXT
from test_mobile_local_provider_composed import _ANSWER, _synthetic_provider


_LABELS = ("deployment", "desktop", "device", "session", "workspace", "thread_id")


def child(profile, boot, gen, op, test_drop_ack):
    from mobile_local_operation_ipc import adopt_local_operation_control
    from mobile_native_desktop_child import prepare_native_desktop_child
    from windows_launcher import Backend
    import mobile_local_operation_ipc as ipc

    config = json.loads(profile.read_text(encoding="utf-8"))
    expected = NativeChildBootstrap(**config["profile"])
    scope = {key: getattr(expected, key) for key in _LABELS}
    exact = consume_native_child_bootstrap(enabled=True, confirmed=True, expected=expected,
        bootstrap_fd=boot, generation_fd=gen, operation_fd=op)
    if exact is not expected:
        raise ValueError("fixed sealed test child refused BOOT")
    observations, sys.stdout = sys.stdout, sys.stderr
    print("sealed", file=observations, flush=True)
    if sys.stdin.readline(14) != "begin\n":
        raise ValueError("pre-adoption barrier")
    gen_stage = adopt_local_desktop_stage(enabled=True, confirmed=True, inherited_fd=gen,
        scope=scope, coordinator=exact.coordinator, expires=exact.expires)
    if gen_stage is None:
        raise ValueError("no inherited GEN")
    assets = Path(config["assets"])
    db = Path(config["db"])
    st = db.stat()
    if [st.st_dev, st.st_ino] != config["verified_file"]:
        raise ValueError("fixed test workspace changed")
    origin, port = exact.coordinator.rsplit(":", 1)
    port = int(port)
    peer = DesktopOutboundPeer(**{key: scope[key] for key in _LABELS[:4]})
    pin = OutboundIdentityPin(peer, exact.workspace, origin, exact.server_sha256, port=port)
    cert, key = assets / "desktop.pem", assets / "desktop.key"
    if sha256(_der(cert)).hexdigest() != exact.desktop_sha256:
        raise ValueError("wrong fixture desktop leaf")
    ca = (assets / "server.pem").read_text(encoding="ascii")
    der = _verify_loopback_server(pin, _HOST, ca, cert, key)
    channel = AuthenticatedChannel(replace(peer), pin.workspace, origin, exact.expires, der, port=port)
    identity = bind_outbound_identity(enabled=True, expected=pin, channel=channel)
    with ExitStack() as stack:
        stack.callback(gen_stage.cancel)
        stack.callback(identity.revoke)
        if test_drop_ack:
            actual = ipc._send

            def close_instead(sock, frame):
                if len(frame) == ipc._CTL.size and ipc._CTL.unpack(frame)[0] == ipc._INSTALL:
                    # The actual worker already validated and installed the exact
                    # projection. Lose the first receipt by closing the real FD.
                    sock.close()
                    print("receipt-cut", file=observations, flush=True)
                    return False
                return actual(sock, frame)

            stack.enter_context(patch.object(ipc, "_send", close_instead))
        control = adopt_local_operation_control(enabled=True, confirmed=True, inherited_fd=op,
            scope=scope, coordinator=exact.coordinator, expires=exact.expires, stage=gen_stage)
        if control is None:
            raise ValueError("no inherited OP")
        stack.callback(control.close)
        transport = open_loopback_desktop_https(enabled=True, identity=identity, channel=channel,
            port=port, ca_pem=ca, certfile=cert, keyfile=key, operation_control=control)
        stack.callback(transport.close)
        prepared = prepare_native_desktop_child(enabled=True, confirmed=True, transport=transport,
            stage=gen_stage, operation=control, workspace_db=db, thread_id=exact.thread_id,
            confirmed_thread_id=exact.thread_id, model_name="split-synthetic", model_port=config["model_port"])
        if prepared is None:
            raise ValueError("native workbench target not prepared")
        backend = stack.enter_context(closing(Backend(prepared.db, 0, desktop_outbound=prepared.launch)))
        backend.start()
        if prepared.take_backend_ready(backend._server) is None:
            raise ValueError("no existing desktop backend readiness")
        print("ready", file=observations, flush=True)
        if sys.stdin.readline(14) != "approve\n":
            raise ValueError("native scope no test approval")
        runtime = backend.desktop_outbound_owner
        review = runtime.prepare_review(exact.thread_id)
        if review is None or not runtime.approve(review, confirmed=True):
            raise ValueError("desktop native scope did not open")
        print("approved", file=observations, flush=True)
        if sys.stdin.readline(14) == "exit\n":
            return


@unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("openssl"), "native Linux split test")
class EnrolledMailboxSplit(unittest.TestCase):
    prepared = same_host.EnrolledMailbox.prepared
    wait = same_host.EnrolledMailbox.wait
    post = same_host.EnrolledMailbox.post
    durable = same_host.EnrolledMailbox.durable

    @classmethod
    def setUpClass(cls):
        if not _isolated() or ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).cert_store_stats()["x509"]:
            raise unittest.SkipTest("sealed loopback private roots required")
        cls.assets = Path(cls.enterClassContext(TemporaryDirectory())).resolve()
        fixture_certs(cls.assets)

    def start(self, *, drop_ack=False):
        stack = self.enterContext(ExitStack())
        self.root = Path(stack.enter_context(TemporaryDirectory())).resolve()
        self.phone = JoinedPairFixture(stack, self.assets, self.root, "success")
        provisional = decode_complete(self.phone.post(REDEEM_ROUTE, self.phone.prepare()))
        self.cookie = provisional[2][b"set-cookie"].split(b";", 1)[0].decode("ascii")
        self.assertEqual(decode_complete(self.phone.post(CONFIRM_ROUTE, {"attempt": self.phone.attempt},
            cookie=self.cookie))[1], {"state": "paired", "attempt": self.phone.attempt})
        self.path = self.root / "app.sqlite"
        with closing(AssistantStore(self.path)) as seed:
            self.thread = seed.new_thread("原会话")["id"]
            self.other = seed.new_thread("另一个会话")["id"]
            seed.append(self.thread, "user", "不得发送的历史私有信息")
        self.path.chmod(0o600)

        def model(_request):
            return 200

        model_port, self.calls = stack.enter_context(_synthetic_provider(model))
        svc = self.coordinator = self.phone.coordinator
        self.owner = stack.enter_context(open_split_enrolled_conversation_owner(enabled=True, confirmed=True,
            listener=self.phone.handle, workspace_db=self.path, confirmed_thread_id=self.thread))
        self.assertIsNone(self.owner._app)
        self.assertIsNone(self.owner._work)
        self.assertIsNone(self.owner.review(self.owner.phone(), self.other))
        self.scope = self.owner.grant(self.owner.review(self.owner.phone(), self.thread), confirmed=True)
        self.assertIsNotNone(self.scope)
        with self.phone.pairing._lock:
            with self.phone.pairing._tx(app=self.owner) as (db, _):
                self.assertEqual(db.execute("PRAGMA query_only").fetchone(), (0,))
                with self.assertRaisesRegex(sqlite3.OperationalError, "readonly"):
                    db.execute("UPDATE app.assistant_threads SET title=title WHERE id=?", (self.thread,))
        pin = self.phone.pairing._desktop._pin
        peer = DesktopOutboundPeer(pin.deployment, pin.desktop, self.scope.phone.device_id, uuid4().hex)
        self.operation = str(uuid4())
        self.relay = open_enrolled_mailbox_text_channel(enabled=True, confirmed=True, owner=self.owner,
            coordinator=svc, peer=peer, scope=self.scope)
        self.assertIsNotNone(self.relay)
        stack.callback(self.relay.close)
        stage = self.relay.stage(expires=monotonic() + 45, confirmed=True)
        self.assertIsNotNone(stage)
        controls = stack.enter_context(prepare_native_child_channels(enabled=True, confirmed=True, stage=stage))
        self.assertFalse(self.relay.bind_inherited_operations(controls, None, confirmed=True))
        self.stage = stage
        record = NativeChildBootstrap(peer.deployment, peer.desktop, peer.device, peer.session, pin.workspace,
            self.thread, svc.desktop_origin, sha256(_der(self.assets / "primary.pem")).hexdigest(),
            pin.client_sha256, stage.expires)
        cfg = self.root / "fixed-synthetic-profile.json"
        st = self.path.stat()
        cfg.write_text(json.dumps(dict(profile=asdict(record), db=str(self.path), assets=str(self.assets),
            verified_file=[st.st_dev, st.st_ino], model_port=model_port)), encoding="utf-8")
        cfg.chmod(0o600)
        g, o = [x.fileno() for x in controls.child_endpoints]
        boot = seal_native_child_bootstrap(enabled=True, confirmed=True, expected=record,
            generation_fd=g, operation_fd=o)
        self.assertIsNotNone(boot)
        try:
            proc = Popen(["/usr/bin/python3", "-BS", __file__, "--test-native-child", str(cfg),
                str(boot), str(g), str(o), "lost" if drop_ack else "normal"], close_fds=True,
                pass_fds=(boot, g, o), stdin=PIPE, stdout=PIPE, bufsize=0)
        finally:
            os.close(boot)
        ownership = []

        def clean():
            if not ownership:
                if proc.poll() is None:
                    proc.terminate()
                proc.wait(timeout=5)
            proc.stdin.close()
            proc.stdout.close()

        stack.callback(clean)

        def receive(line):
            self.assertTrue(select.select([proc.stdout], [], [], 5)[0], "native fixture no observation")
            self.assertEqual(proc.stdout.readline(128), line + b"\n")

        def send(line):
            proc.stdin.write(line + b"\n")
            proc.stdin.flush()

        receive(b"sealed")
        self.assertNotEqual(proc.pid, os.getpid())
        custody = own_prelaunched_native_child(enabled=True, confirmed=True, process=proc, channels=controls)
        self.assertIsNotNone(custody)
        ownership.append(custody)
        stack.callback(custody.close)
        self.assertTrue(self.relay.bind_inherited_operations(controls, custody, confirmed=True))
        send(b"begin")
        receive(b"ready")
        self.assertIsNone(svc._scope)
        send(b"approve")
        receive(b"approved")
        self.wait(lambda: svc._seen is not None, "separate actual desktop mTLS poll")
        self.send, self.receive = send, receive

    def test_actual_separate_backend_is_sole_writer_and_exact_original_reply_once(self):
        self.start()
        packet = self.prepared(drop=True)
        native = self.relay.pending_review()
        self.assertTrue(self.relay.queue(native, confirmed=True, allow_send=True, allow_original_reply=True))

        def result():
            wire = self.post(_REPLY, {"operation_id": self.operation})
            return wire[1] if wire and wire[1]["state"] == "complete" else None

        original = {"state": "complete", "operation_id": self.operation, "text": _ANSWER}
        self.assertEqual(self.wait(result, "exact result sent by separate mTLS child"), original)
        self.assertEqual(result(), original)
        self.assertEqual(self.durable(), [(self.operation, self.thread)])
        self.assertEqual(len(self.calls()), 1)
        self.assertEqual(self.calls()[0][1]["messages"][1:], [{"role": "user", "content": _TEXT}])
        self.assertIsNone(self.post(_SEND, packet))
        self.assertTrue(self.relay.retire_inherited(confirmed=True))
        self.assertIsNone(result())
        self.send(b"exit")

    def test_actual_child_lost_operation_ack_does_not_register_work_or_fall_back(self):
        self.start(drop_ack=True)
        self.prepared()
        native = self.relay.pending_review()
        self.assertIsNotNone(native)
        self.assertFalse(self.relay.queue(native, confirmed=True, allow_send=True, allow_original_reply=True))
        self.receive(b"receipt-cut")
        self.assertFalse(self.stage.live())
        self.assertFalse(self.relay.retire_inherited(confirmed=True))
        self.assertEqual(self.durable(), [])
        self.assertEqual(self.calls(), ())
        with closing(sqlite3.connect(self.phone.path.as_uri() + "?mode=ro", uri=True)) as db:
            self.assertEqual(db.execute("SELECT operation_id,phase FROM mobile_enrolled_relay_offer").fetchall(),
                             [(self.operation, "prepared")])
        self.assertIsNone(self.post(_REPLY, {"operation_id": self.operation}))
        self.send(b"exit")


if __name__ == "__main__":
    if len(sys.argv) == 7 and sys.argv[1] == "--test-native-child":
        child(Path(sys.argv[2]), *map(int, sys.argv[3:6]), sys.argv[6] == "lost")
    else:
        unittest.main()

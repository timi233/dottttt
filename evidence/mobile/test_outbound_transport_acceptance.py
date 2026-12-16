"""Actual desktop service and mutual TLS, not enrollment or a real phone.

Run from the repository root on Linux with Python >=3.11 and OpenSSL:
    export PYTHONPATH="$PWD" DOT_TEST_PARENT_NETNS="$(readlink /proc/self/ns/net)"
    unshare -Urn sh -ec '
      python3 -B -S evidence/local-model/qwen_pinned_compare.py --prepare-loopback
      exec python3 -B -S -m unittest -v evidence.mobile.test_outbound_transport_acceptance'

All listeners are disposable IPv4 loopback. Only the coordinator, independently
approved exact operations, initial channel verification and model are fixtures.
No OS trust change, remote origin, accounts, deployment or model weights.
"""
from collections import deque
from contextlib import closing, contextmanager
from dataclasses import replace
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import multiprocessing
from pathlib import Path
import ssl
from subprocess import DEVNULL, run
from tempfile import TemporaryDirectory
from threading import Event, Thread, current_thread
from time import monotonic, sleep
import unittest
from unittest.mock import patch
from uuid import uuid4

from assistant_store import AssistantStore
from evidence.mobile.test_outbound_owner_process_ipc import _isolated
from mobile_model_call import MobileModelCallBoundary
from mobile_outbound_https import open_loopback_desktop_https
from mobile_outbound_identity import AuthenticatedChannel, OutboundIdentityPin, bind_outbound_identity
from mobile_outbound_owner import DesktopOutboundPeer, _DesktopOutboundOwner
from mobile_outbound_runtime import (
    DesktopOutboundLaunch, DesktopOutboundRuntime, prepare_desktop_outbound, select_local_outbound_workspace,
)
from test_mobile_local_provider_composed import _ANSWER, _PRIVATE, _synthetic_provider
from test_mobile_outbound_runtime import request
from windows_launcher import Backend


_HOST = "coordinator.invalid"
_ORIGIN = "https://" + _HOST
_PEER = DesktopOutboundPeer("deployment-test", "desktop-test", "phone-test", "session-test")
_WORKSPACE = "workspace-test"
_POLL, _READY, _PUBLISH = ("/v1/desktop/" + name for name in ("poll", "ready", "publish"))


def _der(path):
    return ssl.PEM_cert_to_DER_cert(path.read_text(encoding="ascii"))


def _certificates(root):
    """Independent server/client test roots. Two server leaves share SAN + issuer."""
    def openssl(*args):
        run(["openssl", *args], cwd=root, check=True, timeout=10,
            stdin=DEVNULL, stdout=DEVNULL, stderr=DEVNULL)

    new = ("-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes")
    for ca in ("server", "client"):
        openssl("req", "-x509", *new, "-days", "1", "-subj", "/CN=Test " + ca,
                "-keyout", ca + ".key", "-out", ca + ".pem",
                "-addext", "basicConstraints=critical,CA:TRUE", "-addext", "keyUsage=critical,keyCertSign")
    for serial, (name, san) in enumerate((("primary", _HOST), ("rotated", _HOST),
                                         ("mismatch", "other.invalid"), ("desktop", None)), 10):
        ca = "server" if san else "client"
        ext = "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\n"
        ext += "extendedKeyUsage=" + ca + "Auth\n"
        (root / "leaf.ext").write_text(ext + ("subjectAltName=DNS:" + san if san else ""), encoding="ascii")
        openssl("req", "-new", *new, "-subj", "/CN=" + name, "-keyout", name + ".key", "-out", "leaf.csr")
        openssl("x509", "-req", "-in", "leaf.csr", "-CA", ca + ".pem", "-CAkey", ca + ".key",
                "-set_serial", str(serial), "-days", "1", "-extfile", "leaf.ext", "-out", name + ".pem")


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_args):
        pass

    def handle(self):
        try:
            super().handle()
        except (ConnectionResetError, BrokenPipeError):
            # A failed post-handshake check can end a connection before HTTP.
            # Never swallow errors after receiving a request line.
            if hasattr(self, "raw_requestline"):
                raise

    def do_POST(self):
        server = self.server
        size = int(self.headers["Content-Length"])
        if (self.connection.getpeercert(binary_form=True) != server.client
                or self.headers["Host"] != f"{_HOST}:{server.server_port}"
                or self.headers.get_content_type() != "application/json" or not 0 < size <= 32768):
            raise AssertionError("unexpected mTLS client or request envelope")
        result = server.exchange(self.path, json.loads(self.rfile.read(size)))
        self.close_connection = True
        if result is None:  # Coordinator received the reply but its receipt is lost.
            return
        body = json.dumps(result, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)


class _Coordinator(HTTPServer):
    """Serial HTTPS fixture. Never imports or invokes the product's wire codec."""
    def __init__(self, root):
        self.client = _der(root / "desktop.pem")
        self.tls = {}
        for name in ("primary", "rotated", "mismatch"):
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(root / (name + ".pem"), root / (name + ".key"))
            context.load_verify_locations(cafile=root / "client.pem")
            context.verify_mode = ssl.CERT_REQUIRED
            self.tls[name] = context
        self.leaf = "primary"
        self.connections, self.requests, self.errors = [], [], []
        self.pending = deque()
        self.lose_receipt = self.wrong_device = self.rotate_before_publish = False
        self.ready, self.release, self.idle = Event(), Event(), Event()
        self.release.set()
        super().__init__(("127.0.0.1", 0), _Handler)

    def get_request(self):
        raw, address = super().get_request()
        raw.settimeout(4)
        self.connections.append(self.leaf)
        try:
            return self.tls[self.leaf].wrap_socket(raw, server_side=True), address
        except OSError:
            raw.close()
            raise

    def handle_error(self, request, client_address):
        super().handle_error(request, client_address)
        self.errors.append("failed to process an application request")

    def exchange(self, path, message):
        self.requests.append((path, message))
        scope = message["scope"]
        if path == _POLL:
            if not self.pending:
                self.idle.set()
                return dict(scope=scope, state="idle")
            op, prompt = self.pending.popleft()
            if self.wrong_device:
                scope = dict(scope, device="different-phone")
            return dict(scope=scope, state="delivery", operation_id=op, prompt=prompt,
                        send_allowed=True, original_reply_allowed=True)
        if path == _READY:
            self.ready.set()
            if not self.release.wait(4):
                raise AssertionError("test did not release readiness response")
            if self.rotate_before_publish:
                self.leaf = "rotated"
            return dict(scope=scope, operation_id=message["operation_id"], state="ready",
                        original_reply_allowed=True)
        if path == _PUBLISH:
            if self.lose_receipt:
                return None
            return dict(scope=scope, operation_id=message["operation_id"], state="accepted")
        raise AssertionError("unexpected coordinator path")


def _launch(root, thread, port, model_port, approved, *, pinned="primary", workers=None):
    # Out-of-band test pins and approval list; no derivation from coordinator JSON.
    if not _isolated():
        raise RuntimeError("isolated Linux loopback namespace required")
    der = _der(root / (pinned + ".pem"))
    pin = OutboundIdentityPin(_PEER, _WORKSPACE, _ORIGIN, sha256(der).hexdigest(), port=port)
    channel = AuthenticatedChannel(replace(_PEER), _WORKSPACE, _ORIGIN, monotonic() + 120.0, der, port=port)
    identity = bind_outbound_identity(enabled=True, expected=pin, channel=channel)

    def verify(route, operation_id, prompt):
        if workers is not None:
            workers.add(current_thread())
        return (route.peer is identity.peer and route.thread_id == thread and route.workspace == _WORKSPACE
                and (operation_id, prompt) in approved)

    transport = open_loopback_desktop_https(
        enabled=True, identity=identity, channel=channel, port=port,
        ca_pem=(root / "server.pem").read_text(encoding="ascii"),
        certfile=str(root / "desktop.pem"), keyfile=str(root / "desktop.key"), verify_delivery=verify)
    launch = DesktopOutboundLaunch(_WORKSPACE, identity.peer, transport.endpoint, transport,
                                   "synthetic", model_port)
    return select_local_outbound_workspace(
        enabled=True, launch=launch, db=root / "app.sqlite",
        thread_id=thread, confirmed_thread_id=thread), identity


@contextmanager
def _desktop(root, thread, *args, **kwargs):
    launch, identity = _launch(root, thread, *args, **kwargs)
    with closing(Backend(root / "app.sqlite", 0, desktop_outbound=launch)) as backend:
        local = backend.start()
        owner = backend.desktop_outbound_owner
        if type(owner) is not DesktopOutboundRuntime:
            raise AssertionError("missing desktop service runtime")
        try:
            yield owner, owner.prepare_review(thread), local, identity
        finally:
            identity.revoke()


def _ended(owner, review):
    deadline = monotonic() + 5
    while owner.state(review) != "ended":
        if monotonic() >= deadline:
            raise AssertionError("stale grant still active")
        sleep(0.01)


def _first_process(*args):
    with _desktop(*args) as (owner, review, _, _):
        if not owner.approve(review, confirmed=True):
            raise AssertionError("first owner did not approve")
        _ended(owner, review)


class OutboundTransportAcceptance(unittest.TestCase):
    def setUp(self):
        if not _isolated():
            self.skipTest("requires a dedicated Linux loopback-only namespace")
        root = Path(self.enterContext(TemporaryDirectory(prefix="dot-transport-")))
        _certificates(root)
        with closing(AssistantStore(root / "app.sqlite")) as store:
            self.thread = store.new_thread("仅限选中会话")["id"]
            self.other = store.new_thread("仅限选中会话")["id"]
            store.append(self.thread, "user", _PRIVATE[1])
            store.append(self.thread, "assistant", _PRIVATE[2])
            store.append(self.other, "user", _PRIVATE[3])
            store.save_memory(_PRIVATE[0])
        (root / "app.sqlite").chmod(0o600)
        self.relay = self.enterContext(_Coordinator(root))
        task = Thread(target=self.relay.serve_forever, args=(0.02,), daemon=True)
        task.start()
        self.addCleanup(self.assertEqual, self.relay.errors, [])
        self.addCleanup(task.join, 5)
        self.addCleanup(self.relay.shutdown)
        self.addCleanup(self.relay.release.set)
        self.respond = lambda: 200
        port, self.calls = self.enterContext(_synthetic_provider(lambda _: self.respond()))
        self.first = (str(uuid4()), "第一条合成问题")
        self.second = (str(uuid4()), "另一条独立的合成问题")
        self.approved = {self.first, self.second}
        self.args = (root, self.thread, self.relay.server_port, port, self.approved)
        self.workers = set()

    def start(self, *, pinned="primary"):
        owner, review, self.port, identity = self.enterContext(
            _desktop(*self.args, pinned=pinned, workers=self.workers))
        self.assertEqual(owner.state(review), "pending")
        self.assertEqual(review.coordinator, f"{_HOST}:{self.relay.server_port}")
        self.assertTrue(owner.approve(review, confirmed=True))
        return owner, review, identity

    def history(self, *turns):
        for thread, expected in [
                (self.thread, [_PRIVATE[1], _PRIVATE[2]] + [x for op, msg in turns for x in (msg, _ANSWER)]),
                (self.other, [_PRIVATE[3]])]:
            status, result = request(self.port, "/api/assistant/threads/" + thread)
            self.assertEqual(status, 200)
            self.assertEqual([m["text"] for m in result["messages"]], expected)
        self.assertEqual([body["messages"][1:] for _, body in self.calls()],
                         [[{"role": "user", "content": msg}] for _, msg in turns])

    def test_wrong_review_endpoint_peer_or_workspace_stops_before_network(self):
        for field in ("coordinator", "peer", "workspace"):
            with self.subTest(field=field):
                config, identity = _launch(*self.args)
                self.addCleanup(identity.revoke)
                changed = dict(coordinator=_ORIGIN, peer=replace(config.peer), workspace="another-workspace")
                with self.assertRaises(ValueError):
                    prepare_desktop_outbound(replace(config, **{field: changed[field]}), workspace_db=config.workspace_target.db)
        self.assertEqual(self.relay.connections, [])
        self.assertEqual(self.calls(), ())

    def test_lost_receipt_restart_and_replay_do_not_repeat_inference_or_publication(self):
        relay = self.relay
        relay.pending.append(self.first)
        relay.lose_receipt = True
        with closing(multiprocessing.get_context("spawn").Process(target=_first_process, args=self.args)) as first:
            first.start()
            try:
                first.join(12)
                self.assertEqual(first.exitcode, 0)
            finally:
                if first.is_alive():
                    first.terminate()
                    first.join(3)
        self.assertEqual([path for path, _ in relay.requests], [_POLL, _READY, _PUBLISH])
        relay.lose_receipt = False
        relay.pending.extend((self.first, self.second, self.second))
        owner, review, self.port, _ = self.enterContext(_desktop(*self.args))
        self.assertEqual(owner.state(review), "pending")
        self.history(self.first)
        self.assertEqual(len(relay.connections), 3)
        self.assertTrue(owner.approve(review, confirmed=True))
        self.assertTrue(relay.idle.wait(6))
        self.assertTrue(owner.revoke(review))
        self.history(self.first, self.second)
        paths = [path for path, _ in relay.requests]
        self.assertEqual(paths[:9], [_POLL, _READY, _PUBLISH, _POLL, _POLL, _READY, _PUBLISH, _POLL, _POLL])
        self.assertTrue(all(path == _POLL for path in paths[9:]))
        first_scope = relay.requests[0][1]["scope"]
        next_scope = relay.requests[3][1]["scope"]
        self.assertNotEqual(first_scope["generation"], next_scope["generation"])
        for i, (path, body) in enumerate(relay.requests):
            op = self.first[0] if i < 3 else self.second[0]
            generation = first_scope["generation"] if i < 3 else next_scope["generation"]
            scope = dict(deployment=_PEER.deployment, desktop=_PEER.desktop, device=_PEER.device,
                         session=_PEER.session, thread_id=self.thread, workspace=_WORKSPACE,
                         generation=generation)
            expected = dict(scope=scope)
            if path != _POLL:
                expected["operation_id"] = op
            if path == _PUBLISH:
                expected["reply"] = _ANSWER
            self.assertEqual(body, expected)  # No other thread, prompt, prior chat or memory.

    def test_matching_pin_does_not_override_wrong_hostname(self):
        self.relay.leaf = "mismatch"
        self.relay.pending.append(self.first)
        owner, review, _ = self.start(pinned="mismatch")
        _ended(owner, review)
        self.assertEqual(self.relay.connections, ["mismatch"])
        self.assertEqual(self.relay.requests, [])
        self.history()

    def test_valid_certificate_for_same_name_cannot_replace_pin_before_release(self):
        self.relay.rotate_before_publish = True
        self.relay.pending.append(self.first)
        owner, review, _ = self.start()
        _ended(owner, review)
        self.assertEqual(self.relay.connections, ["primary", "primary", "rotated"])
        self.assertEqual([p for p, _ in self.relay.requests], [_POLL, _READY])
        self.history(self.first)

    def test_wrong_device_over_authenticated_transport_never_reaches_model(self):
        self.relay.wrong_device = True
        self.relay.pending.append(self.first)
        owner, review, _ = self.start()
        _ended(owner, review)
        self.assertEqual([p for p, _ in self.relay.requests], [_POLL])
        self.history()

    def _withdraw_before_release(self, which):
        self.relay.pending.append(self.first)
        self.relay.release.clear()
        owner, review, identity = self.start()
        try:
            self.assertTrue(self.relay.ready.wait(5))
            self.history(self.first)  # Local completion is not publication permission.
            if which == "owner":
                self.assertTrue(owner.revoke(review))
            elif which == "identity":
                identity.revoke()
            elif which == "workspace":
                root = self.args[0]
                (root / "extra-link").hardlink_to(root / "app.sqlite")
            else:
                self.approved.remove(self.first)
        finally:
            self.relay.release.set()
        self.assertEqual(len(self.workers), 1)
        worker, = self.workers
        worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertEqual(owner.state(review), "ended")
        self.assertEqual([p for p, _ in self.relay.requests], [_POLL, _READY])
        self.history(self.first)

    def test_owner_revoke_during_ready_blocks_publication(self):
        self._withdraw_before_release("owner")

    def test_new_workspace_hard_link_during_ready_blocks_publication(self):
        self._withdraw_before_release("workspace")

    def test_identity_revoke_during_ready_blocks_publication(self):
        self._withdraw_before_release("identity")

    def test_independent_operation_withdrawal_during_ready_blocks_publication(self):
        self._withdraw_before_release("delivery")

    def test_one_status_read_during_model_return_does_not_strand_an_approved_turn(self):
        entered, finish_model = Event(), Event()
        observed, resume = Event(), Event()
        result = []

        def respond():
            entered.set()
            return 200 if finish_model.wait(5) else 503

        def read_status():
            result.append(owner.state(review))
            observed.set()

        boundary = MobileModelCallBoundary.run

        def signal_model_return(*args, **kwargs):
            try:
                return boundary(*args, **kwargs)
            finally:
                resume.set()

        expire = _DesktopOutboundOwner._expire_locked

        def pause_if_reader_takes_authority_gate(instance, now):
            # Reproduce a scheduler pause inside one UI status read, if it
            # uses the same gate as the nonblocking model completion check.
            # Do not alter the actual readiness, authorization or result.
            expire(instance, now)
            if current_thread() is reader:
                observed.set()
                resume.wait(4)

        self.respond = respond
        self.addCleanup(finish_model.set)
        self.relay.pending.append(self.first)
        reader = Thread(target=read_status, daemon=True)
        with (patch.object(_DesktopOutboundOwner, "_expire_locked", pause_if_reader_takes_authority_gate),
              patch.object(MobileModelCallBoundary, "run", signal_model_return)):
            owner, review, _ = self.start()
            self.assertTrue(entered.wait(5))
            reader.start()
            try:
                self.assertTrue(observed.wait(2))
                finish_model.set()
                self.assertTrue(resume.wait(3))
            finally:
                resume.set()
                reader.join(4)
        self.assertTrue(self.relay.idle.wait(4))
        self.assertEqual(result, ["active"])
        self.assertTrue(owner.revoke(review))
        self.assertEqual([m["operation_id"] for p, m in self.relay.requests if p == _PUBLISH], [self.first[0]])
        self.history(self.first)

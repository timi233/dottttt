"""Evidence-only enrolled handset final take against actual loopback TLS/HTTP.

The existing coordinator owns the real routed request, paired session, mailbox,
and pinned desktop mTLS. A private QA listener adds the new typed enrolled
request gate at ingress and substitutes the joined durable read for the legacy
final desktop-only registry take on REPLY. It does not claim product wiring,
full transaction-safe newly enrolled mutations, a stock browser/handset, or
network deployment. Runtime modules remain unmodified.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from dataclasses import asdict
from hashlib import sha256
from http.client import HTTPConnection, RemoteDisconnected
import json
import os
from pathlib import Path
import socket
import ssl
from subprocess import DEVNULL, PIPE, Popen, TimeoutExpired, run
import sys
from tempfile import TemporaryDirectory
from threading import Event, Lock
from time import monotonic
from unittest.mock import patch
from uuid import uuid4
from weakref import WeakKeyDictionary

import mobile_coordinator_service as coordinator
import mobile_first_party_host as http_host
from evidence.mobile.test_outbound_owner_process_ipc import _isolated
from evidence.mobile.test_outbound_transport_acceptance import _certificates, _der
from mobile_coordinator_device_proof import DesktopCertificatePin, enroll_desktop_certificate, revoke_desktop_certificate
from mobile_coordinator_operator import _anchor_pairing_wal
from mobile_coordinator_phone import COOKIE, _COOKIE, open_coordinator_phone_adapter
from mobile_enrolled_phone_identity import (EnrolledPhonePin, approve_enrolled_phone_listener,
                              enroll_phone_certificate, open_enrolled_phone_verifier, revoke_phone_certificate)
from mobile_enrolled_phone_joined import open_enrolled_phone_joined
from mobile_enrolled_phone_request import (PhoneRequestAction, PhoneRequestPhase, open_enrolled_phone_request_gate)
from mobile_first_party_chat import REPLY_ROUTE, SEND_ROUTE
from mobile_first_party_send_bootstrap import BOOTSTRAP_HEADER, BOOTSTRAP_ROUTE, BROWSER_CSRF_HEADER
from mobile_outbound_client import _ApprovedRoute
from mobile_outbound_https import _scope, open_loopback_desktop_https
from mobile_outbound_identity import AuthenticatedChannel, OutboundIdentityPin, bind_outbound_identity
from mobile_outbound_owner import DesktopOutboundPeer
from mobile_readonly_protocol import TrustedMobileEndpoint, _fields
from mobile_sessions import MobileSessionStore, SessionContext


HANDSET_HOST = "verified-handset-fixture.invalid"
DESKTOP_HOST = "coordinator.invalid"
DESKTOP_ORIGIN = "https://" + DESKTOP_HOST
PROMPT = "合成消息：只允许已核对的两端读取这一条。"
ANSWER = "合成回复：仅用于隔离验证，不包含真实数据。"
_TLS = ssl.TLSVersion.TLSv1_3


def check(result, reason):
    if not result:
        raise AssertionError(reason)


def certs(path):
    _certificates(path)

    def openssl(*args):
        run(["openssl", *args], cwd=path, check=True, stdin=DEVNULL, stdout=DEVNULL, stderr=DEVNULL, timeout=8)

    opts = ("-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes")
    openssl("req", "-x509", *opts, "-days", "1", "-subj", "/CN=Independent synthetic handset issuer",
            "-keyout", "phone-root.key", "-out", "phone-root.pem", "-addext", "basicConstraints=critical,CA:TRUE",
            "-addext", "keyUsage=critical,keyCertSign")
    for name, root, role in (("phone-client", "phone-root", "client"), ("phone-server", "server", "server")):
        (path / "ext").write_text("basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\n"
            + "extendedKeyUsage=" + role + "Auth\n" + ("subjectAltName=DNS:" + HANDSET_HOST if role == "server" else ""),
            encoding="ascii")
        openssl("req", "-new", *opts, "-subj", "/CN=" + name, "-keyout", name + ".key", "-out", "leaf.csr")
        openssl("x509", "-req", "-in", "leaf.csr", "-CA", root + ".pem", "-CAkey", root + ".key", "-set_serial",
                "17" if role == "server" else "19", "-days", "1", "-extfile", "ext", "-out", name + ".pem")
    for key in path.glob("*.key"):
        key.chmod(0o600)


class FinalBoundary:
    def __init__(self):
        self.staged, self.release, self.finished = Event(), Event(), Event()
        self.writes, self.materialized = [], 0
        self.failure = None

    def count_and_send(self, sock, payload):
        written = sock.send(payload)  # one actual nonblocking TLS submission
        self.writes.append(written == len(payload))


class Fixture:
    def __init__(self, assets, run_dir, stack):
        self.assets, self.root = assets, run_dir
        desk_dir, phone_dir = (run_dir / item for item in ("desktop-registry", "phone-registry"))
        for directory in desk_dir, phone_dir:
            directory.mkdir(mode=0o700)
        self.desktop_pin = DesktopCertificatePin("fixture", "desktop", "workspace",
                                            sha256(_der(assets / "desktop.pem")).hexdigest())
        self.desk_args = dict(directory=desk_dir, expected=self.desktop_pin, confirmed=True)
        check(enroll_desktop_certificate(enabled=True, **self.desk_args), "desktop fixture enrollment failed")
        self.sessions_path = run_dir / "private-pair.sqlite"
        self.sessions = MobileSessionStore(self.sessions_path, self.desktop_pin.workspace)
        stack.enter_context(closing(_anchor_pairing_wal(self.sessions_path)))
        stack.callback(self.sessions.revoke_all)
        claim = self.sessions.claim_invite(self.sessions.new_invite())
        pending = self.sessions.pending_pair()
        check(claim and pending and self.sessions.approve_pair(pending.pair_id, claim.comparison_code),
              "trusted local fixture pairing was not separately confirmed")
        self.paired = self.sessions.redeem_claim(claim.claim_secret)
        check(self.paired is not None, "the exact fixture device did not pair")
        self.boundary = FinalBoundary()
        self.proofs, self.lock = WeakKeyDictionary(), Lock()
        self.verifier = self.capture_gate = self.joined = None

        service = coordinator.open_loopback_coordinator(enabled=True, confirmed=True, desktop_pin=self.desktop_pin,
            enrollment_directory=desk_dir, server_name=DESKTOP_HOST, certfile=assets / "primary.pem",
            keyfile=assets / "primary.key", client_ca_pem=(assets / "client.pem").read_text())
        check(service is not None, "private desktop listener did not start")
        self.service = service
        phone_tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        phone_tls.minimum_version, phone_tls.num_tickets = _TLS, 0
        phone_tls.verify_mode = ssl.CERT_REQUIRED
        phone_tls.load_cert_chain(assets / "phone-server.pem", assets / "phone-server.key")
        phone_tls.load_verify_locations(cafile=assets / "phone-root.pem")
        self.phone_tls = phone_tls
        self.client = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self.client.minimum_version = _TLS
        self.client.load_verify_locations(cafile=assets / "server.pem")
        self.client.load_cert_chain(assets / "phone-client.pem", assets / "phone-client.key")
        owner = self
        base = coordinator._PhoneServer

        class TestEnrolledPhone(base):
            def __init__(server, tls, bound_service):
                super().__init__(tls, bound_service)
                # Private synthetic hostname matches the reviewed certificate.
                # HTTP client dials the loopback address without DNS lookup.
                server.endpoint = TrustedMobileEndpoint(f"https://{HANDSET_HOST}:{server.server_address[1]}")

            def _emit(server, sock, target, reply, body):
                if target != REPLY_ROUTE or reply.status != 200 or "text" not in json.loads(reply.body):
                    return super()._emit(sock, target, reply, body)
                owner.typed_final_egress(sock, reply, body)

        native_read = http_host._read_request

        def enrolled_read(sock, endpoint, deadline, limits):
            parsed = native_read(sock, endpoint, deadline, limits)
            if (parsed is not None and sock.context is phone_tls and parsed[:2] == ("POST", REPLY_ROUTE)
                    and not owner.capture_for_reply(sock, parsed[2])):
                return None
            return parsed

        # Only intentionally selected QA listener has mTLS; production dispatch
        # below is otherwise real. Restore helpers after host threads drain.
        stack.enter_context(patch.object(coordinator, "_PhoneServer", TestEnrolledPhone))
        stack.enter_context(patch.object(coordinator, "_tls", return_value=phone_tls))
        stack.enter_context(patch.object(http_host, "_read_request", enrolled_read))
        stack.callback(self.close_security)
        stack.callback(service.close)
        check(service.open_phone(confirmed=True, certfile=assets / "phone-server.pem", keyfile=assets / "phone-server.key",
              make_adapters=lambda endpoint, resolve: open_coordinator_phone_adapter(
                  enabled=True, endpoint=endpoint, sessions=self.sessions, resolve=resolve)), "test phone listener not mounted")
        self.origin = service.phone_origin
        self.port = int(self.origin.rsplit(":", 1)[1])
        self.phone_pin = EnrolledPhonePin(self.desktop_pin.deployment, self.desktop_pin.desktop,
                         self.desktop_pin.workspace, self.paired.device_id, self.origin,
                         sha256(_der(assets / "phone-client.pem")).hexdigest(), sha256(_der(assets / "phone-root.pem")).hexdigest())
        self.phone_args = dict(directory=phone_dir, expected=self.phone_pin, confirmed=True)
        profile = approve_enrolled_phone_listener(enabled=True, confirmed=True, expected=self.phone_pin, tls_context=phone_tls,
                                                  desktop_issuer_sha256=sha256(_der(assets / "client.pem")).hexdigest())
        check(profile is not None and enroll_phone_certificate(enabled=True, **self.phone_args), "handset fixture enrollment failed")
        self.verifier = open_enrolled_phone_verifier(enabled=True, directory=phone_dir, listener=profile)
        self.capture_gate = open_enrolled_phone_request_gate(enabled=True, verifier=self.verifier)
        self.joined = open_enrolled_phone_joined(enabled=True, confirmed=True, phone_verifier=self.verifier,
                              phone_listener=profile, desktop_verifier=service._proof, sessions=self.sessions, paired=self.paired)
        check(self.capture_gate is not None and self.joined is not None, "real typed gate or joined reader unavailable")

        peer = DesktopOutboundPeer(self.desktop_pin.deployment, self.desktop_pin.desktop,
                                             self.paired.device_id, uuid4().hex)
        der = _der(assets / "primary.pem")
        pinned = OutboundIdentityPin(peer, self.desktop_pin.workspace, DESKTOP_ORIGIN, sha256(der).hexdigest(),
                                     port=service.port)
        channel = AuthenticatedChannel(peer, self.desktop_pin.workspace, DESKTOP_ORIGIN, monotonic() + 60,
                                       der, port=service.port)
        identity = bind_outbound_identity(enabled=True, expected=pinned, channel=channel)
        self.thread, self.operation = uuid4().hex, str(uuid4())
        self.route = _ApprovedRoute(identity.peer, self.desktop_pin.workspace, self.thread, uuid4().hex, monotonic() + 45)
        self.transport = open_loopback_desktop_https(enabled=True, identity=identity, channel=channel, port=service.port,
                        ca_pem=(assets / "server.pem").read_text(), certfile=str(assets / "desktop.pem"),
                        keyfile=str(assets / "desktop.key"), verify_delivery=self._approved)
        stack.callback(self.transport.close)
        check(service.approve_scope(_scope(self.route), expires=monotonic() + 45,
                                    authorize=lambda op, text: (op, text) == (self.operation, PROMPT), confirmed=True),
              "actual coordinator did not recognize trusted fixture scope")
        check(self.transport.poll_verified(self.route) is None, "seed scope unexpectedly had a delivery")
        status, self.boot = self.post(BOOTSTRAP_ROUTE, {})
        check(status == 200 and self.boot["thread_id"] == self.thread, "genuine paired bootstrap denied")
        self.select = {"thread_id": self.thread, "operation_id": self.operation}
        check(self.post(SEND_ROUTE, dict(self.select, prompt=PROMPT), self.boot["send_csrf"])
              == (200, {"state": "waiting"}), "genuine positive fixture submission failed")
        check(self.transport.poll_verified(self.route).operation_id == self.operation,
              "genuine desktop mTLS poll got wrong operation")
        check(self.transport.publish(self.route, self.operation, lambda *_: ANSWER), "genuine desktop wire publish denied")

    def close_security(self):
        if self.capture_gate is not None:
            self.capture_gate.close()
        if self.joined is not None:
            self.joined.close()

    def _approved(self, route, op, text):
        return route is self.route and (op, text) == (self.operation, PROMPT)

    def post(self, path, body, csrf=None, hold_read=None):
        metadata = {"Host": f"{HANDSET_HOST}:{self.port}", "Origin": self.origin,
            "Content-Type": "application/json", "Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "same-origin",
            "Sec-Fetch-Dest": "empty", "Cookie": f"{COOKIE}={self.paired.session_secret}", "Connection": "close"}
        if csrf is not None:
            metadata[BROWSER_CSRF_HEADER] = csrf
        if path == BOOTSTRAP_ROUTE:
            metadata[BOOTSTRAP_HEADER] = "v1"
        with socket.create_connection(("127.0.0.1", self.port), timeout=4) as raw:
            with self.client.wrap_socket(raw, server_hostname=HANDSET_HOST) as tls:
                with closing(HTTPConnection(HANDSET_HOST, self.port, timeout=4)) as req:
                    req.auto_open = False
                    req.sock = tls
                    req.request("POST", path, json.dumps(body).encode(), headers=metadata)
                    if hold_read is not None:
                        check(hold_read.wait(4), "no test read release")
                    try:
                        with closing(req.getresponse()) as response:
                            return response.status, json.loads(response.read(4096))
                    except RemoteDisconnected:
                        return 0, None   # EOF before an HTTP response header, never a successful receipt.

    def capture_for_reply(self, sock, headers):
        fields = _fields(headers)
        actual_cookie = _COOKIE.fullmatch((fields or {}).get("cookie", ""))
        if actual_cookie is None:
            return False
        secret = actual_cookie[1]
        from_context = self.capture_gate.capture_request(sock, action=PhoneRequestAction.REPLY,
                                                        deadline=monotonic() + 3)
        if from_context is None:
            return False
        # This pilot exercises the final fence only. The genuine old route
        # still validates cookie/CSRF/body and materializes the output after
        # this first local take; it is not called under the joined transaction.
        with self.capture_gate.take_request(from_context, connection=sock, action=PhoneRequestAction.REPLY,
                    phase=PhoneRequestPhase.MUTATION, principal=from_context.principal,
                    durable_guard=lambda proof: self.joined.guard(proof, session_secret=secret)) as native:
            if native is not from_context.principal:
                return False
        with self.lock:
            self.proofs[sock] = from_context, secret
        return True

    def typed_final_egress(self, sock, response, body):
        witness = self.boundary
        try:
            operation = json.loads(body)["operation_id"]
            check(operation == self.operation and json.loads(response.body) == {"text": ANSWER},
                  "egress fixture did not receive actual typed response")
            with self.lock:
                binding = self.proofs.pop(sock, None)
            check(binding is not None, "response was not socket-bound")
            grant, secret = binding
            witness.materialized += 1
            wire = coordinator._wire(response)
            witness.staged.set()
            check(witness.release.wait(3) and monotonic() < grant.deadline,
                  "fixture did not reach final take inside validated request lifetime")
            sock.setblocking(False)
            svc = self.service
            # Test-only intended lock order: service -> request take + joined
            # durability -> pure in-memory mailbox gate -> one TLS submission.
            # Never call svc._release, svc._proof.activity or other SQLite
            # ingress/public methods below the joined guard.
            with svc._lock:
                if not svc._live():
                    return
                with self.capture_gate.take_request(grant, connection=sock, action=PhoneRequestAction.REPLY,
                    phase=PhoneRequestPhase.FINALIZATION, principal=grant.principal,
                    durable_guard=lambda proof: self.joined.guard(proof, session_secret=secret)) as native:
                    if native is not grant.principal:
                        return
                    mailbox = svc._box
                    with mailbox._gate:
                        if (mailbox._live() and mailbox._current() and mailbox._state == "reply" and mailbox._op == operation):
                            witness.count_and_send(sock, wire)
        except Exception as error:
            # Report a bounded label only, not TLS/HTTP body or identifiers.
            witness.failure = type(error).__name__
        finally:
            witness.finished.set()


def revoke_on_another_process(kind, fixture):
    if kind == "desktop":
        args = {"directory": str(fixture.desk_args["directory"]), "pin": asdict(fixture.desktop_pin)}
    elif kind == "handset":
        args = {"directory": str(fixture.phone_args["directory"]), "pin": asdict(fixture.phone_pin)}
    elif kind == "paired_session":
        args = {"path": str(fixture.sessions_path), "workspace": fixture.desktop_pin.workspace,
                "device": fixture.paired.device_id}
    else:
        raise AssertionError("unrecognized fixture revocation")
    # Only public synthetic role identifiers and file locators travel in the
    # child pipe. No TLS key, cookie, message or response is passed or printed.
    with Popen([sys.executable, "-B", __file__, "--revoke-fixture", kind], stdin=PIPE, stdout=PIPE, stderr=DEVNULL,
               close_fds=True) as proc:
        try:
            output, _ = proc.communicate(json.dumps(args).encode(), timeout=2)
        except TimeoutExpired:
            proc.kill()  # exact owned fixture subprocess only
            proc.wait(timeout=2)
            raise AssertionError("fixture revocation process exceeded bounded time") from None
        check(proc.returncode == 0 and output == b"ok\n", "revocation was not durably confirmed by its distinct process")


def independent_revoke(kind):
    check(_isolated(), "revocation worker is outside synthetic namespace")
    document = json.loads(sys.stdin.buffer.read(4096))
    if kind == "desktop":
        revoked = revoke_desktop_certificate(directory=Path(document["directory"]),
                           expected=DesktopCertificatePin(**document["pin"]), confirmed=True)
    elif kind == "handset":
        revoked = revoke_phone_certificate(directory=Path(document["directory"]),
                           expected=EnrolledPhonePin(**document["pin"]), confirmed=True)
    elif kind == "paired_session":
        revoked = MobileSessionStore(Path(document["path"]), document["workspace"]).revoke(document["device"])
    else:
        raise SystemExit(2)
    if revoked is not True:
        raise SystemExit(2)
    print("ok", flush=True)


def case(fixture, mode):
    fence = fixture.boundary
    after = mode == "after_send"
    client_read = Event()
    if not after:
        client_read.set()
    with ThreadPoolExecutor(max_workers=3) as executor:
        future = executor.submit(fixture.post, REPLY_ROUTE, fixture.select, fixture.boot["reply_csrf"], client_read)
        try:
            check(fence.staged.wait(2) and fence.materialized == 1 and not fence.writes,
                  "genuine reply never reached the final-byte barrier")
            if after:
                fence.release.set()
                check(fence.finished.wait(2) and fence.writes == [True] and fence.failure is None,
                      "joined composition did not hand off one entire nonblocking response")
                changes = [executor.submit(revoke_on_another_process, kind, fixture) for kind in ("desktop", "handset")]
                for result in changes:
                    result.result(timeout=2)
                # Phone intentionally hasn't called getresponse until both
                # revokes committed: already handed-off bytes remain readable.
                client_read.set()
                check(future.result(timeout=2) == (200, {"text": ANSWER}), "completed TLS handoff could not be observed")
            else:
                roles = ("desktop", "handset") if mode == "both" else (mode,)
                changes = [executor.submit(revoke_on_another_process, kind, fixture) for kind in roles]
                for result in changes:
                    result.result(timeout=2)
                fence.release.set()
                check(future.result(timeout=2) == (0, None) and not fence.writes and fence.failure is None,
                      "durable revoke before final take produced bytes or a false receipt")
            status, _ = fixture.post(REPLY_ROUTE, fixture.select, fixture.boot["reply_csrf"])
            check(status == 403 and fence.materialized == 1, "later use of the revoked authority returned protected text")
        finally:
            fence.release.set()
            client_read.set()


def test():
    check(_isolated(), "sealed Linux loopback namespace required before any socket or credential creation")
    with TemporaryDirectory(prefix="dot-joined-wire-test-") as parent:
        root = Path(parent)
        assets = root / "certs"
        assets.mkdir(mode=0o700)
        certs(assets)
        for mode in ("handset", "desktop", "both", "paired_session", "after_send"):
            directory = root / mode
            directory.mkdir(mode=0o700)
            with ExitStack() as stack:
                fixture = Fixture(assets, directory, stack)
                case(fixture, mode)
            print(json.dumps({"case": mode, "passed": True}, sort_keys=True), flush=True)
    print(json.dumps(dict(actual_loopback_mtls_http_and_mailbox=True, test_only_joined_wire_adapter=True,
                          both_durable_registries_and_paired_session_checked=True, before_take_zero_first_bytes=True,
                          one_actual_nonblocking_tls_write_not_retractable=True, production_route_verified=False,
                          physical_phone_verified=False, release_approved=False), sort_keys=True))


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--revoke-fixture":
        independent_revoke(sys.argv[2])
    else:
        test()

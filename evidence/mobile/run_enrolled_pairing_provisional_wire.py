"""Independent real TCP/mTLS evidence for a provisional-only enrolled pair.

No changes to product code. The only instrumented operation is the one actual
nonblocking `SSLSocket.send` on a prepared provisional response in the isolated
fault cases. Valid tests use the product listener, parser, TLS pinning, paired
registry APIs and SQLite transaction. The endpoint deliberately does NOT have
an app/chat grant or a production fresh-cookie CONFIRM route.
"""
from contextlib import ExitStack, closing, contextmanager
import json
from hashlib import sha256
import os
from pathlib import Path
import re
import socket
import sqlite3
import ssl
from subprocess import DEVNULL, run
from tempfile import TemporaryDirectory
from time import monotonic, sleep, time
from unittest.mock import patch
from uuid import uuid4

from evidence.mobile.run_enrolled_joined_egress_race import HANDSET_HOST, certs
from evidence.mobile.test_outbound_owner_process_ipc import _isolated
from evidence.mobile.test_outbound_transport_acceptance import _der
from mobile_coordinator_device_proof import DesktopCertificatePin, enroll_desktop_certificate, open_desktop_verifier
from mobile_enrolled_pairing import ENROLLED_COOKIE, open_enrolled_pairing
from mobile_enrolled_pairing_listener import open_enrolled_pairing_listener
from mobile_enrolled_phone_identity import (EnrolledPhonePin, approve_enrolled_phone_listener,
          bind_enrolled_phone_sni, enroll_phone_certificate, open_enrolled_phone_verifier)
from mobile_readonly_protocol import CLAIM_ROUTE, REDEEM_ROUTE, TrustedMobileEndpoint
from mobile_sessions import MobileSessionStore, _digest


def check(ok, explanation):
    if not ok:
        raise AssertionError(explanation)


def fixture_certs(root):
    certs(root)
    ext = root / "another.ext"
    ext.write_text("basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\n"
                   "extendedKeyUsage=clientAuth\n", encoding="ascii")
    def openssl(*args):
        run(["openssl", *args], cwd=root, check=True, stdin=DEVNULL, stdout=DEVNULL, stderr=DEVNULL, timeout=8)
    openssl("req", "-new", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes",
            "-subj", "/CN=Other synthetic handset leaf", "-keyout", "different.key", "-out", "different.csr")
    openssl("x509", "-req", "-in", "different.csr", "-CA", "phone-root.pem", "-CAkey", "phone-root.key",
            "-set_serial", "31", "-days", "1", "-extfile", "another.ext", "-out", "different.pem")
    (root / "different.key").chmod(0o600)


def tls_client(assets, name):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.hostname_checks_common_name = False
    ctx.load_verify_locations(cafile=assets / "server.pem")
    ctx.load_cert_chain(assets / (name + ".pem"), assets / (name + ".key"))
    return ctx


def tls_server(assets, server, issuer):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    context.num_tickets = 0
    context.verify_mode = ssl.CERT_REQUIRED
    context.load_cert_chain(assets / (server + ".pem"), assets / (server + ".key"))
    context.load_verify_locations(cafile=assets / (issuer + ".pem"))
    return context


class Boundary:
    def __init__(self, case, tls, path):
        self.mode, self.tls, self.path = case, tls, path
        self.offer_calls, self.accepted, self.lock = 0, [], None
        self.error = None
        self.commit_attempts_after_full = 0
        self.actual_commit_busy = 0

    def release_reader(self):
        if self.lock is not None:
            self.lock.close()
            self.lock = None

    def send(self, real, sock, data, *args, **kwargs):
        packet = bytes(data)
        if (not sock.server_side or sock.context is not self.tls
                or (b"set-cookie: " + ENROLLED_COOKIE.encode() + b"=").lower() not in packet.lower()):
            return real(sock, data, *args, **kwargs)
        self.offer_calls += 1
        check(self.offer_calls == 1 and sock.gettimeout() == 0.0,
              "provisional response was retried or used a blocking TLS socket")
        try:
            if self.mode == "wire_eof":
                sock.shutdown(socket.SHUT_RDWR)
            outgoing = packet[:19] if self.mode == "short" else packet
            actual = real(sock, outgoing, *args, **kwargs)
            self.accepted.append((actual, len(packet)))
            if self.mode == "commit_busy" and actual == len(packet):
                # Real rollback-journal conflict. Start the unrelated shared
                # SQLite read only after the complete TLS write, before the
                # application attempts COMMIT of its already staged candidate.
                read = sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True, timeout=0,
                                       isolation_level=None, check_same_thread=False)
                try:
                    check(read.execute("PRAGMA journal_mode").fetchone() == ("delete",),
                          "fixture cannot force real rollback-journal COMMIT BUSY")
                    read.execute("BEGIN")
                    read.execute("SELECT count(*) FROM mobile_device").fetchone()
                    self.lock = read
                except BaseException:
                    read.close()
                    raise
            return actual
        except OSError as exc:
            if self.mode == "wire_eof":
                self.accepted.append((0, len(packet)))
            else:
                self.error = type(exc).__name__
            raise
        except BaseException as exc:
            self.error = type(exc).__name__
            raise

    def expected(self):
        check(self.offer_calls == 1 and self.error is None and len(self.accepted) == 1,
              "independent wire observer missing or saw extra calls")
        actual, total = self.accepted[0]
        if self.mode == "short":
            check(0 < actual == 19 < total, "test did not send a real prefix through TLS")
        elif self.mode == "wire_eof":
            check(actual == 0 < total, "test did not cut the actual output socket")
        else:
            check(actual == total and total > 19, "test did not hand off the full actual TLS frame")
            if self.mode == "commit_busy":
                check(self.lock is not None and self.lock.in_transaction,
                      "real post-write commit fault did not remain held")
        return actual


def decode_complete(data):
    head, sep, payload = data.partition(b"\r\n\r\n")
    if not sep:
        return None
    first, *remaining = head.split(b"\r\n")
    status = int(first.split()[1])
    headers = {}
    for line in remaining:
        code, separator, value = line.partition(b":")
        normalized = code.lower()
        check(separator and normalized not in headers, "unexpected duplicate or invalid test HTTP response header")
        headers[normalized] = value.strip()
    count = headers.get(b"content-length", b"")
    check(count.isdigit() and len(payload) == int(count), "fixture returned an incomplete or repeated response")
    return status, json.loads(payload), headers


class PairFixture:
    def desktop_verifier(self, stack, assets, directory, pin, tls):
        return open_desktop_verifier(enabled=True, directory=directory, expected=pin, tls_context=tls)

    def __init__(self, stack, assets, tmp, mode):
        self.mode, self.assets = mode, assets
        desk_dir, phone_dir = (tmp / name for name in ("desktop", "handset"))
        for path in desk_dir, phone_dir:
            path.mkdir(mode=0o700)
        self.sock = stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_STREAM))
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(4)
        self.port = self.sock.getsockname()[1]
        self.origin = f"https://{HANDSET_HOST}:{self.port}"
        endpoint = TrustedMobileEndpoint(self.origin)
        desk_pin = DesktopCertificatePin("fixture", "desktop", "workspace", sha256(_der(assets / "desktop.pem")).hexdigest())
        phone_pin = EnrolledPhonePin(desk_pin.deployment, desk_pin.desktop, desk_pin.workspace, uuid4().hex, self.origin,
                    sha256(_der(assets / "phone-client.pem")).hexdigest(), sha256(_der(assets / "phone-root.pem")).hexdigest())
        self.tls = tls_server(assets, "phone-server", "phone-root")
        desktop_tls = tls_server(assets, "primary", "client")
        check(bind_enrolled_phone_sni(enabled=True, confirmed=True, expected=phone_pin, tls_context=self.tls),
              "existing handset listener did not accept exact SNI prebinding")
        profile = approve_enrolled_phone_listener(enabled=True, confirmed=True, expected=phone_pin, tls_context=self.tls,
                                     desktop_issuer_sha256=sha256(_der(assets / "client.pem")).hexdigest())
        check(profile is not None and enroll_phone_certificate(enabled=True, confirmed=True, directory=phone_dir,
                     expected=phone_pin) and enroll_desktop_certificate(enabled=True, confirmed=True,
                     directory=desk_dir, expected=desk_pin), "fixture role enrollments were not verified")
        joined_phone = open_enrolled_phone_verifier(enabled=True, directory=phone_dir, listener=profile)
        joined_desktop = self.desktop_verifier(stack, assets, desk_dir, desk_pin, desktop_tls)
        check(joined_phone is not None and joined_desktop is not None, "native fixture certificate proof unavailable")
        self.path = tmp / "pair.sqlite"
        self.sessions = MobileSessionStore(self.path, desk_pin.workspace)
        self.pairing = open_enrolled_pairing(enabled=True, confirmed=True, endpoint=endpoint, phone_verifier=joined_phone,
                                 phone_listener=profile, desktop_verifier=joined_desktop, sessions=self.sessions)
        check(self.pairing is not None, "provisional fixture pairing initialization denied")
        stack.callback(self.pairing.close)
        self.right, self.wrong = tls_client(assets, "phone-client"), tls_client(assets, "different")
        self.wire = Boundary(mode, self.tls, self.path)
        baseline_send = ssl.SSLSocket.send
        stack.enter_context(patch.object(ssl.SSLSocket, "send",
             lambda conn, data, *a, **k: self.wire.send(baseline_send, conn, data, *a, **k)))
        self.handle = open_enrolled_pairing_listener(enabled=True, confirmed=True, listener=self.sock, pairing=self.pairing,
            fixed_port=self.port, trusted_name_binding=(HANDSET_HOST, ("127.0.0.1",)), probe_tls=tls_client(assets, "different"),
            expected_server_leaf_sha256=sha256(_der(assets / "phone-server.pem")).hexdigest(),
            expected_server_issuer_sha256=sha256(_der(assets / "server.pem")).hexdigest())
        check(self.handle is not None, "exact fixed private product listener did not mount")
        stack.callback(self.handle.close)
        stack.callback(self.wire.release_reader)
        if mode == "commit_busy":
            original_tx = self.pairing._tx

            @contextmanager
            def watch_real_commit(*args, **kwargs):
                try:
                    with original_tx(*args, **kwargs) as pair:
                        db, _ = pair
                        def observe(statement):
                            if self.wire.lock is not None and statement.strip().upper() == "COMMIT":
                                self.wire.commit_attempts_after_full += 1
                        db.set_trace_callback(observe)
                        yield pair
                except sqlite3.Error as problem:
                    if (self.wire.lock is not None and self.wire.commit_attempts_after_full == 1
                            and getattr(problem, "sqlite_errorcode", None) == sqlite3.SQLITE_BUSY):
                        self.wire.actual_commit_busy += 1
                    raise

            # Observation only: the genuine SQLite reader supplies BUSY,
            # and the product's original transaction commits or rolls back.
            stack.enter_context(patch.object(self.pairing, "_tx", watch_real_commit))

    def post(self, route, payload, *, cert=None, cookie=None):
        body = json.dumps(payload, separators=(",", ":")).encode("ascii")
        head = (f"POST {route} HTTP/1.1\r\nHost: {HANDSET_HOST}:{self.port}\r\nOrigin: {self.origin}\r\n"
                "Sec-Fetch-Mode: same-origin\r\nSec-Fetch-Site: same-origin\r\nSec-Fetch-Dest: empty\r\n"
                f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\nConnection: close\r\n")
        if cookie is not None:
            head += f"Cookie: {cookie}\r\n"
        with socket.create_connection(("127.0.0.1", self.port), timeout=3) as raw:
            with (cert or self.right).wrap_socket(raw, server_hostname=HANDSET_HOST) as tls:
                check(tls.version() == "TLSv1.3" and not tls.session_reused,
                      "fixture request not on a fresh mutually trusted connection")
                tls.sendall((head + "\r\n").encode("ascii") + body)
                received = bytearray()
                while len(received) < 8192:
                    try:
                        part = tls.recv(1024)
                    except (ssl.SSLEOFError, ConnectionResetError):
                        break
                    if not part:
                        break
                    received.extend(part)
                check(len(received) < 8192, "fixture response limit exceeded")
                return bytes(received)

    def counts(self):
        with closing(sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True, timeout=0)) as db:
            active = db.execute("SELECT count(*) FROM mobile_device").fetchone()[0]
            device, digest, until = db.execute(
                "SELECT device_id,session_digest,pending_until FROM mobile_enrolled_binding WHERE one=1").fetchone()
            return active, device, digest, until

    def prepare(self):
        invite = self.pairing.new_invitation(confirmed=True)
        check(invite is not None, "local owner could not create exact fixture invitation")
        posted = decode_complete(self.post(CLAIM_ROUTE, {"invite": invite.secret}))
        check(posted and posted[0] == 200, "genuine certified local claim did not return comparison")
        self.attempt = posted[1]["attempt"]
        check(type(self.attempt) is str and re.fullmatch(r"[a-f0-9]{32}", self.attempt),
              "real claim did not supply the expected non-authorizing attempt")
        shown = self.pairing.pending_comparison()
        check(shown is not None and shown.code == posted[1]["code"]
              and self.pairing.approve(shown, shown.code, confirmed=True), "exact local comparison not approved")
        return {"claim": posted[1]["claim"]}


def case(fixture):
    mode = fixture.mode
    packet = fixture.prepare()
    check(fixture.counts() == (0, None, None, None), "approval alone put an active credential or candidate on disk")
    if mode == "success":
        # Real alternative same-issuer cert, not a missing or malformed TLS
        # client. Failed leaf proof must not deliver or consume the known claim.
        refused = fixture.post(REDEEM_ROUTE, packet, cert=fixture.wrong)
        check(refused == b"" and fixture.wire.offer_calls == 0 and fixture.counts() == (0, None, None, None),
              "same-issuer different handset profiled as the genuine enrolled leaf")
    response = fixture.post(REDEEM_ROUTE, packet)
    written = fixture.wire.expected()
    expected_handoff = "complete" if mode in {"success", "commit_busy"} else "unconfirmed"
    until = monotonic() + 2  # A forced EOF can reach the client before the worker publishes its local verdict.
    while monotonic() < until:
        trace = fixture.handle.latest()
        if trace is not None and trace.target == REDEEM_ROUTE and trace.handoff == expected_handoff:
            break
        sleep(.01)
    check(trace is not None and trace.target == REDEEM_ROUTE and trace.candidate_committed is (mode == "success")
          and trace.handoff == expected_handoff, "native disposition improperly equated handoff with durable candidate")
    received_cookie = None
    if mode in {"success", "commit_busy"}:
        result = decode_complete(response)
        check(result is not None and result[:2] == (200, {"state": "provisional", "attempt": fixture.attempt}) and len(response) == written,
              "client did not actually receive exactly the complete provisional response")
        raw_cookie = result[2].get(b"set-cookie", b"")
        match = re.fullmatch(ENROLLED_COOKIE.encode() + rb"=([A-Za-z0-9_-]{43}); Path=/; Secure; HttpOnly; SameSite=Strict",
                             raw_cookie)
        check(match is not None, "provisional response cookie missing exact restricted attributes")
        received_cookie = match[1].decode("ascii")
        if mode == "commit_busy":
            check(fixture.wire.commit_attempts_after_full == 1 and fixture.wire.actual_commit_busy == 1,
                  "actual SQL COMMIT did not fail once with BUSY after completed TLS handoff")
    else:
        check(len(response) == written and decode_complete(response) is None and b"Set-Cookie" not in response,
              "genuine short or EOF was converted into a second/successful response")
    fixture.wire.release_reader()  # Read state unblocked; no false denial from the instrumentation.
    active, candidate, digest, until = fixture.counts()
    check(active == 0 and fixture.pairing.selected_phone() is None and fixture.pairing.open_joined(confirmed=True) is None,
          "provisional response gained app authority")
    if mode == "success":
        check(type(candidate) is str and len(candidate) == 32 and digest == _digest("session", received_cookie)
              and type(until) is int and 0 < until - int(time()) <= 60,
              "successful exact handset did not leave precisely one provisional-only candidate")
    else:
        check((candidate, digest, until) == (None, None, None), "uncertain handoff or rejected commit left a candidate")
    if received_cookie is not None:
        check(fixture.sessions.authorize_read(received_cookie) is None,
              "provisional cookie was accepted by the independent ordinary session store")
        check(fixture.post("/api/mobile/chat/bootstrap", {}, cookie=f"{ENROLLED_COOKIE}={received_cookie}") == b"",
              "unmounted chat/bootstrap accepted a provisional cookie")
    check(fixture.post(REDEEM_ROUTE, packet) == b"" and fixture.wire.offer_calls == 1,
          "one-time redeem retried after successful, failed or short handoff")
    check(fixture.handle.close() is True and fixture.counts() == (0, None, None, None),
          "closed listener did not clear candidate state exactly")


def verify():
    check(_isolated(), "sealed Linux private namespace required before keys or sockets")
    with TemporaryDirectory(prefix="dot-enrolled-provisional-wire-") as directory:
        root = Path(directory)
        assets = root / "certs"
        assets.mkdir(mode=0o700)
        fixture_certs(assets)
        for mode in ("success", "commit_busy", "short", "wire_eof"):
            tmp = root / mode
            tmp.mkdir(mode=0o700)
            with ExitStack() as stack:
                case(PairFixture(stack, assets, tmp, mode))
            print(json.dumps({"case": mode, "passed": True}, sort_keys=True), flush=True)
    print(json.dumps(dict(complete_provisional_packet_and_actual_post_send_commit_distinguished=True,
          real_sqlite_busy_after_full_tls_send=True, real_short_tls_write_or_eof_no_retry=True,
          same_enrolled_leaf_required_on_fresh_redeem=True, committed_candidate_never_active_session=True,
          unsafe_cookie_refused=True, production_app_confirm_verified=False, physical_phone_verified=False,
          release_approved=False), sort_keys=True))


if __name__ == "__main__":
    verify()

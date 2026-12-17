"""Standalone two-device, test-only loopback HTTPS pairing rehearsal.

This is an isolated synthetic protocol, not a supported HTTP interface. No
caller can select a bind address, invoke local owner controls through HTTP,
or proxy a request. No real device, application state, or credentials.
"""
from contextlib import contextmanager
from http import HTTPStatus
from http.client import HTTPSConnection
import json
from pathlib import Path
import re
from shutil import which
import socket
import ssl
from subprocess import run
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from mobile_gateway_core import MobileStatusBackend
from mobile_grants import MobileGrantStore
from mobile_https_smoke import _LoopbackHTTPS, _handler
from mobile_pairing_owner import OwnerMobilePairing
from mobile_sessions import INVITE_TTL_S, MobileSessionStore


_ALLOWED = {"/fixture/pair/claim": "invite", "/fixture/pair/redeem": "claim"}
_LEN = re.compile(r"[1-9][0-9]?[0-9]?")
_SECRET = re.compile(r"[A-Za-z0-9_-]{43}")
_SESSION = re.compile(r"__Host-mobile_fixture=([A-Za-z0-9_-]{43})")
_DENIED = (403, {"status": "denied"})
_MAX_REQUEST = 128
_SCOPE = "paired_transport_fixture"
_ONE = "a" * 32
_TWO = "b" * 32
_PRIVATE = "synthetic restricted raw task field"
_OPENSSL = which("openssl")


def _unique(items):
    fields = dict(items)
    if len(fields) != len(items):
        raise ValueError("duplicate field")
    return fields


def _pairing_handler(sessions, grants, backend):
    # Reuse the actual bounded GET dispatcher. Only the new methods below are
    # added, and only in this test module.
    base = _handler(sessions, grants.resolve, backend)

    class Handler(base):
        def _paired_reply(self, body, *, cookie=None):
            data = json.dumps(body, separators=(",", ":")).encode("ascii")
            self.close_connection = True
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Connection", "close")
            self.send_header("Content-Length", str(len(data)))
            if cookie is not None:
                self.send_header("Set-Cookie",
                                 f"__Host-mobile_fixture={cookie}; Path=/; Secure; HttpOnly; SameSite=Strict")
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):
            host = f"127.0.0.1:{self.server.server_port}"
            pieces = self.requestline.split(" ")
            target = pieces[1] if len(pieces) == 3 and pieces[0] == "POST" else ""
            expected = _ALLOWED.get(target)
            lengths = self.headers.get_all("Content-Length", [])
            if (self.headers.get_all("Transfer-Encoding", []) or len(lengths) != 1
                    or not _LEN.fullmatch(lengths[0]) or int(lengths[0]) > _MAX_REQUEST):
                self._reply(HTTPStatus.FORBIDDEN)
                return
            try:
                # Drain only fixed, bounded frames before the fixture closes
                # TLS. The client may have sent the headers and payload in
                # separate records; closing with unread body bytes can race
                # delivery of the generic denial. Never parse a denied body.
                size = int(lengths[0])
                raw = self.rfile.read(size)
                if (len(raw) != size or expected is None or self.client_address[0] != "127.0.0.1"
                        or self.headers.get_all("Host", []) != [host]
                        or self.headers.get_all("Origin", []) != [f"https://{host}"]
                        or self.headers.get_all("Cookie", [])
                        or self.headers.get_all("Content-Type", []) != ["application/json"]):
                    raise ValueError("invalid fixture request")
                fields = json.loads(raw.decode("ascii"), object_pairs_hook=_unique)
                if (type(fields) is not dict or set(fields) != {expected}
                        or type(fields[expected]) is not str
                        or not _SECRET.fullmatch(fields[expected])):
                    raise ValueError("unexpected payload")
            except (UnicodeError, ValueError, OSError, RecursionError):
                self._reply(HTTPStatus.FORBIDDEN)
                return

            if expected == "invite":
                claim = sessions.claim_invite(fields[expected])
                if claim is not None:
                    self._paired_reply({"claim": claim.claim_secret, "code": claim.comparison_code})
                    return
            else:
                session = sessions.redeem_claim(fields[expected])
                if session is not None:
                    # The read-only rehearsal does not return CSRF or any
                    # identifiers and never puts the session value in JSON.
                    self._paired_reply({"state": "paired"}, cookie=session.session_secret)
                    return
            self._reply(HTTPStatus.FORBIDDEN)

    return Handler


@contextmanager
def _paired_fixture(cert, key, sessions, grants, backend):
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.minimum_version = ssl.TLSVersion.TLSv1_2
    tls.load_cert_chain(cert, key)
    # This store is synthetic and dedicated to the fixture. Its process
    # lifecycle cannot keep phone credentials valid across a restart.
    sessions.revoke_all()
    with _LoopbackHTTPS(_pairing_handler(sessions, grants, backend), tls) as server:
        if server.socket.family != socket.AF_INET or server.server_address[0] != "127.0.0.1":
            raise RuntimeError("not the synthetic IPv4 loopback")
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": .025}, daemon=True)
        thread.start()
        try:
            yield f"https://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join(timeout=3)
            if thread.is_alive():
                raise RuntimeError("fixture listener did not stop")
            sessions.revoke_all()


def _certificate(path):
    cert, key = path / "cert.pem", path / "key.pem"
    config = path / "openssl.cnf"
    config.write_text("[req]\ndistinguished_name=dn\n[dn]\n", encoding="ascii")
    run((_OPENSSL, "req", "-new", "-x509", "-nodes", "-newkey", "rsa:2048",
         "-config", str(config), "-subj", "/CN=Pairing rehearsal",
         "-addext", "subjectAltName=IP:127.0.0.1", "-days", "1",
         "-out", str(cert), "-keyout", str(key)), timeout=20, check=True, capture_output=True)
    return cert, key


@unittest.skipUnless(_OPENSSL, "requires already installed OpenSSL for an ephemeral test certificate")
class MobilePairingTransportRehearsalTests(unittest.TestCase):
    def setUp(self):
        directory = Path(self.enterContext(TemporaryDirectory()))
        self.cert, self.key = _certificate(directory)
        self.client_tls = ssl.create_default_context(cafile=str(self.cert))
        self.now = 100
        self.path = directory / "session.fixture.sqlite"
        self.sessions = self._store()
        self.grants = MobileGrantStore(self.sessions)
        self.owner = OwnerMobilePairing(self.sessions, private_transport_ready=lambda: True)
        self.reads = []

    def _store(self):
        return MobileSessionStore(self.path, _SCOPE, now=lambda: self.now)

    def _fixture(self):
        def task(workspace, selected):
            self.reads.append((workspace, selected))
            return {"batch_id": selected, "state": "complete", "ready": 1, "expected": 1,
                    "result": {"mode": "offline", "raw": _PRIVATE}}

        def never(*_):
            raise AssertionError("unexpected backend callback")

        return _paired_fixture(self.cert, self.key, self.sessions, self.grants,
                               MobileStatusBackend(never, never, task, never))

    def fetch(self, origin, target, *, method="POST", body=None, host=None, request_origin=None,
              cookie=None, context=None, raw=None):
        addr = urlsplit(origin)
        self.assertEqual(addr.hostname, "127.0.0.1")
        conn = HTTPSConnection("127.0.0.1", addr.port, context=context or self.client_tls, timeout=3)
        headers = {"Host": addr.netloc if host is None else host,
                   "Origin": origin if request_origin is None else request_origin}
        if cookie is not None:
            headers["Cookie"] = cookie
        if raw is not None or body is not None:
            headers["Content-Type"] = "application/json"
        payload = raw if raw is not None else json.dumps(body) if body is not None else None
        try:
            conn.connect()
            self.assertIn(conn.sock.version(), {"TLSv1.2", "TLSv1.3"})
            conn.request(method, target, body=payload, headers=headers)
            ans = conn.getresponse()
            self.assertEqual(ans.getheader("Cache-Control"), "no-store")
            self.assertEqual(ans.getheader("X-Content-Type-Options"), "nosniff")
            self.assertIsNone(ans.getheader("Location"))
            return (ans.status, json.loads(ans.read())), ans.getheader("Set-Cookie")
        finally:
            conn.close()

    def _claim(self, origin, invitation):
        result, cookies = self.fetch(origin, "/fixture/pair/claim", body={"invite": invitation})
        self.assertIsNone(cookies)
        self.assertEqual(result[0], 200)
        self.assertEqual(set(result[1]), {"claim", "code"})
        self.assertRegex(result[1]["claim"], _SECRET)
        self.assertNotEqual(result[1]["claim"], invitation)
        self.assertRegex(result[1]["code"], r"^[0-9]{6}$")
        return result[1]

    def _pair(self, origin):
        before = set(self.sessions.devices())
        invite = self.owner.new_invitation(confirmed=True)
        phone = self._claim(origin, invite.secret)
        claim = {"claim": phone["claim"]}
        # One invite claim, no session before a separate matching local approval.
        self.assertEqual(self.fetch(origin, "/fixture/pair/claim", body={"invite": invite.secret}), (_DENIED, None))
        self.assertEqual(self.fetch(origin, "/fixture/pair/redeem", body=claim), (_DENIED, None))
        self.assertEqual(set(self.sessions.devices()), before)
        shown = self.owner.snapshot().comparison
        wrong = "000000" if phone["code"] != "000000" else "111111"
        self.assertFalse(self.owner.approve(shown, wrong))
        self.assertTrue(self.owner.approve(shown, phone["code"]))
        self.assertEqual(set(self.sessions.devices()), before)
        result, cookie = self.fetch(origin, "/fixture/pair/redeem", body=claim)
        self.assertEqual(result, (200, {"state": "paired"}))
        value, *attributes = cookie.split("; ")
        self.assertRegex(value, _SESSION)
        self.assertEqual(attributes, ["Path=/", "Secure", "HttpOnly", "SameSite=Strict"])
        self.assertNotIn(phone["claim"], cookie)
        self.assertEqual(self.fetch(origin, "/fixture/pair/redeem", body=claim), (_DENIED, None))
        (device,) = set(self.sessions.devices()) - before
        return device, value

    def _status(self, origin, selected, cookie):
        return self.fetch(origin, "/api/tasks/" + selected, method="GET", cookie=cookie)

    def test_actual_two_pairings_split_grants_revoke_and_teardown(self):
        with self._fixture() as origin:
            addr = urlsplit(origin)
            device_a, cookie_a = self._pair(origin)
            device_b, cookie_b = self._pair(origin)
            self.assertNotEqual(cookie_a, cookie_b)
            self.assertEqual(self._status(origin, _ONE, cookie_a), (_DENIED, None))
            self.assertEqual(self._status(origin, _TWO, cookie_b), (_DENIED, None))
            self.assertFalse(self.reads)
            self.assertTrue(self.grants.replace(device_a, task_ids=frozenset({_ONE})))
            self.assertTrue(self.grants.replace(device_b, task_ids=frozenset({_TWO})))
            for selected, other, cookie in ((_ONE, _TWO, cookie_a), (_TWO, _ONE, cookie_b)):
                self.assertEqual(self._status(origin, other, cookie), (_DENIED, None))
                self.assertEqual(self._status(origin, selected, cookie), ((200, {
                    "batch_id": selected, "expected": 1, "ready": 1, "state": "complete",
                    "result": {"mode": "offline"},
                }), None))
            selected = next(phone for phone in self.owner.snapshot().phones if phone.device_id == device_a)
            self.assertTrue(self.owner.revoke(selected, confirmed=True))
            self.assertEqual(self._status(origin, _ONE, cookie_a), (_DENIED, None))
            self.assertEqual(self._status(origin, _TWO, cookie_b)[0][0], 200)
        self.assertEqual(self.reads, [(_SCOPE, _ONE), (_SCOPE, _TWO), (_SCOPE, _TWO)])
        self.assertEqual(self._store().devices(), ())
        self.assertIsNone(self._store().authorize_read(cookie_b.split("=", 1)[1]))
        with socket.socket() as probe:
            probe.settimeout(1)
            self.assertNotEqual(probe.connect_ex(("127.0.0.1", addr.port)), 0)

    def test_verified_tls_and_exact_wire_scope_before_claim(self):
        with self._fixture() as origin:
            invite = self.owner.new_invitation(confirmed=True).secret
            claim_path = "/fixture/pair/claim"
            body = {"invite": invite}
            with self.assertRaises(ssl.SSLCertVerificationError):
                self.fetch(origin, claim_path, body=body, context=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT))
            for target, opts in (
                (claim_path, {"host": "localhost"}),
                (claim_path, {"request_origin": "https://another.invalid"}),
                (claim_path + "?fixture=1", {}),
                ("/fixture/pair/approve", {}),
                ("//fixture/pair/claim", {}),
                (claim_path, {"cookie": "from_unrelated_flow=1"}),
            ):
                with self.subTest(target=target, opts=opts):
                    self.assertEqual(self.fetch(origin, target, body=body, **opts), (_DENIED, None))
            malformed = (
                '{"invite":"%s","invite":"%s"}' % (invite, invite),
                '{"invite":"%s","extra":"x"}' % invite,
                '{"invite":"%s"}' % ("a" * _MAX_REQUEST),
            )
            for bad in malformed:
                self.assertEqual(self.fetch(origin, claim_path, raw=bad), (_DENIED, None))
            self.assertIsNone(self.owner.snapshot().comparison)
            self.assertEqual(self.sessions.devices(), ())
            self._claim(origin, invite)  # generic denials left the real invite untouched

    def test_other_flow_cookie_denial_finishes_framed_tls_body_before_close(self):
        events = []

        class ObserveBody:
            def __init__(self, stream):
                self.stream = stream

            def __getattr__(self, name):
                return getattr(self.stream, name)

            def read(self, size):
                data = self.stream.read(size)
                events.append(("read", len(data)))
                return data

        original_handler = _pairing_handler

        def observed_handler(sessions, grants, backend):
            base = original_handler(sessions, grants, backend)

            class ObservedHandler(base):
                def setup(self):
                    super().setup()
                    self.rfile = ObserveBody(self.rfile)

                def _reply(self, status, *args):
                    events.append(("reply", status))
                    return super()._reply(status, *args)

            return ObservedHandler

        with patch(__name__ + "._pairing_handler", observed_handler), self._fixture() as origin:
            invite = self.owner.new_invitation(confirmed=True).secret
            body = json.dumps({"invite": invite}).encode("ascii")
            with patch(__name__ + "._unique") as parse:
                self.assertEqual(self.fetch(origin, "/fixture/pair/claim", raw=body,
                                            cookie="from_unrelated_flow=1"), (_DENIED, None))
                parse.assert_not_called()
            self.assertEqual(events, [("read", len(body)), ("reply", HTTPStatus.FORBIDDEN)])
            self.assertIsNone(self.owner.snapshot().comparison)
            self.assertEqual(self.sessions.devices(), ())
            self._claim(origin, invite)

    def test_expired_claim_cannot_redeem_even_after_local_approval(self):
        with self._fixture() as origin:
            invite = self.owner.new_invitation(confirmed=True).secret
            claimed = self._claim(origin, invite)
            self.assertTrue(self.owner.approve(self.owner.snapshot().comparison, claimed["code"]))
            self.now += INVITE_TTL_S
            self.assertEqual(self.fetch(origin, "/fixture/pair/redeem", body={"claim": claimed["claim"]}),
                             (_DENIED, None))
            self.assertEqual(self.sessions.devices(), ())
            self.assertEqual(self.reads, [])


if __name__ == "__main__":
    unittest.main()

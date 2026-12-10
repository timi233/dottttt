"""Synthetic end-to-end TLS smoke on an ephemeral IPv4 loopback listener."""
from hashlib import sha256
import http.client
from itertools import count
import json
from pathlib import Path
import shutil
import socket
import ssl
import subprocess
from tempfile import TemporaryDirectory
import unittest
from urllib.parse import urlsplit

from mobile_gateway_core import MobileGrants, MobileStatusBackend
from mobile_https_smoke import loopback_https_fixture
from mobile_sessions import MobileSessionStore


OPENSSL = shutil.which("openssl")
TASK = "1" * 32
OTHER = "2" * 32
SCOPE = "fixture_https_only"
PRIVATE = "fixture section not allowed in status egress"


@unittest.skipUnless(OPENSSL, "loopback TLS smoke needs an existing OpenSSL CLI to generate fixture cert")
class LoopbackHttpsTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name)
        self.cert = path / "fixture.pem"
        self.key = path / "fixture-key.pem"
        conf = path / "fixture-conf"
        conf.write_text("[req]\ndistinguished_name=dn\n[dn]\n", encoding="ascii")
        subprocess.run((OPENSSL, "req", "-new", "-x509", "-nodes", "-newkey", "rsa:2048",
                        "-config", str(conf), "-subj", "/CN=Mobile loopback fixture",
                        "-addext", "subjectAltName=IP:127.0.0.1", "-days", "1",
                        "-out", str(self.cert), "-keyout", str(self.key)),
                       timeout=20, check=True, capture_output=True)
        self.tls = ssl.create_default_context(cafile=str(self.cert))
        serial = count(1)
        self.sessions = MobileSessionStore(path / "sessions.fixture.sqlite", SCOPE, now=lambda: 100,
                                           entropy=lambda n: sha256(str(next(serial)).encode()).digest()[:n])
        invite = self.sessions.new_invite()
        claim = self.sessions.claim_invite(invite)
        pair = self.sessions.pending_pair()
        self.assertTrue(self.sessions.approve_pair(pair.pair_id, pair.comparison_code))
        self.credential = self.sessions.redeem_claim(claim.claim_secret)
        self.resolved, self.reads = [], []

    def resolve(self, workspace, device):
        self.resolved.append((workspace, device))
        return MobileGrants(workspace, device, task_ids=frozenset({TASK}))

    def status(self, workspace, oid):
        self.reads.append((workspace, oid))
        return {"batch_id": oid, "state": "complete", "ready": 1, "expected": 1,
                "result": {"mode": "offline", "text": PRIVATE}}

    def fixture(self):
        def must_not_call(*_):
            raise AssertionError("unexpected backend callback")
        backend = MobileStatusBackend(must_not_call, must_not_call, self.status, must_not_call)
        return loopback_https_fixture(self.cert, self.key, sessions=self.sessions,
                                      resolve_grants=self.resolve, backend=backend)

    def request(self, origin, *, origin_header=None, host_header=None, target=None, cookie=True,
                method="GET", context=None):
        addr = urlsplit(origin)
        self.assertEqual(addr.hostname, "127.0.0.1")
        connection = http.client.HTTPSConnection("127.0.0.1", addr.port, context=context or self.tls, timeout=3)
        headers = {"Origin": origin if origin_header is None else origin_header,
                   "Host": addr.netloc if host_header is None else host_header}
        if cookie:
            headers["Cookie"] = "__Host-mobile_fixture=" + self.credential.session_secret
        try:
            connection.connect()
            negotiated = connection.sock.version()
            connection.request(method, target or f"/api/tasks/{TASK}", headers=headers)
            response = connection.getresponse()
            return response.status, response.read(), response.getheader("Cache-Control"), negotiated
        finally:
            connection.close()

    def test_verified_tls_status_and_immediate_device_revocation(self):
        with self.fixture() as origin:
            status, response, cache, negotiated = self.request(origin)
            self.assertEqual(status, 200)
            self.assertEqual(cache, "no-store")
            self.assertIn(negotiated, {"TLSv1.2", "TLSv1.3"})
            self.assertEqual(json.loads(response),
                             {"batch_id": TASK, "state": "complete", "ready": 1, "expected": 1,
                              "result": {"mode": "offline"}})
            self.assertNotIn(PRIVATE.encode(), response)
            self.assertNotIn(self.credential.session_secret.encode(), response)
            self.assertTrue(self.sessions.revoke(self.credential.device_id))
            status, response, _, _ = self.request(origin)
            self.assertEqual((status, json.loads(response)), (403, {"status": "denied"}))
        with socket.socket() as s:
            s.settimeout(1)
            self.assertNotEqual(s.connect_ex(("127.0.0.1", urlsplit(origin).port)), 0)
        self.assertEqual(self.resolved, [(SCOPE, self.credential.device_id)])
        self.assertEqual(self.reads, [(SCOPE, TASK)])

    def test_origin_host_missing_cookie_and_untrusted_cert_deny_without_read(self):
        with self.fixture() as origin:
            self.assertEqual(self.request(origin, origin_header=origin.replace("https", "http"))[0], 403)
            self.assertEqual(self.request(origin, host_header="localhost")[0], 403)
            self.assertEqual(self.request(origin, cookie=False)[0], 403)
            self.assertEqual(self.request(origin, target="//api/tasks/" + TASK)[0], 403)
            self.assertEqual(self.request(origin, method="POST")[0], 405)
            with self.assertRaises(ssl.SSLCertVerificationError):
                self.request(origin, context=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT))
            # Valid paired session cannot see a separately scoped task.
            self.assertEqual(self.request(origin, target=f"/api/tasks/{OTHER}")[0], 403)
        self.assertEqual(self.resolved, [(SCOPE, self.credential.device_id)])
        self.assertFalse(self.reads)


if __name__ == "__main__":
    unittest.main()

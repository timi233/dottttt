"""Exact enrolled history wire adversarial checks on disposable private TLS.

Everything on loopback inside the existing isolated namespace; certificates,
app rows and proof values are synthetic.  No external service, model, phone,
coordinator or production data is used.
"""
from contextlib import closing, contextmanager
from hashlib import sha256
import json
from shutil import which
import sqlite3
import ssl
from subprocess import run
import sys
from unittest import TestCase, skipUnless
from unittest.mock import patch
from uuid import uuid4

from mobile_enrolled_phone_request import PhoneRequestPhase as Phase
from mobile_enrolled_pairing_listener import _PairingRelease
import test_enrolled_history_boundary as fixture

BOOT = "/api/mobile/enrolled/history/bootstrap"
READ = "/api/mobile/enrolled/history/read"
BOOT_H = "x-dot-enrolled-history-bootstrap"
READ_H = "x-dot-enrolled-history-proof"
OLD = "旧合成原文，应只出现在独立加密授权阅览中"
OTHER = "另一会话独立合成原文"
WRONG_COOKIE = "x" * 43


@skipUnless(sys.platform == "linux" and ssl.HAS_TLSv1_3 and which("openssl"),
            "sealed Linux TLS evidence")
class EnrolledHistoryWireAdversarial(TestCase):
    @classmethod
    def setUpClass(cls):
        fixture.EnrolledHistoryBoundary.setUpClass.__func__(cls)
        # An actual clientAuth leaf under a different, valid CA. Do not
        # substitute a merely malformed cert or server-only certificate.
        def command(*args):
            run(["openssl", *args], cwd=cls.assets, check=True, capture_output=True, timeout=8)
        ext = cls.assets / "history-distinct-client.ext"
        ext.write_text("basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\nextendedKeyUsage=clientAuth\n",
                       encoding="ascii")
        command("req", "-new", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes",
                "-subj", "/CN=Another synthetic client issuer", "-keyout", "history-distinct-client.key",
                "-out", "history-distinct-client.csr")
        command("x509", "-req", "-in", "history-distinct-client.csr", "-CA", "desk-root.pem", "-CAkey",
                "desk-root.key", "-set_serial", "902", "-days", "1", "-extfile", ext.name,
                "-out", "history-distinct-client.pem")
        (cls.assets / "history-distinct-client.key").chmod(0o600)
        command("verify", "-purpose", "sslclient", "-CAfile", "desk-root.pem", "history-distinct-client.pem")

    setUp = fixture.EnrolledHistoryBoundary.setUp
    digest = fixture.EnrolledHistoryBoundary.digest
    server = fixture.EnrolledHistoryBoundary.server
    approve = fixture.EnrolledHistoryBoundary.approve
    native_revoke = fixture.EnrolledHistoryBoundary.native_revoke
    open_listener = fixture.EnrolledHistoryBoundary.open_listener
    client_for = fixture.EnrolledHistoryBoundary.client_for
    connection = fixture.EnrolledHistoryBoundary.connection
    wire = fixture.EnrolledHistoryBoundary.wire
    challenge = fixture.EnrolledHistoryBoundary.challenge
    approved = fixture.EnrolledHistoryBoundary.approved
    candidate = fixture.EnrolledHistoryBoundary.candidate
    active_rows = fixture.EnrolledHistoryBoundary.active_rows
    provisional = fixture.EnrolledHistoryBoundary.provisional
    assert_confirmed = fixture.EnrolledHistoryBoundary.assert_confirmed
    open_scope = fixture.EnrolledHistoryBoundary.open_scope
    boot = fixture.EnrolledHistoryBoundary.boot
    confirm = fixture.EnrolledHistoryBoundary.confirm
    select = fixture.EnrolledHistoryBoundary.select
    status = fixture.EnrolledHistoryBoundary.status

    def start(self):
        self.assertIsNone(self.open_listener(history_confirmed=1))  # strict explicit confirmation
        self.listener_handle = self.open_listener(history_confirmed=True)
        self.assertIsNotNone(self.listener_handle)
        self.addCleanup(self.listener_handle.close)

    def seed(self):
        self.assistant.begin_turn(self.selected["id"], str(uuid4()), OLD, _fixed_offline=True)
        self.assistant.begin_turn(self.other["id"], str(uuid4()), OTHER, _fixed_offline=True)
        self.assistant.save_memory("独立记忆不应传出")
        self.cookie = self.confirm()
        self.scope = self.select()

    def share(self, *, duration=120):
        preview = self.owner.history_review(self.scope)
        self.assertIsNotNone(preview)
        self.assertIn(OLD, tuple(row.text for row in preview.messages))
        grant = self.owner.grant_history(preview, confirmed=True, duration=duration)
        self.assertIsNotNone(grant)
        return grant

    def request(self, route, *, marker=None, value=None, cookie=None, client=None,
                body=b"{}", method="POST", override=None, duplicate=(), handshake_refusal=False):
        headers = {"Host": self.endpoint.authority, "Origin": self.endpoint.origin,
                   "Content-Type": "application/json", "Content-Length": str(len(body)),
                   "Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "same-origin",
                   "Sec-Fetch-Dest": "empty", "Connection": "close",
                   "Cookie": self.cookie if cookie is None else cookie}
        if marker is not None:
            headers[marker] = value
        headers.update(override or {})
        pairs = tuple((k,v) for k,v in headers.items() if v is not None) + duplicate
        wire = (f"{method} {route} HTTP/1.1\r\n" +
                "".join(f"{k}: {v}\r\n" for k,v in pairs) + "\r\n").encode("ascii")+body
        data = bytearray()
        try:
            with closing(self.connection(client or self.client, self.host)) as conn:
                self.assertEqual(conn.version(), "TLSv1.3")
                self.assertFalse(conn.session_reused)
                self.assertEqual(sha256(conn.getpeercert(binary_form=True)).hexdigest(), self.digest("primary"))
                conn.sendall(wire)
                while len(data) <= 16_384:
                    try:
                        chunk = conn.recv(2048)
                    except (ssl.SSLEOFError, ConnectionResetError):
                        break
                    if not chunk:
                        break
                    data.extend(chunk)
        except (ssl.SSLError, ConnectionResetError):
            if not handshake_refusal:
                raise
        return bytes(data)

    def boot_history(self, **kwargs):
        return self.request(BOOT, marker=BOOT_H, value="v1", **kwargs)

    def read_history(self, proof, **kwargs):
        return self.request(READ, marker=READ_H, value=proof, **kwargs)

    def decode(self, wire):
        head, sep, body = wire.partition(b"\r\n\r\n")
        self.assertTrue(sep)
        self.assertTrue(head.startswith(b"HTTP/1.1 200 OK\r\n"))
        self.assertIn(b"\r\nCache-Control: no-store\r\n", head + b"\r\n")
        self.assertNotIn(b"Set-Cookie", head)
        length = next(line for line in head.splitlines() if line.startswith(b"Content-Length:"))
        self.assertEqual(int(length.split(b":",1)[1]), len(body))
        return json.loads(body)

    def proof(self):
        value = self.decode(self.boot_history())
        self.assertEqual(set(value), {"thread_id","history_scope","history_proof","expires_at"})
        self.assertRegex(value["history_scope"], r"^[0-9a-f]{64}$")
        self.assertRegex(value["history_proof"], r"^[0-9a-f]{64}$")
        self.assertEqual(value["thread_id"], self.selected["id"])
        return value

    def verify_positive(self, proof):
        result = self.decode(self.read_history(proof["history_proof"]))
        self.assertEqual(set(result), {"thread_id","history_scope","expires_at","messages"})
        self.assertEqual(result["history_scope"], proof["history_scope"])
        self.assertEqual(result["expires_at"], proof["expires_at"])
        self.assertEqual(result["thread_id"], proof["thread_id"])
        self.assertIn({"role":"user","text":OLD}, result["messages"])
        self.assertNotIn({"role":"user","text":OTHER}, result["messages"])

    def no_business_writes(self):
        with closing(sqlite3.connect(self.app_path)) as db:
            return tuple(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                         for table in ("assistant_messages", "assistant_turn_operations",
                                       "assistant_mobile_turn_origins", "assistant_memory",
                                       "assistant_reminders", "workbench_tasks"))

    def test_auth_cookie_and_exact_client_certificate_are_independent_of_consent(self):
        self.cookie = "unavailable=" + WRONG_COOKIE
        self.assertEqual(self.boot_history(), b"")
        self.seed()
        self.status(self.cookie, self.scope)
        self.assertEqual(self.boot_history(), b"")
        self.assertEqual(self.read_history("a"*64), b"")
        self.share()
        initial = self.no_business_writes()
        proof = self.proof()
        for client in (self.probe, self.client_for("history-distinct-client")):
            for route in (BOOT, READ):
                with self.subTest(route=route, same_issuer=client is self.probe):
                    response = self.request(route, marker=BOOT_H if route == BOOT else READ_H,
                          value="v1" if route == BOOT else proof["history_proof"], client=client,
                          handshake_refusal=client is not self.probe)
                    self.assertEqual(response, b"")
        cookie_name = self.cookie.split("=",1)[0]
        for cookie in (cookie_name+"="+WRONG_COOKIE, "", "other="+self.cookie.split("=",1)[1]):
            self.assertEqual(self.boot_history(cookie=cookie), b"")
            self.assertEqual(self.read_history(proof["history_proof"], cookie=cookie), b"")
        self.assertEqual(self.read_history(proof["history_scope"]), b"")
        self.assertEqual(self.read_history(proof["history_proof"].upper()), b"")
        self.verify_positive(proof)
        self.assertEqual(self.no_business_writes(), initial)

    def test_proof_cannot_escape_fixed_history_action_envelope(self):
        self.seed()
        self.share()
        proof = self.proof()
        initial = self.no_business_writes()
        for extras in (
            {"override":{"Origin":"null"}},
            {"override":{"Host":"other.invalid"}},
            {"override":{"Sec-Fetch-Site":"same-site"}},
            {"override":{"Sec-Fetch-Mode":"cors"}},
            {"override":{"Sec-Fetch-Dest":"document"}},
            {"override":{"Sec-Fetch-Dest":None}},
            {"duplicate":(("Origin", self.endpoint.origin),)},
            {"duplicate":(("Cookie", self.cookie),)},
            {"duplicate":(("X-Dot-Enrolled-History-Proof", proof["history_proof"]),)},
            {"override":{"X-Dot-Mobile-Enrolled-Text":"v1"}},
            {"override":{"X-Forwarded-Host":self.endpoint.authority}},
            {"method":"GET"},
            {"method":"OPTIONS"},
            {"body":b'{"limit":6}'},
            {"body":json.dumps({"thread_id":self.other["id"]}).encode("ascii")},
            {"body":b"{ }"},
        ):
            with self.subTest(fields=tuple(extras)):
                self.assertEqual(self.read_history(proof["history_proof"], **extras), b"")
        for route in (READ+"?", READ+"/", "/api/mobile/history/read",
                      "/api/mobile/enrolled/chat/reply", "/api/mobile/enrolled/chat/send",
                      "/api/assistant/threads/"+self.selected["id"]+"/history"):
            self.assertEqual(self.request(route, marker=READ_H, value=proof["history_proof"]), b"")
        self.assertEqual(self.request(READ, marker=BOOT_H, value="v1"), b"")
        self.assertEqual(self.request(BOOT, marker=READ_H, value=proof["history_proof"]), b"")
        self.status(self.cookie,self.scope)
        self.verify_positive(proof)
        self.assertEqual(self.no_business_writes(), initial)

    def test_revoke_regrant_and_thread_aba_cannot_restore_old_wire_proof(self):
        self.seed()
        grant = self.share()
        old = self.proof()
        self.assertTrue(self.owner.revoke_history(grant, confirmed=True))
        self.assertEqual(self.read_history(old["history_proof"]), b"")
        self.assertEqual(self.boot_history(), b"")
        renewed_grant = self.share()
        renewed = self.proof()
        self.assertNotEqual(old["history_proof"], renewed["history_proof"])
        self.assertNotEqual(old["history_scope"], renewed["history_scope"])
        self.assertEqual(self.read_history(old["history_proof"]), b"")
        self.verify_positive(renewed)
        self.select(self.other["id"])
        self.scope = self.select(self.selected["id"])
        self.assertEqual(self.boot_history(), b"")
        self.assertFalse(self.owner.history_current(renewed_grant))
        self.share()
        latest = self.proof()
        self.assertNotEqual(renewed["history_proof"], latest["history_proof"])
        self.assertEqual(self.read_history(renewed["history_proof"]), b"")
        self.verify_positive(latest)

    @contextmanager
    def between_takes(self, inject):
        original = self.pairer._take
        mutation = []
        finalization = []
        @contextmanager
        def observed(connection, proof, phase):
            is_read = proof.action.value == READ
            if is_read and phase is Phase.FINALIZATION:
                # The first authorization transaction really exited before
                # an independent writer changes one of the joined records.
                self.assertEqual(mutation, [True])
                finalization.append(inject())
            with original(connection, proof, phase) as result:
                yield result
            if is_read and phase is Phase.MUTATION:
                mutation.append(True)
        with patch.object(self.pairer, "_take", observed):
            yield
        self.assertEqual(mutation, [True])
        self.assertEqual(finalization, [True])

    def test_original_text_edit_between_takes_prevents_any_tls_output(self):
        self.seed()
        self.share()
        proof = self.proof()
        def replace_original():
            with closing(sqlite3.connect(self.app_path, isolation_level=None)) as writer:
                return writer.execute("UPDATE assistant_messages SET text=? WHERE thread_id=? AND text=?",
                               ("已变更原文", self.selected["id"], OLD)).rowcount == 1
        with self.between_takes(replace_original):
            self.assertEqual(self.read_history(proof["history_proof"]), b"")
        self.assertEqual(self.read_history(proof["history_proof"]), b"")

    def test_handset_certificate_revocation_between_takes_prevents_any_tls_output(self):
        self.seed()
        self.share()
        proof = self.proof()
        with self.between_takes(lambda: self.native_revoke("phone")):
            self.assertEqual(self.read_history(proof["history_proof"]), b"")
        self.assertEqual(self.boot_history(), b"")

    def test_expiry_at_actual_release_boundary_prevents_tls_output(self):
        self.seed()
        grant = self.share(duration=3)
        proof = self.proof()
        before = self.wall[0]
        self.wall[0] = grant.expires - 1
        self.verify_positive(proof)
        observed = []
        original = _PairingRelease.write_once
        def expire(release, packet, witness, **kwargs):
            if release.target == READ:
                self.wall[0] = grant.expires
                observed.append(True)
            return original(release, packet, witness, **kwargs)
        with patch.object(_PairingRelease, "write_once", expire):
            self.assertEqual(self.read_history(proof["history_proof"]), b"")
        self.assertEqual(observed,[True])
        self.wall[0] = before
        self.assertEqual(self.read_history(proof["history_proof"]), b"")

    def test_actual_final_release_fences_all_joined_sources_against_independent_writer(self):
        self.seed()
        self.share()
        proof = self.proof()
        locks = []
        original = _PairingRelease.write_once
        def verify(release, packet, witness, **kwargs):
            if release.target == READ:
                for path in (self.app_path, *(source.path for source in self.pairer._sources)):
                    with closing(sqlite3.connect(path, timeout=0, isolation_level=None)) as writer:
                        try:
                            writer.execute("BEGIN IMMEDIATE")
                        except sqlite3.OperationalError as exc:
                            self.assertEqual(exc.sqlite_errorcode, sqlite3.SQLITE_BUSY)
                            locks.append(True)
                        else:
                            writer.rollback()
                            self.fail("final TLS release lacked an independent source write fence")
            return original(release, packet, witness, **kwargs)
        with patch.object(_PairingRelease, "write_once", verify):
            self.verify_positive(proof)
        self.assertEqual(locks,[True]*4)


if __name__ == "__main__":
    from unittest import main
    main()

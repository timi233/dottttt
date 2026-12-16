"""Independent pairing controls: real MemoryBIO and actual SQLite reader lock.

No listener, device, real certificate, product startup or account is used.
The final pairing TLS sender is intentionally not part of this source seam.
"""
from contextlib import closing, contextmanager
from pathlib import Path
import sqlite3
import ssl
import subprocess
from time import monotonic
import unittest
from unittest.mock import patch

from evidence.mobile.outbound_tls_preflight import _negotiate
from evidence.mobile.test_outbound_transport_acceptance import _HOST
from mobile_enrolled_phone_request import PhoneRequestAction as Action, PhoneRequestPhase as Phase
from mobile_readonly_protocol import REDEEM_ROUTE
import test_mobile_enrolled_pairing as fixture


class PairingCommitAudit(fixture.EnrolledPairing):
    def test_selected_leaf_only_across_two_distinct_handshakes_same_issuer(self):
        # Same synthetic CA and same key/subject, but a fresh leaf not
        # selected by the native enrollment. It handshakes successfully.
        root = Path(self.root)
        leaf = root / "alternate.pem"
        (root / "leaf.ext").write_text(
            "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\n"
            "extendedKeyUsage=clientAuth\n", encoding="ascii",
        )
        for args in (
            ("req", "-new", "-key", str(self.assets / "desktop.key"),
             "-subj", "/CN=desktop", "-out", "alternate.csr"),
            ("x509", "-req", "-in", "alternate.csr", "-CA", str(self.assets / "client.pem"),
             "-CAkey", str(self.assets / "client.key"), "-set_serial", "602", "-days", "1",
             "-extfile", "leaf.ext", "-out", leaf.name),
        ):
            subprocess.run(["openssl", *args], cwd=root, check=True, timeout=8,
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        alt = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        alt.load_verify_locations(self.assets / "server.pem")
        alt.load_cert_chain(leaf, self.assets / "desktop.key")
        _, alternate = _negotiate(alt, self.phone_context, _HOST)
        first = self.conn()
        claim = self.request(connection=first)
        self.approve(claim)
        for wire in (first, alternate, self.conn(self.context("client"))):
            reply = self.wire(REDEEM_ROUTE, claim["claim"], connection=wire)
            self.assertEqual(403, reply.status)
            self.assertNotIn("Set-Cookie", dict(reply.headers))
            self.assert_unbound()
        # A rejected handoff from another context or leaf may not mutate or
        # silently replace original approved enrollment.
        fresh = self.conn()
        self.assertIsNot(first, fresh)
        paired = self.wire(REDEEM_ROUTE, claim["claim"], connection=fresh)
        self.assertEqual(200, paired.status)
        self.assertIsNotNone(self.pairer.selected_phone())
        self.assertEqual(403, self.wire(REDEEM_ROUTE, claim["claim"]).status)
        joined = self.pairer.open_joined(confirmed=True)
        self.assertIsNotNone(joined)
        cookie = dict(paired.headers)["Set-Cookie"].split(";", 1)[0].split("=", 1)[1]
        # The copied, even currently valid enrolled cookie plus naked
        # principal cannot authorize chat on an unproven connection.
        with joined.guard(self.phone_verifier._handle, session_secret=cookie) as truth:
            self.assertIs(truth, False)
        gate = self.pairer._gate
        self.assertIsNone(gate.capture_request(self.conn(self.context("client")),
                                               action=Action.BOOTSTRAP, deadline=monotonic()+2))
        good = self.conn()
        current = gate.capture_request(good, action=Action.BOOTSTRAP, deadline=monotonic()+2)
        self.assertIsNotNone(current)
        with gate.take_request(current, connection=good, action=Action.BOOTSTRAP,
                               phase=Phase.MUTATION, principal=current.principal,
                               durable_guard=lambda stamp: joined.guard(stamp, session_secret=cookie)) as live:
            self.assertIs(live, current.principal)

    def test_real_commit_busy_has_staged_rows_but_no_observable_session_or_cookie(self):
        claim = self.request()
        self.approve(claim)
        seen = []
        real_active = self.pairer._active
        original_take = self.pairer._take
        sql = "SELECT count(*) FROM main.mobile_device"
        binding = "SELECT count(*) FROM main.mobile_enrolled_binding WHERE device_id IS NOT NULL"

        with closing(sqlite3.connect(self.sessions._path, isolation_level=None, timeout=0)) as other:
            self.assertEqual("delete", other.execute("PRAGMA journal_mode").fetchone()[0])
            @contextmanager
            def reserve_reader_at_final(connection, proof, phase):
                if phase is Phase.FINALIZATION:
                    other.execute("BEGIN")
                    self.assertEqual((0,), other.execute(sql).fetchone())
                with original_take(connection, proof, phase) as current:
                    yield current

            def observe_before_commit(db):
                if db.execute(sql).fetchone() == (1,):
                    # A real rollback-journal reader already holds a shared
                    # lock. See the exact two staged writes internally, but no
                    # other connection may see a prematurely active pairing.
                    seen.append((db.execute(binding).fetchone(), other.execute(sql).fetchone(),
                                 other.execute(binding).fetchone()))
                return real_active(db)

            with patch.object(self.pairer, "_take", reserve_reader_at_final), \
                 patch.object(self.pairer, "_active", side_effect=observe_before_commit):
                result = self.wire(REDEEM_ROUTE, claim["claim"], connection=self.conn())
            self.assertEqual(403, result.status)
            self.assertNotIn("Set-Cookie", dict(result.headers))
            self.assertEqual([((1,), (0,), (0,))], seen)
            other.rollback()

        self.assert_unbound()
        self.assertEqual(403, self.wire(REDEEM_ROUTE, claim["claim"]).status)
        self.assert_unbound()


def load_tests(loader, _, __):
    return unittest.TestSuite(PairingCommitAudit(name) for name in loader.getTestCaseNames(PairingCommitAudit)
                              if name.startswith(("test_selected_leaf_", "test_real_commit_busy_")))

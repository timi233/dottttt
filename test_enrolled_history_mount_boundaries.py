"""Direct history opt-in versus existing enrolled relay/split factories.

Two TLS endpoints and all credentials/data are disposable and synthetic.
No handset, outbound task/model, public listener, or relay invocation.
"""
from contextlib import ExitStack, closing
from hashlib import sha256
from pathlib import Path
import shutil
import socket
import sqlite3
import ssl
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from assistant_store import AssistantStore, OFFLINE
from evidence.mobile import run_enrolled_pairing_provisional_wire as pairing_fixture
from mobile_enrolled_conversation_scope import open_enrolled_conversation_owner, open_split_enrolled_conversation_owner
from mobile_enrolled_pairing import CONFIRM_ROUTE
from mobile_enrolled_pairing_listener import open_enrolled_pairing_listener
from mobile_enrolled_relay_text import open_enrolled_mailbox_text_channel
from mobile_outbound_owner import DesktopOutboundPeer
from mobile_readonly_protocol import REDEEM_ROUTE
from server import Workbench
from test_mobile_enrolled_mailbox import JoinedPairFixture
import test_mobile_enrolled_mailbox as relay_fixture


@unittest.skipUnless(sys.platform == "linux" and ssl.HAS_TLSv1_3 and shutil.which("openssl"),
                     "dedicated private Linux TLS fixture required")
class EnrolledHistoryMountBoundaries(unittest.TestCase):
    setUpClass = classmethod(relay_fixture.EnrolledMailbox.setUpClass.__func__)

    def setUp(self):
        stack = self.enterContext(ExitStack())
        self.root = Path(stack.enter_context(TemporaryDirectory())).resolve()
        # Fixture plumbing only: request the genuine direct listener opt-in at
        # its existing construction point, not a mocked proof or grant.
        with patch.object(pairing_fixture, "open_enrolled_pairing_listener",
            lambda **kw: open_enrolled_pairing_listener(**kw, history_confirmed=True)):
            self.phone = JoinedPairFixture(stack, self.assets, self.root, "success")
        provisional = pairing_fixture.decode_complete(self.phone.post(REDEEM_ROUTE, self.phone.prepare()))
        self.cookie = provisional[2][b"set-cookie"].split(b";", 1)[0].decode("ascii")
        confirmed = pairing_fixture.decode_complete(self.phone.post(
            CONFIRM_ROUTE, {"attempt": self.phone.attempt}, cookie=self.cookie))
        self.assertEqual(confirmed[1], {"state": "paired", "attempt": self.phone.attempt})
        self.path = self.root / "app.sqlite"
        self.app = stack.enter_context(closing(AssistantStore(self.path)))
        self.thread = self.app.new_thread("直接阅览的独立测试会话")["id"]
        self.path.chmod(0o600)
        self.wb = stack.enter_context(closing(Workbench(self.path)))

    def owner(self):
        owner = self.enterContext(open_enrolled_conversation_owner(enabled=True, confirmed=True,
            listener=self.phone.handle, assistant=self.app, workbench=self.wb))
        scope = owner.grant(owner.review(owner.phone(), self.thread), confirmed=True)
        self.assertIsNotNone(scope)
        return owner, scope

    def request(self, action, name, value):
        body = b"{}"
        head = (f"POST {action} HTTP/1.1\r\nHost: {pairing_fixture.HANDSET_HOST}:{self.phone.port}\r\n"
                f"Origin: {self.phone.origin}\r\nSec-Fetch-Mode: same-origin\r\n"
                "Sec-Fetch-Site: same-origin\r\nSec-Fetch-Dest: empty\r\n"
                "Content-Type: application/json\r\nContent-Length: 2\r\n"
                f"Cookie: {self.cookie}\r\n{name}: {value}\r\nConnection: close\r\n\r\n")
        got = bytearray()
        with socket.create_connection(("127.0.0.1", self.phone.port), timeout=3) as raw:
            with self.phone.right.wrap_socket(raw, server_hostname=pairing_fixture.HANDSET_HOST) as tls:
                self.assertEqual(tls.version(), "TLSv1.3")
                self.assertFalse(tls.session_reused)
                tls.sendall(head.encode("ascii") + body)
                while len(got) < 16 * 1024:
                    try:
                        part = tls.recv(2048)
                    except (ssl.SSLEOFError, ConnectionResetError):
                        break
                    if not part:
                        break
                    got.extend(part)
        return bytes(got)

    def test_exact_direct_option_refuses_split_and_relay_before_mount(self):
        before = sha256(self.phone.path.read_bytes()).digest()
        self.assertIsNone(open_split_enrolled_conversation_owner(enabled=True, confirmed=True,
            listener=self.phone.handle, workspace_db=self.path, confirmed_thread_id=self.thread))
        self.assertEqual(sha256(self.phone.path.read_bytes()).digest(), before)
        self.assertIsNone(self.phone.pairing._scope_owner)
        owner, scope = self.owner()
        peer = DesktopOutboundPeer(self.phone.pairing._desktop_pin.deployment,
                                   self.phone.pairing._desktop_pin.desktop,
                                   scope.phone.device_id, uuid4().hex)
        before = sha256(self.phone.path.read_bytes()).digest()
        self.assertIsNone(open_enrolled_mailbox_text_channel(enabled=True, confirmed=True,
            owner=owner, coordinator=self.phone.coordinator, peer=peer, scope=scope))
        self.assertEqual(sha256(self.phone.path.read_bytes()).digest(), before)
        self.assertIsNone(self.phone.pairing._text_channel)
        self.assertIsNone(self.phone.coordinator._enrolled_relay)
        with closing(sqlite3.connect(self.phone.path)) as db:
            for table in ("mobile_enrolled_text_permission", "mobile_enrolled_relay_offer"):
                self.assertIsNone(db.execute("SELECT name FROM sqlite_master WHERE name=?", (table,)).fetchone())

    def test_exact_utf8_largest_recent_ordinary_rows_over_old_wire_cap(self):
        rows = []
        for text in ("😀" * 512, "🐸" * 512, "𠀀" * 512):
            self.app.begin_turn(self.thread, str(uuid4()), text, _fixed_offline=True)
            rows.extend(({"role":"user","text":text}, {"role":"assistant","text":OFFLINE}))
        owner, scope = self.owner()
        shown = owner.history_review(scope)
        self.assertEqual(tuple((r.role,r.text) for r in shown.messages),
                         tuple((r["role"],r["text"]) for r in rows))
        grant = owner.grant_history(shown, confirmed=True)
        self.assertIsNotNone(grant)
        boot = self.request("/api/mobile/enrolled/history/bootstrap", "X-Dot-Enrolled-History-Bootstrap", "v1")
        status, data, _ = pairing_fixture.decode_complete(boot)
        self.assertEqual(status, 200)
        self.assertEqual(set(data), {"thread_id", "expires_at", "history_scope", "history_proof"})
        self.assertEqual(data["thread_id"], self.thread)
        raw = self.request("/api/mobile/enrolled/history/read", "X-Dot-Enrolled-History-Proof", data["history_proof"])
        self.assertGreater(len(raw), 6000)
        self.assertLessEqual(len(raw), 16 * 1024)
        status, payload, headers = pairing_fixture.decode_complete(raw)
        self.assertEqual(status, 200)
        self.assertEqual(payload, {"thread_id": self.thread, "expires_at":grant.expires,
                                   "history_scope":data["history_scope"], "messages":rows})
        self.assertEqual(headers[b"cache-control"], b"no-store")
        self.assertTrue(owner.revoke_history(grant, confirmed=True))
        self.assertEqual(self.request("/api/mobile/enrolled/history/read", "X-Dot-Enrolled-History-Proof",
                                      data["history_proof"]), b"")

if __name__ == "__main__":
    unittest.main()

"""Bound status reader + persisted device grants over a disposable HTTPS fixture."""
from contextlib import ExitStack, closing
from hashlib import sha256
from http.client import HTTPSConnection
from itertools import count
import json
from pathlib import Path
from shutil import which
import ssl
from subprocess import run
from tempfile import TemporaryDirectory
import time
import unittest
from urllib.parse import urlsplit

from assistant_store import AssistantStore
from mobile_backend_local import bind_local_status_backend
from mobile_grants import MobileGrantStore
from mobile_https_smoke import loopback_https_fixture
from mobile_sessions import MobileSessionStore
from server import Workbench


OPENSSL = which("openssl")
SCOPE = "owner_local_https_fixture"
PRIVATE = "private Chinese synthetic metadata 零号"


@unittest.skipUnless(OPENSSL, "requires existing OpenSSL CLI for an ephemeral test certificate")
class MobileLocalHttpsIntegration(unittest.TestCase):
    def test_two_real_local_scopes_survive_reopen_and_session_revoke_denies_https(self):
        with ExitStack() as stack:
            directory = Path(stack.enter_context(TemporaryDirectory()))
            cfg, cert, key = [directory / name for name in ("fixture.cnf", "fixture.pem", "fixture.key")]
            cfg.write_text("[req]\ndistinguished_name=dn\n[dn]\n", encoding="ascii")
            run((OPENSSL, "req", "-new", "-x509", "-nodes", "-newkey", "rsa:2048",
                 "-config", str(cfg), "-subj", "/CN=Mobile bound local fixture",
                 "-addext", "subjectAltName=IP:127.0.0.1", "-days", "1",
                 "-out", str(cert), "-keyout", str(key)), check=True, capture_output=True, timeout=20)
            tls = ssl.create_default_context(cafile=str(cert))

            db = directory / "owner.fixture.sqlite"
            assistant = AssistantStore(str(db))
            stack.callback(assistant.close)
            workbench = Workbench(db)
            stack.callback(workbench.close)
            backend = bind_local_status_backend(workspace_scope=SCOPE, assistant=assistant, workbench=workbench)
            serial = count(1)
            def entropy(n):
                return sha256(str(next(serial)).encode()).digest()[:n]

            def sessions():
                return MobileSessionStore(directory / "mobile.fixture.sqlite", SCOPE,
                                          now=lambda: 100, entropy=entropy)

            issuer = sessions()
            local_owner = MobileGrantStore(issuer)

            def pair_for_new_task():
                thread = assistant.new_thread(PRIVATE)["id"]
                task = workbench.new({"instruction": PRIVATE, "expected": 1})["batch_id"]
                workbench.upload(task, {"event_id": "synthetic", "filename": PRIVATE + ".txt", "data": "YQ=="})
                deadline = time.monotonic() + 8
                while time.monotonic() < deadline and workbench.status(task)["state"] != "complete":
                    time.sleep(.02)
                self.assertEqual(workbench.status(task)["state"], "complete")
                claim = issuer.claim_invite(issuer.new_invite())
                invitation = issuer.pending_pair()
                self.assertTrue(issuer.approve_pair(invitation.pair_id, invitation.comparison_code))
                device = issuer.redeem_claim(claim.claim_secret)
                self.assertTrue(local_owner.replace(device.device_id, thread_ids=frozenset({thread}),
                                                    task_ids=frozenset({task})))
                return device, thread, task

            a, b = pair_for_new_task(), pair_for_new_task()
            reader_sessions = sessions()
            confirmed_persisted = MobileGrantStore(reader_sessions)
            origin = stack.enter_context(loopback_https_fixture(
                cert, key, sessions=reader_sessions, resolve_grants=confirmed_persisted.resolve, backend=backend))
            address = urlsplit(origin)
            self.assertEqual(address.hostname, "127.0.0.1")

            def fetch(device, route):
                with closing(HTTPSConnection("127.0.0.1", address.port, context=tls, timeout=3)) as conn:
                    conn.request("GET", route, headers={"Origin": origin,
                        "Host": address.netloc, "Cookie": "__Host-mobile_fixture=" + device.session_secret})
                    reply = conn.getresponse()
                    content = json.loads(reply.read())
                    self.assertEqual(reply.getheader("Cache-Control"), "no-store")
                self.assertNotIn(PRIVATE, json.dumps(content, ensure_ascii=False))
                return reply.status, content

            for (device, thread, task), (_, _, other) in ((a, b), (b, a)):
                self.assertEqual(fetch(device, "/api/assistant"),
                                 (200, {"threads": [{"id": thread}], "alerts": [
                                     {"task_id": task, "outcome": "complete", "state": "unread"}]}))
                projected = {"batch_id": task, "state": "complete", "expected": 1, "ready": 1}
                self.assertEqual(fetch(device, "/api/tasks"), (200, {"tasks": [projected]}))
                self.assertEqual(fetch(device, f"/api/tasks/{task}"),
                                 (200, {**projected, "files": [{"index": 0, "status": "ready"}]}))
                self.assertEqual(fetch(device, f"/api/tasks/{other}"), (403, {"status": "denied"}))

            # The same authenticated device no longer has that resource grant;
            # revocation of the session then rejects even the status list.
            self.assertTrue(local_owner.revoke(a[0].device_id))
            self.assertEqual(fetch(a[0], f"/api/tasks/{a[2]}"), (403, {"status": "denied"}))
            self.assertEqual(fetch(a[0], "/api/tasks"), (200, {"tasks": []}))
            self.assertTrue(issuer.revoke(a[0].device_id))
            self.assertEqual(fetch(a[0], "/api/tasks"), (403, {"status": "denied"}))
            self.assertEqual(fetch(b[0], f"/api/tasks/{b[2]}")[0], 200)


if __name__ == "__main__":
    unittest.main()

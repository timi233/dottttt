"""A finite owner-reviewed handoff across real desktop HTTP and phone TLS.

Synthetic chats, temporary SQLite and literal loopback only. No browser, phone,
external provider, network interface or installed release is exercised here.
"""
from http.client import HTTPSConnection
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import ssl
from subprocess import run
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4

from assistant_store import OFFLINE
from mobile_first_party_send_bootstrap import BOOTSTRAP_HEADER, BOOTSTRAP_ROUTE
from mobile_readonly_protocol import CLAIM_ROUTE, REDEEM_ROUTE
from server import DesktopMobileLoopback
from test_mobile_local_provider_composed import _synthetic_provider
from test_mobile_pairing_transport_rehearsal import _certificate, _OPENSSL
from test_proposal_http import request
from test_task_alerts import running_httpd


HISTORY_BOOT = "/api/mobile/history/bootstrap"
HISTORY_READ = "/api/mobile/history/read"
BOOT_HEADER = "x-dot-mobile-history-bootstrap"
PROOF_HEADER = "x-dot-mobile-history-proof"
THREADS = "/api/assistant/threads"
DENIED = (403, {"status": "denied"})
EARLY = "已经移出本次范围的旧记录"
LATER = "桌面新写：用南门替换北门。"
GENERATED = "这条合成模型答复，不属于已核对的离线回执。"
OTHER = "同名的另一个会话只在电脑出现。"


@unittest.skipUnless(_OPENSSL, "needs installed OpenSSL for disposable loopback TLS")
class PhoneHistoryTwoClientAcceptance(unittest.TestCase):
    def private_directory(self, fixture, path):
        """Apply the existing native disposable NTFS fixture policy, not a bypass."""
        self.assertTrue(path.is_relative_to(fixture) and path != fixture)
        self.assertFalse(path.exists())
        path.mkdir(mode=0o700)
        if os.name == "nt":
            from mobile_windows_private_acl import _Native, verify_private_mobile_directory
            account = "*" + _Native().user_sid()
            tool = Path(os.environ["SystemRoot"]) / "System32" / "icacls.exe"
            for args in (("/setowner", account), ("/grant:r", account + ":(OI)(CI)F"),
                         ("/inheritance:r",)):
                result = run([str(tool), str(path), *args], capture_output=True, timeout=10)
                self.assertEqual(result.returncode, 0, "disposable history fixture ACL setup failed")
            self.assertTrue(verify_private_mobile_directory(path))

    def desktop(self, service, path, data=None):
        status, receipt = request(service.server_port, path, data)
        self.assertEqual(status, 200)
        return receipt

    def add_turn(self, service, thread, text):
        result = self.desktop(service, f"{THREADS}/{thread}/turns", {"id": str(uuid4()), "text": text})
        self.assertEqual(result["turn"]["state"], "complete")

    def post(self, route, body, *, headers=None, cookie=None):
        fields = {"Origin": self.host.origin, "Content-Type": "application/json",
                  "Sec-Fetch-Mode": "same-origin", "Sec-Fetch-Site": "same-origin",
                  "Sec-Fetch-Dest": "empty"}
        if cookie:
            fields["Cookie"] = cookie
        fields.update(headers or {})
        port = int(self.host.origin.rsplit(":", 1)[1])
        with closing(HTTPSConnection("127.0.0.1", port, context=self.trust, timeout=5)) as client:
            client.request("POST", route, body=json.dumps(body), headers=fields)
            response = client.getresponse()
            self.assertEqual(response.getheader("Cache-Control"), "no-store")
            return response.status, json.loads(response.read()), response.getheader("Set-Cookie")

    def pair_read_only(self):
        invitation = self.host.pairing.new_invitation(confirmed=True)
        status, claim, _ = self.post(CLAIM_ROUTE, {"invite": invitation.secret})
        self.assertEqual(status, 200)
        self.assertTrue(self.host.pairing.approve(self.host.pairing.snapshot().comparison, claim["code"]))
        status, _, cookie = self.post(REDEEM_ROUTE, {"claim": claim["claim"]})
        self.assertEqual(status, 200)
        self.assertIn("HttpOnly", cookie)
        (phone,) = self.host.pairing.snapshot().phones
        self.assertTrue(self.host.allow_status_for_thread(phone, confirmed=True))
        return phone, cookie.split(";", 1)[0]

    def test_reviewed_snapshot_is_not_a_subscription_or_a_send_grant(self):
        folder = Path(self.enterContext(TemporaryDirectory(prefix="handoff-view-"))).resolve()
        cert, key = _certificate(folder)
        key.chmod(0o600)
        self.trust = ssl.create_default_context(cafile=str(cert))
        workspace = folder / "workspace"
        self.private_directory(folder, workspace)
        db = workspace / "app.sqlite"
        title = {"title": "路线（合成）"}
        reviewed = ("准备：北门。", "集合：九点。", "已确认日期。")
        with running_httpd(db) as service:
            chosen, other = [self.desktop(service, THREADS, title)["id"] for _ in range(2)]
            self.add_turn(service, other, OTHER)
            for text in (EARLY, *reviewed):
                self.add_turn(service, chosen, text)

        # The trusted bootstrap is called first for the workspace, then for the
        # separately derived credential directory. Prepare both actual private
        # directories in the disposable fixture before passing the verifier.
        identity = sha256(os.fsencode(os.path.normcase(str(db.resolve(strict=True))))).hexdigest()
        mobile = workspace / (".dot-mobile-" + identity[:24])
        self.private_directory(folder, mobile)

        def verify_directory(path):
            if path not in (workspace, mobile):
                return False
            if os.name == "nt":
                from mobile_windows_private_acl import verify_private_mobile_directory
                return verify_private_mobile_directory(path)
            return path.is_dir() and not path.is_symlink()

        # A local HTTP recorder, not an inference engine, makes the desktop's
        # *new* reply distinguishable from known-safe fixed offline receipts.
        with _synthetic_provider(lambda _: 200, answer=lambda _: GENERATED) as (port, captured):
            owners = []
            config = DesktopMobileLoopback(chosen, cert, key, owners.append,
                                          verify_private_directory=verify_directory,
                                          enable_history_view=True)
            with running_httpd(db, model="fixture", model_url=f"http://127.0.0.1:{port}/v1/chat/completions",
                               mobile_loopback=config) as service:
                self.host, = owners
                phone, cookie = self.pair_read_only()
                controls = self.host.history_controls

                def boot():
                    return self.post(HISTORY_BOOT, {}, headers={BOOT_HEADER: "v1"}, cookie=cookie)[:2]

                def read(proof):
                    return self.post(HISTORY_READ, {}, headers={PROOF_HEADER: proof}, cookie=cookie)[:2]

                def send_boot():
                    return self.post(BOOTSTRAP_ROUTE, {}, headers={BOOTSTRAP_HEADER: "v1"}, cookie=cookie)[:2]

                def approved(expected):
                    view = controls.snapshot(phone)
                    self.assertIsNotNone(view)
                    self.assertEqual((view.state, view.thread_id, view.device_id), ("ready", chosen, phone.device_id))
                    self.assertEqual([{"role": row.role, "text": row.text} for row in view.messages], expected)
                    self.assertTrue(controls.grant(phone, confirmed=True, _shown=view))
                    status, result = boot()
                    self.assertEqual(status, 200)
                    self.assertEqual(set(result), {"thread_id", "history_scope", "history_proof", "expires_at"})
                    self.assertEqual(result["thread_id"], chosen)
                    return result

                def displayed(grant):
                    status, result = read(grant["history_proof"])
                    self.assertEqual(status, 200)
                    self.assertEqual(set(result), {"thread_id", "history_scope", "expires_at", "messages"})
                    for key in ("thread_id", "history_scope", "expires_at"):
                        self.assertEqual(result[key], grant[key])
                    return result["messages"]

                self.assertEqual(boot(), DENIED)
                self.assertEqual(send_boot(), DENIED)
                first = [row for text in reviewed for row in (
                    {"role": "user", "text": text}, {"role": "assistant", "text": OFFLINE})]
                grant = approved(first)
                self.assertEqual(displayed(grant), first)
                self.assertEqual(send_boot(), DENIED)
                self.assertEqual(captured(), ())

                # A genuine later desktop operation changes this same durable
                # thread; the initial authorization still covers only its cut.
                self.add_turn(service, chosen, LATER)
                local = self.desktop(service, f"{THREADS}/{chosen}")["messages"]
                self.assertEqual([(x["role"], x["text"]) for x in local[-2:]],
                                 [("user", LATER), ("assistant", GENERATED)])
                self.assertEqual(displayed(grant), first)
                self.assertEqual(len(captured()), 1)

                self.assertTrue(controls.revoke(phone, confirmed=True, _shown=controls.snapshot(phone)))
                self.assertEqual(read(grant["history_proof"]), DENIED)
                self.assertEqual(boot(), DENIED)
                second = first[2:] + [{"role": "user", "text": LATER}]
                fresh = approved(second)
                self.assertNotEqual(fresh["history_scope"], grant["history_scope"])
                self.assertEqual(read(grant["history_proof"]), DENIED)
                self.assertEqual(displayed(fresh), second)
                self.assertEqual(send_boot(), DENIED)
                self.assertEqual(len(captured()), 1)

        # Reopen the actual desktop without the opt-in listener: viewing did
        # not edit history, duplicate the operation, or touch its namesake.
        with running_httpd(db) as reopened:
            self.assertEqual(self.desktop(reopened, f"{THREADS}/{chosen}")["messages"], local)
            other_rows = self.desktop(reopened, f"{THREADS}/{other}")["messages"]
            self.assertEqual([(x["role"], x["text"]) for x in other_rows],
                             [("user", OTHER), ("assistant", OFFLINE)])


if __name__ == "__main__":
    unittest.main()

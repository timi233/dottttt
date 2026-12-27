"""A local-owner revocation may cross a wall-clock second without granting access.

Use the real first-party opted-in desktop HTTP/phone TLS/SQLite fixture.
Only its session-clock source is scripted at the decision boundary. The
owner view, both transports, status scope, expiry, generation and durable
clock floor are otherwise the actual product implementation.
"""
from contextlib import closing
from hashlib import sha256
import os
from pathlib import Path
import ssl
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase, main, skipUnless
from unittest.mock import patch

from server import DesktopMobileLoopback
import test_phone_history_two_client_acceptance as wire
from test_task_alerts import running_httpd


@skipUnless(wire._OPENSSL, "needs installed OpenSSL for disposable loopback TLS")
class HistoryRevokeClockBoundary(TestCase):
    # Reuse the actual isolated transports and Windows private fixture ACL
    # admission from the two-client acceptance, not a bypass or mocked store.
    private_directory = wire.PhoneHistoryTwoClientAcceptance.private_directory
    desktop = wire.PhoneHistoryTwoClientAcceptance.desktop
    add_turn = wire.PhoneHistoryTwoClientAcceptance.add_turn
    post = wire.PhoneHistoryTwoClientAcceptance.post
    pair_read_only = wire.PhoneHistoryTwoClientAcceptance.pair_read_only

    def test_exact_live_revoke_forward_second_and_rollback_expiry_stale_generation(self):
        root = Path(self.enterContext(TemporaryDirectory(prefix="history-revoke-clock-"))).resolve()
        cert, key = wire._certificate(root)
        key.chmod(0o600)
        self.trust = ssl.create_default_context(cafile=str(cert))
        workspace = root / "workspace"
        self.private_directory(root, workspace)
        db = workspace / "app.sqlite"
        with running_httpd(db) as service:
            thread = self.desktop(service, wire.THREADS, {"title": "合成撤销时钟"})["id"]
            self.add_turn(service, thread, "这句合成原文只用于阅览撤销测试。")
        identity = sha256(os.fsencode(os.path.normcase(str(db.resolve(strict=True))))).hexdigest()
        mobile = workspace / (".dot-mobile-" + identity[:24])
        self.private_directory(root, mobile)

        def verify_directory(path):
            if path not in (workspace, mobile):
                return False
            if os.name == "nt":
                from mobile_windows_private_acl import verify_private_mobile_directory
                return verify_private_mobile_directory(path)
            return path.is_dir() and not path.is_symlink()

        owners = []
        with wire._synthetic_provider(lambda _: 200) as (port, captured):
            config = DesktopMobileLoopback(thread, cert, key, owners.append,
                                           verify_private_directory=verify_directory,
                                           enable_history_view=True)
            with running_httpd(db, model="fixture", model_url=f"http://127.0.0.1:{port}/v1/chat/completions",
                               mobile_loopback=config):
                self.host, = owners
                phone, cookie = self.pair_read_only()
                controls = self.host.history_controls
                sessions = self.host._workspace._sessions
                clock = [sessions._read_clock()]

                def floor():
                    with closing(sqlite3.connect(sessions._path)) as sql:
                        return sql.execute("SELECT last_time FROM mobile_meta WHERE one=1").fetchone()[0]

                def bootstrap():
                    return self.post(wire.HISTORY_BOOT, {}, cookie=cookie,
                                     headers={wire.BOOT_HEADER: "v1"})[:2]

                def read(proof):
                    return self.post(wire.HISTORY_READ, {}, cookie=cookie,
                                     headers={wire.PROOF_HEADER: proof})[:2]

                def action_at(action, shown, later):
                    # Script the two real owner-admission reads only, after
                    # the exact view is displayed. No sleep, retry, altered
                    # timeout, source, generation or artificial lock.
                    with patch.object(sessions, "_now", side_effect=(clock[0], later)) as sampled:
                        result = action(phone, confirmed=True, _shown=shown)
                    self.assertEqual(sampled.call_count, 2)
                    return result

                def grant():
                    shown = controls.snapshot(phone)
                    self.assertEqual(shown.state, "ready")
                    self.assertTrue(controls.grant(phone, confirmed=True, _shown=shown))
                    status, auth = bootstrap()
                    self.assertEqual(status, 200)
                    status, content = read(auth["history_proof"])
                    self.assertEqual(status, 200)
                    self.assertEqual(content["messages"][0]["text"], "这句合成原文只用于阅览撤销测试。")
                    return auth

                with patch.object(sessions, "_now", lambda: clock[0]):
                    first = grant()
                    first_view = controls.snapshot(phone)
                    self.assertEqual(first_view.state, "shared")
                    self.assertEqual(first_view.expires_at, first["expires_at"])

                    # Existing display without confirmation/after a rollback
                    # cannot retire this generation. Its proof is still live
                    # when the clock returns to the durable floor.
                    self.assertFalse(controls.revoke(phone, _shown=first_view))
                    self.assertFalse(action_at(controls.revoke, first_view, clock[0] - 1))
                    self.assertEqual(read(first["history_proof"])[0], 200)

                    # The old implementation unexpectedly returned False
                    # here, leaving the previously shared text readable.
                    self.assertLess(clock[0] + 1, first["expires_at"])
                    withdrawn = action_at(controls.revoke, first_view, clock[0] + 1)
                    committed_floor = floor()  # Before any handset read can advance the floor.
                    clock[0] += 1
                    self.assertEqual((withdrawn, read(first["history_proof"])), (True, wire.DENIED))
                    self.assertEqual(committed_floor, clock[0])
                    self.assertEqual(bootstrap(), wire.DENIED)

                    # Grant stays strictly same-second: changing this
                    # separate action would loosen consent. No proof issues.
                    ready = controls.snapshot(phone)
                    self.assertEqual(ready.state, "ready")
                    self.assertFalse(action_at(controls.grant, ready, clock[0] + 1))
                    clock[0] += 1
                    self.assertEqual(bootstrap(), wire.DENIED)
                    second = grant()
                    self.assertNotEqual(second["history_scope"], first["history_scope"])
                    self.assertEqual(read(first["history_proof"]), wire.DENIED)

                    # The first generation's native view must not revoke
                    # the newly shared generation after any clock advance.
                    self.assertFalse(controls.revoke(phone, confirmed=True, _shown=first_view))
                    self.assertEqual(read(second["history_proof"])[0], 200)

                    # A proof that expires during the decision is no longer
                    # the live reviewed grant. Do not report a confirmed
                    # current-generation revoke; no old proof can revive.
                    clock[0] = second["expires_at"] - 1
                    near_expiry = controls.snapshot(phone)
                    self.assertEqual(near_expiry.state, "shared")
                    self.assertFalse(action_at(controls.revoke, near_expiry, second["expires_at"]))
                    self.assertEqual(floor(), second["expires_at"])
                    clock[0] = second["expires_at"]
                    self.assertEqual(read(second["history_proof"]), wire.DENIED)
                    self.assertEqual(bootstrap(), wire.DENIED)
                    clock[0] -= 1  # durable floor bars rollback as well
                    self.assertEqual(read(second["history_proof"]), wire.DENIED)
                self.assertEqual(captured(), ())
        print("Exact owner revoke: forward second retired original proof; rollback, expiry, stale view, "
              "cross-second grant remained refused; no provider request", flush=True)


if __name__ == "__main__":
    main()

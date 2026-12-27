"""Independent direct-host acceptance using synthetic TLS peers and disposable SQLite.

No external listener, model or handset.  The fixture supplies the certificate,
request transport, and stores only; endpoints, actions and expectations below
are defined independently of the new implementation.
"""
from contextlib import contextmanager
from unittest import TestCase, skipUnless
from unittest.mock import patch
from uuid import uuid4

from mobile_first_party_host import open_first_party_mobile_host
from mobile_first_party_send_bootstrap import BOOTSTRAP_ROUTE, BOOTSTRAP_HEADER
from mobile_loopback_text_provider import LoopbackMobileTextProvider
from mobile_readonly_protocol import CLAIM_ROUTE, REDEEM_ROUTE
import test_mobile_first_party_history_host as transport

BOOT = "/api/mobile/history/bootstrap"
READ = "/api/mobile/history/read"
BOOT_H = "x-dot-mobile-history-bootstrap"
READ_H = "x-dot-mobile-history-proof"
ACCEPT = {"confirmed": True}
DENIED = (403, {"status": "denied"}, None)


@skipUnless(transport.OPENSSL, "OpenSSL required for private TLS fixture")
class MobileHistoryReadContract(TestCase):
    setUp = transport.NativeHistoryHostTest.setUp
    post = transport.NativeHistoryHostTest.post

    @contextmanager
    def host(self, *, thread=None, opt_in=True):
        kwargs = {"enable_history_view": True} if opt_in else {}
        with open_first_party_mobile_host(
            enabled=True, assistant=self.app, workbench=self.workbench,
            thread_id=thread or self.thread, cert_file=self.cert, key_file=self.key,
            verify_private_directory=lambda _: True,
            local_model=LoopbackMobileTextProvider("unused", 1, enabled=True),
            **kwargs
        ) as host:
            yield host

    def pair_only(self, host):
        before = set(host.pairing.snapshot().phones)
        invite = host.pairing.new_invitation(**ACCEPT)
        status, claim, _ = self.post(host, CLAIM_ROUTE, {"invite": invite.secret})
        self.assertEqual(status, 200)
        self.assertTrue(host.pairing.approve(host.pairing.snapshot().comparison, claim["code"]))
        status, _, cookie = self.post(host, REDEEM_ROUTE, {"claim": claim["claim"]})
        self.assertEqual(status, 200)
        phone, = set(host.pairing.snapshot().phones) - before
        return phone, cookie.split(";", 1)[0]

    def boot(self, host, cookie):
        return self.post(host, BOOT, {}, cookie=cookie, extra={BOOT_H: "v1"})

    def read(self, host, cookie, approval, body=None):
        return self.post(host, READ, {} if body is None else body, cookie=cookie,
                         extra={READ_H: approval["history_proof"]})

    def share(self, host, phone, cookie):
        port = host.history_controls
        shown = port.snapshot(phone)
        self.assertIsNotNone(shown)
        self.assertTrue(port.grant(phone, _shown=shown, **ACCEPT))
        status, reply, new_cookie = self.boot(host, cookie)
        self.assertEqual((status, new_cookie), (200, None))
        self.assertEqual(set(reply), {"thread_id", "history_scope", "history_proof", "expires_at"})
        for key in ("history_scope", "history_proof"):
            self.assertRegex(reply[key], r"^[0-9a-f]{64}$")
        self.assertNotEqual(reply["history_scope"], reply["history_proof"])
        self.assertEqual(reply["thread_id"], self.thread)
        return reply

    def opened(self, host, cookie, approval):
        code, reply, new_cookie = self.read(host, cookie, approval)
        self.assertEqual((code, new_cookie), (200, None))
        self.assertEqual(set(reply), {"thread_id", "history_scope", "expires_at", "messages"})
        for key in ("thread_id", "history_scope", "expires_at"):
            self.assertEqual(approval[key], reply[key])
        self.assertIsInstance(reply["messages"], list)
        self.assertLessEqual(len(reply["messages"]), 6)
        for row in reply["messages"]:
            self.assertEqual(set(row), {"role", "text"})
            self.assertIn(row["role"], ("assistant", "user"))
            self.assertIs(type(row["text"]), str)
            self.assertLessEqual(len(row["text"]), 512)
        return [(row["role"], row["text"]) for row in reply["messages"]]

    def note(self, text, thread=None):
        self.app.begin_turn(thread or self.thread, str(uuid4()), text, _fixed_offline=True)

    def test_default_mount_and_status_plus_send_never_share_text(self):
        self.note("普通对话里的合成样例")
        for mount in (False, True):
            with self.subTest(opt_in=mount), self.host(opt_in=mount) as host:
                phone, cookie = self.pair_only(host)
                self.assertEqual(self.boot(host, cookie), DENIED)
                self.assertTrue(host.allow_status_for_thread(phone, **ACCEPT))
                self.assertEqual(self.boot(host, cookie), DENIED)
                self.assertEqual(host.owner_controls.allow(phone, self.thread, **ACCEPT).state, "allowed")
                code, send, _ = self.post(host, BOOTSTRAP_ROUTE, {}, cookie=cookie, extra={BOOTSTRAP_HEADER: "v1"})
                self.assertEqual(code, 200)
                self.assertEqual(self.boot(host, cookie), DENIED)
                self.assertEqual(self.read(host, cookie, {"history_proof":send["send_csrf"]}), DENIED)
                if mount:
                    owner = host.history_controls
                    self.assertFalse(owner.grant(phone, _shown=owner.snapshot(phone)))
                    self.assertEqual(self.boot(host, cookie), DENIED)

    def test_exact_bounded_snapshot_no_side_effects_and_no_send(self):
        other = self.app.new_thread("合成共享会话")["id"]  # Same title, distinct thread.
        self.note("另一个同名会话的数据", other)
        self.app.save_memory("独立记忆库里的合成条目，不是聊天正文。")
        task = self.workbench.new({"instruction":"仅限附件区的合成文本", "expected":2})["batch_id"]
        self.workbench.link_chat_task(self.thread, {"task_id":task})
        self.workbench.upload(task, {"event_id":"hist-test", "filename":"history-marker-private.txt", "data":"YWJj"})
        for i in range(10):
            self.note(f"已确认的普通消息 {i}")
        with self.host() as host:
            phone, cookie = self.pair_only(host)
            self.assertTrue(host.allow_status_for_thread(phone, **ACCEPT))
            auth = self.share(host, phone, cookie)
            snapshot = self.opened(host, cookie, auth)
            self.assertIn(("user","已确认的普通消息 9"), snapshot)
            self.assertNotIn(("user","已确认的普通消息 0"), snapshot)
            texts = [s for _, s in snapshot]
            self.assertEqual([s for s in texts if s.startswith("已确认的普通消息")],
                             sorted(s for s in texts if s.startswith("已确认的普通消息")))
            for excluded in ("另一个同名", "独立记忆库", "仅限附件区", "history-marker-private"):
                self.assertFalse(any(excluded in s for s in texts))
            self.note("授权后才出现，不属于原文快照")
            before = (self.app.history(self.thread), self.app.history(other), self.workbench.status(task))
            self.assertEqual(self.opened(host, cookie, auth), snapshot)
            self.assertEqual(self.post(host, BOOTSTRAP_ROUTE, {}, cookie=cookie, extra={BOOTSTRAP_HEADER:"v1"}), DENIED)
            self.assertEqual(self.read(host, cookie, auth, {"thread_id":other}), DENIED)
            self.assertEqual(self.read(host, cookie, auth, {"limit":20}), DENIED)
            self.assertEqual((self.app.history(self.thread), self.app.history(other), self.workbench.status(task)), before)

    def test_read_revoke_and_other_device_do_not_cross_generations(self):
        self.note("两部合成手机共用同一个桌面线程")
        with self.host() as host:
            first, first_cookie = self.pair_only(host)
            second, second_cookie = self.pair_only(host)
            for phone in (first, second):
                self.assertTrue(host.allow_status_for_thread(phone, **ACCEPT))
            first_grant = self.share(host, first, first_cookie)
            self.assertEqual(self.boot(host, second_cookie), DENIED)
            self.assertEqual(self.read(host, second_cookie, first_grant), DENIED)
            second_grant = self.share(host, second, second_cookie)
            self.assertNotEqual(first_grant["history_scope"], second_grant["history_scope"])
            port = host.history_controls
            self.assertTrue(port.revoke(first, _shown=port.snapshot(first), **ACCEPT))
            self.assertEqual(self.boot(host, first_cookie), DENIED)
            self.assertEqual(self.read(host, first_cookie, first_grant), DENIED)
            self.assertTrue(self.opened(host, second_cookie, second_grant))
            renewed = self.share(host, first, first_cookie)
            self.assertNotEqual(renewed["history_scope"], first_grant["history_scope"])
            self.assertEqual(self.read(host, first_cookie, first_grant), DENIED)
            self.assertEqual(self.read(host, first_cookie, second_grant), DENIED)
            self.assertTrue(self.opened(host, first_cookie, renewed))

    def test_scope_switch_unpair_and_host_restart_require_new_owner_consent(self):
        self.note("可阅览样例")
        other = self.app.new_thread("合成共享会话")["id"]
        with self.host() as host:
            first, old_cookie = self.pair_only(host)
            self.assertTrue(host.allow_status_for_thread(first, **ACCEPT))
            old = self.share(host, first, old_cookie)
            self.assertTrue(host._workspace.replace_status_scope(
                first.device_id, thread_ids=frozenset({other}), **ACCEPT))
            self.assertTrue(host.allow_status_for_thread(first, **ACCEPT))
            # No read between the two scope changes: losing scope must be
            # final for the old authorization even if the phone never polled.
            self.assertEqual(self.read(host, old_cookie, old), DENIED)
            self.assertEqual(self.boot(host, old_cookie), DENIED)
            latest = self.share(host, first, old_cookie)
            self.assertTrue(host.pairing.revoke(first, **ACCEPT))
            self.assertEqual(self.read(host, old_cookie, latest), DENIED)
            replacement, cookie = self.pair_only(host)
            self.assertTrue(host.allow_status_for_thread(replacement, **ACCEPT))
            self.assertEqual(self.boot(host, cookie), DENIED)
            self.assertEqual(self.read(host, cookie, latest), DENIED)
            before_restart = self.share(host, replacement, cookie)
        with self.host() as fresh:
            self.assertEqual(self.read(fresh, cookie, before_restart), DENIED)
            peer, new_cookie = self.pair_only(fresh)
            self.assertTrue(fresh.allow_status_for_thread(peer, **ACCEPT))
            self.assertEqual(self.boot(fresh, new_cookie), DENIED)
            self.assertEqual(self.read(fresh, new_cookie, before_restart), DENIED)

    def test_expiration_boundary_cannot_be_extended_by_bootstrap(self):
        self.note("短时阅览")
        with self.host() as host:
            phone, cookie = self.pair_only(host)
            self.assertTrue(host.allow_status_for_thread(phone, **ACCEPT))
            sessions = host._workspace._sessions
            clock = [sessions._now()]
            with patch.object(sessions, "_now", lambda:clock[0]):
                grant = self.share(host, phone, cookie)
                self.assertGreater(grant["expires_at"], clock[0])
                self.assertLessEqual(grant["expires_at"], clock[0] + 120)
                clock[0] = grant["expires_at"] - 1
                pre_end = self.boot(host, cookie)
                self.assertEqual(pre_end[0], 200)
                self.assertEqual(pre_end[1]["expires_at"], grant["expires_at"])
                self.assertTrue(self.opened(host, cookie, grant))
                clock[0] += 1
                self.assertEqual(self.boot(host, cookie), DENIED)
                self.assertEqual(self.read(host, cookie, grant), DENIED)

    def test_shown_candidate_excludes_unproven_sources_and_oversized_text(self):
        # All examples are synthetic and in the chosen conversation. Being in
        # the thread alone is insufficient to make a row eligible to expose.
        self.note("长" * 513)
        op = str(uuid4())
        self.app.begin_turn(self.thread, op, "已知来源的问题")
        attempt = self.app.claim_turn(self.thread, op)["attempt_id"]
        self.app.complete_turn(self.thread, op, attempt, "模拟助手返回的记忆摘要，不能当作普通离线回执")
        self.app.append(self.thread, "assistant", "来自旧版本的未标记附件摘要")
        self.note("可核对这一句")
        with self.host() as host:
            peer, cookie = self.pair_only(host)
            self.assertTrue(host.allow_status_for_thread(peer, **ACCEPT))
            grant = self.share(host, peer, cookie)
            visible = self.opened(host, cookie, grant)
            self.assertIn(("user", "可核对这一句"), visible)
            self.assertNotIn(("assistant", "模拟助手返回的记忆摘要，不能当作普通离线回执"), visible)
            self.assertNotIn(("assistant", "来自旧版本的未标记附件摘要"), visible)
            self.assertFalse(any("长" in line for _, line in visible))

    def test_declined_or_outdated_owner_preview_cannot_change_active_grant(self):
        self.note("第一版可核对的原文")
        with self.host() as host:
            first, cookie = self.pair_only(host)
            second, other_cookie = self.pair_only(host)
            for peer in (first, second):
                self.assertTrue(host.allow_status_for_thread(peer, **ACCEPT))
            controls = host.history_controls
            shown = controls.snapshot(first)
            self.assertIsNotNone(shown)
            self.assertFalse(controls.grant(second, _shown=shown, **ACCEPT))
            self.assertEqual(self.boot(host, other_cookie), DENIED)
            self.note("确认框弹出以后才出现的第二版")
            self.assertFalse(controls.grant(first, _shown=shown, **ACCEPT))
            self.assertEqual(self.boot(host, cookie), DENIED)
            grant = self.share(host, first, cookie)
            self.assertIn(("user", "确认框弹出以后才出现的第二版"), self.opened(host, cookie, grant))


if __name__ == "__main__":
    from unittest import main
    main()

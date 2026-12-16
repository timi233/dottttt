"""Standard pair/chat pages over the actual bounded HTTPS parser and mailbox.

Use a disposable local session store and synthetic desktop exchanges. This
proves browser pairing, scope and receipt behavior only, not desktop mTLS
composition, real-device trust or any deployment.
"""
from contextlib import ExitStack, closing
from dataclasses import replace
import os
from pathlib import Path
import ssl
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic
import unittest
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright

from evidence.mobile.outbound_tls_roundtrip_fixture import require_isolation
from mobile_coordinator_mailbox import open_coordinator_mailbox
from mobile_coordinator_phone import ACK_ROUTE, open_coordinator_phone_adapter
from mobile_first_party_chat import REPLY_ROUTE, SEND_ROUTE
from mobile_first_party_host import _asset_bundle, _LIMITS, _Server
from mobile_first_party_send_bootstrap import BOOTSTRAP_ROUTE
from mobile_pairing_owner import OwnerMobilePairing
from mobile_readonly_protocol import CLAIM_ROUTE, REDEEM_ROUTE
from mobile_sessions import MobileSessionStore
from test_mobile_browser_origin_contract import _make_tls_assets


ROOT = Path(__file__).resolve().parents[2]
PAIR = "/mobile/pair/"
CHAT = "/mobile/chat/"
PROMPT = "只发送给测试电脑的文字，保留原文。"
ANSWER = "来自合成电脑的回复，没有调用模型。"


class LostRead:
    def __init__(self, chat):
        self.chat = chat
        self.drop = False

    def reply(self, **kwargs):
        response = self.chat.reply(**kwargs)
        if self.drop and kwargs["raw_target"] == REPLY_ROUTE:
            self.drop = False
            # The request and verified mailbox read occurred. Only its
            # browser receipt transmission is lost, so ACK must not occur.
            raise TimeoutError
        return response


class PhoneCoordinatorBrowser(unittest.TestCase):
    def test_owner_pair_two_explicit_turns_and_lost_reply_no_hidden_resend(self):
        require_isolation()
        chrome = Path(os.environ["CHROME"])
        self.assertTrue(chrome.is_file())
        with ExitStack() as stack:
            directory = Path(stack.enter_context(TemporaryDirectory()))
            cert, key, pin = _make_tls_assets(directory)
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(cert, key)
            active = Event()
            server = _Server(ctx, active)
            stack.callback(server.server_close)
            sessions = MobileSessionStore(directory / "phone.sqlite", "workspace")
            owner = OwnerMobilePairing(sessions, private_transport_ready=active.is_set)
            holder = {}
            resolve = lambda session: holder.get(session.device_id)
            pair, chat = open_coordinator_phone_adapter(enabled=True, endpoint=server.endpoint,
                                                         sessions=sessions, resolve=resolve)
            bridge = LostRead(chat)
            assets = dict(_asset_bundle(ROOT))
            initial = assets[CHAT]
            marker = b'data-attachment-panel="off"'
            self.assertEqual(initial.body.count(marker), 1)
            mounted = initial.body.replace(marker, marker + b' data-chat-mode="coordinator"')
            assets[CHAT] = replace(initial, body=mounted, headers=tuple(
                (name, str(len(mounted)) if name == "Content-Length" else value) for name, value in initial.headers))
            server.configure(assets, pair, bridge)
            server._limits = {**_LIMITS, ACK_ROUTE: 128}
            active.set()
            runner = Thread(target=server.serve_forever, kwargs={"poll_interval": .05}, daemon=True)
            runner.start()

            def stop():
                active.clear()
                server.refuse_and_disconnect()
                server.shutdown()
                runner.join(3)
                self.assertTrue(server.join_workers(3))
                sessions.revoke_all()

            stack.callback(stop)
            playwright = stack.enter_context(sync_playwright())
            browser = playwright.chromium.launch(executable_path=str(chrome), args=[
                "--disable-background-networking", "--disable-quic",
                f"--ignore-certificate-errors-spki-list={pin}"])
            stack.callback(browser.close)
            context = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True,
                                          service_workers="block")
            page = context.new_page()
            events = []

            def record(request):
                path = request.url.removeprefix(server.endpoint.origin)
                if request.method == "POST":
                    # Keep only synthetic conversation frames, not invitation
                    # or any authentication material, in this evidence trace.
                    events.append((path, request.post_data_json if path in {SEND_ROUTE, REPLY_ROUTE, ACK_ROUTE} else None))

            page.on("request", record)
            invite = owner.new_invitation(confirmed=True)
            origin = server.endpoint.origin
            page.goto(origin + PAIR)
            page.locator("#invite").fill(invite.secret)
            page.locator("#claim-action").tap()
            expect(page.locator("#compare-step")).to_be_visible()
            shown = owner.snapshot().comparison
            expect(page.locator("#comparison-code")).to_have_text(shown.code)
            page.locator("#redeem-action").tap()
            expect(page.locator("#pair-status")).to_contain_text("还不能完成配对")
            self.assertTrue(owner.approve(shown, shown.code))
            page.locator("#redeem-action").tap()
            expect(page).to_have_url(origin + CHAT)
            expect(page.locator("#connection-title")).to_have_text("未获得续聊权限")
            box = page.locator("[data-el=draft]")
            expect(box).to_be_disabled()
            paired, = owner.snapshot().phones
            scope = dict(deployment="fixture", desktop="desktop", device=paired.device_id, session="session",
                         workspace="workspace", thread_id=uuid4().hex, generation=uuid4().hex)
            desktop, phone = object(), object()
            clock = [monotonic()]
            mailbox = stack.enter_context(closing(open_coordinator_mailbox(
                enabled=True, scope=scope, desktop=desktop, phone=phone, expires=clock[0]+95,
                clock=lambda: clock[0], authorize=lambda *_: active.is_set())))
            holder[paired.device_id] = (scope["thread_id"], scope["generation"], mailbox, phone)
            page.locator("#connection-action").tap()
            expect(box).to_be_enabled()
            expect(page.locator("#connection-detail")).to_contain_text("该服务可以读取")
            check = page.get_by_role("button", name="查看回复")
            reply = page.locator("[data-el=reply]")
            for ordinal in (1, 2):
                message = f"{ordinal}. {PROMPT}"
                box.fill(message)
                page.get_by_role("button", name="发送", exact=True).tap()
                expect(check).to_be_visible()
                expect(page.locator("#connection-title")).to_have_text("尚未确认送达")
                expect(page.locator("[data-el=questionTitle]")).to_have_text("送达情况未确认")
                claim = mailbox.desktop_exchange(desktop, "poll", {"scope": scope})
                self.assertEqual(claim["prompt"], message)
                op = claim["operation_id"]
                selected = {"scope": scope, "operation_id": op}
                self.assertEqual(mailbox.desktop_exchange(desktop, "ready", selected)["state"], "ready")
                self.assertEqual(mailbox.desktop_exchange(desktop, "publish", {**selected, "reply": ANSWER})["state"],
                                 "accepted")
                if ordinal == 1:
                    bridge.drop = True
                    check.tap()
                    expect(page.locator("#connection-title")).to_have_text("暂未取回回复")
                    expect(reply).to_have_text("")
                    self.assertEqual(mailbox.status(phone, op), "reply")
                    self.assertNotIn(ACK_ROUTE, [route for route, _ in events])
                check.tap()
                expect(reply).to_have_text(ANSWER)
                self.assertEqual(mailbox.status(phone, op), "acknowledged")
                page.get_by_role("button", name="继续提问").tap()
                expect(box).to_have_value("")
            self.assertEqual([route for route, _ in events],
                             [CLAIM_ROUTE, REDEEM_ROUTE, REDEEM_ROUTE, BOOTSTRAP_ROUTE, BOOTSTRAP_ROUTE,
                              SEND_ROUTE, REPLY_ROUTE, REPLY_ROUTE, ACK_ROUTE, SEND_ROUTE, REPLY_ROUTE, ACK_ROUTE])
            for route, payload in events:
                if route in {REPLY_ROUTE, ACK_ROUTE}:
                    self.assertEqual(set(payload), {"thread_id", "operation_id"})
            self.assertTrue(page.evaluate("document.cookie === '' && !localStorage.length && !sessionStorage.length"))
            self.assertEqual(page.url, origin+CHAT)

            send = page.get_by_role("button", name="发送", exact=True)
            question = page.locator("[data-el=question]")
            expired_text = "   未被电脑取走的合成原文。  "
            box.fill(expired_text)
            send.tap()
            expect(check).to_be_visible()
            expect(page.locator("#connection-detail")).to_contain_text("等待电脑取走")
            before_expiry = len(events)
            clock[0] += 31
            check.focus()
            check.press("Enter")
            expect(page.locator("#connection-title")).to_have_text("未送达，等待超时")
            expect(check).to_be_hidden()
            revise = page.get_by_role("button", name="取回为草稿")
            expect(revise).to_be_visible()
            expect(revise).to_be_focused()
            self.assertGreaterEqual(revise.bounding_box()["height"], 44)
            revise.tap()
            expect(box).to_have_value(expired_text)
            expect(question).to_have_text("")
            self.assertEqual([route for route, _ in events[before_expiry:]], [REPLY_ROUTE])

            # Once a desktop took the slot, expiry is NOT proof of non-delivery.
            box.fill("可能已由电脑收到的另一条合成问题。")
            send.tap()
            expect(check).to_be_visible()
            taken = mailbox.desktop_exchange(desktop, "poll", {"scope": scope})
            self.assertNotEqual(taken["operation_id"], events[before_expiry][1]["operation_id"])
            check.tap()
            expect(page.locator("#connection-detail")).to_contain_text("转发已开始，电脑尚未确认")
            # A failed status read after the relay acknowledged the turn
            # retains the same operation; it never offers to resend.
            bridge.drop = True
            check.tap()
            expect(page.locator("[data-el=state]")).to_have_text("暂时无法查询")
            expect(page.get_by_role("button", name="重试原请求")).to_be_hidden()
            expect(question).to_have_text("可能已由电脑收到的另一条合成问题。")
            before_unknown = len(events)
            clock[0] += 31
            check.tap()
            expect(page.locator("#connection-title")).to_have_text("送达结果未知")
            expect(check).to_be_hidden()
            expect(revise).to_be_hidden()
            expect(question).to_have_text("可能已由电脑收到的另一条合成问题。")
            page.get_by_role("button", name="写一条新消息").tap()
            expect(box).to_have_value("")
            self.assertEqual([route for route, _ in events[before_unknown:]], [REPLY_ROUTE])

            # An already acknowledged reply does not get a false 'unknown'
            # or a second ACK from this page.
            box.fill("由同一个手机会话处理过的回执。")
            send.tap()
            expect(check).to_be_visible()
            task = mailbox.desktop_exchange(desktop, "poll", {"scope": scope})
            original = {"scope": scope, "operation_id": task["operation_id"]}
            self.assertEqual(mailbox.desktop_exchange(desktop, "ready", original)["state"], "ready")
            self.assertEqual(mailbox.desktop_exchange(desktop, "publish", {**original, "reply": ANSWER})["state"],
                             "accepted")
            self.assertEqual(mailbox.read(phone, task["operation_id"]), ANSWER)
            self.assertTrue(mailbox.acknowledge(phone, task["operation_id"]))
            before_claimed = len(events)
            check.tap()
            expect(page.locator("#connection-title")).to_have_text("回复已被取回")
            expect(reply).to_have_text("")
            expect(check).to_be_hidden()
            page.get_by_role("button", name="继续提问").tap()
            expect(box).to_have_value("")
            self.assertEqual([route for route, _ in events[before_claimed:]], [REPLY_ROUTE])

            # A 403 has no authenticated reason. Do not keep text or label it
            # a per-message refusal when it could be a revoked session.
            box.fill("授权取消后必须清空的合成正文。")
            send.tap()
            expect(check).to_be_visible()
            holder.clear()
            check.tap()
            expect(page.locator("[data-el=state]")).to_have_text("连接已断开")
            expect(box).to_have_value("")
            expect(question).to_have_text("")
            self.assertNotIn("授权取消后必须清空", page.locator("body").inner_text())
            self.assertTrue(page.evaluate("document.cookie === '' && !localStorage.length && !sessionStorage.length"))

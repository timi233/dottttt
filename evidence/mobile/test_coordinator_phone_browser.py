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
        self.drop_bootstrap = False
        self.lose_ack = None

    def reply(self, **kwargs):
        mode = self.lose_ack if kwargs["raw_target"] == ACK_ROUTE else None
        if mode is not None:
            self.lose_ack = None
        if mode == "before":
            raise TimeoutError  # The mailbox has not committed the acknowledgement.
        response = self.chat.reply(**kwargs)
        if mode == "after":
            raise TimeoutError  # Only the acknowledgement response is lost.
        if self.drop_bootstrap and kwargs["raw_target"] == BOOTSTRAP_ROUTE:
            self.drop_bootstrap = False
            raise TimeoutError  # Lose the same-scope continuation check response.
        if self.drop and kwargs["raw_target"] == REPLY_ROUTE:
            self.drop = False
            # The request and verified mailbox read occurred. Only its
            # browser receipt transmission is lost, so ACK must not occur.
            raise TimeoutError
        return response


class PhoneCoordinatorBrowser(unittest.TestCase):
    def test_owner_pair_two_explicit_turns_and_lost_reply_no_hidden_resend(self):
        self.exercise()

    def test_cold_entry_solicits_only_authorized_existing_reply(self):
        for width, height, outcome in ((320, 568, "read"), (390, 844, "revoked"), (430, 932, "expired"),
                                       (390, 844, "generation"), (430, 932, "claimed"),
                                       (390, 844, "read-then-revoked")):
            with self.subTest(width=width, outcome=outcome):
                self.exercise(width, height, outcome)

    def test_cold_reply_distinguishes_pending_ack_from_lost_ack_response(self):
        for width, height, mode in ((320, 568, "before"), (390, 844, "after")):
            with self.subTest(width=width, height=height, mode=mode):
                self.exercise(width, height, "ack-" + mode)

    def test_in_page_reply_keeps_saved_reply_if_ack_was_never_recorded(self):
        for width, height, mode in ((320, 568, "before"), (390, 844, "after")):
            with self.subTest(width=width, height=height, mode=mode):
                self.exercise(width, height, "in-page-ack-" + mode)

    def test_cold_continuation_keeps_the_readers_keyboard_position(self):
        for outcome in ("continue-offline", "continue-moved", "continue-ready",
                        "continue-unfocused-moved", "continue-unfocused-ready"):
            with self.subTest(outcome=outcome):
                self.exercise(320, 568, outcome)

    def test_cold_reply_already_in_browser_cannot_finish_after_explicit_disconnect(self):
        self.exercise(320, 568, "disconnect-during-read")

    def test_invalid_replacement_never_submits_a_previous_draft(self):
        self.exercise(320, 568, "invalid-draft")

    def exercise(self, width=390, height=844, recovery=None):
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
            context = browser.new_context(viewport={"width": width, "height": height}, is_mobile=True, has_touch=True,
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
            guide = page.get_by_role("region", name="先在电脑上操作")
            expect(guide).to_be_visible()
            expect(guide).to_contain_text("如果还没有会话，先在电脑新建")
            expect(page.get_by_role("link", name="打开配对页")).to_have_attribute("href", PAIR)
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
            expect(guide).to_be_hidden()
            expect(page.locator("#connection-detail")).to_contain_text("该服务可以读取")
            check = page.get_by_role("button", name="查看回复")
            reply = page.locator("[data-el=reply]")
            if recovery == "invalid-draft":
                # Replace a valid draft in one input, like a paste. Rejecting
                # the new value must never make the previous text sendable.
                send = page.get_by_role("button", name="发送", exact=True)
                previous = "这段内容已经作废。"
                replacement = "甲" * 7999 + "🐸乙"
                box.fill(previous)
                expect(send).to_be_enabled()
                box.fill(replacement)
                box.press("Control+Enter")
                box.evaluate("node => node.form.requestSubmit()")
                self.assertEqual([packet["prompt"] for route, packet in events if route == SEND_ROUTE], [])
                self.assertEqual(mailbox.desktop_exchange(desktop, "poll", {"scope": scope})["state"], "idle")
                self.assertTrue(box.input_value() == replacement)
                expect(box).to_have_attribute("aria-invalid", "true")
                expect(page.locator("[data-el=help]")).to_contain_text("8000")
                expect(page.locator("[data-el=help]")).to_be_in_viewport(ratio=1)
                expect(send).to_be_disabled()
                expect(page.locator("[data-el=count]")).to_be_hidden()
                self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))

                # Disconnect must scrub even the rejected text held by the
                # native editor. Reconnection must not restore the old draft.
                old = box.element_handle()
                page.locator("#connection-action").tap()
                self.assertEqual(old.input_value(), "")
                expect(box).to_have_value("")
                page.locator("#connection-action").tap()
                expect(box).to_be_enabled()
                expect(box).to_have_value("")
                expect(send).to_be_disabled()
                expect(page.locator("[data-el=help]")).not_to_contain_text("8000")
                self.assertNotIn(SEND_ROUTE, [r for r, _ in events])

                # The accepted boundary is Unicode scalars, not UTF-16 units.
                box.fill(previous)
                box.evaluate("""(node, value) => {
                    node.dispatchEvent(new CompositionEvent('compositionstart', {bubbles: true}));
                    node.value = value;
                    node.dispatchEvent(new InputEvent('input', {bubbles: true, isComposing: true}));
                }""", replacement)
                box.press("Control+Enter")
                self.assertNotIn(SEND_ROUTE, [r for r, _ in events])
                box.evaluate("node => node.dispatchEvent(new CompositionEvent('compositionend', {bubbles: true}))")
                self.assertTrue(box.input_value() == replacement)
                expect(send).to_be_disabled()
                box.press("End")
                box.press("Backspace")
                corrected = replacement[:-1]
                self.assertTrue(box.input_value() == corrected)
                expect(box).not_to_have_attribute("aria-invalid", "true")
                expect(page.locator("[data-el=count]")).to_have_text("0 字可用")
                expect(send).to_be_enabled()
                send.tap()
                expect(check).to_be_visible()
                claim = mailbox.desktop_exchange(desktop, "poll", {"scope": scope})
                self.assertTrue(claim["prompt"] == corrected)
                self.assertEqual([route for route, _ in events if route in {SEND_ROUTE, REPLY_ROUTE, ACK_ROUTE}],
                                 [SEND_ROUTE])
                self.assertTrue(page.evaluate("document.cookie === '' && !localStorage.length && !sessionStorage.length"))
                context.close()
                return
            if recovery is not None:
                self.cold(context, page, origin, events, record, bridge, pair, mailbox, holder, paired,
                          clock, scope, desktop, phone, recovery)
                return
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
                expect(box).to_be_enabled()
                expect(box).to_have_value("")
            self.assertEqual([route for route, _ in events],
                             [CLAIM_ROUTE, REDEEM_ROUTE, REDEEM_ROUTE, BOOTSTRAP_ROUTE, BOOTSTRAP_ROUTE,
                              SEND_ROUTE, REPLY_ROUTE, REPLY_ROUTE, ACK_ROUTE, BOOTSTRAP_ROUTE,
                              SEND_ROUTE, REPLY_ROUTE, ACK_ROUTE, BOOTSTRAP_ROUTE])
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
            expect(box).to_be_enabled()
            expect(box).to_have_value("")
            self.assertEqual([route for route, _ in events[before_unknown:]], [REPLY_ROUTE, BOOTSTRAP_ROUTE])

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
            expect(box).to_be_enabled()
            expect(box).to_have_value("")
            self.assertEqual([route for route, _ in events[before_claimed:]], [REPLY_ROUTE, BOOTSTRAP_ROUTE])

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

    def in_page_ack(self, context, page, events, bridge, mailbox, scope, phone, operation, mode):
        bridge.lose_ack = mode
        page.locator("[data-el=check]").tap()
        reply = page.locator("[data-el=reply]")
        draft = page.locator("[data-el=draft]")
        expect(reply).to_have_text(ANSWER)
        expect(draft).to_be_disabled()
        durable = "reply" if mode == "before" else "acknowledged"
        self.assertEqual(mailbox.status(phone, operation), durable)
        offset = len(events)
        page.get_by_role("button", name="继续提问", exact=True).tap()
        previous = page.locator("[data-el=previous]")
        previous_reply = page.locator("[data-el=previousReply]")
        if mode == "before":
            expect(page.locator("#connection-title")).to_have_text("回复已显示，取回状态待确认")
            expect(page.locator("#connection-detail")).to_contain_text("在电脑的原对话继续")
            expect(reply).to_have_text(ANSWER)
            expect(previous).to_be_hidden()
            expect(previous_reply).to_have_text("")
            expect(draft).to_be_disabled()
            expect(page.locator("[data-el=send]")).to_be_disabled()
        else:
            expect(draft).to_be_enabled()
            expect(draft).to_have_value("")
            expect(previous).to_be_visible()
            expect(previous_reply).to_be_hidden()
            previous.locator("summary").tap()
            expect(previous_reply).to_have_text(ANSWER)
        self.assertEqual(mailbox.status(phone, operation), durable)
        self.assertEqual(events[offset:], [(BOOTSTRAP_ROUTE, None)])
        self.assertEqual([(route, packet) for route, packet in events if route in {REPLY_ROUTE, ACK_ROUTE}],
                         [(route, {"thread_id": scope["thread_id"], "operation_id": operation})
                          for route in (REPLY_ROUTE, ACK_ROUTE)])
        self.assertEqual([route for route, _ in events if route == SEND_ROUTE], [SEND_ROUTE])
        self.assertTrue(page.evaluate("document.cookie === '' && !localStorage.length && !sessionStorage.length"))
        context.close()

    def cold(self, context, page, origin, events, record, bridge, pair, mailbox, holder, paired,
             clock, scope, desktop, phone, outcome):
        page.locator("[data-el=draft]").fill(PROMPT)
        page.locator("[data-el=send]").tap()
        check = page.locator("[data-el=check]")
        expect(check).to_be_visible()
        op = mailbox.desktop_exchange(desktop, "poll", {"scope": scope})["operation_id"]
        selected = {"scope": scope, "operation_id": op}
        self.assertEqual(mailbox.desktop_exchange(desktop, "ready", selected)["state"], "ready")
        self.assertEqual(mailbox.desktop_exchange(desktop, "publish", dict(selected, reply=ANSWER))["state"], "accepted")
        if outcome.startswith("in-page-ack-"):
            self.in_page_ack(context, page, events, bridge, mailbox, scope, phone, op,
                             outcome.removeprefix("in-page-ack-"))
            return
        bridge.drop = True
        check.tap()
        expect(page.locator("[data-el=state]")).to_have_text("暂时无法查询")
        self.assertEqual(mailbox.status(phone, op), "reply")

        def traffic():
            return [route for route, _ in events if route in {SEND_ROUTE, REPLY_ROUTE, ACK_ROUTE}]

        wanted = [SEND_ROUTE, REPLY_ROUTE]
        if outcome == "read":
            # Actual navigation/back to the stock route, not a dispatched
            # lifecycle event. Even here the first request is only BOOT.
            page.goto(origin + PAIR)
            page.go_back(wait_until="domcontentloaded")
            expect(page.get_by_role("button", name="找回上一条")).to_be_visible()
            self.assertEqual(traffic(), wanted)
        page.close()
        cold = context.new_page()
        cold.on("request", record)
        cold.goto(origin + CHAT)
        restore = cold.get_by_role("button", name="找回上一条", exact=True)
        expect(restore).to_be_in_viewport(ratio=1)
        expect(cold.locator("[data-el=draft]")).to_be_disabled()
        expect(cold.locator("[data-el=question]")).to_have_text("")
        expect(cold.locator("[data-el=reply]")).to_have_text("")
        self.assertEqual(traffic(), wanted)  # No read, ACK or repeat SEND triggered by stock boot.
        self.assertTrue(cold.evaluate("history.state === null && document.cookie === '' && !localStorage.length && !sessionStorage.length"))
        def retire(device):
            self.assertEqual(device, paired.device_id)
            mailbox.revoke()
            holder.clear()
            return True

        if outcome == "revoked":
            self.assertTrue(pair.revoke(paired, confirmed=True, retire=retire))
        elif outcome == "expired":
            clock[0] += 31
        elif outcome == "claimed":
            # A separate approved read from the same phone/slot won before
            # this cold tab tapped. Only its server-side ACK is simulated.
            self.assertEqual(mailbox.read(phone, op), ANSWER)
            self.assertTrue(mailbox.acknowledge(phone, op))
        elif outcome == "generation":
            generation = uuid4().hex
            with closing(open_coordinator_mailbox(
                    enabled=True, scope=dict(scope, generation=generation),
                    desktop=desktop, phone=phone, expires=clock[0]+95,
                    clock=lambda: clock[0], authorize=lambda *_: True)) as fresh:
                holder[paired.device_id] = (scope["thread_id"], generation, fresh, phone)
                restore.tap()
                expect(cold.locator("[data-el=state]")).to_have_text("连接已断开")
                expect(cold.locator("[data-el=reply]")).to_have_text("")
                cold.reload()
                expect(cold.locator("#connection-title")).to_have_text("已核对当前会话")
                expect(restore).to_be_hidden()
                self.assertEqual(traffic(), wanted + [REPLY_ROUTE])
                self.assertIsNone(fresh.recoverable_reply(phone))
            context.close()
            return

        if outcome == "read":
            bridge.drop = True
            restore.tap()
            expect(cold.locator("[data-el=state]")).to_have_text("暂时无法查询")
            expect(cold.locator("[data-el=reply]")).to_have_text("")
            expect(restore).to_be_visible()
            expect(cold.locator("[data-el=retry]")).to_be_hidden()
            wanted += [REPLY_ROUTE]
            self.assertEqual(traffic(), wanted)
        if outcome == "disconnect-during-read":
            # Hold the actual decoded READ from the loopback HTTPS service.
            # Model a late continuation without inventing a reply or proof.
            cold.evaluate("""read => {
                const fetchReal = fetch.bind(window);
                let hold = true;
                const gate = new Promise(release => { window.releaseFixtureRead = release; });
                window.fetch = async (path, options) => {
                    const firstRead = hold && path === read;
                    if (firstRead) hold = false;
                    const response = await fetchReal(path, options);
                    if (!firstRead || response.status !== 200) return response;
                    const decode = response.json.bind(response);
                    Object.defineProperty(response, 'json', {value: async () => {
                        const data = await decode();
                        document.documentElement.dataset.fixtureRead = 'buffered';
                        await gate;
                        document.documentElement.dataset.fixtureRead = 'released';
                        return data;
                    }});
                    return response;
                };
            }""", REPLY_ROUTE)
            restore.tap()
            expect(cold.locator("html")).to_have_attribute("data-fixture-read", "buffered")
            expect(cold.locator("[data-el=reply]")).to_have_text("")
            wanted += [REPLY_ROUTE]
            self.assertEqual(traffic(), wanted)
            cold.get_by_role("button", name="断开此页", exact=True).tap()
            cold.evaluate("window.releaseFixtureRead()")
            expect(cold.locator("html")).to_have_attribute("data-fixture-read", "released")
            cold.evaluate("new Promise(resolve => setTimeout(resolve, 0))")
            expect(cold.locator("#connection-title")).to_have_text("本页已断开")
            expect(restore).to_be_hidden()
            expect(cold.locator("[data-el=again]")).to_be_hidden()
            expect(cold.locator("[data-el=draft]")).to_be_disabled()
            expect(cold.locator("[data-el=question]")).to_have_text("")
            expect(cold.locator("[data-el=reply]")).to_have_text("")
            self.assertEqual(traffic(), wanted)
            self.assertEqual(mailbox.status(phone, op), "reply")

            start = len(events)
            cold.get_by_role("button", name="检查连接", exact=True).tap()
            expect(restore).to_be_visible()
            expect(cold.locator("[data-el=reply]")).to_have_text("")
            self.assertEqual(events[start:], [(BOOTSTRAP_ROUTE, None)])
            restore.tap()
            expect(cold.locator("[data-el=reply]")).to_have_text(ANSWER)
            expect(cold.locator("[data-el=question]")).to_have_text("")
            self.assertEqual(mailbox.status(phone, op), "acknowledged")
            self.assertEqual(traffic(), wanted + [REPLY_ROUTE, ACK_ROUTE])
            for route, packet in events:
                if route in {REPLY_ROUTE, ACK_ROUTE}:
                    self.assertEqual(packet, {"thread_id": scope["thread_id"], "operation_id": op})
            self.assertTrue(cold.evaluate("document.cookie === '' && !localStorage.length && !sessionStorage.length"))
            context.close()
            return

        if outcome.startswith("continue-"):
            restore.press("Enter")
            reply = cold.locator("[data-el=reply]")
            expect(reply).to_have_text(ANSWER)
            wanted += [REPLY_ROUTE, ACK_ROUTE]
            self.assertEqual(mailbox.status(phone, op), "acknowledged")
            again = cold.get_by_role("button", name="继续提问", exact=True)
            draft = cold.locator("[data-el=draft]")
            if outcome == "continue-offline":
                bridge.drop_bootstrap = True
                again.press("Enter")
                expect(cold.locator("#connection-title")).to_have_text("暂时无法核对续聊权限")
                expect(reply).to_have_text(ANSWER)
                expect(draft).to_be_disabled()
                expect(again).to_be_focused()
            elif outcome.endswith("-moved"):
                # Pause the same-scope recheck until the reader has tabbed
                # on to the authorization explanation, then let it succeed.
                held = []
                cold.route(origin + BOOTSTRAP_ROUTE, lambda route: held.append(route))
                explanation = cold.locator(".mc-help-panel summary")
                with cold.expect_request(lambda r: r.url == origin + BOOTSTRAP_ROUTE):
                    if outcome == "continue-unfocused-moved":
                        # Simulate engines where activation does not focus a button.
                        cold.evaluate("document.activeElement.blur()")
                        self.assertTrue(cold.evaluate("document.activeElement === document.body"))
                        again.evaluate("button => button.click()")
                    else:
                        again.press("Enter")
                expect(again).to_be_disabled()
                if outcome == "continue-unfocused-moved":
                    explanation.focus()
                else:
                    cold.keyboard.press("Tab")
                expect(explanation).to_be_focused()
                request, = held
                request.continue_()
                expect(draft).to_be_enabled()
                expect(explanation).to_be_focused()
            else:
                if outcome == "continue-unfocused-ready":
                    cold.evaluate("document.activeElement.blur()")
                    self.assertTrue(cold.evaluate("document.activeElement === document.body"))
                    again.evaluate("button => button.click()")
                else:
                    again.press("Enter")
                expect(draft).to_be_enabled()
                expect(draft).to_be_focused()
            self.assertEqual(traffic(), wanted)
            self.assertTrue(cold.evaluate("document.cookie === '' && !localStorage.length && !sessionStorage.length"))
            context.close()
            return

        if outcome in ("ack-before", "ack-after"):
            mode = outcome.removeprefix("ack-")
            bridge.lose_ack = mode
            restore.tap()
            reply = cold.locator("[data-el=reply]")
            expect(reply).to_have_text(ANSWER)
            self.assertEqual(mailbox.status(phone, op), "reply" if mode == "before" else "acknowledged")
            wanted += [REPLY_ROUTE, ACK_ROUTE]
            self.assertEqual(traffic(), wanted)
            cold.get_by_role("button", name="继续提问", exact=True).tap()
            if mode == "before":
                expect(cold.locator("#connection-title")).to_have_text("回复已显示，取回状态待确认")
                expect(cold.locator("#connection-detail")).to_contain_text("在电脑的原对话继续")
                expect(reply).to_have_text(ANSWER)
                expect(cold.locator("[data-el=draft]")).to_be_disabled()
                self.assertEqual(mailbox.status(phone, op), "reply")
                self.assertEqual(traffic(), wanted)
                # A normal reload is only BOOT. The next explicit recovery
                # checks the same reply and can now receive an exact ACK.
                cold.reload()
                expect(restore).to_be_visible()
                self.assertEqual(traffic(), wanted)
                restore.tap()
                expect(reply).to_have_text(ANSWER)
                self.assertEqual(mailbox.status(phone, op), "acknowledged")
                wanted += [REPLY_ROUTE, ACK_ROUTE]
                cold.get_by_role("button", name="继续提问", exact=True).tap()
            expect(cold.locator("[data-el=draft]")).to_be_enabled()
            expect(cold.locator("[data-el=draft]")).to_have_value("")
            self.assertEqual(traffic(), wanted)
            for route, packet in events:
                if route in {REPLY_ROUTE, ACK_ROUTE}:
                    self.assertEqual(packet, {"thread_id": scope["thread_id"], "operation_id": op})
            self.assertTrue(cold.evaluate("document.cookie === '' && !localStorage.length && !sessionStorage.length"))
            context.close()
            return

        restore.tap()
        if outcome in ("read", "read-then-revoked"):
            expect(cold.locator("[data-el=reply]")).to_have_text(ANSWER)
            expect(cold.locator("[data-el=question]")).to_have_text("")
            self.assertEqual(mailbox.status(phone, op), "acknowledged")
            wanted += [REPLY_ROUTE, ACK_ROUTE]
        else:
            expected_state = {"revoked": "连接已断开", "expired": "这条回复已无法取回", "claimed": "回复已被取回"}
            expect(cold.locator("[data-el=state]")).to_have_text(expected_state[outcome])
            expect(cold.locator("[data-el=reply]")).to_have_text("")
            wanted += [REPLY_ROUTE]
        self.assertEqual(traffic(), wanted)
        for route, packet in events:
            if route in {REPLY_ROUTE, ACK_ROUTE}:
                self.assertEqual(packet, {"thread_id": scope["thread_id"], "operation_id": op})
        if outcome == "read-then-revoked":
            self.assertTrue(pair.revoke(paired, confirmed=True, retire=retire))
            cold.locator("[data-el=again]").tap()
            expect(cold.locator("[data-el=state]")).to_have_text("连接已断开")
            expect(cold.locator("[data-el=draft]")).to_be_disabled()
            expect(cold.locator("[data-el=reply]")).to_have_text("")
            self.assertEqual(traffic(), wanted)
        if outcome == "claimed":
            bridge.drop_bootstrap = True
            cold.locator("[data-el=again]").tap()
            expect(cold.locator("#connection-title")).to_have_text("暂时无法核对续聊权限")
            expect(cold.locator("[data-el=draft]")).to_be_disabled()
            self.assertEqual(traffic(), wanted)
        if outcome in ("read", "expired", "claimed"):
            # The real normal mailbox allows a next manual draft. Opening an
            # editor is inert. Only a new explicit SEND reaches that mailbox.
            cold.locator("[data-el=again]").tap()
            new = cold.locator("[data-el=draft]")
            expect(new).to_be_enabled()
            expect(new).to_have_value("")
            self.assertEqual(traffic(), wanted)
            new.fill("新的合成消息，不是原操作。")
            cold.locator("[data-el=send]").tap()
            expect(cold.locator("[data-el=state]")).to_have_text("等待电脑接收")
            follow_up = mailbox.desktop_exchange(desktop, "poll", {"scope": scope})
            self.assertNotEqual(follow_up["operation_id"], op)
            self.assertEqual(follow_up["prompt"], "新的合成消息，不是原操作。")
            wanted += [SEND_ROUTE]
        cold.close()
        final = context.new_page()
        final.on("request", record)
        final.goto(origin + CHAT)
        room_status = "未获得续聊权限" if outcome in ("revoked", "read-then-revoked") else "已核对当前会话"
        expect(final.locator("#connection-title")).to_have_text(room_status)
        expect(final.get_by_role("button", name="找回上一条", exact=True)).to_be_hidden()
        expect(final.locator("[data-el=question]")).to_have_text("")
        expect(final.locator("[data-el=reply]")).to_have_text("")
        self.assertEqual(traffic(), wanted)
        context.close()

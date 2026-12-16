"""Product phone page, real quarantine gate and protected loopback HTTP.

No approval endpoint, genuine user/mobile device, desktop setup, or model.
The three phone viewports use frozen monotonic time for expiry.
"""
from contextlib import ExitStack, closing
from dataclasses import replace
import os
from pathlib import Path
import ssl
from tempfile import TemporaryDirectory
from threading import Event, Thread
import unittest
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright

from evidence.mobile.outbound_tls_roundtrip_fixture import require_isolation
from evidence.mobile.test_coordinator_phone_browser import CHAT, PAIR, ROOT
from mobile_coordinator_mailbox import open_coordinator_mailbox
from mobile_coordinator_phone import ACK_ROUTE, open_coordinator_phone_adapter
from mobile_coordinator_proposals import open_quarantined_operations
from mobile_first_party_chat import REPLY_ROUTE, SEND_ROUTE
from mobile_first_party_host import _asset_bundle, _LIMITS, _Server
from mobile_native_operation_authority import open_native_operation_authority
from mobile_pairing_owner import OwnerMobilePairing
from mobile_sessions import MobileSessionStore
from test_mobile_browser_origin_contract import _make_tls_assets


class LostResponse:
    def __init__(self, chat):
        self.chat = chat
        self.drop = None

    def reply(self, **kwargs):
        answer = self.chat.reply(**kwargs)
        if kwargs["raw_target"] == self.drop:
            self.drop = None
            raise TimeoutError  # Real server admission, deliberately no browser receipt.
        return answer


class ReviewPhoneBrowser(unittest.TestCase):
    def test_review_receipts_refusal_and_expiry_do_not_offer_a_stale_send(self):
        require_isolation()
        chrome = Path(os.environ["CHROME"])
        self.assertTrue(chrome.is_file())
        for width, height, case in ((320, 568, "expiry"), (390, 844, "decline"), (430, 932, "lost-send"),
                                    (390, 844, "done-with-lost-send"), (320, 568, "claimed"), (430, 932, "unknown"),
                                    (430, 932, "reopened-review"), (390, 844, "reopened-review-expired")):
            with self.subTest(width=width, case=case), ExitStack() as stack:
                directory = Path(stack.enter_context(TemporaryDirectory()))
                cert, key, pin = _make_tls_assets(directory)
                tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                tls.load_cert_chain(cert, key)
                active = Event()
                server = _Server(tls, active)
                stack.callback(server.server_close)
                sessions = MobileSessionStore(directory / "paired.sqlite", "workspace")
                pairing = OwnerMobilePairing(sessions, private_transport_ready=active.is_set)
                paired = {}
                clock = [100.0]
                operator = open_native_operation_authority(enabled=True, clock=lambda: clock[0])
                review_gate = open_quarantined_operations(enabled=True, resolve=lambda ctx: paired.get(ctx.device_id),
                                                          operator=operator, clock=lambda: clock[0])
                stack.callback(review_gate.revoke)
                pair, chat = open_coordinator_phone_adapter(enabled=True, endpoint=server.endpoint,
                                                             sessions=sessions, resolve=review_gate.resolve)
                bridge = LostResponse(chat)
                assets = dict(_asset_bundle(ROOT))
                source = assets[CHAT]
                marker = b'data-attachment-panel="off"'
                self.assertEqual(source.body.count(marker), 1)
                body = source.body.replace(marker, marker + b' data-chat-mode="coordinator"')
                assets[CHAT] = replace(source, body=body, headers=tuple(
                    (name, str(len(body)) if name == "Content-Length" else value) for name, value in source.headers))
                server.configure(assets, pair, bridge)
                server._limits = {**_LIMITS, ACK_ROUTE: 128}
                active.set()
                worker = Thread(target=server.serve_forever, kwargs={"poll_interval": .05}, daemon=True)
                worker.start()

                def stop():
                    active.clear()
                    server.refuse_and_disconnect()
                    server.shutdown()
                    worker.join(3)
                    self.assertTrue(server.join_workers(3))
                    sessions.revoke_all()

                stack.callback(stop)
                pw = stack.enter_context(sync_playwright())
                browser = stack.enter_context(closing(pw.chromium.launch(executable_path=str(chrome), args=[
                    "--disable-background-networking", "--disable-quic",
                    f"--ignore-certificate-errors-spki-list={pin}"])))
                context = browser.new_context(viewport={"width": width, "height": height}, is_mobile=True,
                                              has_touch=True, service_workers="block")
                page = context.new_page()
                requests = []
                def observe(request):
                    if request.url in {server.endpoint.origin + route for route in (SEND_ROUTE, REPLY_ROUTE, ACK_ROUTE)}:
                        requests.append((request.url.removeprefix(server.endpoint.origin), request.post_data_json))

                page.on("request", observe)
                page.goto(server.endpoint.origin + PAIR)
                page.locator("#invite").fill(pairing.new_invitation(confirmed=True).secret)
                page.locator("#claim-action").tap()
                expect(page.locator("#compare-step")).to_be_visible()
                review = pairing.snapshot().comparison
                self.assertTrue(pairing.approve(review, review.code))
                page.locator("#redeem-action").tap()
                expect(page).to_have_url(server.endpoint.origin + CHAT)
                expect(page.locator("#connection-title")).to_have_text("未获得续聊权限")
                draft = page.locator("[data-el=draft]")
                expect(draft).to_be_disabled()
                self.assertEqual(requests, [])
                device, = sessions.devices()
                scope = dict(deployment="test", desktop="desktop", device=device, session="session",
                             workspace="workspace", thread_id=uuid4().hex, generation=uuid4().hex)
                native = review_gate.derive_authorize(scope)
                desk, access = object(), object()
                mailbox = stack.enter_context(closing(open_coordinator_mailbox(
                    enabled=True, scope=scope, desktop=desk, phone=access, expires=190,
                    clock=lambda: clock[0], authorize=native)))
                paired[device] = (scope["thread_id"], scope["generation"], mailbox, access)
                page.locator("#connection-action").tap()
                expect(draft).to_be_enabled()
                message = "  合成文本：人工确认前不送到电脑。\n保持换行和首尾空格。  "
                draft.fill(message)
                send, check = page.locator("[data-el=send]"), page.locator("[data-el=check]")
                state, heading = page.locator("[data-el=state]"), page.locator("[data-el=questionTitle]")
                expect(send).to_be_in_viewport(ratio=1)
                lost_send = case in ("lost-send", "done-with-lost-send")
                if lost_send:
                    bridge.drop = SEND_ROUTE
                if case == "decline":
                    draft.press("Control+Enter")
                else:
                    send.tap()
                expect(check).to_be_in_viewport(ratio=1)
                if not lost_send:
                    expect(state).to_have_text("等待人工确认")
                    expect(heading).to_have_text("待确认的消息")
                else:
                    expect(state).to_have_text("尚未确认送达")
                self.assertEqual(len(requests), 1)
                self.assertEqual(requests[0][1]["prompt"], message)
                op = requests[0][1]["operation_id"]
                self.assertEqual(mailbox.desktop_exchange(desk, "poll", {"scope": scope})["state"], "idle")
                if case in ("done-with-lost-send", "claimed", "unknown", "reopened-review", "reopened-review-expired"):
                    pending = review_gate.take_review()
                    grant = operator.confirm(pending, confirmed=True, allow_send=True, allow_original_reply=True)
                    self.assertTrue(review_gate.admit(pending, grant))
                    self.assertEqual(mailbox.desktop_exchange(desk, "poll", {"scope": scope})["operation_id"], op)
                    answer = "合成回复，不代表调用了模型。"
                    if case == "unknown":
                        clock[0] += 31
                    else:
                        picked = {"scope": scope, "operation_id": op}
                        self.assertEqual(mailbox.desktop_exchange(desk, "ready", picked)["state"], "ready")
                        self.assertEqual(mailbox.desktop_exchange(desk, "publish", dict(picked, reply=answer))["state"],
                                         "accepted")
                        if case == "claimed":
                            self.assertEqual(mailbox.read(access, op), answer)
                            self.assertTrue(mailbox.acknowledge(access, op))
                    if case.startswith("reopened-review"):
                        bridge.drop = REPLY_ROUTE
                        check.tap()
                        expect(state).to_have_text("暂时无法查询")
                        page.close()
                        reopened = context.new_page()
                        reopened.on("request", observe)
                        reopened.goto(server.endpoint.origin + CHAT)
                        restore = reopened.get_by_role("button", name="找回上一条", exact=True)
                        expect(restore).to_be_in_viewport(ratio=1)
                        expect(reopened.locator("[data-el=reply]")).to_have_text("")
                        expect(reopened.locator("[data-el=question]")).to_have_text("")
                        self.assertEqual([route for route, _ in requests], [SEND_ROUTE, REPLY_ROUTE])
                        expired_read = case.endswith("expired")
                        if expired_read:
                            clock[0] += 31
                        restore.tap()
                        if expired_read:
                            expect(reopened.locator("[data-el=state]")).to_have_text("这条回复已无法取回")
                            expect(reopened.locator("[data-el=reply]")).to_have_text("")
                        else:
                            expect(reopened.locator("[data-el=reply]")).to_have_text(answer)
                            self.assertEqual(mailbox.status(access, op), "acknowledged")
                        expect(reopened.locator("[data-el=question]")).to_have_text("")
                        expect(reopened.locator("[data-el=again]")).to_be_hidden()
                        self.assertEqual([route for route, _ in requests],
                                         [SEND_ROUTE, REPLY_ROUTE, REPLY_ROUTE] + ([] if expired_read else [ACK_ROUTE]))
                        self.assertEqual(mailbox.desktop_exchange(desk, "poll", {"scope": scope})["state"], "idle")
                        continue
                    check.tap()
                    labels = {"done-with-lost-send": "已收到回复", "claimed": "回复已被取回", "unknown": "送达结果未知"}
                    expect(state).to_have_text(labels[case])
                    reply = page.locator("[data-el=reply]")
                    expect(reply).to_have_text(answer if case == "done-with-lost-send" else "")
                    again = page.locator("[data-el=again]")
                    expect(again).to_be_hidden()
                    # Even synthetic activation of a stale DOM control must
                    # not move this completed authority back to a new draft.
                    again.evaluate("element => element.click()")
                    expect(draft).to_be_disabled()
                    expect(reply).to_have_text(answer if case == "done-with-lost-send" else "")
                    expected = [SEND_ROUTE, REPLY_ROUTE]
                    if case == "done-with-lost-send":
                        expected.append(ACK_ROUTE)
                    self.assertEqual([route for route, _ in requests], expected)
                    self.assertTrue(page.evaluate("document.cookie === '' && !localStorage.length && !sessionStorage.length"))
                    continue

                if case == "decline":
                    bridge.drop = REPLY_ROUTE
                    check.tap()
                    expect(state).to_have_text("暂时无法查询")
                    expect(page.locator("[data-el=retry]")).to_be_hidden()
                    expect(page.locator("[data-el=question]")).to_have_text(message)
                    self.assertTrue(review_gate.decline(review_gate.take_review(), confirmed=True))
                else:
                    clock[0] = 144.999
                    self.assertIsNotNone(review_gate.take_review())
                    clock[0] = 145.0
                    self.assertIsNone(review_gate.take_review())
                if width == 320:
                    check.focus()
                    check.press("Enter")
                else:
                    check.tap()
                expect(state).to_have_text("本次未获批准" if case == "decline" else "等待超时")
                recover = page.locator("[data-el=revise]")
                expect(recover).to_be_in_viewport(ratio=1)
                if width == 320:
                    expect(recover).to_be_focused()
                    recover.press("Enter")
                else:
                    recover.tap()
                original = page.get_by_role("textbox", name="本次消息的原文（仅供查看）")
                expect(original).to_be_visible()
                expect(draft).to_have_value(message)
                expect(draft).to_have_js_property("readOnly", True)
                expect(page.locator("#connection-title")).to_have_text("本次请求已结束")
                expect(send).to_be_hidden()
                expect(send).to_be_disabled()
                self.assertEqual(draft.evaluate("""node => {
                    node.select();
                    return node.value.slice(node.selectionStart, node.selectionEnd);
                }"""), message)
                draft.press("Control+Enter")
                draft.evaluate("node => node.form.requestSubmit()")
                expected = [SEND_ROUTE, REPLY_ROUTE] if case != "decline" else [SEND_ROUTE, REPLY_ROUTE, REPLY_ROUTE]
                self.assertEqual([route for route, _ in requests], expected)
                self.assertTrue(all(packet == {"thread_id": scope["thread_id"], "operation_id": op}
                                    for route, packet in requests if route == REPLY_ROUTE))
                self.assertEqual(mailbox.desktop_exchange(desk, "poll", {"scope": scope})["state"], "idle")
                self.assertTrue(page.evaluate("document.cookie === '' && !localStorage.length && !sessionStorage.length"))
                page.locator("#connection-action").tap()
                expect(draft).to_have_value("")
                expect(draft).to_be_disabled()
                expect(original).to_have_count(0)
                expect(page.locator("[data-el=question]")).to_have_text("")
                self.assertEqual([route for route, _ in requests], expected)

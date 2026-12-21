"""Prove first-party browser SEND without fixture credential injection.

PYTHONPATH=. CHROME=/path/to/chromium python3 -B evidence/mobile/test_first_party_send_bootstrap_tls.py

Real Chromium in a phone viewport, disposable loopback TLS, trusted local
owner pairing and consent controls, exact root adapter, and a real loopback
HTTP model adapter returning only synthetic text. No real account, device,
host listener, or private data. The fixture supplies a page shell/composer
transport hook, not credentials; actual bootstrap HTTP provides synchronizers.
"""
from collections import Counter, deque
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import time
import json
import os
import re
import unittest
from unittest.mock import patch
from uuid import uuid4

from playwright.sync_api import Error as BrowserError, expect, sync_playwright

from mobile_first_party_chat import REPLY_ROUTE, SEND_ROUTE
from mobile_first_party_send_bootstrap import (
    BOOTSTRAP_HEADER, BOOTSTRAP_ROUTE, BOOTSTRAP_VALUE, BROWSER_CSRF_HEADER,
    BROWSER_CSRF_TTL_S, open_first_party_browser_send,
)
from mobile_model_browser_bootstrap import (
    BOOTSTRAP as STATUS_BOOTSTRAP, MARKER as STATUS_MARKER, MARKER_VALUE as STATUS_VALUE,
    open_browser_model_status_bootstrap,
)
from mobile_readonly_protocol import CLAIM_ROUTE, COOKIE_NAME, REDEEM_ROUTE, TrustedMobileEndpoint
from server import Workbench
import test_first_party_host_text_tls as host
from test_mobile_local_provider_composed import _ANSWER, _synthetic_provider


MOUNT = """async ({source, boot, marker, version, csrf, send, read}) => {
  const url = URL.createObjectURL(new Blob([source], {type:'text/javascript'}));
  let api;
  try { api = await import(url); }
  finally { URL.revokeObjectURL(url); }
  const composer = api.mountMobileConversationComposer(document.querySelector('#fixture'));
  const capability = Object.freeze(Object.create(null));
  // Passive markers for the second touch only; never log the request or its data.
  let clicks = 0, submissions = 0;
  document.querySelector('#fixture').addEventListener('click', event => {
    if (event.target.closest?.('[data-el=send]') && ++clicks === 2) console.debug('second:click');
  }, true);
  const dispatch = async (path, req) => {
    const second = path === send && ++submissions === 2;
    if (second) console.debug('second:dispatch');
    if (req.capability !== capability) return {status:'denied'};
    const opts = {
      method:'POST', mode:'same-origin', credentials:'same-origin',
      redirect:'error', cache:'no-store', signal:req.signal,
      headers:{'Content-Type':'application/json'}
    };
    const access = await fetch(boot, {...opts, headers:{...opts.headers, [marker]:version}, body:'{}'});
    if (second) console.debug(access.status === 200 ? 'second:bootstrap-ok' : 'second:bootstrap-other');
    if (access.status !== 200) return {status:'denied'};
    const data = await access.json();
    const proof = path === send ? data.send_csrf : data.reply_csrf;
    if (second) console.debug('second:send-fetch');
    const response = await fetch(path, {...opts, headers:{...opts.headers, [csrf]:proof},
      body:JSON.stringify({thread_id:data.thread_id, operation_id:req.operationId, prompt:req.text})});
    if (response.status !== 200 && response.status !== 403) throw Error('unexpected response');
    return await response.json();
  };
  return composer.connect({
    enabled:true, capability, transport:{
      isPaired: cap => cap === capability,
      subscribeRevocation: () => () => {},
      submit: req => dispatch(send, req),
      readReply: req => dispatch(read, req),
    }
  });
}"""


_NET_ERROR = re.compile(r"net::ERR_[A-Z0-9_]{1,48}")


def _pair_post(test, page, wire, phase, route, body):
    """Observe one browser POST. A transport failure is never a denial or a retry."""
    target = wire.chat.endpoint.origin + route
    observed = {"started": 0, "status": None, "network": "none"}
    fixture_snapshot = getattr(wire, "pair_response_stages", None)
    before = len(fixture_snapshot()) if fixture_snapshot is not None else 0

    def matches(request):
        return request.url == target and request.method == "POST"

    def started(request):
        if matches(request):
            observed["started"] += 1

    def response(item):
        if matches(item.request):
            observed["status"] = item.status

    def failed(request):
        if matches(request):
            reason = request.failure or ""
            observed["network"] = reason if _NET_ERROR.fullmatch(reason) else "request-failed"

    listeners = (("request", started), ("response", response), ("requestfailed", failed))
    for event, listener in listeners:
        page.on(event, listener)
    try:
        return test.post(page, route, body)
    except BrowserError:
        # Fixed phase, status, bounded browser code and fixture enums only.
        # Playwright/HTTP objects can expose cookie, port or request material.
        fixture = ()
        if fixture_snapshot is not None:
            fixture = tuple(row[1:] for row in fixture_snapshot()[before:] if row[0] == route)
        raise AssertionError(f"browser pairing {phase}: {observed}; fixture={fixture}") from None
    finally:
        for event, listener in listeners:
            page.remove_listener(event, listener)


class _SecondTapStages:
    """Bounded fixture-only phase counts. A browser event may not have been delivered
    to sync Playwright while its main Python thread waits; absent is not proof.
    Server and provider events are recorded on their respective worker threads.
    """
    BROWSER = frozenset(("second:click", "second:dispatch", "second:bootstrap-ok",
                         "second:bootstrap-other", "second:send-fetch"))

    def __init__(self):
        self.active = None

    def arm(self):
        self.active = deque(maxlen=32)

    def browser(self, msg):
        events = self.active
        if events is not None and msg.type == "debug" and msg.text in self.BROWSER:
            events.append(msg.text)

    def provider(self, expected):
        events = self.active
        if events is not None:
            events.append("provider:expected" if expected else "provider:other")

    def route(self, target, serve):
        events = self.active
        phase = {BOOTSTRAP_ROUTE: "bootstrap", SEND_ROUTE: "send"}.get(target)
        if events is None or phase is None:
            return serve()
        events.append(phase + ":entered")
        try:
            result = serve()
        except Exception:
            events.append(phase + ":raised")
            raise
        status = "200" if result.status == 200 else "403" if result.status == 403 else "other"
        events.append(phase + ":" + status)
        return result

    def snapshot(self):
        # No locks, browser/HTTP API calls, product state reads or second wait.
        return dict(sorted(Counter(tuple(self.active or ())).items()))


class BrowserSendBootstrapTLS(unittest.TestCase):
    def setUp(self):
        self.assertTrue(host.OPENSSL, "OpenSSL is required for the disposable TLS fixture")
        self.chrome = os.environ.get("CHROME")
        self.assertTrue(self.chrome and Path(self.chrome).is_file(), "CHROME must name verified Chromium")
        root = Path(self.enterContext(TemporaryDirectory(prefix="dot-browser-send-")))
        self.cert, self.key, self.pin = host._make_tls_assets(root)
        self.db = root / "assistant.sqlite"
        self.app = self.enterContext(host._closing(self.db))
        self.work = Workbench(self.db)
        self.addCleanup(self.work.close)
        self.shared = self.app.new_thread("配对后可续聊的合成会话")["id"]
        self.other = self.app.new_thread("不在本次配对范围")["id"]
        self.app.append(self.shared, "user", host.PRIVATE)
        self.app.append(self.other, "user", "其他会话合成正文")
        self.app.save_memory("合成全局偏好")
        playwright = self.enterContext(sync_playwright())
        self.browser = playwright.chromium.launch(executable_path=self.chrome, args=[
            "--disable-background-networking", "--disable-quic",
            f"--ignore-certificate-errors-spki-list={self.pin}"])
        self.addCleanup(self.browser.close)

    def browser_view(self, wire):
        ctx = self.browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True,
                                       has_touch=True, service_workers="block")
        self.addCleanup(ctx.close)
        page = ctx.new_page()
        page.goto(wire.chat.endpoint.origin + host.PAGE, wait_until="domcontentloaded")
        self.assertTrue(page.evaluate("isSecureContext"))
        return ctx, page

    def post(self, page, route, body, *, extra=None, mode="same-origin"):
        result = page.evaluate("""async ({route, body, extra, mode}) => {
            const r = await fetch(route, {method:'POST', mode, credentials:'same-origin',
              cache:'no-store', redirect:'error', headers:{'Content-Type':'application/json', ...extra},
              body:JSON.stringify(body)});
            return [r.status, r.headers.get('Cache-Control'), await r.json()];
        }""", {"route": route, "body": body, "extra": extra or {}, "mode": mode})
        self.assertEqual(result[1], "no-store")
        return result[0], result[2]

    def setup_mux(self, wire, workspace, controls, *, stages=None):
        chat = wire.chat
        self.assertIsNone(open_first_party_browser_send(chat=chat, thread_id=self.shared))
        self.assertIsNone(open_first_party_browser_send(enabled=True, chat=chat, thread_id="a" * 32))
        wrapped = open_first_party_browser_send(enabled=True, chat=chat, thread_id=self.shared)
        self.assertIsNotNone(wrapped)
        status = open_browser_model_status_bootstrap(enabled=True, workspace=workspace,
                   consent=controls._consent, endpoint=chat.endpoint, thread_id=self.shared)

        class Mux:
            endpoint = chat.endpoint
            # Both routes remain separate in the fixture and in their proofs.
            def reply(self, **kw):
                target = kw["raw_target"]
                service = status if target == STATUS_BOOTSTRAP else wrapped
                if stages is None:
                    return service.reply(**kw)
                return stages.route(target, lambda: service.reply(**kw))

        wire.chat = Mux()
        self.addCleanup(setattr, wire, "chat", chat)
        return wrapped, chat

    def assert_denied(self, result):
        # Even an unexpected fixture credential success is never printed.
        status, payload = result
        self.assertEqual(status, 403)
        self.assertEqual(payload, host.DENIED)

    def bootstrap(self, page):
        return self.post(page, BOOTSTRAP_ROUTE, {}, extra={BOOTSTRAP_HEADER: BOOTSTRAP_VALUE})

    def send(self, page, route, body, token):
        return self.post(page, route, body, extra={BROWSER_CSRF_HEADER: token})

    def pair(self, ctx, page, wire, workspace):
        invite = workspace.pairing.new_invitation(confirmed=True)
        before = set(workspace.pairing.snapshot().phones)
        status, claim = _pair_post(self, page, wire, "claim", CLAIM_ROUTE, {"invite": invite.secret})
        self.assertEqual(status, 200)
        self.assert_denied(_pair_post(self, page, wire, "redeem-before-owner", REDEEM_ROUTE,
                                      {"claim": claim["claim"]}))
        self.assertTrue(workspace.pairing.approve(workspace.pairing.snapshot().comparison, claim["code"]))
        redeem_status, redeemed = _pair_post(self, page, wire, "redeem-after-owner", REDEEM_ROUTE,
                                             {"claim": claim["claim"]})
        self.assertEqual(redeem_status, 200)
        self.assertEqual(set(redeemed), {"state"})
        self.assertEqual(redeemed["state"], "paired")
        phone, = set(workspace.pairing.snapshot().phones) - before
        cookie, = ctx.cookies([wire.chat.endpoint.origin])
        self.assertEqual((cookie["name"], cookie["httpOnly"], cookie["secure"], cookie["sameSite"]),
                         (COOKIE_NAME, True, True, "Strict"))
        return phone, cookie["value"]  # Fixture-only observation, not injection.

    @staticmethod
    def expiry(workspace, phone):
        with workspace._sessions._tx() as db:
            row = db.execute("SELECT idle_expires_at FROM mobile_device WHERE device_id=?",
                             (phone.device_id,)).fetchone()
            return row[0]

    def test_live_grant_token_scope_expiry_and_regrant_replay(self):
        with _synthetic_provider(lambda _: 200) as (port, captured):
            with host.listen(self.cert, self.key, self.app, self.work, port) as (wire, workspace, controls):
                bound, chat = self.setup_mux(wire, workspace, controls)
                tick = [int(time()) + 2]  # Never earlier than the freshly bound fixture.
                with patch.object(workspace._sessions, "_now", lambda: tick[0]):
                    one, page = self.browser_view(wire)
                    for extra, mode in ((None, "same-origin"),
                                        ({BOOTSTRAP_HEADER: BOOTSTRAP_VALUE}, "cors")):
                        self.assert_denied(self.post(page, BOOTSTRAP_ROUTE, {}, extra=extra, mode=mode))
                    self.assert_denied(self.bootstrap(page))
                    phone, session = self.pair(one, page, wire, workspace)
                    self.assert_denied(self.bootstrap(page))
                    self.assertTrue(workspace.replace_status_scope(phone.device_id,
                                    thread_ids=frozenset({self.shared}), confirmed=True))
                    self.assert_denied(self.bootstrap(page))
                    self.assertEqual(controls.allow(phone, self.shared, confirmed=False).state, "unavailable")
                    self.assert_denied(self.bootstrap(page))
                    self.assertEqual(controls.allow(phone, self.shared, confirmed=True).state, "allowed")
                    self.assertEqual(captured(), ())
                    self.assertEqual(self.bootstrap(page)[0], 200)
                    idle_before = self.expiry(workspace, phone)
                    tick[0] += 8

                    self.assert_denied(self.post(page, BOOTSTRAP_ROUTE, {"thread_id": self.other},
                                      extra={BOOTSTRAP_HEADER: BOOTSTRAP_VALUE}))
                    self.assert_denied(self.post(page, BOOTSTRAP_ROUTE, {},
                                      extra={BOOTSTRAP_HEADER: BOOTSTRAP_VALUE}, mode="cors"))
                    status, tokens = self.bootstrap(page)
                    self.assertEqual(status, 200)
                    self.assertEqual(set(tokens), {"thread_id", "expires_at", "send_csrf", "reply_csrf"})
                    self.assertEqual(tokens["thread_id"], self.shared)
                    self.assertEqual(tokens["expires_at"], tick[0] + BROWSER_CSRF_TTL_S)
                    self.assertTrue(tokens["send_csrf"] != tokens["reply_csrf"])
                    self.assertEqual(self.expiry(workspace, phone), idle_before)
                    data = {"thread_id": self.shared, "operation_id": str(uuid4()), "prompt": host.PROMPT}

                    actual_status, old_status = self.post(page, STATUS_BOOTSTRAP, {},
                                                          extra={STATUS_MARKER: STATUS_VALUE})
                    self.assertEqual(actual_status, 200)
                    for body, token in ((data | {"thread_id": self.other}, tokens["send_csrf"]),
                                        (data | {"consent_reference": "a" * 64}, tokens["send_csrf"]),
                                        (data, old_status["proof"]), (data, tokens["reply_csrf"]),
                                        (data, "0" * 66)):
                        self.assert_denied(self.send(page, SEND_ROUTE, body, token))
                    self.assert_denied(self.post(page, SEND_ROUTE, data))
                    self.assert_denied(self.send(page, REPLY_ROUTE, data, tokens["reply_csrf"]))
                    self.assertEqual(self.expiry(workspace, phone), idle_before)
                    self.assertEqual(captured(), ())

                    # A same-text but different trusted receiving object or
                    # adapter epoch must not reuse the synchronizer.
                    raw_headers = (("Host", bound.endpoint.authority), ("Origin", bound.endpoint.origin),
                                   ("Content-Type", "application/json"), ("Content-Length", "2"),
                                   ("Cookie", f"{COOKIE_NAME}={session}"), ("Sec-Fetch-Site", "same-origin"),
                                   ("Sec-Fetch-Mode", "same-origin"), ("Sec-Fetch-Dest", "empty"),
                                   (BOOTSTRAP_HEADER, BOOTSTRAP_VALUE))
                    wrong_endpoint = bound.reply(received_on=TrustedMobileEndpoint(bound.endpoint.origin),
                                method="POST", raw_target=BOOTSTRAP_ROUTE, headers=raw_headers, body=b"{}")
                    self.assertEqual(wrong_endpoint.status, 403)
                    newer = open_first_party_browser_send(enabled=True, chat=chat, thread_id=self.shared)
                    raw = json.dumps(data).encode("ascii")
                    rekey_headers = tuple((k, str(len(raw)) if k == "Content-Length" else v)
                                          for k, v in raw_headers if k != BOOTSTRAP_HEADER)
                    rekey_headers += ((BROWSER_CSRF_HEADER, tokens["send_csrf"]),)
                    self.assertEqual(newer.reply(received_on=newer.endpoint, method="POST",
                                    raw_target=SEND_ROUTE, headers=rekey_headers, body=raw).status, 403)

                    two, other_page = self.browser_view(wire)
                    other_phone, _ = self.pair(two, other_page, wire, workspace)
                    self.assertTrue(workspace.replace_status_scope(other_phone.device_id,
                                    thread_ids=frozenset({self.shared}), confirmed=True))
                    self.assertEqual(controls.allow(other_phone, self.shared, confirmed=True).state, "allowed")
                    other_tokens = self.bootstrap(other_page)[1]
                    self.assert_denied(self.send(other_page, SEND_ROUTE, data, tokens["send_csrf"]))
                    self.assert_denied(self.send(page, SEND_ROUTE, data, other_tokens["send_csrf"]))
                    self.assertEqual(captured(), ())

                    self.assertEqual(self.send(page, SEND_ROUTE, data, tokens["send_csrf"]),
                                     (200, {"state": "complete"}))
                    self.assertEqual(self.send(page, SEND_ROUTE, data, tokens["send_csrf"]),
                                     (200, {"state": "complete"}))
                    after_send = self.expiry(workspace, phone)
                    self.assertGreater(after_send, idle_before)
                    tick[0] += 9
                    self.assert_denied(self.send(page, REPLY_ROUTE, data, tokens["send_csrf"]))
                    self.assertEqual(self.send(page, REPLY_ROUTE, data, tokens["reply_csrf"]), (200, {"text": _ANSWER}))
                    self.assertEqual(self.expiry(workspace, phone), after_send)
                    self.assert_denied(self.send(other_page, REPLY_ROUTE, data, other_tokens["reply_csrf"]))

                    tick[0] = tokens["expires_at"]
                    self.assert_denied(self.send(page, REPLY_ROUTE, data, tokens["reply_csrf"]))
                    tick[0] -= 1
                    self.assert_denied(self.bootstrap(page))  # Clock rollback stays closed.
                    tick[0] += 2
                    renewed = self.bootstrap(page)[1]
                    self.assertEqual(self.send(page, REPLY_ROUTE, data, renewed["reply_csrf"]), (200, {"text": _ANSWER}))
                    self.assertTrue(controls.revoke(phone, self.shared, confirmed=True))
                    self.assert_denied(self.bootstrap(page))
                    self.assert_denied(self.send(page, REPLY_ROUTE, data, renewed["reply_csrf"]))
                    self.assertEqual(controls.allow(phone, self.shared, confirmed=True).state, "allowed")
                    replacement = self.bootstrap(page)[1]
                    self.assertTrue(replacement["reply_csrf"] != renewed["reply_csrf"])
                    self.assert_denied(self.send(page, REPLY_ROUTE, data, renewed["reply_csrf"]))
                    self.assert_denied(self.send(page, REPLY_ROUTE, data, replacement["reply_csrf"]))
                    self.assert_denied(self.send(page, SEND_ROUTE, data, replacement["send_csrf"]))
                    # Grant again near the original session idle deadline. The
                    # token can't outlive that deadline or renew it by itself.
                    expire = self.expiry(workspace, phone)
                    tick[0] = expire - 3
                    self.assertEqual(controls.allow(phone, self.shared, confirmed=True).state, "allowed")
                    short_status, short = self.bootstrap(page)
                    self.assertEqual(short_status, 200)
                    self.assertEqual(short["expires_at"], expire)
                    self.assertEqual(self.expiry(workspace, phone), expire)
                    tick[0] = expire
                    self.assert_denied(self.bootstrap(page))
                    self.assert_denied(self.send(page, SEND_ROUTE, data, short["send_csrf"]))
                    self.assertEqual(len(captured()), 1)

    def test_phone_composer_uses_bootstrap_without_injected_credentials_and_clears_on_revoke(self):
        entered, release = Event(), Event()
        stages = _SecondTapStages()
        def model(args):
            expected = args["messages"][-1]["content"] == host.LATE
            stages.provider(expected)
            if expected:
                entered.set()
                return 200 if release.wait(8) else 503
            return 200

        with _synthetic_provider(model) as (port, captured):
            with host.listen(self.cert, self.key, self.app, self.work, port) as (wire, workspace, controls):
                self.setup_mux(wire, workspace, controls, stages=stages)
                ctx, page = self.browser_view(wire)
                page.on("console", stages.browser)
                phone, _ = self.pair(ctx, page, wire, workspace)
                self.assertTrue(workspace.replace_status_scope(phone.device_id,
                                thread_ids=frozenset({self.shared}), confirmed=True))
                self.assertEqual(controls.allow(phone, self.shared, confirmed=True).state, "allowed")
                page.add_style_tag(content=(host.ROOT / "mobile_conversation_composer.css").read_text(encoding="utf8"))
                self.assertTrue(page.evaluate(MOUNT, {
                    "source": (host.ROOT / "mobile_conversation_composer.mjs").read_text(encoding="utf8"),
                    "boot": BOOTSTRAP_ROUTE, "marker": BOOTSTRAP_HEADER, "version": BOOTSTRAP_VALUE,
                    "csrf": BROWSER_CSRF_HEADER, "send": SEND_ROUTE, "read": REPLY_ROUTE,
                }))
                box = page.get_by_role("textbox", name="想接着说点什么？")
                button = page.get_by_role("button", name="发送", exact=True)
                box.fill(host.PROMPT)
                with page.expect_response(wire.chat.endpoint.origin + REPLY_ROUTE) as response:
                    button.tap()
                self.assertEqual(response.value.json(), {"text": _ANSWER})
                expect(page.locator("[data-el=reply]")).to_have_text(_ANSWER)
                page.get_by_role("button", name="继续提问").tap()
                box.fill(host.LATE)
                with page.expect_response(wire.chat.endpoint.origin + SEND_ROUTE) as refused:
                    try:
                        stages.arm()
                        button.tap()
                        if not entered.wait(5):
                            self.fail(f"second prompt did not reach expected provider input within 5s; "
                                      f"observed stage counts={stages.snapshot()}")
                        self.assertTrue(controls.revoke(phone, self.shared, confirmed=True))
                    finally:
                        release.set()
                self.assertEqual((refused.value.status, refused.value.json()), (403, host.DENIED))
                expect(box).to_be_disabled()
                expect(page.locator("[data-el=reply]")).to_have_text("")
                self.assertTrue(page.evaluate("document.cookie === '' && !localStorage.length && !sessionStorage.length"))
            self.assertEqual([request["messages"][-1]["content"] for _, request in captured()],
                             [host.PROMPT, host.LATE])
            self.assertNotIn(host.PRIVATE, str(captured()))
        self.assertEqual([(row["role"], row["text"]) for row in self.app.history(self.shared)],
                         [("user", host.PRIVATE), ("user", host.PROMPT), ("assistant", _ANSWER),
                          ("user", host.LATE)])
        self.assertEqual([row["text"] for row in self.app.history(self.other)], ["其他会话合成正文"])


class SecondTapStageTests(unittest.TestCase):
    def test_snapshot_keeps_only_fixed_stages_and_is_not_a_second_request(self):
        from types import SimpleNamespace
        stages = _SecondTapStages()
        calls = []
        def serve():
            calls.append(1)
            return SimpleNamespace(status=200, body="not for telemetry")
        stages.route(BOOTSTRAP_ROUTE, serve)
        stages.arm()
        answer = stages.route(BOOTSTRAP_ROUTE, serve)
        stages.route("/not-an-observed-route", serve)
        stages.browser(SimpleNamespace(type="debug", text="second:click"))
        stages.browser(SimpleNamespace(type="debug", text=answer.body))
        stages.provider(False)
        before = len(calls)
        expected = {"bootstrap:entered": 1, "bootstrap:200": 1, "second:click": 1, "provider:other": 1}
        self.assertEqual(stages.snapshot(), expected)
        self.assertEqual(stages.snapshot(), expected)
        self.assertEqual(len(calls), before)

    def test_raised_or_unexpected_status_remains_bounded_and_redacted(self):
        from types import SimpleNamespace
        stages = _SecondTapStages()
        stages.arm()
        def rejected():
            raise ValueError("private fixture detail")
        with self.assertRaises(ValueError):
            stages.route(SEND_ROUTE, rejected)
        stages.route(SEND_ROUTE, lambda: SimpleNamespace(status=503))
        stages.route(SEND_ROUTE, lambda: SimpleNamespace(status=403))
        self.assertEqual(stages.snapshot(), {"send:entered": 3, "send:raised": 1,
                                             "send:other": 1, "send:403": 1})
        for _ in range(50):
            stages.provider(True)
        self.assertEqual(stages.snapshot(), {"provider:expected": 32})


if __name__ == "__main__":
    unittest.main()

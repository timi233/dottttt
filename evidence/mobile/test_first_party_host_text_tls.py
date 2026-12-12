"""First-party paired browser -> TLS dispatch -> real local model HTTP adapter.

Run: PYTHONPATH=. CHROME=/path/to/verified/chromium python3 -B evidence/mobile/test_first_party_host_text_tls.py

All addresses are literal loopback and all text, certificates and pairings
are synthetic. The HTTP model endpoint synthesizes a response; the app's
actual adapter and persisted chat run unmocked. Only the static test document
and separate SEND-credential handoff are fixture-only.
"""
from contextlib import closing, contextmanager
from http.client import HTTPSConnection
import json
import os
from pathlib import Path
import re
import secrets
import ssl
from tempfile import TemporaryDirectory
from threading import Event, Thread
import unittest
from unittest.mock import patch
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright

from assistant_store import AssistantStore
from mobile_first_party_chat import (
    CSRF_HEADER, MAX_BODY_BYTES, REPLY_ROUTE, SEND_ROUTE, open_first_party_mobile_chat,
)
from mobile_loopback_text_provider import LoopbackMobileTextProvider
from mobile_model_live_consent import MobileModelLiveConsent
from mobile_model_owner_control import open_mobile_model_owner_control
from mobile_owner_workspace import open_mobile_owner_workspace
from mobile_readonly_protocol import (
    BROWSER_READ_HEADER, CLAIM_ROUTE, COOKIE_NAME, REDEEM_ROUTE,
    ReadOnlyMobileProtocol, TrustedMobileEndpoint,
)
from server import Workbench
from test_mobile_browser_origin_contract import OPENSSL, _make_tls_assets
from test_mobile_composer_continuation_tls import HTML, MOUNT
from test_mobile_local_provider_composed import _ANSWER, _synthetic_provider
from test_mobile_protocol_actual_tls_bridge import _Fixture, _Handler

ROOT = Path(__file__).resolve().parents[2]
PAGE = "/fixture/first-party-chat"
DENIED = {"status": "denied"}
LENGTH = re.compile(r"[1-9][0-9]{0,4}")
PROMPT = "这是一条手机发到电脑处理的合成问题。"
LATE = "这条合成回复必须在撤销之后丢弃。"
PRIVATE = "其他会话、早期内容和全局记忆不会送给模型。"


class Handler(_Handler):
    def _request(self):
        self.close_connection = True
        words = self.requestline.split(" ")
        wire = self.server
        if (len(words) != 3 or words[0] != self.command or words[2] != "HTTP/1.1"
                or self.client_address[0] != "127.0.0.1"
                or self._one("Host") != wire.chat.endpoint.authority
                or self._one("Transfer-Encoding") is not None or self._one("Expect") is not None):
            return self._deny()
        target = words[1]
        if target == PAGE and self.command == "GET" and not self._one("Content-Length"):
            body = HTML.encode("utf-8")
            return self._respond(200, (
                ("Content-Type", "text/html; charset=utf-8"),
                ("Content-Length", str(len(body))), ("Cache-Control", "no-store")), body)
        length = self._one("Content-Length")
        if (self.command != "POST" or type(length) is not str or not LENGTH.fullmatch(length)
                or int(length) > (128 if target in (CLAIM_ROUTE, REDEEM_ROUTE) else MAX_BODY_BYTES)):
            return self._deny()
        body = self.rfile.read(int(length))
        if len(body) != int(length):
            return self._deny()
        service = wire.pairing if target in (CLAIM_ROUTE, REDEEM_ROUTE) else wire.chat
        result = service.reply(received_on=wire.chat.endpoint, method=self.command,
                               raw_target=target, headers=tuple(self.headers.raw_items()), body=body)
        return self._respond(result.status, result.headers, result.body)

    do_GET = do_POST = do_OPTIONS = _request


@contextmanager
def listen(cert, key, assistant, work, model_port):
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.minimum_version = ssl.TLSVersion.TLSv1_2
    tls.load_cert_chain(cert, key)
    ready = Event()
    with _Fixture(tls) as wire:
        wire.RequestHandlerClass = Handler
        endpoint = TrustedMobileEndpoint(f"https://127.0.0.1:{wire.server_port}")
        ready.set()
        workspace = open_mobile_owner_workspace(enabled=True, assistant=assistant, workbench=work,
                private_transport_ready=ready.is_set, verify_private_directory=lambda _: True)
        try:
            consent = MobileModelLiveConsent(workspace._grants, endpoint=endpoint,
                                             binding_key=secrets.token_bytes(32), enabled=True)
            controls = open_mobile_model_owner_control(enabled=True, workspace=workspace, consent=consent)
            provider = LoopbackMobileTextProvider("synthetic-host", model_port, enabled=True,
                                                  timeout_seconds=10)
            wire.chat = open_first_party_mobile_chat(enabled=True, endpoint=endpoint,
                        assistant=assistant, owner_control=controls, local_model=provider)
            wire.pairing = ReadOnlyMobileProtocol(endpoint, workspace.transport)
            runner = Thread(target=wire.serve_forever, kwargs={"poll_interval": .02}, daemon=True)
            runner.start()
            try:
                yield wire, workspace, controls
            finally:
                ready.clear()
                wire.shutdown()
                runner.join(4)
                if runner.is_alive():
                    raise RuntimeError("synthetic host did not stop")
        finally:
            ready.clear()
            if not workspace.stop():
                raise RuntimeError("synthetic pairing did not stop")


class FirstPartyHostTextTLS(unittest.TestCase):
    def setUp(self):
        self.assertTrue(OPENSSL, "OpenSSL is required for the disposable TLS fixture")
        folder = Path(self.enterContext(TemporaryDirectory(prefix="dot-first-party-chat-")))
        self.cert, self.key, self.pin = _make_tls_assets(folder)
        self.db = folder / "assistant.sqlite"
        self.app = self.enterContext(_closing(self.db))
        self.work = Workbench(self.db)
        self.addCleanup(self.work.close)
        self.shared = self.app.new_thread("明确配对的合成会话")["id"]
        self.other = self.app.new_thread("独立合成会话")["id"]
        self.app.append(self.shared, "user", PRIVATE + " 当前会话。")
        self.app.append(self.other, "user", PRIVATE + " 独立会话。")
        self.app.save_memory(PRIVATE)

    def history(self, thread):
        return [(row["role"], row["text"]) for row in self.app.history(thread)]

    def post(self, wire, route, device, payload, extra=()):
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        trust = ssl.create_default_context(cafile=str(self.cert))
        with closing(HTTPSConnection("127.0.0.1", wire.server_port, context=trust, timeout=5)) as http:
            http.putrequest("POST", route, skip_accept_encoding=True)
            http.putheader("Content-Length", str(len(raw)))
            http.putheader("Content-Type", "application/json")
            http.putheader("Origin", wire.chat.endpoint.origin)
            http.putheader("Cookie", COOKIE_NAME + "=" + device.session_secret)
            http.putheader(CSRF_HEADER, device.csrf_secret)
            for key, value in extra:
                http.putheader(key, value)
            http.endheaders(raw)
            result = http.getresponse()
            self.assertEqual(result.getheader("Cache-Control"), "no-store")
            self.assertIsNone(result.getheader("Set-Cookie"))
            return result.status, json.loads(result.read())

    def pair_programmatic(self, workspace):
        invite = workspace.pairing.new_invitation(confirmed=True)
        claim = workspace.transport.claim(invite.secret, origin_acceptable=True)
        self.assertTrue(workspace.pairing.approve(workspace.pairing.snapshot().comparison,
                                                  claim.comparison_code))
        device = workspace._sessions.redeem_claim(claim.claim_secret)
        self.assertTrue(workspace.replace_status_scope(device.device_id,
                        thread_ids=frozenset({self.shared}), confirmed=True))
        phone, = (phone for phone in workspace.pairing.snapshot().phones
                  if phone.device_id == device.device_id)
        return device, phone

    def allow_with_test_handoff(self, control, phone):
        """Observe the local consent receipt without exposing it on a route."""
        receipts = []
        real_grant = control._consent.grant_send
        def retain_synthetic_material(*args, **kwargs):
            receipt = real_grant(*args, **kwargs)
            if receipt is not None:
                receipts.append(receipt)
            return receipt
        with patch.object(control._consent, "grant_send", retain_synthetic_material):
            self.assertEqual(control.allow(phone, self.shared, confirmed=True).state, "allowed")
        receipt, = receipts
        return receipt.reference

    def test_scope_and_request_framing_and_replay_via_tls(self):
        self.assertIsNone(open_first_party_mobile_chat(endpoint=object(), local_model=object()))
        with _synthetic_provider(lambda _: 200) as (port, captured):
            with listen(self.cert, self.key, self.app, self.work, port) as (wire, workspace, control):
                device, phone = self.pair_programmatic(workspace)
                expected = (403, DENIED)
                data = {"thread_id": self.shared, "operation_id": str(uuid4()),
                        "prompt": PROMPT, "consent_reference": "f" * 64}
                self.assertEqual(self.post(wire, SEND_ROUTE, device, data), expected)
                self.assertEqual(captured(), ())
                data["consent_reference"] = self.allow_with_test_handoff(control, phone)
                for route, payload, extra in (
                        (SEND_ROUTE + "?", data, ()),
                        (SEND_ROUTE, data | {"thread_id": self.other}, ()),
                        (SEND_ROUTE, data | {"prior_user_texts": []}, ()),
                        (SEND_ROUTE, data, (("Origin", wire.chat.endpoint.origin),)),
                        (SEND_ROUTE, data, ((CSRF_HEADER, device.csrf_secret),)),
                        (SEND_ROUTE, data, ((BROWSER_READ_HEADER, "v1"),)),
                        (SEND_ROUTE, data, (("Sec-Fetch-Site", "cross-site"),)),
                        (REPLY_ROUTE, data, ()),
                ):
                    self.assertEqual(self.post(wire, route, device, payload, extra), expected)
                self.assertEqual(captured(), ())
                self.assertEqual(self.post(wire, SEND_ROUTE, device, data), (200, {"state": "complete"}))
                self.assertEqual(self.post(wire, SEND_ROUTE, device, data), (200, {"state": "complete"}))
                self.assertEqual(self.post(wire, REPLY_ROUTE, device, data | {"prompt": "错配"}), expected)
                self.assertEqual(self.post(wire, REPLY_ROUTE, device, data), (200, {"text": _ANSWER}))
                # Even another separately authorized phone on the same thread
                # cannot adopt the earlier operation or read its reply.
                other_device, other_phone = self.pair_programmatic(workspace)
                other_ref = self.allow_with_test_handoff(control, other_phone)
                self.assertEqual(self.post(wire, REPLY_ROUTE, other_device, data), expected)
                self.assertEqual(self.post(wire, REPLY_ROUTE, other_device,
                                           data | {"consent_reference": other_ref}), expected)
                self.assertEqual(self.post(wire, SEND_ROUTE, other_device,
                                           data | {"consent_reference": other_ref}), expected)
                self.assertTrue(control.revoke(phone, self.shared, confirmed=True))
                self.assertEqual(self.post(wire, REPLY_ROUTE, device, data), expected)
                fresh = self.allow_with_test_handoff(control, phone)
                self.assertNotEqual(fresh, data["consent_reference"])
                self.assertEqual(self.post(wire, REPLY_ROUTE, device,
                                           data | {"consent_reference": fresh}), expected)
            (path, request), = captured()
            self.assertEqual(path, "/v1/chat/completions")
            self.assertEqual(request["messages"][1:], [{"role": "user", "content": PROMPT}])
            self.assertNotIn(PRIVATE, str(request))
        self.assertEqual(self.history(self.shared), [("user", PRIVATE + " 当前会话。"),
                                                    ("user", PROMPT), ("assistant", _ANSWER)])
        self.assertEqual(self.history(self.other), [("user", PRIVATE + " 独立会话。")])
        with _closing(self.db) as restarted:
            self.assertEqual([(m["role"], m["text"]) for m in restarted.history(self.shared)],
                             self.history(self.shared))

    def test_phone_view_pair_send_with_local_http_and_revoke_during_processing(self):
        chrome = os.environ.get("CHROME")
        self.assertTrue(chrome and Path(chrome).is_file(), "CHROME must point to verified local Chromium")
        playwright = self.enterContext(sync_playwright())
        browser = playwright.chromium.launch(executable_path=chrome, args=[
            "--disable-background-networking", "--disable-quic",
            f"--ignore-certificate-errors-spki-list={self.pin}",
        ])
        self.addCleanup(browser.close)
        phone_browser = browser.new_context(viewport={"width": 390, "height": 844},
                                             is_mobile=True, has_touch=True, service_workers="block")
        self.addCleanup(phone_browser.close)
        model_busy, release = Event(), Event()
        def model(payload):
            if payload["messages"][-1]["content"] == LATE:
                model_busy.set()
                return 200 if release.wait(8) else 503
            return 200

        with _synthetic_provider(model) as (port, captured):
            with listen(self.cert, self.key, self.app, self.work, port) as (wire, workspace, control):
                page = phone_browser.new_page()
                page.goto(wire.chat.endpoint.origin + PAGE, wait_until="domcontentloaded")
                self.assertTrue(page.evaluate("isSecureContext"))
                def post(route, data):
                    return page.evaluate("""async ([route, data]) => {
                        const res = await fetch(route, {method: 'POST', mode: 'same-origin',
                           headers: {'Content-Type':'application/json'}, body: JSON.stringify(data)});
                        return [res.status, await res.json()];
                    }""", [route, data])

                invite = workspace.pairing.new_invitation(confirmed=True)
                status, claim = post(CLAIM_ROUTE, {"invite": invite.secret})
                self.assertEqual(status, 200)
                self.assertEqual(post(REDEEM_ROUTE, {"claim": claim["claim"]}), [403, DENIED])
                self.assertTrue(workspace.pairing.approve(workspace.pairing.snapshot().comparison, claim["code"]))
                records = []
                actual_redeem = workspace._sessions.redeem_claim
                def retain_synthetic_material(secret):
                    result = actual_redeem(secret)
                    if result is not None:
                        records.append(result)
                    return result
                # Only the test inspects the private return. The real wire
                # route still returns only paired status and an HttpOnly cookie.
                with patch.object(workspace._sessions, "redeem_claim", retain_synthetic_material):
                    self.assertEqual(post(REDEEM_ROUTE, {"claim": claim["claim"]}), [200, {"state": "paired"}])
                device, = records
                phone, = workspace.pairing.snapshot().phones
                cookie, = phone_browser.cookies([wire.chat.endpoint.origin])
                self.assertEqual((cookie["name"], cookie["httpOnly"], cookie["secure"]), (COOKIE_NAME, True, True))
                self.assertTrue(workspace.replace_status_scope(device.device_id,
                                thread_ids=frozenset({self.shared}), confirmed=True))
                self.assertEqual(control.allow(phone, self.shared, confirmed=False).state, "unavailable")
                reference = self.allow_with_test_handoff(control, phone)
                page.add_style_tag(content=(ROOT / "mobile_conversation_composer.css").read_text(encoding="utf-8"))
                page.evaluate(MOUNT, {
                    "source": (ROOT / "mobile_conversation_composer.mjs").read_text(encoding="utf-8"),
                    "scope": self.shared, "csrf": device.csrf_secret, "reference": reference,
                    "header": CSRF_HEADER, "submit": SEND_ROUTE, "read": REPLY_ROUTE,
                })
                textbox = page.get_by_role("textbox", name="想接着说点什么？")
                send = page.get_by_role("button", name="发送", exact=True)
                expect(textbox).to_be_disabled()
                page.evaluate("activateSyntheticComposer()")
                textbox.fill(PROMPT)
                with page.expect_response(wire.chat.endpoint.origin + REPLY_ROUTE) as reply:
                    send.tap()
                self.assertEqual(reply.value.json(), {"text": _ANSWER})
                expect(page.locator("[data-el=reply]")).to_have_text(_ANSWER)
                page.get_by_role("button", name="继续提问").tap()
                textbox.fill(LATE)
                with page.expect_response(wire.chat.endpoint.origin + SEND_ROUTE) as rejected:
                    try:
                        send.tap()
                        self.assertTrue(model_busy.wait(5), "local HTTP model not reached")
                        self.assertTrue(control.revoke(phone, self.shared, confirmed=True))
                    finally:
                        release.set()
                self.assertEqual(rejected.value.status, 403)
                self.assertEqual(rejected.value.json(), DENIED)
                expect(textbox).to_be_disabled()
                expect(page.locator("[data-el=reply]")).to_have_text("")
                self.assertTrue(page.evaluate("document.cookie === '' && !localStorage.length && !sessionStorage.length"))
            self.assertEqual([p["messages"][-1]["content"] for _, p in captured()], [PROMPT, LATE])
            self.assertTrue(all(PRIVATE not in str(p) for _, p in captured()))
        self.assertEqual(self.history(self.shared), [("user", PRIVATE + " 当前会话。"),
                   ("user", PROMPT), ("assistant", _ANSWER), ("user", LATE)])
        self.assertEqual(self.history(self.other), [("user", PRIVATE + " 独立会话。")])


@contextmanager
def _closing(db):
    assistant = AssistantStore(db)
    try:
        yield assistant
    finally:
        assistant.close()


if __name__ == "__main__":
    unittest.main()

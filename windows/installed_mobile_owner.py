"""One cross-surface owner witness; only called by the disposable frozen runner.

The native Tk code is the installed CArchive script and PYZ, run by the
test interpreter. This is not an opt-in route in ordinary Dottttt.exe.
"""
from base64 import urlsafe_b64decode
from contextlib import closing
import gc
from hashlib import sha256
from http.client import HTTPConnection
import os
from pathlib import Path
import socket
import sqlite3
from tempfile import TemporaryDirectory
from threading import Lock
from time import monotonic, time
from traceback import extract_tb
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright

from assistant_store import AssistantStore
from mobile_first_party_chat import SEND_ROUTE
from mobile_first_party_send_bootstrap import BOOTSTRAP_HEADER, BOOTSTRAP_ROUTE, BROWSER_CSRF_HEADER
from mobile_readonly_protocol import COOKIE_NAME
from mobile_sessions import _digest
from server import DesktopMobileLoopback
from test_mobile_browser_origin_contract import OPENSSL, _make_tls_assets
from test_mobile_first_party_pair_page_tls import ActualPairingPageTLS
from test_mobile_local_provider_composed import _ANSWER, _synthetic_provider
from test_windows_launcher_mobile_owner import _fixture_startup
import windows_launcher as launcher


APPROVED = "合成验收：选定的本机对话"
OTHER = "合成验收：不共享的本机对话"
PRIVATE = "合成仅桌面正文 PRIVATE-FIXTURE-CHECK"
PROMPT = "合成手机续聊，仅向选定的本机对话提交"
WITHHELD = "撤回后禁止处理的合成消息"
DENIED = (403, {"status": "denied"})


class InstalledOwnerBrowser(TestCase):
    press_claim = ActualPairingPageTLS.press_claim
    press_redeem = ActualPairingPageTLS.press_redeem
    post = ActualPairingPageTLS.post

    def desktop_http(self, port, method, path, body=None):
        with closing(HTTPConnection("127.0.0.1", port, timeout=2)) as conn:
            conn.request(method, path, body, {"Content-Type": "application/json"} if body else {})
            response = conn.getresponse()
            response.read(4096)
            return response.status

    def browser_flow(self, app, host, browser, shared, other, calls, steps):
        with closing(browser.new_context(viewport={"width": 390, "height": 844},
                                          is_mobile=True, has_touch=True, service_workers="block")) as context:
            foreign = []
            def route(request):
                if request.request.url.startswith(host.origin + "/"):
                    request.continue_()
                else:
                    foreign.append(True)
                    request.abort()
            context.route("**/*", route)
            page = context.new_page()
            page.set_default_timeout(8_000)
            app.activate(shared)
            app.mobile_button.invoke()
            panel = app._mobile_dialog
            panel.update_idletasks()
            self.assertTrue(panel.winfo_viewable())
            self.assertEqual(panel.title(), "手机与设备")
            self.assertTrue(panel._invite_button.instate(["!disabled"]))
            response = page.goto(host.origin + "/mobile/pair/", wait_until="domcontentloaded")
            self.assertEqual(response.status, 200)
            self.assertTrue(page.evaluate("isSecureContext"))
            expect(page.get_by_role("heading", name="连接你的电脑")).to_be_visible()
            with patch("tkinter.messagebox.askyesno", return_value=True) as review:
                panel._invite_button.invoke()
                self.assertEqual(review.call_args.kwargs["default"], "no")
            self.assertTrue(panel._invite_secret.get())
            self.assertEqual(self.press_claim(page, host, panel._invite_secret.get())[0], 200)
            code = page.locator("#comparison-code").inner_text()
            panel._refresh()
            self.assertTrue(panel._desk_code.get() == "本机显示：" + code)
            self.assertEqual(panel._invite_secret.get(), "")
            panel._phone_code.set(str((int(code) + 1) % 1_000_000).zfill(6))
            panel._approve_button.invoke()
            self.assertIn("没有配对", panel._notice.get())
            self.assertEqual(self.press_redeem(page, host), 403)
            self.assertEqual(context.cookies([host.origin]), [])
            panel._phone_code.set(code)
            panel._approve_button.invoke()
            self.assertEqual(self.press_redeem(page, host), 200)
            page.wait_for_url(host.origin + "/mobile/chat/")
            expect(page.get_by_text("未获得续聊权限", exact=True)).to_be_visible()
            cookie, = context.cookies([host.origin])
            self.assertEqual((cookie["name"], cookie["httpOnly"], cookie["secure"], cookie["sameSite"]),
                             (COOKIE_NAME, True, True, "Strict"))
            panel._refresh()
            phone, = host.pairing.snapshot().phones
            steps.append("native real pairing")

            def bootstrap():
                return self.post(page, BOOTSTRAP_ROUTE, {}, {BOOTSTRAP_HEADER: "v1"})

            self.assertEqual(bootstrap(), DENIED)
            with patch("tkinter.messagebox.askyesno", return_value=True) as review:
                panel._share_buttons[phone.device_id].invoke()
                self.assertIn(APPROVED, review.call_args.args[1])
                self.assertNotIn(OTHER, review.call_args.args[1])
            self.assertEqual(host.owner_controls.snapshot(phone, shared).state, "available")
            self.assertEqual(host.owner_controls.snapshot(phone, other).state, "not_shared")
            self.assertEqual(bootstrap(), DENIED)
            self.assertEqual(calls(), ())
            app.activate(other)
            panel._thread_buttons[phone.device_id].invoke()
            self.assertIsNone(panel._thread_dialog)
            self.assertEqual(bootstrap(), DENIED)
            app.activate(shared)
            panel._thread_buttons[phone.device_id].invoke()
            consent = panel._thread_dialog
            self.assertIsNotNone(consent)
            consent.update_idletasks()
            self.assertTrue(consent.winfo_viewable())
            with patch("tkinter.messagebox.askyesno", return_value=True) as review:
                consent._allow_button.invoke()
                self.assertEqual(review.call_args.kwargs["default"], "no")
                self.assertIn(APPROVED, review.call_args.args[1])
                self.assertNotIn(OTHER, review.call_args.args[1])
            self.assertEqual(host.owner_controls.snapshot(phone, shared).state, "allowed")
            self.assertEqual(host.owner_controls.snapshot(phone, other).state, "not_shared")
            steps.append("scoped native status and send authorization")

            page.get_by_role("button", name="检查连接", exact=True).tap()
            box = page.get_by_role("textbox", name="想接着说点什么？")
            expect(box).to_be_enabled()
            box.fill(PROMPT)
            with page.expect_request(lambda item: item.url == host.origin + SEND_ROUTE
                                     and item.method == "POST") as submitted:
                page.get_by_role("button", name="发送", exact=True).tap()
            # Capture the actual browser's already admitted synchronizer, in
            # memory only. Never log it, mint a replacement or inject a fake
            # session. The old proof must remain fresh in the negative control;
            # expiry alone would not prove that native withdrawal fenced it.
            first = submitted.value
            stale_send = first.header_value(BROWSER_CSRF_HEADER)
            self.assertTrue(type(stale_send) is str and len(stale_send) == 66,
                            "missing actual browser SEND proof")
            wire_token = urlsafe_b64decode(stale_send + "==")
            self.assertTrue(len(wire_token) == 49 and wire_token[:1] == b"\x01",
                            "unexpected browser SEND proof envelope")
            expires = int.from_bytes(wire_token[9:17], "big")
            sent_body = first.post_data_json
            self.assertEqual(set(sent_body), {"thread_id", "operation_id", "prompt"})
            self.assertEqual((sent_body["thread_id"], sent_body["prompt"]), (shared, PROMPT))
            expect(page.locator("[data-el=reply]")).to_have_text(_ANSWER)
            (model_route, request), = calls()
            self.assertEqual(model_route, "/v1/chat/completions")
            self.assertEqual(request["messages"][1:], [{"role": "user", "content": PROMPT}])
            self.assertNotIn(PRIVATE, page.content())
            self.assertTrue(page.evaluate("document.cookie === '' && !localStorage.length && !sessionStorage.length"))
            steps.append("one bounded browser continuation")

            with patch("tkinter.messagebox.askyesno", return_value=True):
                consent._revoke_button.invoke()
            self.assertEqual(host.owner_controls.snapshot(phone, shared).state, "available")
            self.assertEqual(bootstrap(), DENIED)
            # Current ordinary phone UI checks authorization on the explicit
            # continuation BEFORE it invites a new draft. Require the real
            # empty preflight denial and scrub, with no UI-generated SEND.
            continuation = []
            def observe(request):
                if request.method == "POST" and request.url.startswith(host.origin + "/"):
                    continuation.append(request.url.removeprefix(host.origin))
            page.on("request", observe)
            try:
                with page.expect_response(lambda item: item.url == host.origin + BOOTSTRAP_ROUTE
                                          and item.request.method == "POST") as checked:
                    page.get_by_role("button", name="继续提问", exact=True).tap()
                self.assertEqual((checked.value.status, checked.value.json()), DENIED)
                self.assertEqual(checked.value.request.post_data_json, {})
                expect(page.locator("#connection-title")).to_have_text("续聊权限或回复未能确认")
                expect(box).to_be_disabled()
                expect(box).to_have_value("")
                expect(page.get_by_role("button", name="发送", exact=True)).to_be_disabled()
                expect(page.locator("[data-el=question]")).to_have_text("")
                expect(page.locator("[data-el=reply]")).to_have_text("")
                expect(page.locator("[data-el=previousReply]")).to_have_text("")
                self.assertEqual(continuation, [BOOTSTRAP_ROUTE])
                self.assertEqual(len(calls()), 1)
            finally:
                page.remove_listener("request", observe)

            # Independent hostile-client negative control: a new operation
            # with the same still-fresh proof from the actual first SEND.
            # This goes through the real same-origin TLS server and paired
            # cookie even though the stock UI correctly refuses to send.
            late_id = str(uuid4())
            self.assertNotEqual(late_id, sent_body["operation_id"])
            self.assertTrue(time() < expires, "revocation control proof expired before request")
            resolution, guard = [], Lock()
            original_resolve = host._server.chat._resolve
            def observe_resolve(db, *, action, session_digest, browser_csrf):
                result = original_resolve(db, action=action, session_digest=session_digest,
                                          browser_csrf=browser_csrf)
                # A pass-through observation of the real resolver: it is
                # reached only after the server accepted the HTTP/body/scope
                # framing. Keep just booleans, never the proof/session value.
                if action == SEND_ROUTE:
                    with guard:
                        resolution.append((session_digest == _digest("session", cookie["value"]),
                                           browser_csrf == stale_send, result is None))
                return result

            envelope = {"thread_id": shared, "operation_id": late_id, "prompt": WITHHELD}
            with patch.object(host._server.chat, "_resolve", new=observe_resolve):
                # Match the stock phone fetch policy. Without strict-origin,
                # some WebKit engines omit Origin and the parser may deny
                # before the revoked-owner resolver is even reached.
                status, caching, result = page.evaluate('''async ([route, data, headers]) => {
                    const r = await fetch(route, {method:'POST', mode:'same-origin',
                        credentials:'same-origin', cache:'no-store', redirect:'error',
                        referrerPolicy:'strict-origin',
                        headers:{'Content-Type':'application/json',...headers},
                        body: JSON.stringify(data)});
                    return [r.status, r.headers.get('Cache-Control'), await r.json()];
                }''', [SEND_ROUTE, envelope, {BROWSER_CSRF_HEADER: stale_send}])
            self.assertEqual((status, caching, result), (403, "no-store", DENIED[1]))
            with guard:
                self.assertEqual(resolution, [(True, True, True)])
            self.assertTrue(time() < expires, "revocation control proof expired during request")
            expect(box).to_be_disabled()
            expect(box).to_have_value("")
            self.assertEqual(len(calls()), 1)
            self.assertEqual(host.pairing.snapshot().phones, (phone,))
            self.assertFalse(foreign, "the phone UI requested a foreign destination")
            steps.append("native revoke fenced live browser grant")

    def test_native_owner_and_paired_browser(self):
        chrome = os.environ.get("CHROME")
        self.assertTrue(chrome and Path(chrome).is_file() and OPENSSL, "test Edge/OpenSSL are required")
        path = Path(self.enterContext(TemporaryDirectory(prefix="dot-frozen-owner-"))).resolve(strict=True)
        cert, key, pin = _make_tls_assets(path)
        if os.name != "nt":
            key.chmod(0o600)
        db = path / "assistant.sqlite"
        with closing(AssistantStore(db)) as store:
            shared = store.new_thread(APPROVED)["id"]
            other = store.new_thread(OTHER)["id"]
            store.append(other, "user", PRIVATE)
        companion = path / (".dot-mobile-" + sha256(os.fsencode(os.path.normcase(str(db)))).hexdigest()[:24])
        # Test-owned path attestation only, not production Windows ACL evidence.
        def fixture_directory(selected):
            return Path(selected) in (path, companion)

        host_seen, desktop_ports, steps, errors = [], [], [], []
        approved = DesktopMobileLoopback(shared, cert, key, host_seen.append,
                                         verify_private_directory=fixture_directory)
        self.addCleanup(gc.collect)
        runtime = self.enterContext(sync_playwright())
        browser = runtime.chromium.launch(executable_path=chrome, args=[
            "--disable-background-networking", "--disable-quic",
            f"--ignore-certificate-errors-spki-list={pin}",
        ])
        self.addCleanup(browser.close)
        original_gui = launcher.run_gui

        def exercise_gui(port, web, *, root, mobile_owner):
            desktop_ports.append(port)
            deadline = monotonic() + 10
            def step():
                try:
                    app = mobile_owner._window() if mobile_owner._window is not None else None
                    if (app is None or not app.thread_rows) and monotonic() < deadline:
                        root.after(20, step)
                        return
                    self.assertIsNotNone(app)
                    self.assertTrue(app.thread_rows)
                    (host,) = host_seen
                    self.assertIs(mobile_owner._assistant, host._server.chat._chat._assistant)
                    self.assertEqual(host._server.server_address[0], "127.0.0.1")
                    self.assertNotEqual(host._server.server_address[1], port)
                    self.assertEqual(self.desktop_http(port, "GET", "/mobile/pair/"), 404)
                    self.assertEqual(self.desktop_http(port, "POST", BOOTSTRAP_ROUTE, "{}"), 404)
                    self.browser_flow(app, host, browser, shared, other, calls, steps)
                except Exception as exc:
                    # Never dump provider text, pairing secrets or a Playwright call log.
                    points = [frame.lineno for frame in extract_tb(exc.__traceback__)
                              if Path(frame.filename).name == "installed_mobile_owner.py"]
                    errors.append(f"{type(exc).__name__}:{points[-1] if points else 'external'}")
                root.quit()
            root.after(0, step)
            original_gui(port, web, root=root, mobile_owner=mobile_owner)

        with _synthetic_provider(lambda _: 200) as (model_port, calls):
            with _fixture_startup(self), patch.object(launcher, "run_gui", side_effect=exercise_gui):
                launcher.run_trusted_mobile_desktop(
                    db, approved=approved, port=0, model="synthetic",
                    model_url=f"http://127.0.0.1:{model_port}/v1/chat/completions")
            self.assertFalse(errors, f"owner browser check ended after {steps}: {errors}")
            self.assertEqual(len(calls()), 1)
        self.assertEqual(len(steps), 4)
        (host,), (desktop_port,) = host_seen, desktop_ports
        self.assertFalse(host._ready.is_set())
        self.assertEqual(host.pairing.snapshot().phones, ())
        session_db = companion / "sessions.sqlite"
        with closing(sqlite3.connect(session_db.as_uri() + "?mode=ro", uri=True)) as read:
            self.assertEqual(read.execute("SELECT count(*) FROM mobile_device").fetchone(), (0,))
        for port in (desktop_port, host._server.server_address[1]):
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
                probe.settimeout(2)
                self.assertNotEqual(probe.connect_ex(("127.0.0.1", port)), 0)
        with closing(AssistantStore(db)) as store:
            self.assertEqual([(row["role"], row["text"]) for row in store.history(shared)],
                             [("user", PROMPT), ("assistant", _ANSWER)])
            self.assertEqual([row["text"] for row in store.history(other)], [PRIVATE])

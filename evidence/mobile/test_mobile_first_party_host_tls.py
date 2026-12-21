"""Actual opt-in host -> actual Chromium mobile page -> loopback model adapter.

CHROME=/path/to/verified/chromium PYTHONPATH=. python3 -B evidence/mobile/test_mobile_first_party_host_tls.py

The production first-party listener serves the assets and its exact private
routes; no test listener wrapper, browser-injected SEND credentials, real
phone, account, or relay. Only the certificate and model reply are synthetic.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from hashlib import sha256
from http.client import HTTPException, HTTPSConnection
import json
import os
from pathlib import Path
import re
import socket
import ssl
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
import unittest

from playwright.sync_api import Error as BrowserError, expect, sync_playwright

from assistant_store import AssistantStore
from mobile_first_party_chat import REPLY_ROUTE, SEND_ROUTE
from mobile_first_party_host import (
    MAX_WORKERS, READ_BUDGET_SECONDS, open_first_party_mobile_host,
)
from mobile_first_party_send_bootstrap import BOOTSTRAP_HEADER, BOOTSTRAP_ROUTE
from mobile_loopback_text_provider import LoopbackMobileTextProvider
from mobile_readonly_protocol import CLAIM_ROUTE, COOKIE_NAME, REDEEM_ROUTE
from server import Workbench
from test_mobile_browser_origin_contract import OPENSSL, _make_tls_assets
from test_mobile_local_provider_composed import _ANSWER, _synthetic_provider


ROOT = Path(__file__).resolve().parents[2]
PAGE = "/mobile/chat/"
DENIED = {"status": "denied"}
_PHONE_ASSET_FILES = {
    PAGE: "mobile_first_party_phone.html",
    PAGE + "mobile_first_party_phone.mjs": "mobile_first_party_phone.mjs",
    PAGE + "mobile_conversation_composer.mjs": "mobile_conversation_composer.mjs",
    PAGE + "mobile_first_party_phone.css": "mobile_first_party_phone.css",
    PAGE + "mobile_conversation_composer.css": "mobile_conversation_composer.css",
}
_BOOT_TIMEOUT_MS = 14_000  # Asset load + the browser module's own 8.5-second bootstrap budget.
_PHONE_PHASES = {
    "等待连接电脑": "document-only", "正在检查连接": "checking",
    "未获得续聊权限": "denied", "暂时联系不上电脑": "offline",
    "需要电脑提供的私有链接": "insecure", "已核对当前会话": "ready",
}
_NET_ERROR = re.compile(r"net::ERR_[A-Z0-9_]{1,48}")
LATE = "这是关停前抵达电脑的合成消息。"
HIDDEN = "别的会话正文应始终留在电脑。"
PROMPT = "这条消息经过真实的第一方 HTTPS 监听。"


class FirstPartyListenerTLS(unittest.TestCase):
    def setUp(self):
        self.assertTrue(OPENSSL, "OpenSSL is required for the disposable certificate")
        folder = Path(self.enterContext(TemporaryDirectory(prefix="dot-first-party-listener-")))
        self.cert, self.key, self.pin = _make_tls_assets(folder)
        self.db = folder / "assistant.sqlite"
        self.app = self.enterContext(closing(AssistantStore(self.db)))
        self.work = self.enterContext(closing(Workbench(self.db)))
        self.shared = self.app.new_thread("已选择的合成对话")["id"]
        self.other = self.app.new_thread("仅桌面可见的合成会话")["id"]
        self.app.append(self.other, "user", HIDDEN)
        self.app.save_memory("合成长期记忆，不传给手机模型")
        self.trust = ssl.create_default_context(cafile=str(self.cert))

    def open(self, port, **extra):
        options = dict(enabled=True, assistant=self.app, workbench=self.work,
                       thread_id=self.shared, local_model=LoopbackMobileTextProvider(
                           "synthetic", port, enabled=True, timeout_seconds=12),
                       cert_file=self.cert, key_file=self.key, verify_private_directory=lambda _path: True)
        return open_first_party_mobile_host(**(options | extra))

    @staticmethod
    def port(host):
        return int(host.origin.rsplit(":", 1)[1])

    def browser(self, host, width):
        chrome = os.environ.get("CHROME")
        self.assertTrue(chrome and Path(chrome).is_file(), "CHROME must name verified Chromium")
        playwright = self.enterContext(sync_playwright())
        browser = playwright.chromium.launch(executable_path=chrome, args=[
            "--disable-background-networking", "--disable-quic",
            f"--ignore-certificate-errors-spki-list={self.pin}",
        ])
        self.addCleanup(browser.close)
        context = self.enterContext(closing(browser.new_context(
            viewport={"width": width, "height": 844}, is_mobile=True, has_touch=True, service_workers="block")))
        page = context.new_page()
        expected = {(host.origin + path, "GET"): path for path in _PHONE_ASSET_FILES}
        expected[host.origin + BOOTSTRAP_ROUTE, "POST"] = BOOTSTRAP_ROUTE
        started, observed, failed = set(), {}, {}

        def request_path(request):
            return expected.get((request.url, request.method))

        def on_request(request):
            if path := request_path(request):
                started.add(path)

        def on_response(response):
            if path := request_path(response.request):
                observed[path] = response

        def on_failed(request):
            if path := request_path(request):
                reason = request.failure or ""
                failed[path] = reason if _NET_ERROR.fullmatch(reason) else "request-failed"

        page.on("request", on_request)
        page.on("response", on_response)
        page.on("requestfailed", on_failed)
        try:
            # The browser itself issues bootstrap after its real ES module
            # graph loads. A 200 navigation alone does not establish this.
            with page.expect_response(lambda item: request_path(item.request) == BOOTSTRAP_ROUTE,
                                      timeout=_BOOT_TIMEOUT_MS) as initial_bootstrap:
                response = page.goto(host.origin + PAGE, wait_until="domcontentloaded",
                                     timeout=_BOOT_TIMEOUT_MS)
            self.assertIsNotNone(response, "first-party navigation returned no response")
            self.assertEqual(response.status, 200)
            self.assertIn("frame-ancestors 'none'", response.headers.get("content-security-policy", ""))
            self.assertTrue(page.evaluate("isSecureContext"))
            for path, filename in _PHONE_ASSET_FILES.items():
                asset = observed.get(path)
                self.assertIsNotNone(asset, "missing browser response for " + path)
                self.assertEqual(asset.status, 200, path)
                self.assertEqual(asset.headers.get("cache-control"), "no-store", path)
                expected_file = (ROOT / filename).read_bytes()
                if path == PAGE and getattr(host, "attachment_controls", None) is not None:
                    marker = b'data-attachment-panel="off"'
                    self.assertEqual(expected_file.count(marker), 1)
                    expected_file = expected_file.replace(marker, b'data-attachment-panel="on"', 1)
                self.assertEqual(asset.headers.get("content-length"), str(len(expected_file)), path)
                # Corroborate exact bytes through the same immutable
                # listener's bounded raw TLS GET. CDP body retrieval is not
                # a bounded operation on the browser's closed connections.
                try:
                    code, raw_headers, raw_asset = self.raw(host, "GET", path)
                except (OSError, HTTPException) as exc:
                    raise AssertionError(f"bounded TLS asset check at {path}: {type(exc).__name__}") from None
                self.assertEqual(code, 200, path)
                self.assertEqual(raw_headers.get("Content-Type"), asset.headers.get("content-type"), path)
                self.assertEqual(sha256(raw_asset).hexdigest(), sha256(expected_file).hexdigest(), path)
            bootstrap = initial_bootstrap.value
            self.assertEqual(bootstrap.status, 403)
            self.assertEqual(bootstrap.headers.get("cache-control"), "no-store")
            self.assertEqual(bootstrap.headers.get("content-type"), "application/json")
            self.assertEqual(bootstrap.headers.get("content-length"),
                             str(len(json.dumps(DENIED, separators=(",", ":")))))
            expect(page.get_by_text("未获得续聊权限", exact=True)).to_be_visible()
        except (AssertionError, BrowserError) as exc:
            try:
                label = page.locator("#connection-title").text_content(timeout=300)
                phase = _PHONE_PHASES.get(label, "unknown")
            except BrowserError:
                phase = "unreadable"
            # Fixed paths, status codes, network classes and known UI phases
            # only: do not dump request/response bodies, cookies or credentials.
            paths = tuple(_PHONE_ASSET_FILES) + (BOOTSTRAP_ROUTE,)
            summary = {path: failed.get(path) or (observed[path].status if path in observed
                       else "pending" if path in started else "not requested") for path in paths}
            raise AssertionError(f"pre-pair browser startup: phase={phase}; routes={summary}") from exc
        finally:
            page.remove_listener("request", on_request)
            page.remove_listener("response", on_response)
            page.remove_listener("requestfailed", on_failed)
        return context, page

    def post(self, page, route, data, headers=None):
        status, caching, response = page.evaluate("""async ([route, data, headers]) => {
            const r = await fetch(route, {method:'POST', mode:'same-origin', credentials:'same-origin',
                    cache:'no-store', headers:{'Content-Type':'application/json',...headers},
                    body: JSON.stringify(data)});
            return [r.status, r.headers.get('Cache-Control'), await r.json()];
        }""", [route, data, headers or {}])
        self.assertEqual(caching, "no-store")
        return status, response

    def pair(self, host, page, context, *, allow=True):
        invite = host.pairing.new_invitation(confirmed=True)
        status, claim = self.post(page, CLAIM_ROUTE, {"invite": invite.secret})
        self.assertEqual(status, 200)
        self.assertEqual(self.post(page, REDEEM_ROUTE, {"claim": claim["claim"]}), (403, DENIED))
        self.assertTrue(host.pairing.approve(host.pairing.snapshot().comparison, claim["code"]))
        status, pair_result = self.post(page, REDEEM_ROUTE, {"claim": claim["claim"]})
        self.assertEqual(status, 200)
        self.assertEqual(set(pair_result), {"state"})
        self.assertEqual(pair_result["state"], "paired")
        cookie, = context.cookies([host.origin])
        self.assertEqual((cookie["name"], cookie["httpOnly"], cookie["secure"], cookie["sameSite"]),
                         (COOKIE_NAME, True, True, "Strict"))
        phone, = host.pairing.snapshot().phones
        self.assertFalse(host.allow_status_for_thread(phone))
        self.assertTrue(host.allow_status_for_thread(phone, confirmed=True))
        self.assertEqual(self.post(page, BOOTSTRAP_ROUTE, {}, {BOOTSTRAP_HEADER: "v1"}), (403, DENIED))
        if allow:
            self.assertEqual(host.owner_controls.allow(phone, self.shared, confirmed=True).state, "allowed")
            page.get_by_role("button", name="检查连接", exact=True).tap()
            expect(page.get_by_role("textbox", name="想接着说点什么？")).to_be_enabled()
        return phone

    def send(self, page, message):
        page.get_by_role("textbox", name="想接着说点什么？").fill(message)
        page.get_by_role("button", name="发送", exact=True).tap()

    def expect_original_browser_turn(self, host, page, message, called):
        # Arm both observers before the single click: SEND can finish and
        # cause its one guarded REPLY read before Python regains control.
        routes = {host.origin + SEND_ROUTE: "send", host.origin + REPLY_ROUTE: "reply"}
        started = {"send": 0, "reply": 0}
        status = {"send": None, "reply": None}
        network = {"send": "none", "reply": "none"}
        stage = "send-receipt"

        def route_of(request):
            return routes.get(request.url) if request.method == "POST" else None

        def on_request(request):
            if (route := route_of(request)) is not None:
                started[route] += 1

        def on_response(response):
            if (route := route_of(response.request)) is not None:
                status[route] = response.status

        def on_failed(request):
            if (route := route_of(request)) is not None:
                reason = request.failure or ""
                network[route] = reason if _NET_ERROR.fullmatch(reason) else "request-failed"

        # The provider in open() has 12 s to respond; the listener has a
        # separate bounded read and a 2 s write. The browser gives REPLY
        # 8.5 s. The ordinary 5 s DOM assertion still governs rendering.
        send_ms = 12_000 + int(READ_BUDGET_SECONDS * 1000) + 2_000
        page.on("request", on_request)
        page.on("response", on_response)
        page.on("requestfailed", on_failed)
        try:
            with page.expect_response(lambda r: route_of(r.request) == "reply",
                                      timeout=send_ms + 8500) as received:
                with page.expect_response(lambda r: route_of(r.request) == "send",
                                          timeout=send_ms) as sent:
                    self.send(page, message)
                self.assertEqual(sent.value.status, 200)
                stage = "reply-receipt"
            self.assertEqual(received.value.status, 200)
            stage = "operation-binding"
            # Request metadata stays test-local. Never include an operation,
            # prompt, cookie, token, headers or reply in failure diagnostics.
            sent_data = sent.value.request.post_data_json
            read_data = received.value.request.post_data_json
            self.assertTrue(isinstance(sent_data, dict) and isinstance(read_data, dict))
            send_op = sent_data.get("operation_id")
            self.assertTrue(isinstance(send_op, str) and len(send_op) == 36
                            and send_op == read_data.get("operation_id"))
            stage = "render"
            expect(page.locator("[data-el=reply]")).to_have_text(_ANSWER)
            self.assertEqual(started, {"send": 1, "reply": 1})
        except (AssertionError, BrowserError, ValueError):
            try:
                phase = page.locator("[data-el=reply]").evaluate(
                    "e => e.closest('[data-phase]')?.dataset.phase", timeout=300)
            except BrowserError:
                phase = "unreadable"
            if phase not in {"ready", "sending", "checking", "waiting", "done", "uncertain",
                             "unsent", "offline", "model_unavailable", "read_interrupted", "revoked",
                             "locked", "unreadable"}:
                phase = "unknown"
            raise AssertionError(f"phone turn stage={stage}; phase={phase}; started={started}; "
                                 f"status={status}; network={network}; provider_calls={len(called())}") from None
        finally:
            page.remove_listener("request", on_request)
            page.remove_listener("response", on_response)
            page.remove_listener("requestfailed", on_failed)

    def raw(self, host, method, target, headers=(), data=None):
        with closing(HTTPSConnection("127.0.0.1", self.port(host), context=self.trust, timeout=5)) as client:
            client.putrequest(method, target, skip_accept_encoding=False)
            for key, value in headers:
                client.putheader(key, value)
            client.endheaders(data)
            response = client.getresponse()
            return response.status, dict(response.getheaders()), response.read()

    def test_default_off_and_actual_browser_uses_no_injected_credentials(self):
        self.assertIsNone(open_first_party_mobile_host(assistant=object(), cert_file=object()))
        with _synthetic_provider(lambda _: 200) as (port, called):
            with self.assertRaises(ValueError):
                self.open(port, thread_id="a" * 32)
            with self.open(port) as host:
                self.assertTrue(host.origin.startswith("https://127.0.0.1:"))
                status, headers, doc = self.raw(host, "GET", PAGE)
                self.assertEqual(status, 200)
                self.assertEqual(headers["Cache-Control"], "no-store")
                self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
                self.assertEqual(doc, (ROOT / "mobile_first_party_phone.html").read_bytes())
                context, page = self.browser(host, 390)
                self.pair(host, page, context)
                self.expect_original_browser_turn(host, page, PROMPT, called)
                self.assertTrue(page.evaluate("document.cookie === '' && !localStorage.length && !sessionStorage.length"))
                self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                route, request = called()[0]
                self.assertEqual(route, "/v1/chat/completions")
                self.assertEqual(request["messages"][1:], [{"role": "user", "content": PROMPT}])
                self.assertEqual(len(called()), 1)
            with socket.socket() as probe:
                probe.settimeout(2)
                self.assertNotEqual(probe.connect_ex(("127.0.0.1", self.port(host))), 0)
            self.assertEqual(host.pairing.snapshot().phones, ())
        self.assertEqual([(row["role"], row["text"]) for row in self.app.history(self.shared)],
                         [("user", PROMPT), ("assistant", _ANSWER)])
        self.assertEqual([row["text"] for row in self.app.history(self.other)], [HIDDEN])

    def test_exact_wire_routes_and_nonreflective_rejections(self):
        with _synthetic_provider(lambda _: 200) as (port, called), self.open(port) as host:
            cases = (
                ("GET", PAGE + "?extra=1", (), None),
                ("GET", "/mobile/chat/%2e%2e/README.md", (), None),
                ("GET", "/README.md", (), None),
                ("GET", PAGE, (("Host", host.origin.removeprefix("https://")),), None),
                ("GET", PAGE, (("Origin", "https://localhost"),), None),
                ("GET", PAGE, (("Content-Length", "1"),), b"x"),
                ("POST", BOOTSTRAP_ROUTE, (("Origin", host.origin), ("Content-Length", "40000"),
                                         ("Content-Type", "application/json")), None),
                ("POST", SEND_ROUTE, (("Origin", host.origin), ("Transfer-Encoding", "chunked"),
                                      ("Content-Type", "application/json")), None),
            )
            for method, target, head, body in cases:
                status, headers, payload = self.raw(host, method, target, head, body)
                self.assertEqual(status, 403)
                self.assertEqual(headers["Cache-Control"], "no-store")
                self.assertNotIn("Set-Cookie", headers)
                self.assertEqual(json.loads(payload), DENIED)
            self.assertEqual(called(), ())
            self.assertEqual(self.app.history(self.shared), [])

    def test_bounded_worker_admission_absolute_read_and_recovery(self):
        with _synthetic_provider(lambda _: 200) as (port, called), self.open(port) as host:
            start = monotonic()
            blocked = []
            try:
                for _ in range(MAX_WORKERS):
                    stalled = socket.create_connection(("127.0.0.1", self.port(host)), timeout=1)
                    blocked.append(stalled)  # No TLS client bytes. Bounded independently.
                until = monotonic() + 1
                while monotonic() < until:
                    with host._server.lock:
                        if len(host._server.workers) == MAX_WORKERS:
                            break
                    sleep(.005)
                with host._server.lock:
                    self.assertEqual(len(host._server.workers), MAX_WORKERS)
                with socket.create_connection(("127.0.0.1", self.port(host)), timeout=2) as overflow:
                    try:
                        self.assertEqual(overflow.recv(1), b"")
                    except ConnectionResetError:
                        pass  # Windows may reset instead of yielding EOF.
                for stalled in blocked:
                    stalled.settimeout(READ_BUDGET_SECONDS + 2)
                    try:
                        self.assertEqual(stalled.recv(1), b"")
                    except ConnectionResetError:
                        pass
                self.assertLess(monotonic() - start, READ_BUDGET_SECONDS + 2)
            finally:
                for stalled in blocked:
                    stalled.close()
            self.assertEqual(self.raw(host, "GET", PAGE)[0], 200)
            self.assertEqual(called(), ())

    def test_dribbling_header_cannot_refresh_absolute_read_deadline(self):
        with _synthetic_provider(lambda _: 200) as (port, called), self.open(port) as host:
            with socket.create_connection(("127.0.0.1", self.port(host)), timeout=2) as raw:
                with self.trust.wrap_socket(raw, server_hostname="127.0.0.1") as tls:
                    tls.settimeout(.25)
                    tls.sendall(b"GET /mobile/chat/ HTTP/1.1\r\nX-Synthetic-Slow: ")
                    started = monotonic()
                    drips = 0
                    while monotonic() - started < READ_BUDGET_SECONDS + 2:
                        # A small ordinary incomplete request held below the
                        # per-read timeout must not keep a worker forever.
                        try:
                            tls.sendall(b"x")
                            drips += 1
                            if not tls.recv(1):
                                break
                            self.fail("partial request reached an HTTP handler")
                        except TimeoutError:
                            continue
                        except (ConnectionResetError, BrokenPipeError, ssl.SSLEOFError):
                            break
                    else:
                        self.fail("absolute read deadline did not release the worker")
                    self.assertGreater(drips, 8)
                    self.assertLess(monotonic() - started, READ_BUDGET_SECONDS + 2)
            self.assertEqual(self.raw(host, "GET", PAGE)[0], 200)
            self.assertEqual(called(), ())

    def test_stop_revokes_paired_session_and_fences_inflight_completion(self):
        started, release = Event(), Event()

        def model(request):
            self.assertEqual(request["messages"][-1]["content"], LATE)
            started.set()
            return 200 if release.wait(8) else 503

        with _synthetic_provider(model) as (port, called):
            host = self.open(port)
            self.addCleanup(host.close)
            context, page = self.browser(host, 430)
            self.pair(host, page, context)
            try:
                self.send(page, LATE)
                self.assertTrue(started.wait(5))
                with ThreadPoolExecutor(max_workers=1) as pool:
                    stopped = pool.submit(host.close)
                    try:
                        limit = monotonic() + 2
                        while host._ready.is_set() and monotonic() < limit:
                            sleep(.005)
                        self.assertFalse(host._ready.is_set())
                    finally:
                        release.set()
                    self.assertTrue(stopped.result(timeout=5))
            finally:
                release.set()
            self.assertEqual(len(called()), 1)
            self.assertEqual(host.pairing.snapshot().phones, ())
            self.assertEqual([(row["role"], row["text"]) for row in self.app.history(self.shared)],
                             [("user", LATE)])
            self.assertTrue(host.close())


if __name__ == "__main__":
    unittest.main()

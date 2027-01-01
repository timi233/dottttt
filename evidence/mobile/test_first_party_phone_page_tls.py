"""Serve the actual phone page/transport and exercise it over disposable TLS.

PYTHONPATH=. CHROME=/path/to/chromium python3 -B evidence/mobile/test_first_party_phone_page_tls.py

This fixture supplies only static asset hosting, a verified disposable socket,
and a synthetic loopback model responder. Browser scripts and wire handlers
are the real files. No injected browser credentials/transport or user data.
"""
from contextlib import closing, contextmanager
from contextvars import ContextVar
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPSConnection
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import ssl
from tempfile import TemporaryDirectory
from threading import Event, Lock
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

from playwright.sync_api import Error as BrowserError, expect, sync_playwright

from mobile_first_party_chat import REPLY_ROUTE, SEND_ROUTE
from mobile_first_party_send_bootstrap import BOOTSTRAP_ROUTE, open_first_party_browser_send
from mobile_readonly_protocol import CLAIM_ROUTE, REDEEM_ROUTE
from server import Workbench
import test_first_party_host_text_tls as host
import test_first_party_send_bootstrap_tls as bootstrap_fixture
from test_mobile_local_provider_composed import _ANSWER, _synthetic_provider


PAGE = "/mobile/chat/"
ASSETS = {
    PAGE: ("mobile_first_party_phone.html", "text/html; charset=utf-8"),
    PAGE + "mobile_first_party_phone.mjs": ("mobile_first_party_phone.mjs", "text/javascript"),
    PAGE + "mobile_conversation_composer.mjs": ("mobile_conversation_composer.mjs", "text/javascript"),
    PAGE + "mobile_first_party_phone.css": ("mobile_first_party_phone.css", "text/css"),
    PAGE + "mobile_conversation_composer.css": ("mobile_conversation_composer.css", "text/css"),
}
CSP = ("default-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'; "
       "connect-src 'self'; script-src 'self'; style-src 'self'; object-src 'none'")


# Fixture-only evidence. The context belongs to one parsed POST on its handler
# thread, never to the socket in general (Chromium opens several at startup).
_STARTUP_REQUEST = ContextVar("phone_pre_pair_observer", default=None)
_FIRST_SEND_REQUEST = ContextVar("phone_first_send_observer", default=None)
_STARTUP_NET = frozenset(("net::ERR_CONNECTION_RESET", "net::ERR_CONNECTION_CLOSED",
                          "net::ERR_EMPTY_RESPONSE", "net::ERR_CONNECTION_REFUSED",
                          "net::ERR_TIMED_OUT", "net::ERR_CONNECTION_TIMED_OUT",
                          "net::ERR_ABORTED", "net::ERR_FAILED"))
_STARTUP_NAMES = {PAGE: "document", PAGE + "mobile_first_party_phone.mjs": "phone-script",
                  PAGE + "mobile_conversation_composer.mjs": "composer-script",
                  PAGE + "mobile_first_party_phone.css": "phone-style",
                  PAGE + "mobile_conversation_composer.css": "composer-style",
                  BOOTSTRAP_ROUTE: "bootstrap"}


def _startup_error(raw):
    return raw if type(raw) is str and raw in _STARTUP_NET else "request-failed"


class _StartupProbe:
    stages = frozenset(("dispatched", "returned-403", "returned-other", "prepared-403",
                        "prepared-other", "written", "write-error"))

    def __init__(self):
        self._lock = Lock()
        self._events = []
        self._closed = False

    def claim(self):
        with self._lock:
            if self._closed or self._events:
                return False
            self._events.append("handler")
            return True

    def note(self, stage):
        with self._lock:
            if not self._closed and self._events and stage in self.stages and stage not in self._events:
                self._events.append(stage)

    def close(self):
        with self._lock:
            self._closed = True
            return tuple(self._events)


class _FirstSendProbe(_StartupProbe):
    # These labels belong to the first exact parsed SEND, not a browser
    # request-start event, TCP socket, successful client receipt or REPLY.
    # A late request in the same fixture can overlap a later observation
    # window; the labels themselves are not operation/page identities.
    stages = frozenset(("dispatched", "adapter-entered", "returned-200",
                        "returned-403", "returned-other", "prepared-200",
                        "prepared-403", "prepared-other", "written",
                        "drop-selected", "drop-returned", "write-error"))


def _status_stage(prefix, status):
    return prefix + ("-200" if status == 200 else "-403" if status == 403 else "-other")


@contextmanager
def _observe_first_send(wire):
    probe = _FirstSendProbe()
    wire.first_send_probe = probe
    try:
        yield probe
    finally:
        probe.close()
        wire.first_send_probe = None


def _keyboard_entry_snapshot(probe, captured):
    # Independent host-side samples, not an atomic snapshot or proof of
    # keyboard delivery. Playwright's synchronous event pump is not running
    # during Event.wait; do not drain it or issue a browser/host request here.
    stages = probe.close()
    calls = len(captured())
    return f"first_send_host={stages}; provider_calls_at_sample={calls}"


class Fixture(host._Fixture):
    # Chromium opens concurrent TLS sockets for scripts/styles. Do not block
    # the accept loop on a browser connection that has not handshaken yet.
    # Keep concurrent dispatch, but let server_close join accepted workers.
    # The inherited daemon mode otherwise leaves a pending ClientHello alive
    # past fixture exit until this fixture's existing socket timeout expires.
    daemon_threads = False

    def __init__(self, tls):
        self._pair_guard = Lock()
        self._pair_stages = []
        super().__init__(tls)

    def note_pair_response(self, target, status, phase):
        with self._pair_guard:
            self._pair_stages.append((target, status, phase))

    def pair_response_stages(self):
        with self._pair_guard:
            return tuple(self._pair_stages)

    def get_request(self):
        return ThreadingHTTPServer.get_request(self)

    def process_request_thread(self, connection, address):
        try:
            connection.settimeout(3)
            tls = self._tls.wrap_socket(connection, server_side=True)
        except OSError:
            connection.close()
            return
        return super().process_request_thread(tls, address)


class Handler(host.Handler):
    def _request(self):
        words = self.requestline.split(" ")
        if self.command == "GET" and len(words) == 3 and words[1] in ASSETS:
            if (words[0] != "GET" or words[2] != "HTTP/1.1" or self.client_address[0] != "127.0.0.1"
                    or self._one("Host") != self.server.chat.endpoint.authority
                    or any(self._one(header) is not None for header in ("Transfer-Encoding", "Expect", "Content-Length"))):
                return self._deny()
            name, mime = ASSETS[words[1]]
            data = (host.ROOT / name).read_bytes()
            return self._respond(200, (
                ("Content-Type", mime), ("Content-Length", str(len(data))), ("Cache-Control", "no-store"),
                ("Content-Security-Policy", CSP), ("X-Content-Type-Options", "nosniff"),
            ), data)
        if self.command == "POST" and len(words) == 3 and words[1] == BOOTSTRAP_ROUTE:
            probe = getattr(self.server, "startup_probe", None)
            if probe is not None and probe.claim():
                token = _STARTUP_REQUEST.set(probe)
                try:
                    return super()._request()
                finally:
                    _STARTUP_REQUEST.reset(token)
        if self.command == "POST" and len(words) == 3 and words[1] == SEND_ROUTE:
            probe = getattr(self.server, "first_send_probe", None)
            if probe is not None and probe.claim():
                token = _FIRST_SEND_REQUEST.set(probe)
                try:
                    return super()._request()
                finally:
                    _FIRST_SEND_REQUEST.reset(token)
        return super()._request()

    def _write_response(self, status, headers, body):
        probe = _FIRST_SEND_REQUEST.get()
        drop = {SEND_ROUTE: self.server.drop_send_ack, REPLY_ROUTE: self.server.drop_reply_ack}.get(self.path)
        if status == 200 and self.command == "POST" and drop and drop.is_set():
            # Simulate a lost response only after (and independent of) the
            # real host's exact bound durable acknowledgement.
            if probe is not None:
                probe.note("drop-selected")
            drop.clear()
            self.close_connection = True
            try:
                self.connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                if self.path == SEND_ROUTE:
                    self.server.send_ack_shutdown = "raised"
                raise
            if self.path == SEND_ROUTE:
                # Returned by the fixture's local socket, not proof the
                # browser consumed a failure or painted an interruption.
                self.server.send_ack_shutdown = "returned"
            if probe is not None:
                probe.note("drop-returned")
            return None
        result = super()._respond(status, headers, body)
        if probe is not None:
            probe.note("written")
        return result

    def _respond(self, status, headers, body):
        probe = _STARTUP_REQUEST.get()
        if probe is not None:
            probe.note("prepared-403" if status == 403 else "prepared-other")
            try:
                result = self._write_response(status, headers, body)
            except OSError:
                probe.note("write-error")
                raise
            probe.note("written")
            return result
        probe = _FIRST_SEND_REQUEST.get()
        if probe is not None:
            probe.note(_status_stage("prepared", status))
            try:
                return self._write_response(status, headers, body)
            except OSError:
                probe.note("write-error")
                raise
        if self.path not in (CLAIM_ROUTE, REDEEM_ROUTE) or self.command != "POST":
            return self._write_response(status, headers, body)
        self.server.note_pair_response(self.path, status, "prepared")
        try:
            result = self._write_response(status, headers, body)
        except OSError:
            self.server.note_pair_response(self.path, status, "write-error")
            raise
        self.server.note_pair_response(self.path, status, "written")
        return result

    do_GET = do_POST = do_OPTIONS = _request


_TURN_LABELS = {SEND_ROUTE: "send", REPLY_ROUTE: "reply"}
_TURN_RESULT_LABELS = frozenset(("pending", "running", "complete", "failed", "unknown",
                                  "superseded", "expired", "denied", "offline", "model_unavailable"))
_CONNECTION_PHASE = {
    "正在提交消息": "sending", "电脑已收到消息": "received",
    "连接暂时中断": "send-interrupted", "暂未取回回复": "read-interrupted",
    "续聊权限或回复未能确认": "unconfirmed", "正在重新核对会话": "scope-check",
    "已核对当前会话": "ready", "本页已断开": "closed",
}
_COMPOSER_PHASE = {
    "正在提交": "sending", "正在查看回复": "reading", "等待回复": "waiting",
    "已收到回复": "done", "已送达，回复暂未取回": "read-interrupted",
    "暂未确认结果": "uncertain", "尚未确认送达": "unconfirmed",
    "桌面模型未就绪": "model-unavailable", "连接已断开": "closed",
}


def _wire_turn_result(raw):
    # Fixture only. Retain a finite state or a boolean reply shape, never
    # prompt, reply plaintext, operation id, opaque token or response body.
    if type(raw) is not bytes or len(raw) > 4_096:
        return "other"
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        return "other"
    if type(body) is not dict:
        return "other"
    if set(body) == {"text"} and type(body["text"]) is str and body["text"]:
        return "text"
    for key in ("state", "status"):
        if set(body) == {key} and type(body[key]) is str and body[key] in _TURN_RESULT_LABELS:
            return body[key]
    return "other"


@contextmanager
def _observe_turn(page, origin):
    # No Playwright route interception, wait extension, read retry or SEND.
    targets = {origin + route: label for route, label in _TURN_LABELS.items()}
    events, script_error = [], False

    def note(request, stage):
        target = targets.get(request.url) if request.method == "POST" else None
        if target and len(events) < 12:
            events.append((target, stage))

    def on_failed(request):
        reason = request.failure or ""
        note(request, reason if bootstrap_fixture._NET_ERROR.fullmatch(reason) else "request-failed")

    def on_script_error(_error):
        nonlocal script_error
        script_error = True

    def summary():
        return tuple(events), script_error

    listeners = (("request", lambda req: note(req, "started")),
                 ("response", lambda res: note(res.request, res.status)),
                 ("requestfinished", lambda req: note(req, "finished")),
                 ("requestfailed", on_failed), ("pageerror", on_script_error))
    for event, listener in listeners:
        page.on(event, listener)
    try:
        yield summary
    finally:
        for event, listener in listeners:
            page.remove_listener(event, listener)


def _observed_phase(page, selector, fixed):
    try:
        return fixed.get(page.locator(selector).text_content(timeout=300), "unknown")
    except BrowserError:
        return "unavailable"


class RecordedBrowserWire:
    def __init__(self, chat, thread):
        self.endpoint = chat.endpoint
        self._chat = chat
        self._guard = Lock()
        self._wire = self.binding(thread)
        self._rows, self._turn_results = [], []
        self.send_done = Event()

    def binding(self, thread):
        wire = open_first_party_browser_send(enabled=True, chat=self._chat, thread_id=thread)
        if wire is None:
            raise RuntimeError("synthetic scope not available")
        return wire

    def switch(self, thread):
        selected = self.binding(thread)
        with self._guard:
            self._wire = selected

    def reply(self, **kwargs):
        first_send = _FIRST_SEND_REQUEST.get()
        if first_send is not None:
            # Host.Handler only calls reply after validating the framing
            # and reading the requested body in full.
            first_send.note("dispatched")
        with self._guard:
            handle = self._wire
        probe = _STARTUP_REQUEST.get()
        if probe is not None:
            probe.note("dispatched")
        if first_send is not None:
            first_send.note("adapter-entered")
        result = handle.reply(**kwargs)
        if probe is not None:
            probe.note("returned-403" if result.status == 403 else "returned-other")
        if first_send is not None:
            first_send.note(_status_stage("returned", result.status))
        target = kwargs["raw_target"]
        operation_id = None
        if target in (SEND_ROUTE, REPLY_ROUTE):
            operation_id = json.loads(kwargs["body"])["operation_id"]
        with self._guard:
            self._rows.append((target, result.status, operation_id))
            if target in _TURN_LABELS:
                self._turn_results.append((_TURN_LABELS[target], result.status, _wire_turn_result(result.body)))
        if target == SEND_ROUTE:
            self.send_done.set()
        return result

    def record(self):
        with self._guard:
            return tuple(self._rows)

    def turn_results(self):
        with self._guard:
            return tuple(self._turn_results)


class FirstPartyPhonePageTLS(unittest.TestCase):
    pair = bootstrap_fixture.BrowserSendBootstrapTLS.pair
    post = bootstrap_fixture.BrowserSendBootstrapTLS.post
    assert_denied = bootstrap_fixture.BrowserSendBootstrapTLS.assert_denied

    def setUp(self):
        self.assertTrue(host.OPENSSL, "OpenSSL is required for local TLS")
        chrome = os.environ.get("CHROME")
        self.assertTrue(chrome and Path(chrome).is_file(), "CHROME must name verified Chromium")
        directory = Path(self.enterContext(TemporaryDirectory(prefix="phone-first-party-page-")))
        self.cert, self.key, pin = host._make_tls_assets(directory)
        self.db = directory / "fixture.sqlite"
        self.app = self.enterContext(host._closing(self.db))
        self.work = Workbench(self.db)
        self.addCleanup(self.work.close)
        self.shared = self.app.new_thread("同名合成会话")["id"]
        self.other = self.app.new_thread("同名合成会话")["id"]
        self.app.append(self.other, "user", host.PRIVATE)
        playwright = self.enterContext(sync_playwright())
        self.browser = playwright.chromium.launch(executable_path=chrome, args=[
            "--disable-background-networking", "--disable-quic",
            f"--ignore-certificate-errors-spki-list={pin}",
        ])
        self.addCleanup(self.browser.close)

    @contextmanager
    def service(self, model=lambda _: 200):
        with patch.object(host, "_Fixture", Fixture), _synthetic_provider(model) as (port, captured), host.listen(
                self.cert, self.key, self.app, self.work, port) as (wire, workspace, controls):
            wire.chat = selected = RecordedBrowserWire(wire.chat, self.shared)
            wire.drop_send_ack = Event()
            wire.send_ack_shutdown = "not-returned"
            wire.drop_reply_ack = Event()
            wire.RequestHandlerClass = Handler
            yield wire, workspace, controls, selected, captured

    def page(self, wire, width):
        origin = wire.chat.endpoint.origin
        context = self.browser.new_context(viewport={"width": width, "height": 844},
                                           is_mobile=True, has_touch=True, service_workers="block")
        self.addCleanup(context.close)
        page = context.new_page()
        page.set_default_timeout(8000)
        attempts = []
        page.on("request", lambda req: attempts.append(req.url.partition(origin)[2] if req.url.startswith(origin + "/") else "unexpected origin"))
        # DOMContentLoaded is not completion of the asynchronous bootstrap.
        # Use the existing page request budget for the real wire response,
        # then keep the normal DOM assertion for the rendered denial.
        startup = {(origin + route, "GET"): route for route in ASSETS}
        startup[origin + BOOTSTRAP_ROUTE, "POST"] = BOOTSTRAP_ROUTE
        seen, script_error, bootstrap_requests = {}, False, 0
        probe = _StartupProbe()

        def phase(request):
            return startup.get((request.url, request.method))

        def on_request(request):
            nonlocal bootstrap_requests
            if route := phase(request):
                seen[route] = "pending"
                if route == BOOTSTRAP_ROUTE:
                    bootstrap_requests = min(bootstrap_requests + 1, 2)

        def on_response(response):
            if route := phase(response.request):
                seen[route] = response.status

        def on_failed(request):
            if route := phase(request):
                seen[route] = (_startup_error(request.failure) if route == BOOTSTRAP_ROUTE
                               else "request-failed")

        def on_script_error(_error):
            nonlocal script_error
            script_error = True

        listeners = (("request", on_request), ("response", on_response),
                     ("requestfailed", on_failed), ("pageerror", on_script_error))
        for event, listener in listeners:
            page.on(event, listener)
        wire.startup_probe = probe
        try:
            with page.expect_response(lambda item: phase(item.request) == BOOTSTRAP_ROUTE) as bootstrap:
                response = page.goto(origin + PAGE, wait_until="domcontentloaded")
                self.assertTrue(response.ok)
                self.assertTrue(page.evaluate("isSecureContext"))
            self.assertEqual(bootstrap.value.status, 403)
            expect(page.get_by_text("未获得续聊权限", exact=True)).to_be_visible()
            expect(self.box(page)).to_be_disabled()
        except (AssertionError, BrowserError):
            try:
                label = page.locator("#connection-title").text_content(timeout=300)
            except BrowserError:
                label = None
            state = {"等待连接电脑": "document only", "正在检查连接": "checking",
                     "未获得续聊权限": "denied", "暂时联系不上电脑": "offline",
                     "需要电脑提供的私有链接": "insecure", "已核对当前会话": "ready"}.get(label, "unknown")
            summary = {label: seen.get(path, "not requested") for path, label in _STARTUP_NAMES.items()}
            if bootstrap_requests > 1:
                summary["bootstrap"] = "multiple requests"
            raise AssertionError(f"pre-pair startup at width {width}: state={state}; "
                                 f"script_error={script_error}; routes={summary}; "
                                 f"first_host={probe.close()}") from None
        finally:
            wire.startup_probe = None
            probe.close()
            for event, listener in listeners:
                page.remove_listener(event, listener)
        return context, page, attempts

    @staticmethod
    def box(page):
        return page.get_by_role("textbox", name="想接着说点什么？")

    def allow(self, context, page, wire, workspace, controls, thread=None):
        thread = thread or self.shared
        phone, _ = self.pair(context, page, wire, workspace)
        self.assertTrue(workspace.replace_status_scope(phone.device_id,
                        thread_ids=frozenset({thread}), confirmed=True))
        self.assertEqual(controls.allow(phone, thread, confirmed=True).state, "allowed")
        self._expect_approved_editor(page, wire)
        return phone

    def _expect_approved_editor(self, page, wire):
        target = wire.chat.endpoint.origin + BOOTSTRAP_ROUTE
        start = len(wire.chat.record())
        events = []
        script_error = False

        def matches(request):
            return request.url == target and request.method == "POST"

        def note(stage):
            if len(events) < 8:
                events.append(stage)
            elif len(events) == 8:
                events.append("more-events")

        def on_request(request):
            if matches(request):
                note("started")

        def on_response(response):
            if matches(response.request):
                note(response.status)

        def on_finished(request):
            if matches(request):
                note("finished")

        def on_failed(request):
            if matches(request):
                reason = request.failure or ""
                note(reason if bootstrap_fixture._NET_ERROR.fullmatch(reason) else "request-failed")

        def on_script_error(_error):
            nonlocal script_error
            script_error = True

        listeners = (("request", on_request), ("response", on_response),
                     ("requestfinished", on_finished), ("requestfailed", on_failed),
                     ("pageerror", on_script_error))
        for event, handler in listeners:
            page.on(event, handler)
        try:
            page.get_by_role("button", name="检查连接", exact=True).tap()
            expect(self.box(page)).to_be_enabled()
        except (AssertionError, BrowserError):
            # Never fetch again or print credentials, request/response bodies,
            # exception text, origins or arbitrary page content on failure.
            try:
                label = page.locator("#connection-title").text_content(timeout=300)
            except BrowserError:
                label = None
            phase = {"等待连接电脑": "document-only", "正在检查连接": "checking",
                     "未获得续聊权限": "unavailable", "暂时联系不上电脑": "offline",
                     "已核对当前会话": "ready", "本页已断开": "closed",
                     "需要电脑提供的私有链接": "insecure"}.get(label, "unknown")
            adapter = tuple(status for path, status, _ in wire.chat.record()[start:]
                            if path == BOOTSTRAP_ROUTE)[:8]
            width = (page.viewport_size or {}).get("width", "unknown")
            raise AssertionError(f"post-approval bootstrap: width={width}; phase={phase}; "
                                 f"script_error={script_error}; browser={tuple(events)}; "
                                 f"adapter={adapter}") from None
        finally:
            for event, handler in listeners:
                page.remove_listener(event, handler)

    def send(self, page, prompt):
        self.box(page).fill(prompt)
        page.get_by_role("button", name="发送", exact=True).tap()

    def no_leak(self, page, attempts):
        self.assertNotIn("unexpected origin", attempts)
        self.assertTrue(page.evaluate("document.cookie === '' && !localStorage.length && !sessionStorage.length"))
        expected = set(ASSETS) | {BOOTSTRAP_ROUTE, SEND_ROUTE, REPLY_ROUTE,
                                "/api/mobile/pair/claim", "/api/mobile/pair/redeem"}
        self.assertTrue(set(attempts) <= expected)

    def test_keyboard_connection_retry_survives_network_failure(self):
        with self.service() as (wire, _, _, selected, captured):
            context, page, attempts = self.page(wire, 320)
            page.set_viewport_size({"width": 320, "height": 568})
            button = page.get_by_role("button", name="检查连接", exact=True)
            label = page.locator("#connection-title")
            target = wire.chat.endpoint.origin + BOOTSTRAP_ROUTE
            pending = []
            page.route(target, lambda route: pending.append(route))
            button.focus()
            with page.expect_request(lambda req: req.url == target):
                page.keyboard.press("Enter")
            expect(label).to_have_text("正在检查连接")
            self.assertTrue(button.evaluate("el => el === document.activeElement"),
                            "the pending retry dropped keyboard focus")
            expect(button).to_be_disabled()
            page.keyboard.press("Enter")
            page.keyboard.press("Space")
            self.assertEqual(len(pending), 1)
            pending.pop().abort("failed")
            expect(label).to_have_text("暂时联系不上电脑")
            expect(button).to_be_focused()
            expect(button).to_be_enabled()

            # A second explicit attempt reaches the server. If the user tabs
            # away before the receipt, finishing must not steal focus back.
            with page.expect_request(lambda req: req.url == target):
                page.keyboard.press("Enter")
            expect(label).to_have_text("正在检查连接")
            self.assertEqual(len(pending), 1)
            page.keyboard.press("Tab")
            expect(button).not_to_be_focused()
            pending.pop().continue_()
            expect(label).to_have_text("未获得续聊权限")
            expect(button).not_to_be_focused()
            expect(self.box(page)).to_be_disabled()
            self.assertEqual(tuple(p for p in attempts if p not in ASSETS),
                             (BOOTSTRAP_ROUTE,) * 3)
            self.assertEqual(selected.record(), ((BOOTSTRAP_ROUTE, 403, None),) * 2)
            self.assertFalse(captured())
            self.no_leak(page, attempts)
            context.close()

    def test_phone_first_use_guide_after_denial_does_not_expose_or_create_scope(self):
        with self.service() as (wire, workspace, controls, selected, captured):
            context, page, attempts = self.page(wire, 320)
            page.set_viewport_size({"width": 320, "height": 568})
            guide = page.get_by_role("region", name="先在电脑上操作")
            expect(guide).to_be_visible()
            expect(guide).to_contain_text("还未配对，或原配对失效")
            expect(guide).to_contain_text("当前安装版还不能生成真机邀请")
            expect(guide).to_contain_text("已经配对")
            expect(guide).to_contain_text("如果还没有会话，先在电脑新建")
            link = page.get_by_role("link", name="打开配对页", exact=True)
            expect(link).to_have_attribute("href", "/mobile/pair/")
            expect(self.box(page)).to_be_disabled()
            expect(page.get_by_role("button", name="发送", exact=True)).to_be_disabled()
            self.assertGreaterEqual(link.bounding_box()["height"], 44)
            self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
            self.assertNotIn(host.PRIVATE, page.locator("body").inner_text())
            self.assertEqual(tuple(row for row in attempts if row not in ASSETS), (BOOTSTRAP_ROUTE,))
            self.assertEqual(selected.record(), ((BOOTSTRAP_ROUTE, 403, None),))
            self.assertEqual(context.cookies(), [])
            self.no_leak(page, attempts)

            self.allow(context, page, wire, workspace, controls)
            expect(guide).to_be_hidden()
            expect(link).to_be_hidden()
            page.get_by_role("button", name="断开此页").tap()
            expect(guide).to_be_hidden()
            expect(link).to_be_hidden()
            expect(self.box(page)).to_be_disabled()
            self.assertEqual(captured(), ())
        self.assertEqual(self.app.history(self.shared), [])
        self.assertEqual([row["text"] for row in self.app.history(self.other)], [host.PRIVATE])

    def test_phone_widths_real_bootstrap_send_replay_and_disconnect(self):
        with self.service() as (wire, workspace, controls, selected, captured):
            for width in (320, 390, 430):
                with self.subTest(width=width):
                    context, page, attempts = self.page(wire, width)
                    boot_before = sum(r[:2] == (BOOTSTRAP_ROUTE, 200) for r in selected.record())
                    call_before = len(captured())
                    self.allow(context, page, wire, workspace, controls)
                    self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                    self.assertGreaterEqual(page.get_by_role("button", name="断开此页").bounding_box()["height"], 44)
                    self.assertGreaterEqual(page.get_by_role("button", name="发送", exact=True).bounding_box()["height"], 44)
                    sent_before = len([r for r in selected.record() if r[0] == SEND_ROUTE])

                    message = f"宽度 {width} 的合成续聊问题。"
                    if width == 390:
                        wire.drop_send_ack.set()
                        self.send(page, message)
                        expect(page.get_by_text("连接暂时中断", exact=True)).to_be_visible()
                        expect(page.locator("[data-el=question]")).to_have_text(message)
                        expect(page.locator("[data-el=questionTitle]")).to_have_text("送达情况未确认")
                        page.get_by_role("button", name="重试原请求").tap()
                    else:
                        self.send(page, message)
                    expect(page.locator("[data-el=reply]")).to_have_text(_ANSWER)
                    expect(page.locator("[data-el=questionToggle]")).to_be_hidden()
                    self.assertEqual(len(captured()), call_before + 1)
                    # Cached SEND and REPLY tokens need no repeated bootstrap.
                    self.assertEqual(sum(r[:2] == (BOOTSTRAP_ROUTE, 200) for r in selected.record()), boot_before + 1)
                    sent = [r for r in selected.record() if r[0] == SEND_ROUTE][sent_before:]
                    self.assertEqual(len(sent), 2 if width == 390 else 1)
                    self.assertEqual(len({r[2] for r in sent}), 1)
                    page.get_by_role("button", name="断开此页").tap()
                    expect(self.box(page)).to_be_disabled()
                    expect(page.locator("[data-el=question]")).to_have_text("")
                    expect(page.locator("[data-el=reply]")).to_have_text("")
                    self.no_leak(page, attempts)
                    context.close()
        self.assertEqual([row["role"] for row in self.app.history(self.shared)], ["user", "assistant"] * 3)
        self.assertEqual([row["text"] for row in self.app.history(self.other)], [host.PRIVATE])

    def test_followup_can_reference_last_reply_without_sending_or_retrieving_it(self):
        with self.service() as (wire, workspace, controls, selected, captured):
            context, page, attempts = self.page(wire, 320)
            page.set_viewport_size({"width": 320, "height": 568})
            phone = self.allow(context, page, wire, workspace, controls)
            original = "先答这一条。合成原问题不要带进新草稿。"
            followup = "这是另外一条新问题。"
            previous = page.locator("[data-el=previous]")
            preview = page.locator("[data-el=previousReply]")
            # Same failure-only finite observer already used by the second
            # turn below. Keep the first turn's original assertion and budget.
            origin = wire.chat.endpoint.origin
            adapter_baseline = len(selected.turn_results())
            with _observe_turn(page, origin) as first_observation:
                self.send(page, original)
                try:
                    expect(page.locator("[data-el=reply]")).to_have_text(_ANSWER)
                except (AssertionError, BrowserError):
                    events, script_error = first_observation()
                    adapter = selected.turn_results()[adapter_baseline:adapter_baseline + 8]
                    calls = len(captured())
                    connection = _observed_phase(page, "#connection-title", _CONNECTION_PHASE)
                    composer = _observed_phase(page, "[data-el=state]", _COMPOSER_PHASE)
                    raise AssertionError(f"first reply not rendered: calls={calls}; adapter={adapter}; "
                                         f"browser={events}; script_error={script_error}; "
                                         f"connection={connection}; composer={composer}") from None
            self.assertEqual(len(captured()), 1)
            before, requested = selected.record(), tuple(attempts)
            with page.expect_request(wire.chat.endpoint.origin + BOOTSTRAP_ROUTE) as verified:
                page.get_by_role("button", name="继续提问", exact=True).tap()
            self.assertEqual(verified.value.post_data_json, {})
            expect(self.box(page)).to_be_editable()
            expect(self.box(page)).to_have_value("")
            expect(page.locator("[data-el=question]")).to_have_text("")
            expect(page.locator("[data-el=reply]")).to_have_text("")
            expect(preview).to_be_hidden()
            control = previous.locator("summary")
            expect(control).to_have_text("对照上一条回复")
            expect(control).to_be_visible()
            self.assertGreaterEqual(control.bounding_box()["height"], 44)

            self.box(page).fill(followup)
            control.tap()
            expect(preview).to_be_visible()
            expect(preview).to_have_text(_ANSWER)
            control.tap()
            expect(preview).to_be_hidden()
            expect(self.box(page)).to_have_value(followup)
            # Continuing verifies the exact live scope without resending
            # the old prompt, reading the old reply, or running a model.
            self.assertEqual(selected.record(), before + ((BOOTSTRAP_ROUTE, 200, None),))
            self.assertEqual(tuple(attempts), requested + (BOOTSTRAP_ROUTE,))
            self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
            self.assertEqual(len(captured()), 1)

            control.tap()
            origin = wire.chat.endpoint.origin
            adapter_baseline = len(selected.turn_results())
            with _observe_turn(page, origin) as turn_observation:
                with page.expect_request(origin + SEND_ROUTE) as sent:
                    page.get_by_role("button", name="发送", exact=True).tap()
                self.assertEqual(sent.value.post_data_json["prompt"], followup)
                expect(previous).to_be_hidden()
                expect(preview).to_have_text("")
                try:
                    expect(page.locator("[data-el=reply]")).to_have_text(_ANSWER)
                except (AssertionError, BrowserError):
                    # Take transport snapshots first; best-effort DOM labels
                    # afterwards are explanatory only and cannot pass the test.
                    events, script_error = turn_observation()
                    adapter = selected.turn_results()[adapter_baseline:adapter_baseline + 8]
                    calls = len(captured())
                    connection = _observed_phase(page, "#connection-title", _CONNECTION_PHASE)
                    composer = _observed_phase(page, "[data-el=state]", _COMPOSER_PHASE)
                    raise AssertionError(f"follow-up reply not rendered: initial_calls=1; calls={calls}; "
                                         f"adapter={adapter}; browser={events}; script_error={script_error}; "
                                         f"connection={connection}; composer={composer}") from None
            after = selected.record()[len(before):]
            self.assertEqual([(route, status) for route, status, _ in after],
                             [(BOOTSTRAP_ROUTE, 200), (SEND_ROUTE, 200), (REPLY_ROUTE, 200)])
            self.assertIsNone(after[0][2])
            self.assertNotEqual(after[1][2], before[-1][2])
            self.assertEqual(after[1][2], after[2][2])
            self.assertEqual(len(captured()), 2)
            _, payload = captured()[-1]
            self.assertEqual(payload["messages"][1:], [{"role": "user", "content": followup}])

            # Leaving the page erases the derived view and its plaintext.
            with page.expect_request(wire.chat.endpoint.origin + BOOTSTRAP_ROUTE) as verified:
                page.get_by_role("button", name="继续提问", exact=True).tap()
            self.assertEqual(verified.value.post_data_json, {})
            expect(self.box(page)).to_be_editable()
            control.tap()
            expect(preview).to_have_text(_ANSWER)
            self.signal_lifecycle(page, "pagehide", persisted=False)
            expect(previous).to_be_hidden()
            expect(preview).to_have_text("")
            expect(self.box(page)).to_be_disabled()
            self.assertNotIn(_ANSWER, page.locator("body").text_content())
            self.assertTrue(controls.revoke(phone, self.shared, confirmed=True))
            page.get_by_role("button", name="检查连接", exact=True).tap()
            expect(page.locator("#connection-title")).to_have_text("未获得续聊权限")
            expect(preview).to_have_text("")
            self.assertEqual(attempts.count(SEND_ROUTE), 2)
            self.assertEqual(attempts.count(REPLY_ROUTE), 2)
            self.no_leak(page, attempts)
        self.assertEqual([(r["role"], r["text"]) for r in self.app.history(self.shared)],
                         [("user", original), ("assistant", _ANSWER),
                          ("user", followup), ("assistant", _ANSWER)])

    @staticmethod
    def signal_lifecycle(page, phase, persisted=True):
        # Deliberately dispatched, not proof the runner enables BFCache for
        # our no-store document. JS, TLS and authorization remain real.
        page.evaluate("([phase, persisted]) => dispatchEvent(new PageTransitionEvent(phase, {persisted}))",
                      [phase, persisted])

    def test_dispatched_restore_rechecks_once_and_discards_old_operation_and_draft(self):
        with self.service() as (wire, workspace, controls, selected, captured):
            context, page, attempts = self.page(wire, 390)
            page.wait_for_load_state("load")
            self.signal_lifecycle(page, "pageshow", persisted=False)
            self.assertEqual(attempts.count(BOOTSTRAP_ROUTE), 1)
            phone = self.allow(context, page, wire, workspace, controls)
            wire.drop_send_ack.set()
            baseline = len(selected.turn_results())
            with _observe_turn(page, wire.chat.endpoint.origin) as observed:
                self.send(page, "已落盘、但回执丢失的旧操作")
                try:
                    expect(page.get_by_text("连接暂时中断", exact=True)).to_be_visible()
                except (AssertionError, BrowserError):
                    # First snapshot the failed five-second gate. The two DOM
                    # reads below only label failure; neither can pass it.
                    browser, script_error = observed()
                    adapter = selected.turn_results()[baseline:baseline + 8]
                    consumed = not wire.drop_send_ack.is_set()
                    shutdown = wire.send_ack_shutdown
                    calls = len(captured())
                    connection = _observed_phase(page, "#connection-title", _CONNECTION_PHASE)
                    composer = _observed_phase(page, "[data-el=state]", _COMPOSER_PHASE)
                    raise AssertionError(f"lost SEND acknowledgement not shown before restore: "
                                         f"drop_consumed={consumed}; socket_shutdown={shutdown}; "
                                         f"adapter={adapter}; calls={calls}; browser={browser}; "
                                         f"script_error={script_error}; connection={connection}; "
                                         f"composer={composer}") from None
            expect(page.locator("[data-el=question]")).to_have_text("已落盘、但回执丢失的旧操作")
            old = selected.record()
            self.signal_lifecycle(page, "pagehide")
            expect(self.box(page)).to_be_disabled()
            expect(page.locator("[data-el=question]")).to_have_text("")
            self.signal_lifecycle(page, "pageshow")
            self.signal_lifecycle(page, "pageshow")
            expect(self.box(page)).to_be_enabled()
            expect(self.box(page)).to_have_value("")
            expect(page.locator("[data-el=reply]")).to_have_text("")
            self.assertEqual(selected.record(), old + ((BOOTSTRAP_ROUTE, 200, None),))
            self.assertEqual(len(captured()), 1)
            self.box(page).fill("草稿不应进入另一对话")
            self.signal_lifecycle(page, "pagehide")
            self.assertTrue(workspace.replace_status_scope(phone.device_id,
                            thread_ids=frozenset({self.other}), confirmed=True))
            self.assertEqual(controls.allow(phone, self.other, confirmed=True).state, "allowed")
            selected.switch(self.other)
            self.signal_lifecycle(page, "pageshow")
            expect(page.get_by_text("当前会话已变更", exact=True)).to_be_visible()
            expect(self.box(page)).to_be_disabled()
            expect(self.box(page)).to_have_value("")
            self.assertEqual(selected.record(), old + ((BOOTSTRAP_ROUTE, 200, None),) * 2)
            self.assertEqual(len(captured()), 1)
            page.get_by_role("button", name="检查连接", exact=True).tap()
            expect(self.box(page)).to_be_enabled()
            page.get_by_role("button", name="断开此页", exact=True).tap()
            before = list(attempts)
            self.signal_lifecycle(page, "pagehide")
            self.signal_lifecycle(page, "pageshow")
            expect(self.box(page)).to_be_disabled()
            self.assertEqual(attempts, before, "explicit disconnect reconnected on restore")
            self.no_leak(page, attempts)
        self.assertEqual([row["text"] for row in self.app.history(self.other)], [host.PRIVATE])

    def test_dispatched_hidden_restore_waits_for_visibility_rechecks_once_with_no_draft(self):
        with self.service() as (wire, workspace, controls, selected, captured):
            context, page, attempts = self.page(wire, 320)
            page.wait_for_load_state("load")
            phone = self.allow(context, page, wire, workspace, controls)
            # Synthetic ordering of events, not a real operating-system
            # suspension. The bootstrap responses and grants are genuine.
            def visibility(hidden):
                page.evaluate("""hidden => {
                    if (hidden) Object.defineProperty(document, 'hidden', {configurable: true, value: true});
                    else delete document.hidden;
                    document.dispatchEvent(new Event('visibilitychange'));
                }""", hidden)

            for revoked in (False, True):
                self.box(page).fill("切回页面时不得还原的合成草稿")
                before = selected.record()
                self.signal_lifecycle(page, "pagehide")
                visibility(True)
                self.signal_lifecycle(page, "pageshow")
                visibility(True)
                expect(self.box(page)).to_be_disabled()
                expect(self.box(page)).to_have_value("")
                self.assertEqual(selected.record(), before)
                if revoked:
                    self.assertTrue(controls.revoke(phone, self.shared, confirmed=True))
                visibility(False)
                visibility(False)
                if revoked:
                    expect(page.locator("#connection-title")).to_have_text("未获得续聊权限")
                    expect(self.box(page)).to_be_disabled()
                else:
                    expect(self.box(page)).to_be_enabled()
                expect(self.box(page)).to_have_value("")
                self.assertEqual(selected.record(), before + ((BOOTSTRAP_ROUTE, 403 if revoked else 200, None),))
            self.assertEqual(captured(), ())
            self.assertNotIn(SEND_ROUTE, attempts)
            self.assertNotIn(REPLY_ROUTE, attempts)
            self.no_leak(page, attempts)

    def test_dispatched_restore_late_bootstrap_cannot_overwrite_revocation(self):
        with self.service() as (wire, workspace, controls, selected, captured):
            context, page, attempts = self.page(wire, 390)
            phone = self.allow(context, page, wire, workspace, controls)
            page.get_by_role("button", name="断开此页", exact=True).tap()
            # Hold a genuine received 200 past browser abort, using only its
            # already received JSON. No credentials or responses are invented.
            page.evaluate("""(boot) => {
                const original = fetch.bind(window);
                let next = true;
                let release;
                const wait = new Promise(resolve => { release = resolve; });
                window.releaseOldBootstrap = release;
                window.fetch = async (path, options) => {
                    const hold = path === boot && next;
                    if (hold) next = false;
                    const response = await original(path, options);
                    if (!hold || response.status !== 200) return response;
                    const received = await response.json();
                    Object.defineProperty(response, 'json', {value: async () => {
                      document.documentElement.dataset.fixtureOldBootstrap = 'delivered';
                      return received;
                    }});
                    document.documentElement.dataset.fixtureOldBootstrap = 'ready';
                    await wait;
                    return response;
                };
            }""", BOOTSTRAP_ROUTE)
            old = selected.record()
            try:
                page.get_by_role("button", name="检查连接", exact=True).tap()
                expect(page.locator("html")).to_have_attribute("data-fixture-old-bootstrap", "ready")
                expect(page.get_by_text("正在检查连接", exact=True)).to_be_visible()
                self.signal_lifecycle(page, "pagehide")
                self.assertTrue(controls.revoke(phone, self.shared, confirmed=True))
                self.signal_lifecycle(page, "pageshow")
                expect(page.get_by_text("未获得续聊权限", exact=True)).to_be_visible()
                page.evaluate("window.releaseOldBootstrap()")
                expect(page.locator("html")).to_have_attribute("data-fixture-old-bootstrap", "delivered")
                page.evaluate("new Promise(resolve => setTimeout(resolve, 0))")
                expect(page.get_by_text("未获得续聊权限", exact=True)).to_be_visible()
                expect(self.box(page)).to_be_disabled()
                self.assertEqual(selected.record(), old + ((BOOTSTRAP_ROUTE, 200, None),
                                                           (BOOTSTRAP_ROUTE, 403, None)))
                self.assertEqual(captured(), ())
                self.no_leak(page, attempts)
            finally:
                page.evaluate("window.releaseOldBootstrap()")

    def unsent_draft(self, wire, workspace, controls, selected, captured, width, *, expire=True):
        context, page, attempts = self.page(wire, width)
        page.clock.install()
        phone = self.allow(context, page, wire, workspace, controls)
        # With either a still-fresh connection or an expired one, an offline
        # new send checks without a body; there is no SEND receipt to recover.
        if expire:
            page.clock.fast_forward(51000)
        original = "断网前的草稿，尚未发给电脑。"
        records = selected.record()
        boot_requests = attempts.count(BOOTSTRAP_ROUTE)
        context.set_offline(True)
        try:
            self.send(page, original)
            expect(page.locator("#connection-title")).to_have_text("消息没有发出")
            expect(page.locator("#connection-detail")).to_contain_text("草稿还在本页")
            expect(page.locator("#connection-detail")).to_contain_text("刷新或断开此页会清除草稿")
            expect(self.box(page)).to_be_enabled()
            expect(self.box(page)).to_have_value(original)
            expect(page.locator("[data-el=question]")).to_have_text("")
            expect(page.locator("[data-el=retry]")).to_be_hidden()
            expect(page.locator("[data-el=check]")).to_be_hidden()
            self.assertEqual(attempts.count(BOOTSTRAP_ROUTE), boot_requests + 1)
            self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
            self.no_leak(page, attempts)
        finally:
            context.set_offline(False)
        page.clock.fast_forward(1000)
        self.assertEqual(selected.record(), records, "reconnection must not submit a draft")
        self.assertNotIn(SEND_ROUTE, attempts)
        self.assertNotIn(REPLY_ROUTE, attempts)
        self.assertEqual(captured(), ())
        self.assertEqual(self.app.history(self.shared), [])
        return page, phone, attempts

    def test_fresh_connection_going_offline_preserves_draft_before_first_send(self):
        with self.service() as (wire, workspace, controls, selected, captured):
            page, _, attempts = self.unsent_draft(wire, workspace, controls, selected, captured, 390, expire=False)
            message = "网络回来后明确选择发送的合成文字"
            self.send(page, message)
            expect(page.locator("[data-el=reply]")).to_have_text(_ANSWER)
            self.assertEqual(attempts.count(SEND_ROUTE), 1)
            self.assertEqual(len(captured()), 1)
            self.assertEqual([row["text"] for row in self.app.history(self.shared)], [message, _ANSWER])
            self.no_leak(page, attempts)

    def test_unsent_draft_can_be_edited_after_offline_bootstrap_and_explicitly_sent_once(self):
        with self.service() as (wire, workspace, controls, selected, captured):
            page, _, attempts = self.unsent_draft(wire, workspace, controls, selected, captured, 320)
            edited = "改好后手动发送，只发这一条。"
            before = len(selected.record())
            self.send(page, edited)
            expect(page.locator("[data-el=reply]")).to_have_text(_ANSWER)
            self.assertEqual([row[0] for row in selected.record()[before:]],
                             [BOOTSTRAP_ROUTE, SEND_ROUTE, REPLY_ROUTE])
            self.assertEqual(len(captured()), 1)
            self.assertEqual([row["text"] for row in self.app.history(self.shared)], [edited, _ANSWER])
            self.no_leak(page, attempts)

    def test_unsent_draft_is_scrubbed_by_disconnect_and_does_not_reappear_on_reconnect(self):
        with self.service() as (wire, workspace, controls, selected, captured):
            page, _, attempts = self.unsent_draft(wire, workspace, controls, selected, captured, 390)
            page.get_by_role("button", name="断开此页", exact=True).tap()
            expect(self.box(page)).to_be_disabled()
            expect(self.box(page)).to_have_value("")
            page.get_by_role("button", name="检查连接", exact=True).tap()
            expect(self.box(page)).to_be_enabled()
            expect(self.box(page)).to_have_value("")
            expect(page.locator("[data-el=question]")).to_have_text("")
            self.assertNotIn(SEND_ROUTE, attempts)
            self.assertNotIn(REPLY_ROUTE, attempts)
            self.assertEqual(captured(), ())
            self.no_leak(page, attempts)

    def test_unsent_draft_never_moves_to_a_different_conversation_or_revoked_grant(self):
        with self.service() as (wire, workspace, controls, selected, captured):
            for changed, width in ((False, 390), (True, 430)):
                with self.subTest(changed=changed):
                    page, phone, attempts = self.unsent_draft(wire, workspace, controls, selected, captured, width)
                    if changed:
                        self.assertTrue(workspace.replace_status_scope(phone.device_id,
                                        thread_ids=frozenset({self.other}), confirmed=True))
                        self.assertEqual(controls.allow(phone, self.other, confirmed=True).state, "allowed")
                        selected.switch(self.other)
                    else:
                        self.assertTrue(controls.revoke(phone, self.shared, confirmed=True))
                    page.get_by_role("button", name="发送", exact=True).tap()
                    expect(page.locator("#connection-title")).to_have_text(
                        "当前会话已变更" if changed else "这条草稿没有发出")
                    expect(page.locator("#connection-detail")).to_contain_text("没有发出")
                    if changed:
                        expect(page.locator("#connection-pair")).to_be_hidden()
                    else:
                        expect(page.get_by_role("link", name="打开配对页")).to_have_attribute("href", "/mobile/pair/")
                        expect(page.locator("#connection-guide")).to_be_visible()
                    expect(self.box(page)).to_be_disabled()
                    expect(self.box(page)).to_have_value("")
                    expect(page.locator("[data-el=question]")).to_have_text("")
                    self.assertNotIn(SEND_ROUTE, attempts)
                    self.assertNotIn(REPLY_ROUTE, attempts)
                    self.assertEqual(captured(), ())
                    self.assertEqual(self.app.history(self.shared), [])
                    self.assertEqual([row["text"] for row in self.app.history(self.other)], [host.PRIVATE])
                    self.no_leak(page, attempts)
                    page.context.close()

    def test_held_send_shortcut_does_not_resend_restored_draft_on_reconnect(self):
        with self.service() as (wire, workspace, controls, selected, captured):
            context, page, attempts = self.page(wire, 320)
            self.allow(context, page, wire, workspace, controls)
            editor = self.box(page)
            draft = "重连后保持草稿：👩‍💻\n第二行  有两个空格。"
            editor.fill(draft)
            page.keyboard.down("Control")
            try:
                context.set_offline(True)
                try:
                    page.keyboard.down("Enter")
                    expect(page.locator("[data-el=state]")).to_have_text("草稿未发送")
                    expect(editor).to_be_focused()
                    expect(editor).to_have_value(draft)
                    self.assertNotIn(SEND_ROUTE, attempts)
                finally:
                    context.set_offline(False)
                before = list(attempts)
                received = list(selected.record())
                # Observe the browser's own repeat at the newly focused editor,
                # after the product handler. Do not insert a keyup or focus it.
                page.evaluate("""() => document.addEventListener('keydown', event => {
                  window.heldSendObservation = [event.isTrusted, event.repeat, event.defaultPrevented,
                    event.target.matches('[data-el=draft]'),
                    document.querySelector('#mobile-composer [data-phase]').dataset.phase];
                }, {once:true})""")
                page.keyboard.down("Enter")
                self.assertEqual(page.evaluate("window.heldSendObservation"), [True, True, True, True, "unsent"])
                expect(editor).to_have_value(draft)
                self.assertEqual(attempts, before)
                self.assertEqual(list(selected.record()), received)
                self.assertEqual(captured(), ())
            finally:
                page.keyboard.up("Enter")
                page.keyboard.up("Control")
            page.keyboard.press("Control+Enter")
            expect(page.locator("[data-el=reply]")).to_have_text(_ANSWER)
            self.assertEqual([row[0] for row in selected.record()[len(received):]],
                             [BOOTSTRAP_ROUTE, SEND_ROUTE, REPLY_ROUTE])
            self.assertEqual(len(captured()), 1)
            self.assertEqual([row["text"] for row in self.app.history(self.shared)], [draft, _ANSWER])
            self.no_leak(page, attempts)

    def _expect_focused_after_lost_send(self, page, wire, attempts, start):
        check = page.locator("[data-el=check]")
        try:
            expect(check).to_be_focused()
        except (AssertionError, BrowserError) as error:
            # Snapshot only the three route counts and receipt disposition. No prompt,
            # reply, URL, ID or raw DOM text. Never retry, extend the assertion or refocus.
            routes = (BOOTSTRAP_ROUTE, SEND_ROUTE, REPLY_ROUTE)
            browser = tuple(attempts[start[0]:].count(route) for route in routes)
            rows = wire.chat.record()[start[1]:]
            served = tuple(sum(r == route for r, _, _ in rows) for route in routes)
            ack_still_armed = wire.drop_send_ack.is_set()
            composer = _observed_phase(page, "[data-el=state]", {
                **_COMPOSER_PHASE, "草稿未发送": "unsent"})
            raise AssertionError(f"lost SEND focus: browser(bootstrap,send,read)={browser}; "
                                 f"served={served}; ack_still_armed={ack_still_armed}; "
                                 f"composer={composer}") from error
        return check

    def test_keyboard_same_focus_after_unsent_and_failed_reply_read(self):
        with self.service() as (wire, workspace, controls, selected, captured):
            context, page, attempts = self.page(wire, 320)
            page.clock.install()
            self.allow(context, page, wire, workspace, controls)
            page.clock.fast_forward(51000)
            editor = self.box(page)
            editor.fill("这条草稿不会自动重发。")
            context.set_offline(True)
            try:
                editor.press("Control+Enter")
                expect(page.locator("[data-el=state]")).to_have_text("草稿未发送")
                expect(editor).to_be_focused()
                expect(editor).to_have_value("这条草稿不会自动重发。")
                self.assertNotIn(SEND_ROUTE, attempts)
            finally:
                context.set_offline(False)
            wire.drop_send_ack.set()
            observation = len(attempts), len(selected.record())
            page.keyboard.press("Control+Enter")
            check = self._expect_focused_after_lost_send(page, wire, attempts, observation)
            expect(page.locator("[data-el=question]")).to_have_text("这条草稿不会自动重发。")
            page.clock.fast_forward(51000)
            context.set_offline(True)
            try:
                with page.expect_event("requestfailed", predicate=lambda req: req.url.endswith(BOOTSTRAP_ROUTE)):
                    page.keyboard.press("Enter")
                expect(check).to_be_focused()
                self.assertNotIn(REPLY_ROUTE, attempts)
            finally:
                context.set_offline(False)
            page.keyboard.press("Enter")
            expect(page.locator("[data-el=replyTitle]")).to_be_focused()
            expect(page.locator("[data-el=reply]")).to_have_text(_ANSWER)
            page.keyboard.press("Tab")
            expect(page.locator("[data-el=again]")).to_be_focused()
            # The reply read renewed only READ. The expired SEND grant must
            # be rechecked on Continue, before inviting the next draft.
            before_continue = len(selected.record())
            with page.expect_request(wire.chat.endpoint.origin + BOOTSTRAP_ROUTE) as renewal:
                page.keyboard.press("Enter")
            self.assertEqual(renewal.value.post_data_json, {})
            expect(editor).to_be_focused()
            expect(editor).to_have_value("")
            self.assertEqual(selected.record()[before_continue:], ((BOOTSTRAP_ROUTE, 200, None),))
            self.assertEqual(attempts.count(SEND_ROUTE), 1)
            self.assertEqual(attempts.count(REPLY_ROUTE), 1)
            self.assertEqual(len(captured()), 1)

            # The second turn's submit receipt is lost. A keyboard user can
            # explicitly choose the existing same-ID retry. If it also loses
            # connectivity, return to the read-only check, never to retry.
            start = len(selected.record())
            wire.drop_send_ack.set()
            editor.fill("下一条，仍在同一个会话。")
            editor.press("Control+Enter")
            expect(check).to_be_focused()
            retry = page.get_by_role("button", name="重试原请求")
            page.keyboard.press("Tab")
            expect(retry).to_be_focused()
            context.set_offline(True)
            try:
                with page.expect_event("requestfailed", predicate=lambda req: req.url.endswith(SEND_ROUTE)):
                    page.keyboard.press("Enter")
                expect(check).to_be_focused()
            finally:
                context.set_offline(False)
            page.keyboard.press("Tab")
            expect(retry).to_be_focused()
            # The offline event retired the old READ proof, not the
            # exact-ID SEND retry. Its completed ack must now be followed
            # by a fresh EMPTY scope check before the original READ.
            with page.expect_request(wire.chat.endpoint.origin + BOOTSTRAP_ROUTE) as read_scope:
                page.keyboard.press("Enter")
            self.assertEqual(read_scope.value.post_data_json, {})
            expect(page.locator("[data-el=reply]")).to_have_text(_ANSWER)
            expect(page.locator("[data-el=replyTitle]")).to_be_focused()
            page.keyboard.press("Tab")
            expect(page.locator("[data-el=again]")).to_be_focused()
            with page.expect_request(wire.chat.endpoint.origin + BOOTSTRAP_ROUTE) as next_scope:
                page.keyboard.press("Enter")
            self.assertEqual(next_scope.value.post_data_json, {})
            expect(editor).to_be_focused()
            expect(editor).to_be_editable()
            expect(editor).to_have_value("")
            rows = selected.record()[start:]
            # Both SENDs use the same already-authorized operation.
            # The interrupted READ proof is renewed with an empty BOOT,
            # and the second explicit Continue has its own scope check.
            self.assertEqual([(route, status) for route, status, _ in rows],
                             [(SEND_ROUTE, 200), (SEND_ROUTE, 200), (BOOTSTRAP_ROUTE, 200),
                              (REPLY_ROUTE, 200), (BOOTSTRAP_ROUTE, 200)])
            operation = rows[0][2]
            self.assertIsNotNone(operation)
            self.assertTrue(all(rows[i][2] == operation for i in (0, 1, 3)))
            self.assertTrue(all(rows[i][2] is None for i in (2, 4)))
            self.assertNotIn(operation, [op for _, _, op in selected.record()[:before_continue]])
            self.assertEqual(len(captured()), 2)
            self.assertEqual([row["role"] for row in self.app.history(self.shared)], ["user", "assistant"] * 2)
            self.no_leak(page, attempts)

    def test_explicit_reply_read_never_takes_back_focus_after_tab(self):
        # Each wire is new, but both subtests use the same SQLite conversation.
        prior = []
        for lose_read in (False, True):
            with self.subTest(lose_read=lose_read):
                self.assertEqual(self.app.history(self.shared), prior)
                question = "读取回执会中断，我正在看帮助。" if lose_read else "读取回执会送达，我正在看帮助。"
                arrived, release, expired = Event(), Event(), Event()

                class HoldReadReceipt(Handler):
                    def _write_response(self, status, headers, body):
                        # Pause only the finished same-turn READ, never the SEND or the model.
                        if self.path == REPLY_ROUTE and self.command == "POST" and status == 200:
                            arrived.set()
                            if not release.wait(5):
                                expired.set()
                        return super()._write_response(status, headers, body)

                with self.service() as (wire, workspace, controls, selected, captured):
                    wire.RequestHandlerClass = HoldReadReceipt
                    context, page, attempts = self.page(wire, 375)
                    try:
                        self.allow(context, page, wire, workspace, controls)
                        start = len(selected.record())
                        wire.drop_send_ack.set()
                        self.box(page).fill(question)
                        observation = len(attempts), start
                        self.box(page).press("Control+Enter")
                        check = self._expect_focused_after_lost_send(page, wire, attempts, observation)
                        self.assertNotIn(REPLY_ROUTE, attempts)
                        if lose_read:
                            wire.drop_reply_ack.set()
                        help_toggle = page.locator(".mc-help-panel summary")
                        try:
                            page.keyboard.press("Enter")
                            self.assertTrue(arrived.wait(4), "explicit reply was not served")
                            for _ in range(5):
                                if help_toggle.evaluate("n => n === document.activeElement"):
                                    break
                                page.keyboard.press("Tab")
                            expect(help_toggle).to_be_focused()
                        finally:
                            release.set()
                        expect(page.locator("#mobile-composer [data-phase]")).to_have_attribute(
                            "data-phase", "offline" if lose_read else "done")
                        expect(page.locator("[data-el=reply]")).to_have_text("" if lose_read else _ANSWER)
                        if lose_read:
                            expect(check).to_be_visible()
                        expect(help_toggle).to_be_focused()
                        self.assertFalse(expired.is_set(), "read completed before the manual focus move")
                        self.assertFalse(wire.drop_reply_ack.is_set())
                        self.assertEqual((attempts.count(SEND_ROUTE), attempts.count(REPLY_ROUTE)), (1, 1))
                        rows = selected.record()[start:]
                        self.assertEqual([(r, s) for r, s, _ in rows], [(SEND_ROUTE, 200), (REPLY_ROUTE, 200)])
                        self.assertEqual(rows[0][2], rows[1][2])
                        self.assertEqual(len(captured()), 1)
                        history = self.app.history(self.shared)
                        self.assertEqual(history[:len(prior)], prior)
                        self.assertEqual([(m["role"], m["text"]) for m in history[len(prior):]],
                                         [("user", question), ("assistant", _ANSWER)])
                        prior = history
                    finally:
                        release.set()
                        context.close()

    def test_touch_outage_never_auto_focuses_editor(self):
        with self.service() as (wire, workspace, controls, selected, captured):
            page, _, attempts = self.unsent_draft(wire, workspace, controls, selected, captured, 375)
            expect(self.box(page)).not_to_be_focused()
            self.assertNotIn(SEND_ROUTE, attempts)

    def test_keyboard_does_not_take_focus_back_after_user_moves_or_revoke(self):
        for revoke in (False, True):
            with self.subTest(revoke=revoke):
                entered, release = Event(), Event()

                def model(_):
                    entered.set()
                    return 200 if release.wait(5) else 503

                with self.service(model) as (wire, workspace, controls, selected, captured):
                    context, page, attempts = self.page(wire, 375)
                    try:
                        phone = self.allow(context, page, wire, workspace, controls)
                        with page.expect_response(wire.chat.endpoint.origin + SEND_ROUTE) as sent:
                            try:
                                editor = self.box(page)
                                editor.fill("焦点已经由本人移开。")
                                with _observe_first_send(wire) as first_send:
                                    editor.press("Control+Enter")
                                    if not entered.wait(4):
                                        self.fail("keyboard SEND: synthetic provider entry not observed within 4s; "
                                                  + _keyboard_entry_snapshot(first_send, captured))
                                summary = page.locator(".mc-help-panel summary")
                                for _ in range(5):
                                    if summary.evaluate("n => n === document.activeElement"):
                                        break
                                    page.keyboard.press("Tab")
                                expect(summary).to_be_focused()
                                if revoke:
                                    self.assertTrue(controls.revoke(phone, self.shared, confirmed=True))
                            finally:
                                release.set()
                        self.assertEqual(sent.value.status, 403 if revoke else 200)
                        expect(page.locator("[data-el=state]")).to_have_text(
                            "连接已断开" if revoke else "已收到回复")
                        expect(summary).to_be_focused()
                        self.assertEqual(attempts.count(SEND_ROUTE), 1)
                        self.assertEqual(len(captured()), 1)
                        self.no_leak(page, attempts)
                    finally:
                        context.close()

    def test_fresh_continuation_checks_changed_scope_before_inviting_a_draft(self):
        with self.service() as (wire, workspace, controls, selected, captured):
            context, page, attempts = self.page(wire, 390)
            phone = self.allow(context, page, wire, workspace, controls)
            self.send(page, "第一条合成消息")
            expect(page.locator("[data-el=reply]")).to_have_text(_ANSWER)
            other_before = self.app.history(self.other)
            self.assertTrue(workspace.replace_status_scope(phone.device_id,
                            thread_ids=frozenset({self.other}), confirmed=True))
            self.assertEqual(controls.allow(phone, self.other, confirmed=True).state, "allowed")
            selected.switch(self.other)
            before = selected.record()
            # The old browser proof is fresh; the explicit next-question
            # check must not open an editor under the newly selected scope.
            with page.expect_response(wire.chat.endpoint.origin + BOOTSTRAP_ROUTE) as checked:
                page.get_by_role("button", name="继续提问", exact=True).tap()
            self.assertEqual(checked.value.status, 200)
            self.assertEqual(checked.value.request.post_data_json, {})
            self.assertEqual(checked.value.json()["thread_id"], self.other)
            expect(page.locator("#connection-title")).to_have_text("当前会话已变更")
            expect(self.box(page)).to_be_disabled()
            expect(self.box(page)).to_have_value("")
            expect(page.locator("[data-el=reply]")).to_have_text("")
            expect(page.locator("[data-el=previousReply]")).to_have_text("")
            self.assertEqual(selected.record(), before + ((BOOTSTRAP_ROUTE, 200, None),))
            # Only a later explicit connection check may open the new empty
            # editor. It cannot carry the previous reply or send anything.
            page.get_by_role("button", name="检查连接", exact=True).tap()
            expect(self.box(page)).to_be_editable()
            expect(self.box(page)).to_have_value("")
            expect(page.locator("[data-el=previousReply]")).to_have_text("")
            self.assertEqual(selected.record(), before + ((BOOTSTRAP_ROUTE, 200, None),) * 2)
            self.assertEqual(attempts.count(SEND_ROUTE), 1)
            self.assertEqual(attempts.count(REPLY_ROUTE), 1)
            self.assertEqual(len(captured()), 1)
            self.assertEqual(self.app.history(self.other), other_before)
            self.no_leak(page, attempts)

    def test_new_scope_after_cache_expiry_clears_without_sending_old_draft(self):
        with self.service() as (wire, workspace, controls, selected, captured):
            context, page, attempts = self.page(wire, 390)
            page.clock.install()
            phone = self.allow(context, page, wire, workspace, controls)
            self.send(page, "第一条合成消息")
            expect(page.locator("[data-el=reply]")).to_have_text(_ANSWER)
            page.get_by_role("button", name="继续提问").tap()
            self.box(page).fill("这条旧草稿不应发到新会话。")
            self.assertTrue(workspace.replace_status_scope(phone.device_id,
                            thread_ids=frozenset({self.other}), confirmed=True))
            self.assertEqual(controls.allow(phone, self.other, confirmed=True).state, "allowed")
            selected.switch(self.other)
            page.clock.fast_forward(51000)
            page.get_by_role("button", name="发送", exact=True).tap()
            expect(page.get_by_text("当前会话已变更", exact=True)).to_be_visible()
            expect(self.box(page)).to_be_disabled()
            expect(self.box(page)).to_have_value("")
            expect(page.locator("[data-el=reply]")).to_have_text("")
            self.assertEqual(len([r for r in selected.record() if r[0] == SEND_ROUTE]), 1)
            page.get_by_role("button", name="检查连接", exact=True).tap()
            expect(self.box(page)).to_be_enabled()
            self.send(page, "新会话中由本人确认的下一条")
            expect(page.locator("[data-el=reply]")).to_have_text(_ANSWER)
            self.assertEqual(len(captured()), 2)
            self.no_leak(page, attempts)
        self.assertEqual([row["text"] for row in self.app.history(self.other)],
                         [host.PRIVATE, "新会话中由本人确认的下一条", _ANSWER])

    def test_offline_during_reply_refresh_never_restores_a_sent_message_as_a_draft(self):
        with self.service() as (wire, workspace, controls, selected, captured):
            context, page, attempts = self.page(wire, 390)
            page.clock.install()
            self.allow(context, page, wire, workspace, controls)
            message = "电脑已收到，不要再发送。"
            wire.drop_send_ack.set()
            self.send(page, message)
            expect(page.locator("#connection-title")).to_have_text("连接暂时中断")
            page.clock.fast_forward(51000)
            check = page.get_by_role("button", name="查看回复", exact=True)
            context.set_offline(True)
            try:
                with page.expect_event("requestfailed", predicate=lambda req: req.url.endswith(BOOTSTRAP_ROUTE)):
                    check.tap()
                expect(check).to_be_visible()
                expect(self.box(page)).to_be_disabled()
                expect(self.box(page)).to_have_value("")
                expect(page.locator("[data-el=question]")).to_have_text(message)
                self.assertEqual(attempts.count(SEND_ROUTE), 1)
                self.assertNotIn(REPLY_ROUTE, attempts)
            finally:
                context.set_offline(False)
            check.tap()
            expect(page.locator("[data-el=reply]")).to_have_text(_ANSWER)
            rows = [r for r in selected.record() if r[0] in (SEND_ROUTE, REPLY_ROUTE)]
            self.assertEqual([r[0] for r in rows], [SEND_ROUTE, REPLY_ROUTE])
            self.assertEqual(rows[0][2], rows[1][2])
            self.assertEqual(len(captured()), 1)
            self.no_leak(page, attempts)

    def test_uncertain_send_after_scope_change_warns_to_check_original_conversation(self):
        with self.service() as (wire, workspace, controls, selected, captured):
            context, page, attempts = self.page(wire, 390)
            page.clock.install()
            phone = self.allow(context, page, wire, workspace, controls)
            message = "可能已送达：只核对原来的同名会话"
            wire.drop_send_ack.set()
            self.send(page, message)
            expect(page.locator("#connection-title")).to_have_text("连接暂时中断")
            expect(page.locator("[data-el=question]")).to_have_text(message)
            self.assertTrue(workspace.replace_status_scope(phone.device_id,
                            thread_ids=frozenset({self.other}), confirmed=True))
            self.assertEqual(controls.allow(phone, self.other, confirmed=True).state, "allowed")
            selected.switch(self.other)
            page.clock.fast_forward(51000)
            page.get_by_role("button", name="查看回复", exact=True).tap()
            expect(page.locator("#connection-title")).to_have_text("当前会话已变更")
            detail = page.locator("#connection-detail")
            expect(detail).to_contain_text("上一条消息可能已送达")
            expect(detail).to_contain_text("先到电脑的原对话核对，不要重发")
            expect(self.box(page)).to_be_disabled()
            expect(self.box(page)).to_have_value("")
            expect(page.locator("[data-el=question]")).to_have_text("")
            page.get_by_role("button", name="检查连接", exact=True).tap()
            expect(self.box(page)).to_be_enabled()
            expect(self.box(page)).to_have_value("")
            self.assertEqual((attempts.count(SEND_ROUTE), attempts.count(REPLY_ROUTE), len(captured())), (1, 0, 1))
            self.assertEqual([r["text"] for r in self.app.history(self.shared)], [message, _ANSWER])
            self.assertEqual([r["text"] for r in self.app.history(self.other)], [host.PRIVATE])
            self.no_leak(page, attempts)

    def test_confirmed_send_lost_reply_can_only_check_even_after_token_expiry(self):
        with self.service() as (wire, workspace, controls, selected, captured):
            for width in (320, 390, 430):
                with self.subTest(width=width):
                    context, page, attempts = self.page(wire, width)
                    if width == 320:
                        page.set_viewport_size({"width": 320, "height": 568})
                    page.clock.install()
                    self.allow(context, page, wire, workspace, controls)
                    start, calls = len(selected.record()), len(captured())
                    wire.drop_reply_ack.set()
                    message = f"宽度 {width}，已收到但未取回的回复。"
                    adapter_start = len(selected.turn_results())
                    with (_observe_turn(page, wire.chat.endpoint.origin) as trace,
                          _observe_first_send(wire) as first_send):
                        self.send(page, message)
                        check = page.locator("[data-el=check]")
                        try:
                            expect(check).to_be_visible()
                        except (AssertionError, BrowserError):
                            # Capture the existing per-turn observations before the
                            # two explanatory DOM reads. No new action, recovery,
                            # retry, or change to the original visibility budget.
                            events, script_error = trace()
                            first_host = first_send.close()
                            provider_calls_delta = len(captured()) - calls
                            adapter = selected.turn_results()[adapter_start:adapter_start + 8]
                            drop_consumed = not wire.drop_reply_ack.is_set()
                            connection = _observed_phase(page, "#connection-title", _CONNECTION_PHASE)
                            composer = _observed_phase(page, "[data-el=state]", _COMPOSER_PHASE)
                            # Collapse arbitrary browser error strings to one label.
                            stages = tuple((route, stage if type(stage) is int or
                                            stage in ("started", "finished") else "failed")
                                           for route, stage in events)
                            raise AssertionError(
                                f"lost-reply check unavailable: width={width}; "
                                f"drop_consumed={drop_consumed}; adapter={adapter}; browser={stages}; "
                                f"first_send_host={first_host}; provider_calls_delta={provider_calls_delta}; "
                                f"script_error={script_error}; connection={connection}; composer={composer}"
                            ) from None
                        expect(page.locator("[data-el=retry]")).to_be_hidden(timeout=1000)
                        expect(page.locator("#connection-title")).to_have_text("暂未取回回复")
                        events, _ = trace()
                    # A complete host result is not a browser receipt. The
                    # test below independently checks no extra SEND or retry.
                    self.assertIn(("reply", 200, "text"), selected.turn_results()[adapter_start:])
                    self.assertIn(("send", 200), events)
                    self.assertNotIn(("reply", 200), events)
                    self.assertTrue(any(route == "reply" and isinstance(stage, str)
                                        and bootstrap_fixture._NET_ERROR.fullmatch(stage)
                                        for route, stage in events))
                    expect(page.locator("[data-el=questionTitle]")).to_have_text("电脑已收到消息")
                    expect(page.locator("[data-el=question]")).to_have_text(message)
                    expect(page.locator("[data-el=reply]")).to_have_text("")
                    expect(self.box(page)).to_be_disabled()
                    self.assertGreaterEqual(check.bounding_box()["height"], 44)
                    for item in (check, page.locator("[data-el=status]")):
                        expect(item).to_be_in_viewport(ratio=1)
                    self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                    page.clock.fast_forward(51000)
                    # Neither foregrounding nor an out-of-band click on a
                    # hidden retry button may reopen submission or discard it.
                    page.evaluate("""() => {
                        dispatchEvent(new Event('online'));
                        document.dispatchEvent(new Event('visibilitychange'));
                        document.querySelector('[data-el=retry]').click();
                    }""")
                    expect(check).to_be_enabled()
                    expect(page.locator("[data-el=question]")).to_have_text(message)
                    self.assertEqual([r[0] for r in selected.record()[start:]], [SEND_ROUTE, REPLY_ROUTE])
                    check.tap()
                    expect(page.locator("[data-el=reply]")).to_have_text(_ANSWER)
                    rows = selected.record()[start:]
                    self.assertEqual([r[0] for r in rows],
                                     [SEND_ROUTE, REPLY_ROUTE, BOOTSTRAP_ROUTE, REPLY_ROUTE])
                    self.assertEqual(len({r[2] for r in rows if r[0] != BOOTSTRAP_ROUTE}), 1)
                    self.assertEqual(attempts.count(SEND_ROUTE), 1)
                    self.assertEqual(len(captured()), calls + 1)
                    self.no_leak(page, attempts)
                    context.close()

    def test_approved_bootstrap_reply_loss_reports_adapter_not_editor_success(self):
        class LoseApprovedBootstrap(Handler):
            def _write_response(self, status, headers, body):
                if self.path == BOOTSTRAP_ROUTE and status == 200:
                    # Cut this disposable TLS stream after the real adapter
                    # prepared a 200 but before any response bytes.
                    self.close_connection = True
                    self.connection.shutdown(socket.SHUT_RDWR)
                    return None
                return super()._write_response(status, headers, body)

        with self.service() as (wire, workspace, controls, selected, captured):
            wire.RequestHandlerClass = LoseApprovedBootstrap
            context, page, attempts = self.page(wire, 430)
            with self.assertRaisesRegex(
                    AssertionError, r"post-approval bootstrap: width=430; phase=offline; "
                    r"script_error=False; browser=\('started', 'net::ERR_[A-Z0-9_]+'\); adapter=\(200,\)"):
                self.allow(context, page, wire, workspace, controls)
            expect(self.box(page)).to_be_disabled()
            self.assertEqual(attempts.count(BOOTSTRAP_ROUTE), 2)  # pre-grant and one explicit check
            self.assertEqual(selected.record(), ((BOOTSTRAP_ROUTE, 403, None),
                                                  (BOOTSTRAP_ROUTE, 200, None)))
            self.assertNotIn(SEND_ROUTE, attempts)
            self.assertEqual(captured(), ())
            self.no_leak(page, attempts)

    def test_long_question_keeps_receipt_and_reply_in_view_without_resending(self):
        with self.service() as (wire, workspace, controls, selected, captured):
            for width, height in ((320, 568), (390, 844), (430, 932)):
                with self.subTest(width=width):
                    context, page, attempts = self.page(wire, width)
                    page.set_viewport_size({"width": width, "height": height})
                    self.allow(context, page, wire, workspace, controls)
                    calls = len(captured())
                    # Exercise both hard line breaks and a long unbroken word.
                    message = "多行文本样本。\n" * 65 if width != 390 else "ABC123" * 120
                    self.box(page).fill(message)
                    send = page.get_by_role("button", name="发送", exact=True)
                    expect(send).to_be_in_viewport(ratio=1)
                    wire.drop_reply_ack.set()
                    send.tap()
                    check = page.locator("[data-el=check]")
                    for item in (check, page.locator("[data-el=status]")):
                        expect(item).to_be_in_viewport(ratio=1)
                    question = page.locator("[data-el=question]")
                    toggle = page.get_by_role("button", name="展开全文")
                    expect(toggle).to_have_attribute("aria-expanded", "false")
                    self.assertEqual(toggle.get_attribute("aria-controls"), question.get_attribute("id"))
                    self.assertGreaterEqual(toggle.bounding_box()["height"], 44)
                    self.assertEqual(question.text_content(), message)
                    self.assertTrue(question.evaluate("e => e.scrollHeight > e.clientHeight"))
                    previous = list(attempts)
                    toggle.tap()
                    collapse = page.get_by_role("button", name="收起全文")
                    expect(collapse).to_have_attribute("aria-expanded", "true")
                    self.assertTrue(question.evaluate("e => e.scrollHeight <= e.clientHeight + 1"))
                    collapse.tap()
                    expect(check).to_be_in_viewport(ratio=1)
                    self.assertEqual(previous, attempts)
                    check.tap()
                    reply = page.locator("[data-el=reply]")
                    expect(reply).to_have_text(_ANSWER)
                    expect(reply).to_be_in_viewport(ratio=1)
                    self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                    self.assertEqual(attempts.count(SEND_ROUTE), 1)
                    self.assertEqual(attempts.count(REPLY_ROUTE), 2)
                    self.assertEqual(len(captured()), calls + 1)
                    self.assertEqual(captured()[-1][1]["messages"][-1]["content"], message)
                    page.get_by_role("button", name="断开此页").tap()
                    expect(question).to_have_text("")
                    expect(page.locator("[data-el=questionToggle]")).to_be_hidden()
                    self.no_leak(page, attempts)
                    context.close()

    def test_confirmed_send_lost_reply_revocation_scrubs_without_resubmitting(self):
        with self.service() as (wire, workspace, controls, selected, captured):
            context, page, attempts = self.page(wire, 390)
            phone = self.allow(context, page, wire, workspace, controls)
            wire.drop_reply_ack.set()
            self.send(page, "只许取回这一次的回复")
            check = page.locator("[data-el=check]")
            expect(check).to_be_visible()
            self.assertTrue(controls.revoke(phone, self.shared, confirmed=True))
            check.tap()
            expect(page.locator("[data-el=state]")).to_have_text("连接已断开")
            expect(page.locator("[data-el=question]")).to_have_text("")
            expect(page.locator("[data-el=reply]")).to_have_text("")
            expect(check).to_be_hidden()
            expect(self.box(page)).to_be_disabled()
            self.assertEqual(attempts.count(SEND_ROUTE), 1)
            self.assertEqual(attempts.count(REPLY_ROUTE), 2)
            self.assertEqual(len(captured()), 1)
            self.no_leak(page, attempts)

    def test_expired_uncertain_send_cannot_retry_under_new_grant(self):
        with self.service() as (wire, workspace, controls, selected, captured):
            context, page, attempts = self.page(wire, 390)
            page.clock.install()
            phone = self.allow(context, page, wire, workspace, controls)
            wire.drop_send_ack.set()
            self.send(page, "已经入库但回执丢失的合成消息")
            expect(page.get_by_text("连接暂时中断", exact=True)).to_be_visible()
            self.assertTrue(controls.revoke(phone, self.shared, confirmed=True))
            self.assertEqual(controls.allow(phone, self.shared, confirmed=True).state, "allowed")
            page.clock.fast_forward(51000)
            before = selected.record()
            page.get_by_role("button", name="重试原请求").tap()
            expect(page.get_by_text("续聊权限或回复未能确认", exact=True)).to_be_visible()
            expect(page.locator("#connection-detail")).to_contain_text("上一条消息可能已送达")
            expect(page.locator("#connection-detail")).to_contain_text("先到电脑的原对话核对，不要重发")
            expect(self.box(page)).to_be_disabled()
            expect(page.locator("[data-el=question]")).to_have_text("")
            self.assertEqual(selected.record(), before)
            self.assertEqual(len(captured()), 1)
            self.no_leak(page, attempts)

    def test_refreshes_only_reply_when_inference_outlives_browser_token_cache(self):
        entered, release = Event(), Event()

        def model(_):
            entered.set()
            return 200 if release.wait(8) else 503

        with self.service(model) as (wire, workspace, controls, selected, captured):
            context, page, attempts = self.page(wire, 320)
            page.clock.install()
            self.allow(context, page, wire, workspace, controls)
            start = len(selected.record())
            with page.expect_response(wire.chat.endpoint.origin + REPLY_ROUTE):
                try:
                    self.send(page, "长推理返回后只刷新回复凭证。")
                    self.assertTrue(entered.wait(5))
                    page.clock.fast_forward(51000)
                finally:
                    release.set()
            expect(page.locator("[data-el=reply]")).to_have_text(_ANSWER)
            rows = selected.record()[start:]
            self.assertEqual([(route, status) for route, status, _ in rows],
                             [(SEND_ROUTE, 200), (BOOTSTRAP_ROUTE, 200), (REPLY_ROUTE, 200)])
            self.assertEqual(rows[0][2], rows[-1][2])
            self.assertEqual(len(captured()), 1)
            self.no_leak(page, attempts)

    def test_preapproval_redeem_wire_loss_is_reported_without_retry_or_approval(self):
        class LosePreapprovalResponse(Handler):
            def _write_response(self, status, headers, body):
                if self.path == REDEEM_ROUTE and status == 403:
                    # Cut TLS after the real adapter's negative result, before
                    # any response bytes; do not fabricate a browser result.
                    self.connection.shutdown(socket.SHUT_RDWR)
                    raise ConnectionError("synthetic response loss")
                return super()._write_response(status, headers, body)

        with self.service() as (wire, workspace, controls, selected, captured):
            wire.RequestHandlerClass = LosePreapprovalResponse
            context, page, attempts = self.page(wire, 320)
            with self.assertRaisesRegex(
                    AssertionError,
                    r"browser pairing redeem-before-owner: .*'started': 1, 'status': None, "
                    r"'network': 'net::ERR_[A-Z0-9_]+'\}; "
                    r"fixture=\(\(403, 'prepared'\), \(403, 'write-error'\)\)"):
                self.allow(context, page, wire, workspace, controls)
            self.assertEqual(attempts.count(CLAIM_ROUTE), 1)
            self.assertEqual(attempts.count(REDEEM_ROUTE), 1)
            self.assertEqual(context.cookies(), [])
            self.assertEqual(workspace.pairing.snapshot().state, "comparison")
            self.assertEqual(workspace.pairing.snapshot().phones, ())
            self.assertEqual(selected.record(), ((BOOTSTRAP_ROUTE, 403, None),))
            self.assertEqual(captured(), ())
            self.no_leak(page, attempts)

    def test_interrupted_send_can_check_while_running_without_resend_or_disconnect(self):
        entered, release = Event(), Event()

        def model(_):
            entered.set()
            return 200 if release.wait(8) else 503

        with self.service(model) as (wire, workspace, controls, selected, captured):
            context, page, attempts = self.page(wire, 320)
            page.clock.install()
            self.allow(context, page, wire, workspace, controls)
            prompt = "信号中断后查看同一条回复，不再发送。"
            check = page.get_by_role("button", name="查看回复", exact=True)
            retry = page.get_by_role("button", name="重试原请求", exact=True)
            # Only the browser clock advances. The real service and model
            # are still on the first attempt, which has not published yet.
            wire.drop_send_ack.set()
            try:
                self.send(page, prompt)
                self.assertTrue(entered.wait(5))
                page.clock.fast_forward(66000)
                expect(page.get_by_text("连接暂时中断", exact=True)).to_be_visible()
                with page.expect_response(wire.chat.endpoint.origin + REPLY_ROUTE) as pending:
                    check.tap()
                self.assertEqual(pending.value.status, 200)
                self.assertEqual(pending.value.json(), {"state": "running"})
                expect(page.locator("#connection-title")).to_have_text("电脑已收到消息")
                expect(page.locator("[data-el=state]")).to_have_text("等待回复")
                # The offline event now retires the READ proof. Its next
                # explicit check must fail at the EMPTY bootstrap, before
                # an original body READ. Preserve the same hard event gate.
                context.set_offline(True)
                before_check = len(attempts), len(selected.record())
                try:
                    with page.expect_event("requestfailed", predicate=lambda req: req.url.endswith(BOOTSTRAP_ROUTE)) as stopped:
                        check.tap()
                    self.assertEqual(stopped.value.post_data_json, {})
                    expect(check).to_be_visible()
                    expect(retry).to_be_hidden(timeout=1000)
                    expect(page.locator("[data-el=questionTitle]")).to_have_text("电脑已收到消息")
                    self.assertEqual(attempts[before_check[0]:], [BOOTSTRAP_ROUTE])
                    self.assertEqual(len(selected.record()), before_check[1])
                finally:
                    context.set_offline(False)
                expect(page.locator("[data-el=question]")).to_have_text(prompt)
                expect(page.locator("[data-el=reply]")).to_have_text("")
                expect(check).to_be_enabled()
                expect(retry).to_be_hidden()
                self.assertEqual(attempts.count(SEND_ROUTE), 1)
                self.assertEqual(attempts.count(REPLY_ROUTE), 1)
            finally:
                release.set()
                self.assertTrue(selected.send_done.wait(5))
            before_read = len(selected.record())
            with page.expect_request(wire.chat.endpoint.origin + BOOTSTRAP_ROUTE) as renewed:
                with page.expect_response(wire.chat.endpoint.origin + REPLY_ROUTE) as completed:
                    check.tap()
            self.assertEqual(renewed.value.post_data_json, {})
            self.assertEqual(completed.value.status, 200)
            self.assertEqual([(route, status) for route, status, _ in selected.record()[before_read:]],
                             [(BOOTSTRAP_ROUTE, 200), (REPLY_ROUTE, 200)])
            self.assertEqual(attempts.count(REPLY_ROUTE), 2)
            expect(page.locator("[data-el=reply]")).to_have_text(_ANSWER)
            rows = [r for r in selected.record() if r[0] in (SEND_ROUTE, REPLY_ROUTE)]
            self.assertEqual([r[0] for r in rows], [REPLY_ROUTE, SEND_ROUTE, REPLY_ROUTE])
            self.assertEqual(len({r[2] for r in rows}), 1)
            self.assertEqual(len(captured()), 1)
            self.assertEqual([(r["role"], r["text"]) for r in self.app.history(self.shared)],
                             [("user", prompt), ("assistant", _ANSWER)])
            self.no_leak(page, attempts)

    def test_provider_unavailable_after_accept_keeps_thread_and_never_resends_on_reconnect(self):
        original, followup = "只发一次的合成问题", "恢复后的新问题"

        def model(payload):
            return 503 if payload["messages"][-1]["content"] == original else 200

        with self.service(model) as (wire, workspace, controls, selected, captured):
            context, page, attempts = self.page(wire, 390)
            self.allow(context, page, wire, workspace, controls)
            with page.expect_response(wire.chat.endpoint.origin + SEND_ROUTE) as receipt:
                self.send(page, original)
            # The wire deliberately discloses no reason: a 503 after acceptance
            # is indistinguishable here from a grant revoked in flight.
            self.assertEqual(receipt.value.status, 403)
            expect(page.locator("#connection-title")).to_have_text("续聊权限或回复未能确认")
            expect(page.locator("#connection-detail")).to_contain_text("先到电脑的原对话核对，不要重发")
            expect(page.get_by_role("link", name="打开配对页")).to_have_attribute("href", "/mobile/pair/")
            expect(page.locator("#connection-guide")).to_be_visible()
            expect(self.box(page)).to_be_disabled()
            expect(page.locator("[data-el=question]")).to_have_text("")
            expect(page.locator("[data-el=reply]")).to_have_text("")
            expect(page.locator("[data-el=retry]")).to_be_hidden()
            self.assertEqual([(r["role"], r["text"]) for r in self.app.history(self.shared)], [("user", original)])
            # Both an explicit connection check and complete navigation renew
            # scope only. Neither is a retry of the already-recorded operation.
            self._expect_approved_editor(page, wire)
            page.reload(wait_until="domcontentloaded")
            expect(self.box(page)).to_be_enabled()
            expect(self.box(page)).to_have_value("")
            self.assertEqual((attempts.count(SEND_ROUTE), attempts.count(REPLY_ROUTE), len(captured())), (1, 0, 1))
            self.send(page, followup)
            expect(page.locator("[data-el=reply]")).to_have_text(_ANSWER)
            sends = [r for r in selected.record() if r[0] == SEND_ROUTE]
            self.assertEqual([r[1] for r in sends], [403, 200])
            self.assertNotEqual(sends[0][2], sends[1][2])
            self.assertEqual([(r["role"], r["text"]) for r in self.app.history(self.shared)],
                             [("user", original), ("user", followup), ("assistant", _ANSWER)])
            self.assertEqual([r["text"] for r in self.app.history(self.other)], [host.PRIVATE])
            self.assertEqual([p["messages"][-1]["content"] for _, p in captured()], [original, followup])
            self.no_leak(page, attempts)

    def test_revocation_while_processing_clears_actual_page_and_late_output(self):
        entered, release = Event(), Event()

        def model(payload):
            if payload["messages"][-1]["content"] == host.LATE:
                entered.set()
                return 200 if release.wait(8) else 503
            return 200

        with self.service(model) as (wire, workspace, controls, selected, captured):
            context, page, attempts = self.page(wire, 430)
            phone = self.allow(context, page, wire, workspace, controls)
            with page.expect_response(wire.chat.endpoint.origin + SEND_ROUTE) as refused:
                try:
                    self.send(page, host.LATE)
                    self.assertTrue(entered.wait(5))
                    self.assertTrue(controls.revoke(phone, self.shared, confirmed=True))
                finally:
                    release.set()
            self.assertEqual(refused.value.status, 403)
            expect(page.get_by_text("续聊权限或回复未能确认", exact=True)).to_be_visible()
            expect(self.box(page)).to_be_disabled()
            expect(page.locator("[data-el=question]")).to_have_text("")
            expect(page.locator("[data-el=reply]")).to_have_text("")
            self.assertEqual([(row["role"], row["text"]) for row in self.app.history(self.shared)],
                             [("user", host.LATE)])
            self.assertEqual(len(captured()), 1)
            self.no_leak(page, attempts)


class PhoneTLSFixtureLifecycleTests(unittest.TestCase):
    def test_close_drains_accepted_connection_waiting_for_client_hello(self):
        # An accepted TCP connection need not have sent its TLS handshake.
        # Keep the peer open through server close: the fixture, not cleanup of
        # the caller's browser context, must retire its accepted worker.
        entered, retired = Event(), Event()

        class ObservedFixture(Fixture):
            def process_request_thread(self, connection, address):
                entered.set()
                try:
                    return super().process_request_thread(connection, address)
                finally:
                    retired.set()

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as peer:
            with ObservedFixture(ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)) as wire:
                peer.connect(wire.server_address)
                wire.handle_request()
                self.assertTrue(entered.wait(3), "TCP connection was not accepted")
            self.assertTrue(retired.is_set(), "accepted TLS worker outlived its fixture")


class FirstSendDiagnosticsTests(unittest.TestCase):
    """Real TLS, actual local adapter, synthetic provider; no browser needed."""

    setUp = host.FirstPartyHostTextTLS.setUp
    pair_programmatic = host.FirstPartyHostTextTLS.pair_programmatic
    service = FirstPartyPhonePageTLS.service

    def post(self, wire, route, device, payload, *, proof=None, extra=()):
        # A synthetic HTTP client, not a browser acceptance. No credential
        # shortcuts: use the same real TLS/bootstrap and owner grant.
        trust = ssl.create_default_context(cafile=str(self.cert))
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        with closing(HTTPSConnection("127.0.0.1", wire.server_port, context=trust, timeout=5)) as client:
            client.putrequest("POST", route, skip_accept_encoding=True)
            for key, value in (
                    ("Content-Length", str(len(raw))), ("Content-Type", "application/json"),
                    ("Origin", wire.chat.endpoint.origin),
                    ("Cookie", bootstrap_fixture.COOKIE_NAME + "=" + device.session_secret),
                    ("Sec-Fetch-Site", "same-origin"), ("Sec-Fetch-Mode", "same-origin"),
                    ("Sec-Fetch-Dest", "empty"),
                    ((bootstrap_fixture.BOOTSTRAP_HEADER, bootstrap_fixture.BOOTSTRAP_VALUE)
                     if route == BOOTSTRAP_ROUTE else (bootstrap_fixture.BROWSER_CSRF_HEADER, proof)),
                    *extra):
                client.putheader(key, value)
            client.endheaders(raw)
            response = client.getresponse()
            self.assertEqual(response.getheader("Cache-Control"), "no-store")
            self.assertTrue(response.getheader("Set-Cookie") is None, "unexpected cookie response")
            return response.status, json.loads(response.read())

    def approved(self, wire, workspace, controls):
        device, phone = self.pair_programmatic(workspace)
        self.assertEqual(controls.allow(phone, self.shared, confirmed=True).state, "allowed")
        status, tokens = self.post(wire, BOOTSTRAP_ROUTE, device, {})
        self.assertEqual(status, 200)
        self.assertTrue({"send_csrf", "reply_csrf"} <= set(tokens), "missing bootstrap proof")
        request = {"thread_id": self.shared, "operation_id": str(uuid4()),
                   "prompt": host.PROMPT}
        return device, request, tokens

    def test_real_completed_send_not_claimed_by_unrelated_reply(self):
        probe = _FirstSendProbe()
        with self.service() as (wire, workspace, controls, selected, captured):
            device, payload, tokens = self.approved(wire, workspace, controls)
            wire.first_send_probe = probe
            self.assertTrue(self.post(wire, REPLY_ROUTE, device, payload, proof=tokens["reply_csrf"]) ==
                            (403, host.DENIED), "unadmitted REPLY was not denied")
            self.assertTrue(self.post(wire, SEND_ROUTE, device, payload, proof=tokens["send_csrf"]) ==
                            (200, {"state": "complete"}), "approved SEND did not complete")
            self.assertEqual(len(captured()), 1)
            self.assertIn(("send", 200, "complete"), selected.turn_results())
        # server_close already joined the finite fixture handlers. Reading
        # the completed probe here avoids racing the client's response read.
        self.assertEqual(probe.close(), ("handler", "dispatched", "adapter-entered",
                                         "returned-200", "prepared-200", "written"))

    def test_keyboard_entry_evidence_distinguishes_no_send_from_denied_send(self):
        # Two controls with no provider callback, not a reproduction of the
        # hosted keyboard failure. Use the ordinary revoked permission path.
        probe = _FirstSendProbe()
        prior = self.app.history(self.shared)
        with self.service() as (wire, workspace, controls, selected, captured):
            device, payload, tokens = self.approved(wire, workspace, controls)
            with _observe_first_send(wire) as no_send:
                self.assertEqual(_keyboard_entry_snapshot(no_send, captured),
                                 "first_send_host=(); provider_calls_at_sample=0")
            phone, = workspace.pairing.snapshot().phones
            self.assertTrue(controls.revoke(phone, self.shared, confirmed=True))
            wire.first_send_probe = probe
            self.assertTrue(self.post(wire, SEND_ROUTE, device, payload, proof=tokens["send_csrf"]) ==
                            (403, host.DENIED), "revoked SEND did not remain denied")
        # Fixture teardown joins handlers, so the normal 403 write is complete.
        self.assertEqual(_keyboard_entry_snapshot(probe, captured),
                         "first_send_host=('handler', 'dispatched', 'adapter-entered', 'returned-403', "
                         "'prepared-403', 'written'); provider_calls_at_sample=0")
        self.assertTrue(self.app.history(self.shared) == prior, "revoked control changed history")

    def test_real_early_frame_denial_not_dispatched(self):
        probe = _FirstSendProbe()
        with self.service() as (wire, workspace, controls, selected, captured):
            device, payload, tokens = self.approved(wire, workspace, controls)
            wire.first_send_probe = probe
            self.assertTrue(self.post(wire, SEND_ROUTE, device, payload, proof=tokens["send_csrf"],
                                      extra=(("Expect", "unsupported"),)) == (403, host.DENIED),
                            "unsupported request framing was not denied")
            self.assertEqual((selected.turn_results(), captured()), ((), ()))
        self.assertEqual(probe.close(), ("handler", "prepared-403", "written"))

    def test_real_inflight_adapter_snapshot_is_frozen_before_return(self):
        entered, release = Event(), Event()

        def held_provider(_):
            entered.set()
            return 200 if release.wait(8) else 503

        with self.service(held_provider) as (wire, workspace, controls, selected, captured):
            device, payload, tokens = self.approved(wire, workspace, controls)
            with _observe_first_send(wire) as probe, ThreadPoolExecutor(max_workers=1) as worker:
                sent = worker.submit(self.post, wire, SEND_ROUTE, device, payload, proof=tokens["send_csrf"])
                try:
                    self.assertTrue(entered.wait(3))
                    observed = ("handler", "dispatched", "adapter-entered")
                    self.assertEqual(probe.close(), observed)
                    self.assertEqual(selected.turn_results(), ())
                    self.assertEqual(len(captured()), 1)
                    self.assertFalse(probe.claim())
                    probe.note("private-marker")  # never evidence
                finally:
                    release.set()
                self.assertTrue(sent.result(timeout=5) == (200, {"state": "complete"}),
                                "approved SEND did not complete after provider release")
                self.assertIn(("send", 200, "complete"), selected.turn_results())
        self.assertEqual(probe.close(), observed)
        self.assertIsNone(wire.first_send_probe)

    def test_real_intentional_drop_is_not_reported_as_written(self):
        probe = _FirstSendProbe()
        with self.service() as (wire, workspace, controls, selected, captured):
            device, payload, tokens = self.approved(wire, workspace, controls)
            wire.first_send_probe = probe
            wire.drop_send_ack.set()
            with self.assertRaises(OSError):
                self.post(wire, SEND_ROUTE, device, payload, proof=tokens["send_csrf"])
            self.assertFalse(wire.drop_send_ack.is_set())
            self.assertIn(("send", 200, "complete"), selected.turn_results())
            self.assertEqual(len(captured()), 1)
        self.assertEqual(probe.close(), ("handler", "dispatched", "adapter-entered",
                                         "returned-200", "prepared-200", "drop-selected",
                                         "drop-returned"))


class PrePairDiagnosticsTests(unittest.TestCase):
    """Socket-free fixture controls. No browser run, navigation, or credentials."""
    def exercise(self, probe, *, status=403, write_error=False, early_denial=False,
                 target=BOOTSTRAP_ROUTE):
        response = SimpleNamespace(status=status, headers=(), body=b"synthetic-body")
        service = Mock()
        service.reply.return_value = response
        with patch.object(RecordedBrowserWire, "binding", return_value=service):
            wire = RecordedBrowserWire(SimpleNamespace(endpoint=None), None)
        handler = object.__new__(Handler)
        handler.server = SimpleNamespace(startup_probe=probe, chat=wire)
        handler.command, handler.path = "POST", target
        handler.requestline = "POST " + target + " HTTP/1.1"
        handler._write_response = Mock(side_effect=OSError("private error text") if write_error else None)

        def dispatch(h):
            if early_denial:
                return h._respond(403, (), b"")
            result = h.server.chat.reply(raw_target=h.path)
            return h._respond(result.status, result.headers, result.body)

        with patch.object(host.Handler, "_request", dispatch):
            if write_error:
                with self.assertRaises(OSError):
                    handler._request()
            else:
                handler._request()
        self.assertIsNone(_STARTUP_REQUEST.get())
        self.assertEqual(service.reply.call_count, 0 if early_denial else 1)
        handler._write_response.assert_called_once()

    def test_expected_denial_response_vs_early_handler_denial(self):
        probe = _StartupProbe()
        self.exercise(probe)
        self.assertEqual(probe.close(), ("handler", "dispatched", "returned-403",
                                         "prepared-403", "written"))
        probe = _StartupProbe()
        self.exercise(probe, early_denial=True)
        self.assertEqual(probe.close(), ("handler", "prepared-403", "written"))

    def test_write_error_is_not_written_and_other_status_is_bounded(self):
        probe = _StartupProbe()
        self.exercise(probe, status=503, write_error=True)
        self.assertEqual(probe.close(), ("handler", "dispatched", "returned-other",
                                         "prepared-other", "write-error"))

    def test_only_first_exact_request_and_no_late_or_unknown_stages(self):
        probe = _StartupProbe()
        self.exercise(probe, target="/unrelated")
        self.assertTrue(probe.claim())  # unrelated request did not consume observation
        self.assertFalse(probe.claim())
        probe.note("private-marker")
        self.assertEqual(probe.close(), ("handler",))
        probe.note("written")
        self.exercise(probe)
        self.assertEqual(probe.close(), ("handler",))
        self.assertEqual(_StartupProbe().close(), ())

    def test_browser_failure_values_are_closed_set(self):
        for raw in (None, "", "net::ERR_PRIVATE_MARKER", "net::ERR_ABORTED private-marker",
                    "https://example.invalid/private-marker"):
            self.assertEqual(_startup_error(raw), "request-failed")
        for known in _STARTUP_NET:
            self.assertEqual(_startup_error(known), known)
        self.assertEqual(set(_STARTUP_NAMES), {*ASSETS, BOOTSTRAP_ROUTE})
        self.assertFalse(any("/" in name for name in _STARTUP_NAMES.values()))


if __name__ == "__main__":
    unittest.main()

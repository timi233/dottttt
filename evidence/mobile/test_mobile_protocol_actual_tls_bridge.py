"""Actual Chromium -> un-intercepted loopback TLS -> private owner protocol.

Run from the checkout:
  PYTHONPATH=. CHROME=/path/to/verified/chromium python3 -B evidence/mobile/test_mobile_protocol_actual_tls_bridge.py

This test uses synthetic workspaces, an exact disposable certificate pin, no
real phone/account, no network relay, and no production routes. A minimal
inert document is here only to give the browser a real same-origin context.
"""
from contextlib import contextmanager
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import socket
import ssl
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread
import time
import unittest

from playwright.sync_api import sync_playwright

from assistant_store import AssistantStore
from mobile_owner_workspace import open_mobile_owner_workspace
from mobile_readonly_protocol import (
    BROWSER_READ_HEADER, BROWSER_READ_VALUE, CLAIM_ROUTE, COOKIE_NAME, REDEEM_ROUTE,
    BrowserStatusReadPolicy, ReadOnlyMobileProtocol, TrustedMobileEndpoint,
)
from server import Workbench
from test_mobile_browser_origin_contract import OPENSSL, _make_tls_assets

PAGE = "/fixture/private-bridge"
TASKS = "/api/tasks"
PRIVATE = "合成文件、标题或正文：不应出现在状态接口"
DENIED = {"status": "denied"}
BODY_LENGTH = re.compile(r"(?:0|[1-9][0-9]{0,2})")
TASK_PATH = re.compile(r"/api/tasks/[a-f0-9]{32}")


@dataclass(frozen=True)
class WireShape:
    kind: str
    status: int
    origin: str
    same_origin_fetch: bool
    marker: bool
    cookie: bool
    set_cookie: bool


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *ignored):
        pass

    def _respond(self, status, headers, body):
        self.close_connection = True
        self.send_response_only(status)
        self.send_header("Connection", "close")
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_error(self, code, message=None, explain=None):
        # Do not echo a malformed request line or raw headers in evidence.
        self._deny()

    def _deny(self):
        payload = b'{"status":"denied"}'
        self._respond(403, (("Content-Type", "application/json"),
                            ("Cache-Control", "no-store"),
                            ("Content-Length", str(len(payload)))), payload)

    def _one(self, name):
        values = self.headers.get_all(name, ())
        return None if not values else values[0] if len(values) == 1 else "duplicate"

    def _request(self):
        self.close_connection = True
        endpoint = self.server.protocol.endpoint
        words = self.requestline.split(" ")
        if (len(words) != 3 or words[0] != self.command or words[2] != "HTTP/1.1"
                or self.client_address[0] != "127.0.0.1"
                or self._one("Host") != endpoint.authority
                or self._one("Transfer-Encoding") is not None
                or self._one("Expect") is not None):
            return self._deny()
        # Pass the original un-normalized origin-form target to the adapter.
        target = words[1]
        length = self._one("Content-Length")
        if length is not None and (not BODY_LENGTH.fullmatch(length) or int(length) > 128):
            return self._deny()
        if self.command != "POST" and length not in (None, "0"):
            return self._deny()
        body = self.rfile.read(int(length)) if length is not None else b""
        if length is not None and len(body) != int(length):
            return self._deny()
        if target == PAGE and self.command == "GET":
            html = b"<!doctype html><title>Private mobile protocol rehearsal</title><main>Synthetic fixture</main>"
            return self._respond(200, (
                ("Content-Type", "text/html; charset=utf-8"), ("Content-Length", str(len(html))),
                ("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff"),
                ("Content-Security-Policy", "default-src 'none'; connect-src 'self'; "
                                            "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"),
            ), html)
        # This fixture never rewrites Host, Origin, Cookie or Fetch Metadata.
        actual = self.server.protocol.reply(
            received_on=endpoint, method=self.command, raw_target=target,
            headers=tuple(self.headers.raw_items()), body=body,
        )
        kind = {CLAIM_ROUTE: "claim", REDEEM_ROUTE: "redeem", TASKS: "list"}.get(
            target, "detail" if TASK_PATH.fullmatch(target) else "other")
        origin = self._one("Origin")
        self.server.record(WireShape(
            kind, actual.status, "absent" if origin is None else
            "exact" if origin == endpoint.origin else "other",
            (self._one("Sec-Fetch-Site"), self._one("Sec-Fetch-Mode"),
             self._one("Sec-Fetch-Dest")) == ("same-origin", "same-origin", "empty"),
            self._one(BROWSER_READ_HEADER) == BROWSER_READ_VALUE, self._one("Cookie") is not None,
            any(name == "Set-Cookie" for name, _ in actual.headers),
        ))
        return self._respond(actual.status, actual.headers, actual.body)

    do_GET = do_POST = do_OPTIONS = do_HEAD = _request


class _Fixture(ThreadingHTTPServer):
    address_family = socket.AF_INET
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, tls):
        self._tls = tls
        self._observations = []
        self._lock = Lock()
        super().__init__(("127.0.0.1", 0), _Handler)
        if self.server_address[0] != "127.0.0.1":
            self.server_close()
            raise RuntimeError("fixture IP was not literal loopback")

    def get_request(self):
        connection, address = super().get_request()
        try:
            connection.settimeout(3.0)
            return self._tls.wrap_socket(connection, server_side=True), address
        except BaseException:
            connection.close()
            raise

    def handle_error(self, request, address):
        # Assertions catch missing responses without logging request material.
        pass

    def record(self, observation):
        with self._lock:
            self._observations.append(observation)

    def observations(self, kind):
        with self._lock:
            return [row for row in self._observations if row.kind == kind]


@contextmanager
def _serve(cert, key, assistant, workbench):
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.minimum_version = ssl.TLSVersion.TLSv1_2
    tls.load_cert_chain(cert, key)
    ready = Event()
    with _Fixture(tls) as wire:
        origin = f"https://127.0.0.1:{wire.server_port}"
        endpoint = TrustedMobileEndpoint(origin)
        ready.set()
        owner = open_mobile_owner_workspace(
            enabled=True, assistant=assistant, workbench=workbench,
            private_transport_ready=ready.is_set,
            # This test creates only a disposable local workspace; it is
            # neither an actual Windows DACL verification nor a mount.
            verify_private_directory=lambda _path: True,
        )
        try:
            wire.protocol = ReadOnlyMobileProtocol(endpoint, owner.transport,
                                                   BrowserStatusReadPolicy(endpoint))
            thread = Thread(target=wire.serve_forever, kwargs={"poll_interval": .025}, daemon=True)
            thread.start()
            try:
                # Verify the ephemeral TLS identity with OpenSSL/Python too.
                trust = ssl.create_default_context(cafile=str(cert))
                with socket.create_connection(("127.0.0.1", wire.server_port), timeout=2) as raw:
                    with trust.wrap_socket(raw, server_hostname="127.0.0.1") as checked:
                        if checked.version() not in ("TLSv1.2", "TLSv1.3"):
                            raise RuntimeError("unexpected fixture TLS version")
                yield origin, wire, owner
            finally:
                wire.shutdown()
                thread.join(timeout=4)
                if thread.is_alive():
                    raise RuntimeError("TLS fixture server did not stop")
        finally:
            ready.clear()
            if not owner.stop():
                raise RuntimeError("synthetic mobile owner did not revoke sessions")


@unittest.skipUnless(OPENSSL, "requires existing OpenSSL for the isolated certificate")
class MobileProtocolActualTLSBridge(unittest.TestCase):
    def _workbench_task(self, workbench, index):
        task = workbench.new({"instruction": PRIVATE, "expected": 1})["batch_id"]
        workbench.upload(task, {"event_id": f"fixture-{index}", "filename": PRIVATE + ".txt",
                                "data": "YQ=="})
        deadline = time.monotonic() + 8
        while workbench.status(task)["state"] != "complete" and time.monotonic() < deadline:
            time.sleep(.025)
        self.assertEqual(workbench.status(task)["state"], "complete")
        return task

    def _fetch(self, page, path, *, value=None, marker=True):
        method = "GET" if value is None else "POST"
        result = page.evaluate("""async ({path, method, value, marker, header, v, claimRoute}) => {
          // Claim never creates a cookie. Redeem must accept Set-Cookie, so
          // it cannot use credentials:'omit', even before a session exists.
          const options = {method, mode:'same-origin', credentials:
            path === claimRoute ? 'omit' : 'same-origin', redirect:'error', cache:'no-store'};
          if (method === 'POST') {
            options.headers = {'Content-Type':'application/json'};
            options.body = JSON.stringify(value);
          } else if (marker) {
            options.headers = {[header]:v};
          }
          const response = await fetch(path, options);
          return [response.status, await response.json(), response.headers.get('cache-control')];
        }""", {"path": path, "method": method, "value": value, "marker": marker,
               "header": BROWSER_READ_HEADER, "v": BROWSER_READ_VALUE, "claimRoute": CLAIM_ROUTE})
        self.assertEqual(result[2], "no-store")
        return result[:2]

    def _paired_browser(self, browser, origin, owner, wire, width):
        context = browser.new_context(viewport={"width": width, "height": 844},
                                      is_mobile=True, has_touch=True, service_workers="block")
        self.addCleanup(context.close)
        page = context.new_page()
        self.assertEqual(page.goto(origin + PAGE, wait_until="domcontentloaded").status, 200)
        self.assertTrue(page.evaluate("window.isSecureContext"))
        self.assertEqual(self._fetch(page, TASKS), [403, DENIED])
        before = set(owner.pairing.snapshot().phones)
        invite = owner.pairing.new_invitation(confirmed=True)
        self.assertIsNotNone(invite)
        status, claim = self._fetch(page, CLAIM_ROUTE, value={"invite": invite.secret})
        self.assertEqual(status, 200)
        self.assertEqual(set(claim), {"claim", "code"})
        self.assertEqual(wire.observations("claim")[-1],
                         WireShape("claim", 200, "exact", True, False, False, False))
        exchange = {"claim": claim["claim"]}
        self.assertEqual(self._fetch(page, REDEEM_ROUTE, value=exchange), [403, DENIED])
        self.assertEqual(len(context.cookies([origin])), 0)
        self.assertEqual(set(owner.pairing.snapshot().phones), before)
        shown = owner.pairing.snapshot().comparison
        self.assertIsNotNone(shown)
        self.assertTrue(shown.code == claim["code"], "desktop comparison differs from the browser")
        wrong = "000000" if shown.code != "000000" else "111111"
        self.assertFalse(owner.pairing.approve(shown, wrong))
        self.assertTrue(owner.pairing.approve(shown, claim["code"]))
        self.assertEqual(self._fetch(page, REDEEM_ROUTE, value=exchange), [200, {"state": "paired"}])
        self.assertEqual(wire.observations("redeem")[-1],
                         WireShape("redeem", 200, "exact", True, False, False, True))
        cookie, = context.cookies([origin])
        self.assertEqual((cookie["name"], cookie["path"], cookie["sameSite"]),
                         (COOKIE_NAME, "/", "Strict"))
        self.assertTrue(cookie["httpOnly"] and cookie["secure"])
        self.assertTrue(page.evaluate("document.cookie === '' && !localStorage.length "
                                      "&& !sessionStorage.length"))
        self.assertEqual(self._fetch(page, REDEEM_ROUTE, value=exchange), [403, DENIED])
        self.assertEqual(self._fetch(page, TASKS), [200, {"tasks": []}])
        # A real get with a valid cookie has no Origin, but uses observed
        # Fetch Metadata. The missing-marker form must not fall back.
        self.assertEqual(wire.observations("list")[-1],
                         WireShape("list", 200, "absent", True, True, True, False))
        self.assertEqual(self._fetch(page, TASKS, marker=False), [403, DENIED])
        self.assertEqual(wire.observations("list")[-1],
                         WireShape("list", 403, "absent", True, False, True, False))
        device, = set(owner.pairing.snapshot().phones) - before
        return page, device

    def test_two_real_browser_cookie_jars_wire_to_exact_owner_policy(self):
        directory = Path(self.enterContext(TemporaryDirectory(prefix="dot-mobile-wire-browser-")))
        executable = os.environ.get("CHROME")
        if not executable or not Path(executable).is_file():
            raise RuntimeError("CHROME must name the verified local Chromium binary")
        cert, key, pin = _make_tls_assets(directory)
        db = directory / "app.sqlite"
        assistant = AssistantStore(db)
        self.addCleanup(assistant.close)
        workbench = Workbench(db)
        self.addCleanup(workbench.close)
        paths = [self._workbench_task(workbench, n) for n in range(2)]
        origin, wire, owner = self.enterContext(_serve(cert, key, assistant, workbench))
        playwright = self.enterContext(sync_playwright())
        browser = playwright.chromium.launch(executable_path=executable, args=[
            "--disable-background-networking", "--disable-quic",
            f"--ignore-certificate-errors-spki-list={pin}",
        ])
        self.addCleanup(browser.close)
        a, b = [self._paired_browser(browser, origin, owner, wire, width) for width in (320, 430)]
        for index, ((page, device), task) in enumerate(zip((a, b), paths)):
            own, other = f"{TASKS}/{task}", f"{TASKS}/{paths[1 - index]}"
            self.assertTrue(owner.replace_status_scope(device.device_id, task_ids=frozenset({task}),
                                                       confirmed=True))
            status, listed = self._fetch(page, TASKS)
            self.assertEqual(status, 200)
            self.assertEqual([row["batch_id"] for row in listed["tasks"]], [task])
            status, detail = self._fetch(page, own)
            self.assertEqual(status, 200)
            self.assertEqual(detail["batch_id"], task)
            self.assertEqual(detail["state"], "complete")
            self.assertNotIn(PRIVATE, json.dumps(detail, ensure_ascii=False))
            self.assertEqual(self._fetch(page, other), [403, DENIED])
        self.assertTrue(owner.pairing.revoke(a[1], confirmed=True))
        self.assertEqual(self._fetch(a[0], TASKS), [403, DENIED])
        self.assertEqual(self._fetch(a[0], f"{TASKS}/{paths[0]}"), [403, DENIED])
        self.assertEqual(self._fetch(b[0], f"{TASKS}/{paths[1]}")[0], 200)
        self.assertTrue(owner.stop())
        self.assertEqual(self._fetch(b[0], TASKS), [403, DENIED])


if __name__ == "__main__":
    unittest.main(verbosity=2)

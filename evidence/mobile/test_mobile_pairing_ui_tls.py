"""Real Chromium -> cert-verified loopback pairing -> existing owner/status stores.

Run from the bench checkout:
  PYTHONPATH=. CHROME=/path/to/chromium python3 -B evidence/mobile/test_mobile_pairing_ui_tls.py

Playwright fulfills the static shell and relays a fixed set of same-origin
requests to the prior disposable HTTPS fixture via hostname-verifying Python
TLS. No mocked pairing/status results or seeded cookies. Chromium itself
does not install/trust the temporary certificate. This is synthetic evidence,
not a real phone, production transport, or a native Tk-window test.
"""
from contextlib import closing
from http.client import HTTPSConnection
from pathlib import Path
import os
import socket
import ssl
from tempfile import TemporaryDirectory
import time
import unittest
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

from assistant_store import AssistantStore
from mobile_backend_local import bind_local_status_backend
from mobile_grants import MobileGrantStore
from mobile_pairing_owner import OwnerMobilePairing
from mobile_sessions import INVITE_TTL_S, MobileSessionStore
from server import Workbench
from test_mobile_pairing_transport_rehearsal import _OPENSSL, _certificate, _paired_fixture


HTML = Path(__file__).with_name("pairing_ui_rehearsal.html").read_text(encoding="utf-8")
SCOPE = "browser_tls_fixture_owner"
PRIVATE = "不要从源端返回这个合成文本"
COOKIE_NAME = "__Host-mobile_fixture"
CLAIM = "/fixture/pair/claim"
REDEEM = "/fixture/pair/redeem"

# This is the test transport translation, not a separate mock server. The
# existing test server deliberately gives the same 403 to an unapproved,
# stale, or invalid claim. Only the page's locally bounded timer ends wait.
INIT = """
(() => {
  const post = (path, payload, signal) => fetch(path, {
    method:'POST', headers:{'Content-Type':'application/json'},
    body:JSON.stringify(payload), cache:'no-store', redirect:'error', signal
  });
  window.dotPairingFixtureTransport = Object.freeze({
    async claim(invite, signal) {
      const result = await post('/fixture/pair/claim', {invite}, signal);
      if (result.status === 403) return {outcome:'denied'};
      if (result.status !== 200) throw new Error('unexpected claim status');
      const row = await result.json();
      return {outcome:'claimed', claim:row.claim, code:row.code, expiresInMs:TTL * 1000};
    },
    async redeem(claim, signal) {
      const result = await post('/fixture/pair/redeem', {claim}, signal);
      if (result.status === 403) return {outcome:'waiting'};
      if (result.status !== 200 || (await result.json()).state !== 'paired')
        throw new Error('unexpected redeem result');
      return {outcome:'paired'};
    },
    // Browser disconnect only clears its UI. This test separately revokes
    // the real session at the desktop before pressing disconnect.
    disconnect() {},
  });
})();
""".replace("TTL * 1000", str(INVITE_TTL_S * 1000))
PROBE = """() => ({
  invite:document.getElementById('invite').value,
  code:document.getElementById('pairCode').textContent,
  cookie:document.cookie,
  noStorage:!localStorage.length && !sessionStorage.length,
  location:location.href,
  fits:document.documentElement.scrollWidth <= innerWidth
})"""


class VerifiedLoopbackRelay:
    """Closed test relay; only its fixed IPv4 listener is ever contacted."""

    def __init__(self, origin, verify_tls, read_paths):
        self.shell = origin + "/"
        address = urlsplit(origin)
        if address.hostname != "127.0.0.1" or address.scheme != "https" or not address.port:
            raise ValueError("expected the fixture's IPv4 loopback origin")
        self.origin = origin
        self.port = address.port
        self.host = address.netloc
        self.verify_tls = verify_tls
        self.read_paths = frozenset(read_paths)
        self.calls = []
        self.unexpected = []

    def route(self, route):
        request = route.request
        if request.method == "GET" and request.url == self.shell:
            route.fulfill(status=200, content_type="text/html; charset=utf-8", body=HTML)
            return
        address = urlsplit(request.url)
        path = address.path
        is_post = request.method == "POST" and path in {CLAIM, REDEEM}
        is_read = request.method == "GET" and path in self.read_paths
        if ((not is_post and not is_read) or request.url != self.origin + path
                or request.frame.url != self.shell):
            self.unexpected.append("not an exact route from the fixture page")
            route.abort()
            return
        frontend_origin = request.header_value("origin")
        if ((is_post and frontend_origin != self.origin)
                or (is_read and frontend_origin not in (None, self.origin))):
            self.unexpected.append("unexpected fixture origin header")
            route.abort()
            return
        wire_headers = {"Host": self.host, "Origin": self.origin}
        cookie = request.header_value("cookie")  # real Chromium cookie jar, not seeded in Python
        if cookie is not None:
            wire_headers["Cookie"] = cookie
        body = request.post_data_buffer if is_post else None
        if is_post:
            if request.header_value("content-type") != "application/json" or not body or len(body) > 128:
                self.unexpected.append("unexpected fixture payload shape")
                route.abort()
                return
            wire_headers["Content-Type"] = "application/json"

        # The only network leg: real TLS, pinned trust input and IP SAN
        # verification. Send no cookie or captured request body to another host.
        with closing(HTTPSConnection("127.0.0.1", self.port, context=self.verify_tls, timeout=3)) as conn:
            conn.connect()
            if conn.sock.version() not in {"TLSv1.2", "TLSv1.3"}:
                raise AssertionError("unexpected TLS version")
            conn.request(request.method, path, body=body, headers=wire_headers)
            response = conn.getresponse()
            status = response.status
            if status not in {200, 403} or response.getheader("Location") is not None:
                raise AssertionError("unexpected test-server status or redirect")
            if (response.getheader("Cache-Control") != "no-store"
                    or response.getheader("Content-Type") != "application/json"):
                raise AssertionError("unexpected fixture response headers")
            out_headers = {"Content-Type": "application/json", "Cache-Control": "no-store",
                           "X-Content-Type-Options": "nosniff"}
            new_cookie = response.getheader("Set-Cookie")
            if new_cookie is not None:
                if path != REDEEM or status != 200:
                    raise AssertionError("cookie issued outside successful redemption")
                out_headers["Set-Cookie"] = new_cookie
            raw = response.read(8193)
            if len(raw) > 8192:
                raise AssertionError("unexpected fixture response length")
        self.calls.append((path, status, cookie is not None, new_cookie is not None))
        route.fulfill(status=status, headers=out_headers, body=raw)


@unittest.skipUnless(_OPENSSL, "requires existing OpenSSL for a disposable fixture certificate")
class BrowserToPrivatePairingTLS(unittest.TestCase):
    def _workbench_task(self, workbench, index):
        task = workbench.new({"instruction": f"{PRIVATE} {index}", "expected": 1})["batch_id"]
        workbench.upload(task, {"event_id": f"synthetic-{index}", "filename": PRIVATE + ".txt",
                                "data": "YQ=="})
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline and workbench.status(task)["state"] != "complete":
            time.sleep(.02)
        self.assertEqual(workbench.status(task)["state"], "complete")
        return task

    def _paired_browser(self, browser, origin, verify_tls, paths, owner, sessions, width):
        context = browser.new_context(viewport={"width": width, "height": 844},
                                      is_mobile=True, has_touch=True, service_workers="block")
        relay = VerifiedLoopbackRelay(origin, verify_tls, paths)
        context.route("**/*", relay.route)
        context.add_init_script(INIT)
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda _error: errors.append("browser script error"))
        self.addCleanup(lambda: self.assertEqual(errors, []))
        self.addCleanup(lambda: self.assertEqual(relay.unexpected, []))
        page.goto(relay.shell)
        invitation = owner.new_invitation(confirmed=True)
        self.assertIsNotNone(invitation)
        before = set(sessions.devices())
        page.get_by_label("邀请码", exact=True).fill(invitation.secret)
        page.get_by_role("button", name="发送配对请求").tap()
        expect(page.get_by_role("heading", name="请在电脑上核对")).to_be_focused()
        shown = owner.snapshot().comparison
        self.assertIsNotNone(shown)
        self.assertTrue(page.locator("#pairCode").inner_text() == shown.code,
                        "browser and desktop must show the same ephemeral comparison")
        with page.expect_response(lambda response: response.url == origin + REDEEM
                                  and response.status == 403, timeout=4500):
            page.get_by_role("button", name="电脑上已确认").tap()
        expect(page.get_by_role("heading", name="测试配对已完成")).to_be_hidden()
        self.assertIn((REDEEM, 403, False, False), relay.calls)
        self.assertEqual(set(sessions.devices()), before)
        self.assertEqual(len(context.cookies([origin])), 0)

        incorrect = "000000" if shown.code != "000000" else "111111"
        self.assertFalse(owner.approve(shown, incorrect))
        self.assertTrue(owner.approve(shown, page.locator("#pairCode").inner_text()))
        expect(page.get_by_role("heading", name="测试配对已完成")).to_be_focused(timeout=7000)
        self.assertIn((REDEEM, 200, False, True), relay.calls)
        [cookie] = context.cookies([origin])
        self.assertEqual(cookie["name"], COOKIE_NAME)
        self.assertTrue(cookie["httpOnly"] and cookie["secure"])
        self.assertEqual((cookie["sameSite"], cookie["path"]), ("Strict", "/"))
        state = page.evaluate(PROBE)
        self.assertTrue(state == {"invite": "", "code": "", "cookie": "", "noStorage": True,
                                  "location": relay.shell, "fits": True},
                        "confirmation did not clear browser secrets or fit the viewport")
        [device] = set(sessions.devices()) - before
        self.assertEqual(sessions.authorize_read(cookie["value"]).device_id, device)
        return page, relay, device, cookie["value"]

    @staticmethod
    def _read_status(page, target):
        return page.evaluate("""async path => {
          const reply = await fetch(path, {cache:'no-store', redirect:'error'});
          return [reply.status, await reply.json()];
        }""", target)

    def test_two_chromium_contexts_pair_against_real_owner_and_revoke(self):
        with TemporaryDirectory() as temp, sync_playwright() as playwright:
            directory = Path(temp)
            cert, key = _certificate(directory)
            verified = ssl.create_default_context(cafile=str(cert))
            db = directory / "app.fixture.sqlite"
            assistant, workbench = AssistantStore(str(db)), None
            try:
                workbench = Workbench(db)
                a = self._workbench_task(workbench, 1)
                b = self._workbench_task(workbench, 2)
                path_a, path_b = "/api/tasks/" + a, "/api/tasks/" + b
                backend = bind_local_status_backend(workspace_scope=SCOPE,
                                                    assistant=assistant, workbench=workbench)
                sessions = MobileSessionStore(directory / "mobile.fixture.sqlite", SCOPE)
                grants = MobileGrantStore(sessions)
                owner = OwnerMobilePairing(sessions, private_transport_ready=lambda: True)
                browser = playwright.chromium.launch(executable_path=os.environ.get("CHROME") or None,
                                                     args=["--no-proxy-server"])
                try:
                    with _paired_fixture(cert, key, sessions, grants, backend) as origin:
                        relay_paths = {"/api/tasks", path_a, path_b}
                        phone_a, relay_a, device_a, secret_a = self._paired_browser(
                            browser, origin, verified, relay_paths, owner, sessions, 320)
                        phone_b, relay_b, device_b, secret_b = self._paired_browser(
                            browser, origin, verified, relay_paths, owner, sessions, 430)
                        self.assertTrue(secret_a != secret_b, "devices must not share a session")
                        for phone in (phone_a, phone_b):
                            self.assertEqual(self._read_status(phone, "/api/tasks"), [200, {"tasks": []}])

                        self.assertTrue(grants.replace(device_a, task_ids=frozenset({a})))
                        self.assertTrue(grants.replace(device_b, task_ids=frozenset({b})))
                        denied = [403, {"status": "denied"}]
                        for phone, relay, current, allowed, other in (
                            (phone_a, relay_a, a, path_a, path_b),
                            (phone_b, relay_b, b, path_b, path_a),
                        ):
                            projection = {"batch_id": current, "expected": 1, "ready": 1, "state": "complete"}
                            self.assertEqual(self._read_status(phone, "/api/tasks"),
                                             [200, {"tasks": [projection]}])
                            self.assertEqual(self._read_status(phone, allowed),
                                             [200, {**projection, "files": [{"index": 0, "status": "ready"}]}])
                            self.assertEqual(self._read_status(phone, other), denied)
                            self.assertIn((allowed, 200, True, False), relay.calls)

                        selected = next(phone for phone in owner.snapshot().phones if phone.device_id == device_a)
                        self.assertTrue(owner.revoke(selected, confirmed=True))
                        self.assertEqual(self._read_status(phone_a, "/api/tasks"), denied)
                        self.assertEqual(self._read_status(phone_b, path_b)[0], 200)
                        phone_a.get_by_role("button", name="断开测试连接").tap()
                        expect(phone_a.get_by_role("heading", name="输入一次性邀请码")).to_be_focused()

                        port = urlsplit(origin).port
                    self.assertEqual(sessions.devices(), ())
                    self.assertIsNone(sessions.authorize_read(secret_a))
                    self.assertIsNone(sessions.authorize_read(secret_b))
                    with socket.socket() as probe:
                        probe.settimeout(1)
                        self.assertNotEqual(probe.connect_ex(("127.0.0.1", port)), 0)
                finally:
                    browser.close()
            finally:
                if workbench is not None:
                    workbench.close()
                assistant.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)

"""Two real disposable Chromium contexts and exact client-certificate desk access."""
from contextlib import closing
from http.client import HTTPSConnection, RemoteDisconnected
import json
import os
from pathlib import Path
import ssl
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4

from playwright.sync_api import sync_playwright

from evidence.mobile import test_outbound_tls_roundtrip_browser as tls_fixture
from evidence.mobile.outbound_enrollment_fixture import PAGE, isolated_enrollment
from evidence.mobile.outbound_tls_roundtrip_fixture import APPROVED_PHONE, DESK_HEADER, LOCAL_WORKER, PHONE_HEADER, WORK
from mobile_first_party_chat import REPLY_ROUTE, SEND_ROUTE
from mobile_first_party_send_bootstrap import BOOTSTRAP_HEADER, BOOTSTRAP_ROUTE, BROWSER_CSRF_HEADER
from mobile_model_live_consent import MODEL_CONSENT_TTL_S
from mobile_pairing_owner import PairedPhone
from mobile_readonly_protocol import CLAIM_ROUTE, COOKIE_NAME, REDEEM_ROUTE
from mobile_sessions import INVITE_TTL_S


_DENIED = {"status": "denied"}
_PROMPT = "第一方出站配对的合成单轮。"
_REPLY = "测试回复，仅保存在临时通道。"
_PENDING_NAME = "__Host-dot-outbound-pending"


def desktop_pki(room):
    ca, key = room / "desktop-ca.pem", room / "desktop-ca.key"
    ext = room / "desktop-client.cnf"
    ext.write_text("basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\n"
                   "extendedKeyUsage=clientAuth\n", encoding="ascii")
    tls_fixture._run("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
         "-subj", "/CN=isolated desktop client CA", "-keyout", str(key), "-out", str(ca),
         "-addext", "basicConstraints=critical,CA:TRUE", "-addext", "keyUsage=critical,keyCertSign,cRLSign")
    clients = []
    for serial in (12, 13):
        cert, private, csr = (room / f"client-{serial}.{suffix}" for suffix in ("pem", "key", "csr"))
        tls_fixture._run("openssl", "req", "-new", "-newkey", "rsa:2048", "-nodes",
            "-subj", "/CN=disposable workstation", "-keyout", str(private), "-out", str(csr))
        tls_fixture._run("openssl", "x509", "-req", "-in", str(csr), "-CA", str(ca), "-CAkey", str(key),
            "-set_serial", str(serial), "-days", "1", "-extfile", str(ext), "-out", str(cert))
        clients.append((cert, private))
    return ca, tuple(clients)


def _post(page, path, value, headers=None):
    return page.evaluate("""async ([path, body, headers]) => {
        const response = await fetch(path, {method:'POST', mode:'same-origin',
          credentials:'same-origin', cache:'no-store', redirect:'error', referrerPolicy:'no-referrer',
          headers:{'Content-Type':'application/json', ...headers}, body:JSON.stringify(body),
          signal:AbortSignal.timeout(4000)});
        return [response.status, response.headers.get('Cache-Control'), await response.json()]
    }""", [path, value, headers or {}])


class EnrollmentHarness:
    """Reusable real enrollment fixture; contains no discoverable tests."""
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory(prefix="dot-isolated-outbound-enroll-")))
        self.server_ca, self.cert, self.server_key = tls_fixture.certs(self.root)
        self.desktop_ca, self.clients = desktop_pki(self.root)
        self.sequence = 0
        self.identity, self.owner, self.phone, self.desktop, self.store, self.wb, self.other = self.mount()
        self.playwright = self.enterContext(sync_playwright())
        self.chrome = os.environ.get("CHROME")
        self.assertTrue(self.chrome and Path(self.chrome).is_file())
        env = tls_fixture.browser_home(self.root / "disposable-chromium", self.server_ca)
        self.browser = self.playwright.chromium.launch(executable_path=self.chrome, env=env,
            args=["--disable-background-networking", "--disable-quic", "--no-proxy-server"])
        self.addCleanup(self.browser.close)
        self.observed = []

    def mount(self):
        self.sequence += 1
        home = self.root / f"fixture-{self.sequence}"
        home.mkdir()
        return self.enterContext(isolated_enrollment(enabled=True, room=home, certificate=self.cert,
            key=self.server_key, client_ca=self.desktop_ca, desktop_certificate=self.clients[0][0]))

    def page(self, phone=None):
        phone = phone or self.phone
        context = self.enterContext(closing(self.browser.new_context(
            ignore_https_errors=False, service_workers="block", viewport={"width": 390, "height": 844})))
        page = context.new_page()
        self.addCleanup(self.close_page, page)

        def gate(route):
            url = route.request.url
            if url.startswith(phone.origin + "/"):
                # Fixed path, no messages, headers or credential values.
                self.observed.append((route.request.method, url))
                route.continue_()
            else:
                route.abort()

        page.route("**/*", gate)
        self.assertEqual(page.goto(phone.origin + PAGE, wait_until="domcontentloaded").status, 200)
        self.assertTrue(page.evaluate("isSecureContext"))
        return context, page

    @staticmethod
    def close_page(page):
        if not page.is_closed():
            page.unroute_all(behavior="wait")
            page.close()

    def desk(self, route, payload=None, *, cert=0, extra=None, server=None):
        listener = server or self.desktop
        context = ssl.create_default_context(cafile=str(self.server_ca))
        if cert == "wrong-purpose":
            context.load_cert_chain(str(self.cert), str(self.server_key))
        elif cert is not None:
            leaf, key = self.clients[cert]
            context.load_cert_chain(str(leaf), str(key))
        with closing(HTTPSConnection("127.0.0.1", listener.server_port, context=context, timeout=4)) as wire:
            body = json.dumps(payload if payload is not None else {}, separators=(",", ":"))
            wire.request("POST", WORK + route, body=body,
                         headers={"Content-Type": "application/json", **(extra or {})})
            response = wire.getresponse()
            self.assertEqual(response.getheader("Cache-Control"), "no-store")
            return response.status, json.loads(response.read(4096))

    def denied(self, observed):
        # An unexpected success might contain a cookie/proof/claim. Do not
        # render either operand as an assertion diff in that failure case.
        self.assertTrue(observed == (403, _DENIED), "fixture request did not return the fixed denial")

    def post(self, page, route, payload=None, headers=None):
        code, cache, body = _post(page, route, payload if payload is not None else {}, headers)
        self.assertEqual(cache, "no-store")
        return code, body

    def boot(self, page):
        return self.post(page, BOOTSTRAP_ROUTE, headers={BOOTSTRAP_HEADER: "v1"})

    def claim(self, page):
        invite = self.identity.invite(self.owner, confirmed=True)
        self.assertTrue(invite is not None)
        status, pending = self.post(page, CLAIM_ROUTE, {"invite": invite.secret})
        self.assertEqual(status, 200)
        self.assertTrue(set(pending) == {"claim", "code"} and len(pending["claim"]) == 43
                        and len(pending["code"]) == 6 and pending["code"].isdigit())
        return invite, pending

    def confirm(self, pending):
        shown = self.identity.comparison(self.owner)
        self.assertIsNotNone(shown)
        self.assertTrue(self.identity.approve(self.owner, shown, pending["code"], confirmed=True))

    def pair(self, page):
        _, pending = self.claim(page)
        self.confirm(pending)
        self.assertTrue(self.post(page, REDEEM_ROUTE, {"claim": pending["claim"]}) == (200, {"state": "paired"}),
                        "expected exactly the paired acknowledgement")
        phone, = self.identity.phones(self.owner)
        return phone

    def grant(self, phone, page):
        self.assertTrue(self.identity.share(self.owner, phone, self.identity.thread, confirmed=True))
        self.denied(self.boot(page))
        self.assertTrue(self.identity.grant(self.owner, phone, self.identity.thread, confirmed=True))
        status, proof = self.boot(page)
        self.assertEqual(status, 200)
        self.assertTrue(set(proof) == {"thread_id", "expires_at", "send_csrf", "reply_csrf"})
        self.assertTrue(proof["send_csrf"] != proof["reply_csrf"] and len(proof["send_csrf"]) == 66
                        and len(proof["reply_csrf"]) == 66 and proof["thread_id"] == self.identity.thread)
        return proof

    def send(self, page, proof, *, operation=None, thread=None, body=_PROMPT):
        return self.post(page, SEND_ROUTE, {
            "thread_id": thread or self.identity.thread, "operation_id": operation or self.identity.turn,
            "prompt": body}, {BROWSER_CSRF_HEADER: proof["send_csrf"]})

    def read(self, page, proof, *, body=_PROMPT):
        return self.post(page, REPLY_ROUTE, {
            "thread_id": self.identity.thread, "operation_id": self.identity.turn,
            "prompt": body}, {BROWSER_CSRF_HEADER: proof["reply_csrf"]})

    def no_activity(self):
        self.assertEqual(self.store.history(self.identity.thread), [])
        with self.wb.lock:
            total = self.wb.db.execute("SELECT count(*) FROM workbench_tasks").fetchone()[0]
        self.assertEqual(total, 0)

    def no_secrets_in_browser_storage(self, page):
        self.assertTrue(page.evaluate("document.cookie === '' && !localStorage.length && !sessionStorage.length"))
        self.assertTrue(all("?" not in url and "#" not in url for _, url in self.observed))


class IsolatedOutboundEnrollment(EnrollmentHarness, unittest.TestCase):
    def test_sealed_real_two_browser_invite_claim_native_confirmation_then_exact_round_trip(self):
        first, handset = self.page()
        other, spectator = self.page()
        self.assertIsNone(self.identity.invite(object(), confirmed=True))
        self.assertIsNone(self.identity.invite(self.owner, confirmed=1))
        self.denied(self.desk("connect"))
        self.denied(self.boot(handset))
        invitation, pending = self.claim(handset)
        cookies = first.cookies()
        self.assertTrue(len(cookies) == 1 and cookies[0]["name"] == _PENDING_NAME
                        and cookies[0]["secure"] and cookies[0]["httpOnly"]
                        and cookies[0]["expires"] == -1 and cookies[0]["sameSite"] == "Strict")
        self.assertTrue(not other.cookies(), "unapproved context obtained a cookie")
        self.denied(self.post(spectator, CLAIM_ROUTE, {"invite": invitation.secret}))
        self.denied(self.post(handset, REDEEM_ROUTE, {"claim": pending["claim"]}))
        self.denied(self.post(spectator, REDEEM_ROUTE, {"claim": pending["claim"]}))
        self.assertTrue(not self.identity.phones(self.owner), "unexpected paired device")
        self.no_activity()
        shown = self.identity.comparison(self.owner)
        wrong = ("0" if pending["code"][0] != "0" else "1") + pending["code"][1:]
        self.assertFalse(self.identity.approve(object(), shown, pending["code"], confirmed=True))
        self.assertFalse(self.identity.approve(self.owner, shown, wrong, confirmed=True))
        self.confirm(pending)
        # Even possession of the pending claim alone in the independent
        # browser cannot redeem; it does not own the provisional cookie.
        self.denied(self.post(spectator, REDEEM_ROUTE, {"claim": pending["claim"]}))
        self.assertTrue(self.post(handset, REDEEM_ROUTE, {"claim": pending["claim"]}) == (200, {"state": "paired"}),
                        "expected exactly the paired acknowledgement")
        self.denied(self.post(handset, REDEEM_ROUTE, {"claim": pending["claim"]}))
        actual = first.cookies()
        self.assertTrue(len(actual) == 1 and actual[0]["name"] == COOKIE_NAME and actual[0]["httpOnly"]
                        and actual[0]["secure"] and actual[0]["path"] == "/" and actual[0]["expires"] == -1
                        and actual[0]["sameSite"] == "Strict")
        self.assertTrue(not other.cookies(), "unapproved context obtained a cookie")
        self.denied(self.boot(handset))  # Paired is not STATUS or SEND.
        self.denied(self.desk("connect"))
        self.no_activity()
        phone, = self.identity.phones(self.owner)
        self.assertFalse(self.identity.grant(self.owner, phone, self.identity.thread, confirmed=True))
        self.assertFalse(self.identity.share(self.owner, phone, self.other, confirmed=True))
        proof = self.grant(phone, handset)
        self.denied(self.boot(spectator))
        self.denied(self.send(spectator, proof))
        self.denied(self.send(handset, proof, thread=self.other))
        self.denied(self.send(handset, proof, operation=str(uuid4())))
        self.denied(self.send(handset, {**proof, "send_csrf": proof["reply_csrf"]}))

        # The second browser now gets an independent real cookie, not SEND.
        # Combining this cookie with the first phone's valid proof still fails.
        _, second_pending = self.claim(spectator)
        self.denied(self.post(spectator, REDEEM_ROUTE, {"claim": second_pending["claim"]}))
        self.confirm(second_pending)
        self.assertTrue(self.post(spectator, REDEEM_ROUTE, {"claim": second_pending["claim"]})
                        == (200, {"state": "paired"}), "second independent session not established")
        second, = (item for item in self.identity.phones(self.owner) if item != phone)
        self.assertTrue(self.identity.share(self.owner, second, self.identity.thread, confirmed=True))
        self.assertFalse(self.identity.grant(self.owner, second, self.identity.thread, confirmed=True))
        self.denied(self.boot(spectator))
        self.denied(self.send(spectator, proof))
        self.assertEqual(self.send(handset, proof), (200, {"state": "offline", "desktop_online": False}))
        self.assertEqual(self.desk("connect"), (200, {"state": "online"}))
        self.assertEqual(self.desk("poll"), (200, {"state": "empty"}))
        self.assertEqual(self.send(handset, proof), (200, {"state": "waiting", "desktop_online": True}))
        self.assertEqual(self.send(handset, proof), (200, {"state": "waiting", "desktop_online": True}))
        self.assertEqual(self.desk("poll"), (200, {"state": "ready", "text": _PROMPT}))
        self.assertEqual(self.desk("poll"), (200, {"state": "empty"}))
        self.assertEqual(self.desk("saved"), (200, {"state": "saved"}))
        self.assertEqual(self.desk("begin"), (200, {"state": "processing"}))
        self.assertEqual(self.desk("finish", {"text": _REPLY}), (200, {"state": "finished"}))
        self.denied(self.read(spectator, proof))
        self.denied(self.read(handset, proof, body="不同的合成消息"))
        self.assertEqual(self.read(handset, proof), (200, {"state": "reply", "text": _REPLY}))
        self.assertTrue(self.identity.revoke(self.owner, phone, self.identity.thread, confirmed=True))
        self.denied(self.read(handset, proof))
        self.assertTrue(phone in self.identity.phones(self.owner), "original device did not remain paired")
        self.assertTrue(self.identity.grant(self.owner, phone, self.identity.thread, confirmed=True))
        code, fresh = self.boot(handset)
        self.assertEqual(code, 200)
        self.assertTrue(fresh["send_csrf"] != proof["send_csrf"])
        self.denied(self.send(handset, proof))  # Same device and same operation, old generation.
        self.denied(self.send(handset, fresh))  # Used operation is not recycled.
        self.denied(self.read(handset, fresh))
        self.denied(self.desk("connect"))
        self.no_activity()  # Enrollment/Broker alone never calls the desktop store or model.
        self.no_secrets_in_browser_storage(handset)
        self.no_secrets_in_browser_storage(spectator)
        scope_db = self.identity._sessions._path.read_bytes()
        credentials = (invitation.secret, pending["claim"], actual[0]["value"], cookies[0]["value"],
                       proof["send_csrf"], proof["reply_csrf"], fresh["send_csrf"], fresh["reply_csrf"])
        self.assertTrue(all(value.encode("ascii") not in scope_db for value in credentials),
                        "raw enrollment credentials were persisted")

    def test_same_device_new_generation_rejects_old_proof_but_fresh_can_start_unused_turn(self):
        _, handset = self.page()
        phone = self.pair(handset)
        old = self.grant(phone, handset)
        self.assertTrue(self.identity.revoke(self.owner, phone, self.identity.thread, confirmed=True))
        self.denied(self.boot(handset))
        self.assertTrue(self.identity.grant(self.owner, phone, self.identity.thread, confirmed=True))
        code, fresh = self.boot(handset)
        self.assertEqual(code, 200)
        self.assertTrue(old["send_csrf"] != fresh["send_csrf"])
        self.assertEqual(self.desk("connect"), (200, {"state": "online"}))
        self.denied(self.send(handset, old))
        self.assertEqual(self.desk("poll"), (200, {"state": "empty"}))
        self.assertEqual(self.send(handset, fresh), (200, {"state": "waiting", "desktop_online": True}))
        self.assertEqual(self.desk("poll"), (200, {"state": "ready", "text": _PROMPT}))
        self.no_activity()

    def test_distinct_pinned_desktop_identity_missing_wrong_and_same_ca_other_cert(self):
        _, handset = self.page()
        for credential in (None, "wrong-purpose"):
            with self.assertRaises((ssl.SSLError, ConnectionError, RemoteDisconnected)):
                self.desk("connect", cert=credential)
        self.denied(self.desk("connect", cert=1))
        self.denied(self.desk("connect", extra={DESK_HEADER: LOCAL_WORKER}))
        self.denied(self.boot(handset))
        self.denied(self.post(handset, BOOTSTRAP_ROUTE,
                                   headers={BOOTSTRAP_HEADER: "v1", PHONE_HEADER: APPROVED_PHONE}))
        self.denied(self.desk("connect"))  # correct cert doesn't grant owner consent
        phone = self.pair(handset)
        self.grant(phone, handset)
        self.denied(self.desk("connect", cert=1))
        self.denied(self.desk("connect", extra={"Origin": self.phone.origin}))
        self.denied(self.desk("connect", extra={"Cookie": "not-a-desktop-credential"}))
        self.assertEqual(self.desk("connect"), (200, {"state": "online"}))
        self.assertFalse(self.identity.approve(PairedPhone(phone.device_id), None, "", confirmed=True))
        self.no_activity()

    def test_invite_expiry_browser_proof_expiry_and_unpair_fail_closed(self):
        _, expired = self.page()
        _, pending = self.claim(expired)
        shown = self.identity.comparison(self.owner)
        self.assertTrue(self.identity.advance(self.owner, INVITE_TTL_S))
        self.assertFalse(self.identity.approve(self.owner, shown, pending["code"], confirmed=True))
        self.denied(self.post(expired, REDEEM_ROUTE, {"claim": pending["claim"]}))
        self.assertTrue(not self.identity.phones(self.owner), "unexpected paired device")
        _, handset = self.page()
        phone = self.pair(handset)
        proof = self.grant(phone, handset)
        self.assertTrue(self.identity.advance(self.owner, 60))
        self.denied(self.send(handset, proof))
        self.assertEqual(self.boot(handset)[0], 200)  # this proof expired, not yet the owner grant
        self.assertTrue(self.identity.advance(self.owner, MODEL_CONSENT_TTL_S))
        self.denied(self.boot(handset))
        self.denied(self.desk("connect"))
        self.assertIsNone(self.identity._relay)
        self.assertTrue(self.identity.revoke(self.owner, phone, self.identity.thread, confirmed=True, unpair=True))
        self.assertTrue(not self.identity.phones(self.owner), "unexpected paired device")
        self.denied(self.boot(handset))
        self.no_activity()

    def test_cookie_and_proof_same_hostname_other_workspace_do_not_transfer(self):
        first, handset = self.page()
        phone = self.pair(handset)
        proof = self.grant(phone, handset)
        subset, other_owner, other_phone, other_desk, other_store, _work, other_thread = self.mount()
        self.assertNotEqual(other_phone.origin, self.phone.origin)
        self.assertFalse(subset.share(other_owner, phone, subset.thread, confirmed=True))
        self.assertFalse(subset.grant(other_owner, phone, other_thread, confirmed=True))
        browser = first.new_page()  # same cookie jar, second workspace on another port
        self.addCleanup(self.close_page, browser)
        self.assertEqual(browser.goto(other_phone.origin + PAGE, wait_until="domcontentloaded").status, 200)
        self.assertTrue(any(cookie["name"] == COOKIE_NAME for cookie in first.cookies(other_phone.origin)))
        self.denied(self.boot(browser))
        self.denied(self.send(browser, proof))
        self.denied(self.desk("connect", server=other_desk))
        self.assertEqual(other_store.history(subset.thread), [])
        self.assertEqual(self.boot(handset)[0], 200)


class DefaultIsolatedEnrollment(unittest.TestCase):
    def test_disabled_does_not_touch_any_args_or_network(self):
        with isolated_enrollment(enabled=False, room=object(), desktop_certificate=object()) as value:
            self.assertIsNone(value)


if __name__ == "__main__":
    unittest.main(verbosity=2)

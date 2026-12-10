"""Browser-issued pairing cookie -> private TLS -> status-only proof acceptance.

Run from an isolated checkout:
  PYTHONPATH=. CHROME=/path/to/verified/chromium python3 -B evidence/mobile/test_mobile_browser_proof_bootstrap_tls.py
This does not mount a product route, use an account/phone or run a model.
"""

from contextlib import contextmanager
from dataclasses import dataclass
import os
from pathlib import Path
from secrets import token_bytes
import socket
import ssl
from tempfile import TemporaryDirectory
from threading import Event, Thread
import time
import unittest
from unittest.mock import patch

from playwright.sync_api import sync_playwright

from assistant_store import AssistantStore
from mobile_model_browser_bootstrap import (
    BOOTSTRAP, MARKER, MARKER_VALUE, PROOF_HEADER, STATUS,
    open_browser_model_status_bootstrap,
)
from mobile_model_live_consent import MobileModelLiveConsent
from mobile_model_owner_control import open_mobile_model_owner_control
from mobile_owner_workspace import open_mobile_owner_workspace
from mobile_readonly_protocol import (
    BrowserStatusReadPolicy, ReadOnlyMobileProtocol, TrustedMobileEndpoint, _DENIED, COOKIE_NAME,
)
from server import Workbench
import test_mobile_protocol_actual_tls_bridge as known
from test_mobile_browser_origin_contract import _make_tls_assets, OPENSSL


@dataclass(repr=False)
class _Multiplexer:
    endpoint: TrustedMobileEndpoint
    ordinary: ReadOnlyMobileProtocol
    bootstrap: object

    def reply(self, **wire):
        if wire.get("raw_target") in (BOOTSTRAP, STATUS):
            return self.bootstrap.reply(**wire) if self.bootstrap else _DENIED
        return self.ordinary.reply(**wire)


@dataclass(repr=False)
class _Harness:
    origin: str
    wire: object
    workspace: object
    consent: object
    controls: object
    endpoint: TrustedMobileEndpoint
    fixed_thread: str

    def new_key(self):
        self.wire.protocol.bootstrap = open_browser_model_status_bootstrap(
            enabled=True, workspace=self.workspace, consent=self.consent,
            endpoint=self.endpoint, thread_id=self.fixed_thread,
        )
        if self.wire.protocol.bootstrap is None:
            raise RuntimeError("synthetic bootstrap could not bind")


@contextmanager
def _listen(cert, key, assistant, workbench, thread_id, clock):
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.minimum_version = ssl.TLSVersion.TLSv1_2
    tls.load_cert_chain(cert, key)
    ready = Event()
    with known._Fixture(tls) as wire:
        origin = f"https://127.0.0.1:{wire.server_port}"
        endpoint = TrustedMobileEndpoint(origin)
        ready.set()
        owner = open_mobile_owner_workspace(
            enabled=True, assistant=assistant, workbench=workbench,
            private_transport_ready=ready.is_set, verify_private_directory=lambda _: True,
        )
        if owner is None:
            raise RuntimeError("synthetic owner unavailable")
        try:
            # Keep the actual session transaction and rollback check, but make
            # UI/API advances below deterministic without a real 60s wait.
            owner._sessions._now = clock
            consent = MobileModelLiveConsent(owner._grants, endpoint=endpoint,
                                             binding_key=token_bytes(32), enabled=True)
            controls = open_mobile_model_owner_control(enabled=True, workspace=owner, consent=consent)
            wire.protocol = _Multiplexer(
                endpoint, ReadOnlyMobileProtocol(endpoint, owner.transport, BrowserStatusReadPolicy(endpoint)), None,
            )
            handle = _Harness(origin, wire, owner, consent, controls, endpoint, thread_id)
            listener = Thread(target=wire.serve_forever, kwargs={"poll_interval": .025}, daemon=True)
            listener.start()
            try:
                trust = ssl.create_default_context(cafile=str(cert))
                with socket.create_connection(("127.0.0.1", wire.server_port), timeout=2) as raw:
                    with trust.wrap_socket(raw, server_hostname="127.0.0.1"):
                        pass
                yield handle
            finally:
                ready.clear()
                wire.shutdown()
                listener.join(timeout=4)
                if listener.is_alive():
                    raise RuntimeError("synthetic browser bootstrap listener did not stop")
        finally:
            ready.clear()
            if not owner.stop():
                raise RuntimeError("synthetic owner did not revoke sessions")


@unittest.skipUnless(OPENSSL, "requires existing OpenSSL for the disposable localhost certificate")
class MobileModelBrowserProofTLS(unittest.TestCase):
    _fetch = known.MobileProtocolActualTLSBridge._fetch
    _paired_browser = known.MobileProtocolActualTLSBridge._paired_browser

    def post(self, page, target, *, proof=None, marker=True, body="{}", with_cookie=True):
        observation = page.evaluate("""async ({target, proof, marker, body, markerName, markerValue, proofHeader, withCookie}) => {
          const headers = {'Content-Type':'application/json'};
          if (marker) headers[markerName] = markerValue;
          if (proof !== null) headers[proofHeader] = proof;
          const response = await fetch(target, {method:'POST', mode:'same-origin',
            credentials:withCookie ? 'same-origin' : 'omit', redirect:'error', cache:'no-store', headers, body});
          return {
            status: response.status, json: await response.json(),
            noStore: response.headers.get('Cache-Control') === 'no-store',
            noCookie: !response.headers.has('Set-Cookie'),
            noCors: !response.headers.has('Access-Control-Allow-Origin')
          };
        }""", {"target": target, "proof": proof, "marker": marker, "body": body,
                "markerName": MARKER, "markerValue": MARKER_VALUE, "proofHeader": PROOF_HEADER,
                "withCookie": with_cookie})
        self.assertTrue(observation["noStore"] and observation["noCookie"] and observation["noCors"],
                        "feature responses must not set browser secrets, enable CORS or allow cache")
        return observation["status"], observation["json"]

    def issue(self, page):
        code, body = self.post(page, BOOTSTRAP)
        self.assertEqual(code, 200)
        self.assertEqual(set(body), {"proof"})
        proof = body["proof"]
        self.assertTrue(type(proof) is str and len(proof) == 66 and proof.isascii(),
                        "not an opaque bounded status proof")
        return proof

    def pair(self, browser, bridge, width):
        # Uses actual browser claim -> user compares on native owner -> browser
        # redeem. Neither this test nor the helper injects/re-creates a cookie.
        return self._paired_browser(browser, bridge.origin, bridge.workspace, bridge.wire, width)

    def grant_status(self, bridge, device, thread):
        return bridge.workspace.replace_status_scope(device.device_id, thread_ids=frozenset({thread}),
                                                       confirmed=True)

    @staticmethod
    def caps(bridge, device):
        with bridge.workspace._sessions._tx() as db:
            row = db.execute("""SELECT d.idle_expires_at, d.absolute_expires_at,
                c.expires_at, c.generation FROM mobile_device d
                JOIN mobile_model_send_consent c ON c.device_id=d.device_id
                WHERE d.device_id=? AND c.thread_id=?""",
                (device.device_id, bridge.fixed_thread)).fetchone()
            return tuple(row)

    def malformed_envelopes_must_not_reach_scope(self, bridge):
        defaults = {
            "host": bridge.endpoint.authority, "origin": bridge.origin,
            "content-type": "application/json", "content-length": "2", MARKER: MARKER_VALUE,
            "sec-fetch-site": "same-origin", "sec-fetch-mode": "same-origin", "sec-fetch-dest": "empty",
            # Shape only, never a real credential or authorization test.
            "cookie": COOKIE_NAME + "=" + ("a" * 43),
        }
        changes = [
            {"host": "127.0.0.1:1"}, {"origin": "null"}, {"origin": "https://localhost:1"},
            {"sec-fetch-site": "same-site"}, {"sec-fetch-mode": "cors"}, {"sec-fetch-dest": "document"},
            {"sec-fetch-site": None}, {"origin": None}, {"content-length": "02"},
            {"x-forwarded-host": bridge.endpoint.authority},
        ]
        receiver = bridge.wire.protocol.bootstrap
        with patch.object(bridge.consent, "_checked_section",
                          side_effect=AssertionError("malformed envelope reached consent scope")):
            for patch_fields in changes:
                selected = dict(defaults, **patch_fields)
                fields = tuple((k, v) for k, v in selected.items() if v is not None)
                self.assertIs(receiver.reply(received_on=bridge.endpoint, method="POST", raw_target=BOOTSTRAP,
                                             body=b"{}", headers=fields), _DENIED)
            fields = tuple(defaults.items())
            self.assertIs(receiver.reply(received_on=bridge.endpoint, method="POST", raw_target=BOOTSTRAP,
                                         body=b"{}", headers=fields + (("Origin", bridge.origin),)), _DENIED)
            self.assertIs(receiver.reply(received_on=TrustedMobileEndpoint(bridge.origin),
                                         method="POST", raw_target=BOOTSTRAP, body=b"{}", headers=fields), _DENIED)

    def test_runtime_uses_only_real_browser_issued_cookie_and_same_live_status_scope(self):
        exe = os.environ.get("CHROME")
        self.assertTrue(exe and Path(exe).is_file(), "CHROME must point to verified local Chromium")
        directory = Path(self.enterContext(TemporaryDirectory(prefix="dot-browser-status-proof-")))
        cert, key, pin = _make_tls_assets(directory)
        db = directory / "assistant.sqlite"
        assistant = AssistantStore(db)
        self.addCleanup(assistant.close)
        workbench = Workbench(db)
        self.addCleanup(workbench.close)
        fixture_thread = assistant.new_thread("合成会话：不会作为网页状态返回")["id"]
        foreign_thread = assistant.new_thread("另一会话")["id"]
        assistant.append(fixture_thread, "user", "合成私有正文不应被访问")
        clock = [int(time.time()) + 10]
        playwright = self.enterContext(sync_playwright())
        browser = playwright.chromium.launch(executable_path=exe, args=[
            "--disable-background-networking", "--disable-quic",
            f"--ignore-certificate-errors-spki-list={pin}",
        ])
        self.addCleanup(browser.close)
        deny = (403, {"status": "denied"})
        ready = (200, {"status": "ready"})
        old_proof = None
        with _listen(cert, key, assistant, workbench, fixture_thread, lambda: clock[0]) as bridge:
            self.assertIsNone(open_browser_model_status_bootstrap())
            self.assertIsNone(open_browser_model_status_bootstrap(
                enabled=True, workspace=bridge.workspace, consent=bridge.consent,
                endpoint=TrustedMobileEndpoint(bridge.origin), thread_id=fixture_thread,
            ))
            a, device_a = self.pair(browser, bridge, 320)
            self.assertEqual(self.post(a, BOOTSTRAP), deny)  # not mounted even after pairing
            bridge.new_key()
            self.malformed_envelopes_must_not_reach_scope(bridge)
            self.assertEqual(self.post(a, BOOTSTRAP), deny)
            self.assertTrue(self.grant_status(bridge, device_a, fixture_thread))
            self.assertEqual(self.post(a, BOOTSTRAP), deny)  # status is not model consent
            self.assertEqual(bridge.controls.allow(device_a, fixture_thread, confirmed=True).state, "allowed")
            b, device_b = self.pair(browser, bridge, 430)
            self.assertTrue(self.grant_status(bridge, device_b, foreign_thread))
            self.assertEqual(bridge.controls.allow(device_b, foreign_thread, confirmed=True).state, "allowed")
            self.assertEqual(self.post(b, BOOTSTRAP), deny)  # wrong fixed thread
            self.assertTrue(self.grant_status(bridge, device_b, fixture_thread))
            self.assertEqual(bridge.controls.allow(device_b, fixture_thread, confirmed=True).state, "allowed")
            lease = self.caps(bridge, device_a)
            clock[0] += 8
            self.assertEqual(self.post(a, BOOTSTRAP, marker=False), deny)
            self.assertEqual(self.post(a, BOOTSTRAP, body='{"thread":"foreign"}'), deny)
            self.assertEqual(self.post(a, BOOTSTRAP+"?scope=other"), deny)
            self.assertEqual(self.post(a, BOOTSTRAP, with_cookie=False), deny)
            # Model proof traffic itself may not call the assistant backend.
            with patch.object(bridge.workspace, "_backend", object()):
                issued = self.issue(a)
            wire = bridge.wire.observations("other")[-1]
            self.assertTrue(wire.origin == "exact" and wire.same_origin_fetch and wire.cookie and not wire.set_cookie,
                            "status proof did not use monitored original same-origin browser headers")
            self.assertEqual(self.post(a, STATUS), deny)
            with patch.object(bridge.workspace, "_backend", object()):
                self.assertEqual(self.post(a, STATUS, proof=issued), ready)
            self.assertEqual(self.post(a, "/api/mobile/model/submit", proof=issued), deny)
            self.assertEqual(self.post(b, STATUS, proof=issued), deny)
            self.assertEqual(self.post(a, BOOTSTRAP, proof=issued), deny)
            self.assertEqual(self.caps(bridge, device_a), lease)
            self.assertTrue(a.evaluate("document.cookie === '' && localStorage.length === 0 && sessionStorage.length === 0"))
            clock[0] += 60
            self.assertEqual(self.post(a, STATUS, proof=issued), deny)
            current = self.issue(a)
            self.assertTrue(bridge.controls.revoke(device_a, fixture_thread, confirmed=True))
            self.assertEqual(self.post(a, STATUS, proof=current), deny)
            self.assertEqual(self.post(a, BOOTSTRAP), deny)
            self.assertEqual(bridge.controls.allow(device_a, fixture_thread, confirmed=True).state, "allowed")
            self.assertEqual(self.post(a, STATUS, proof=current), deny)
            before_rekey = self.issue(a)
            bridge.new_key()
            self.assertEqual(self.post(a, STATUS, proof=before_rekey), deny)
            old_proof = self.issue(a)
            self.assertEqual(self.post(a, STATUS, proof=old_proof), ready)
            self.assertTrue(bridge.workspace.stop())
            self.assertEqual(self.post(a, STATUS, proof=old_proof), deny)

        with _listen(cert, key, assistant, workbench, fixture_thread, lambda: clock[0]) as bridge:
            bridge.new_key()
            self.assertEqual(a.goto(bridge.origin + known.PAGE, wait_until="domcontentloaded").status, 200)
            self.assertEqual(self.post(a, STATUS, proof=old_proof), deny)
            self.assertEqual(self.post(a, BOOTSTRAP), deny)
            # Cookies follow the literal host across ports; the old device was
            # truly denied by the fresh server, not quietly absent on the wire.
            self.assertTrue(bridge.wire.observations("other")[-1].cookie)
            fresh_page, fresh_device = self.pair(browser, bridge, 390)
            self.assertTrue(self.grant_status(bridge, fresh_device, fixture_thread))
            self.assertEqual(bridge.controls.allow(fresh_device, fixture_thread, confirmed=True).state, "allowed")
            self.assertEqual(self.post(fresh_page, STATUS, proof=old_proof), deny)
            self.assertEqual(self.post(fresh_page, STATUS, proof=self.issue(fresh_page)), ready)


if __name__ == "__main__":
    unittest.main(verbosity=2)

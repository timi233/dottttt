"""Measure real Chromium HTTP/1.1 request headers over sealed loopback TLS.

Run: CHROME=/path/to/chromium python3 -B evidence/mobile/test_mobile_browser_origin_contract.py

A disposable certificate covers only 127.0.0.1 and localhost. Separate ephemeral
ports give same-site different origins (127.0.0.1) and a cross-site origin
(localhost). Every socket binds IPv4 loopback. No proxy or DNS settings change;
Chromium gets the exact ephemeral certificate's SPKI pin. No Playwright routing
or request interception is used. Each listener checks its exact Host. It never
logs headers, URL inputs, cookies, bodies, or credentials.

A possible contract for read-only GET is explicit same-origin fetch with a
fixed innocuous marker and mandatory browser-controlled Fetch Metadata, plus
exact trusted TLS endpoint, Host, method/route, and valid scoped session. The
marker is not authentication. If Origin is present it must still be exact.
Reject missing or contradictory metadata; never reuse this rule for writes.
Raw HTTP clients can forge metadata and still need the protected session secret.
This is evidence, not a product policy; real Safari/iOS is not covered.
"""
from base64 import b64encode
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from hashlib import sha256
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import secrets
from shutil import which
import socket
import ssl
from subprocess import run
from tempfile import TemporaryDirectory
from threading import Lock, Thread
import unittest

from playwright.sync_api import sync_playwright


OWNER, SIBLING, EXTERNAL = "owner", "sibling", "external"
HOSTS = {OWNER: "127.0.0.1", SIBLING: "127.0.0.1", EXTERNAL: "localhost"}
DOCUMENT = "/fixture/bootstrap"
STATUS = "/api/tasks"
CLAIM = "/api/mobile/pair/claim"
READ_MARKER = "x-dot-mobile-read"
READ_MARKER_VALUE = "v1"
COOKIE_NAME = "__Host-dot-mobile"
OPENSSL = which("openssl")


@dataclass(frozen=True)
class Observed:
    method: str
    origin: str | None
    site: str | None
    mode: str | None
    dest: str | None
    marker: str | None
    requested_method: str | None
    requested_headers: str | None
    synthetic_session_cookie: bool
    exact_https_host: bool = True


def candidate_read_gate(observed, owner_origin):
    """Illustrate the origin layer only; not a replacement for authorization."""
    return (
        observed.method == "GET"
        and observed.exact_https_host
        and observed.origin in (None, owner_origin)
        and observed.site == "same-origin"
        and observed.mode == "same-origin"
        and observed.dest == "empty"
        and observed.marker == READ_MARKER_VALUE
        and observed.synthetic_session_cookie
    )


def _openssl(*args, input_bytes=None):
    try:
        return run((OPENSSL, *args), input=input_bytes, check=True, capture_output=True,
                   timeout=15).stdout
    except Exception as exc:
        # No subprocess command line, filesystem paths or stderr in results.
        raise RuntimeError("the ephemeral TLS fixture certificate could not be generated") from None


def _make_tls_assets(directory):
    root = Path(directory)
    cert, key, config = root / "fixture.pem", root / "fixture.key", root / "openssl.cnf"
    config.write_text("[req]\ndistinguished_name=dn\n[dn]\n", encoding="ascii")
    _openssl("req", "-new", "-x509", "-nodes", "-newkey", "rsa:2048",
             "-sha256", "-config", str(config), "-subj", "/CN=Loopback evidence fixture",
             "-days", "1", "-addext", "subjectAltName=IP:127.0.0.1,DNS:localhost",
             "-out", str(cert), "-keyout", str(key))
    public = _openssl("x509", "-in", str(cert), "-pubkey", "-noout")
    spki = _openssl("pkey", "-pubin", "-outform", "DER", input_bytes=public)
    return cert, key, b64encode(sha256(spki).digest()).decode("ascii")


class _LoopbackTLS(ThreadingHTTPServer):
    address_family = socket.AF_INET
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, fixture, tls, role):
        self.fixture = fixture
        self.role = role
        super().__init__(("127.0.0.1", 0), _Handler)
        if self.server_address[0] != "127.0.0.1":
            self.server_close()
            raise RuntimeError("the test server did not bind to IPv4 loopback")
        try:
            self.socket = tls.wrap_socket(self.socket, server_side=True)
        except BaseException:
            self.server_close()
            raise

    def handle_error(self, request, client_address):
        # Suppress server internals, not test failures. A failed request will
        # be caught by external HTTP assertions and missing observations.
        pass


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def _respond(self, status, content_type, body, cookie=None, csp=None):
        self.close_connection = True
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if cookie is not None:
            self.send_header("Set-Cookie", cookie)
        if csp is not None:
            self.send_header("Content-Security-Policy", csp)
        self.end_headers()
        self.wfile.write(body)

    def _one(self, name):
        values = self.headers.get_all(name, ())
        return None if not values else values[0] if len(values) == 1 else "duplicate"

    def _deny(self):
        self._respond(HTTPStatus.FORBIDDEN, "application/json", b'{"status":"synthetic-denial"}')

    def _handle(self):
        fixture = self.server.fixture
        role = self.server.role
        authority = self._one("Host")
        expected = f"{HOSTS[role]}:{self.server.server_port}"
        if (self.client_address[0] != "127.0.0.1" or authority != expected
                or self._one("Transfer-Encoding") is not None):
            self._deny()
            return
        if self.command == "POST":
            length = self._one("Content-Length")
            if not (length and length.isascii() and length.isdecimal() and len(length) < 4
                    and 0 <= int(length) <= 128):
                self._deny()
                return
            self.connection.settimeout(3.0)
            if len(self.rfile.read(int(length))) != int(length):
                self._deny()
                return
        if self.path == DOCUMENT and self.command == "GET":
            cookie = None
            if role == OWNER:
                cookie = (f"{COOKIE_NAME}={fixture.synthetic_session}; "
                          "Path=/; Secure; HttpOnly; SameSite=Strict")
            self._respond(HTTPStatus.OK, "text/html; charset=utf-8",
                          b"<!doctype html><title>Synthetic origin evidence</title>"
                          b"<main>Isolated fixture</main>",
                          cookie=cookie,
                          csp="default-src 'none'; connect-src " + fixture.origin(OWNER) +
                              "; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
            return
        if role != OWNER or self.path not in {STATUS, CLAIM}:
            self._deny()
            return
        O = self._one("Origin")
        fixture.record(Observed(
            self.command,
            O if O in {None, *(fixture.origin(role) for role in HOSTS)} else "other",
            self._one("Sec-Fetch-Site"), self._one("Sec-Fetch-Mode"), self._one("Sec-Fetch-Dest"),
            self._one(READ_MARKER), self._one("Access-Control-Request-Method"),
            self._one("Access-Control-Request-Headers"),
            self._one("Cookie") == f"{COOKIE_NAME}={fixture.synthetic_session}",
            authority == expected,
        ))
        # No Access-Control-Allow-* headers; cross-origin JavaScript must not
        # read the response and a custom marker cannot pass its preflight.
        self._deny()

    do_GET = do_POST = do_OPTIONS = _handle


class OriginFixture:
    def __init__(self):
        self.synthetic_session = secrets.token_urlsafe(32)
        self._lock = Lock()
        self._observed = []

    @contextmanager
    def serve(self, cert, key):
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.minimum_version = ssl.TLSVersion.TLSv1_2
        tls.load_cert_chain(cert, key)
        self.ports = {}
        with ExitStack() as resources:
            for role in HOSTS:
                server = resources.enter_context(self._start(tls, role))
                self.ports[role] = server.server_port
            # Independently verify the exact TLS identity served on every
            # loopback port. Chromium is limited to the exact ephemeral SPKI.
            trust = ssl.create_default_context(cafile=str(cert))
            for role, host in HOSTS.items():
                with socket.create_connection(("127.0.0.1", self.ports[role]), timeout=2) as tcp:
                    with trust.wrap_socket(tcp, server_hostname=host) as checked:
                        if checked.version() not in ("TLSv1.2", "TLSv1.3"):
                            raise RuntimeError("unexpected local TLS negotiation")
            yield self

    @contextmanager
    def _start(self, tls, role):
        server = _LoopbackTLS(self, tls, role)
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": .05}, daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join(timeout=3)
            server.server_close()
            if thread.is_alive():
                raise RuntimeError("fixture listener did not stop")

    def origin(self, role):
        return f"https://{HOSTS[role]}:{self.ports[role]}"

    def record(self, observation):
        with self._lock:
            self._observed.append(observation)

    def observations(self):
        with self._lock:
            return self._observed[:]


@unittest.skipUnless(OPENSSL, "requires preinstalled OpenSSL for fresh isolated TLS")
class MobileBrowserOriginContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        work = cls.enterClassContext(TemporaryDirectory(prefix="mobile-origin-fixture-"))
        cls.cert, cls.key, pin = _make_tls_assets(work)
        pw = cls.enterClassContext(sync_playwright())
        executable = os.environ.get("CHROME")
        if not executable or not os.path.isfile(executable):
            raise RuntimeError("CHROME must name the preverified local Chromium executable")
        # These are literal numeric loopback or localhost URLs, with no DNS
        # rewriting and no proxy overrides. Never globally bypass trust.
        cls.browser = pw.chromium.launch(executable_path=executable, headless=True, args=[
            "--disable-background-networking", "--disable-quic",
            f"--ignore-certificate-errors-spki-list={pin}",
        ])
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.fixture = self.enterContext(OriginFixture().serve(self.cert, self.key))
        self.context = self.browser.new_context(service_workers="block")
        self.addCleanup(self.context.close)
        self.page = self.context.new_page()
        self.owner = self.fixture.origin(OWNER)
        self.visit(OWNER)
        self.assertTrue(self.page.evaluate("window.isSecureContext"))

    def visit(self, host):
        response = self.page.goto(self.fixture.origin(host) + DOCUMENT, wait_until="domcontentloaded")
        self.assertIsNotNone(response)
        self.assertEqual(response.status, 200)

    def fetch(self, path=STATUS, **options):
        return self.page.evaluate("""async ({url, options}) => {
            try {
                const response = await fetch(url, options);
                await response.text();
                return String(response.status);
            } catch (error) { return error.name; }
        }""", {"url": self.owner + path, "options": options})

    def last(self, count=1):
        observations = self.fixture.observations()
        self.assertEqual(len(observations), count, observations)
        self.assertTrue(observations[-1].exact_https_host)
        return observations[-1]

    def test_ordinary_same_origin_get_omits_origin_even_with_strict_cookie(self):
        self.assertEqual(self.fetch(), "403")
        observed = self.last()
        self.assertIsNone(observed.origin)
        self.assertEqual((observed.site, observed.mode, observed.dest),
                         ("same-origin", "cors", "empty"))
        self.assertTrue(observed.synthetic_session_cookie)
        self.assertFalse(candidate_read_gate(observed, self.owner))

    def test_deliberately_same_origin_read_is_distinguishable_without_origin(self):
        self.assertEqual(self.fetch(mode="same-origin", credentials="same-origin",
                                    headers={READ_MARKER: READ_MARKER_VALUE},
                                    cache="no-store", redirect="error"), "403")
        observed = self.last()
        self.assertEqual((observed.origin, observed.site, observed.mode, observed.dest),
                         (None, "same-origin", "same-origin", "empty"))
        self.assertTrue(candidate_read_gate(observed, self.owner))
        self.assertTrue(self.page.evaluate("document.cookie === ''"))

    def test_same_site_sibling_get_can_send_cookie_but_is_not_same_origin(self):
        self.visit(SIBLING)
        self.assertEqual(self.fetch(credentials="include"), "TypeError")
        observed = self.last()
        self.assertEqual((observed.origin, observed.site, observed.mode, observed.dest),
                         (self.fixture.origin(SIBLING), "same-site", "cors", "empty"))
        self.assertTrue(observed.synthetic_session_cookie)
        self.assertFalse(candidate_read_gate(observed, self.owner))

    def test_cross_site_get_has_independent_metadata_and_no_strict_cookie(self):
        self.visit(EXTERNAL)
        self.assertEqual(self.fetch(credentials="include", headers={
            "Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "same-origin", "Origin": self.owner,
        }), "TypeError")
        observed = self.last()
        self.assertEqual((observed.origin, observed.site, observed.mode, observed.dest),
                         (self.fixture.origin(EXTERNAL), "cross-site", "cors", "empty"))
        self.assertFalse(observed.synthetic_session_cookie)
        self.assertFalse(candidate_read_gate(observed, self.owner))

    def test_cross_origin_marker_is_preflighted_but_same_origin_mode_does_not_leave(self):
        self.visit(SIBLING)
        self.assertEqual(self.fetch(credentials="include",
                                    headers={READ_MARKER: READ_MARKER_VALUE}), "TypeError")
        observed = self.last()
        self.assertEqual((observed.method, observed.origin, observed.site, observed.mode),
                         ("OPTIONS", self.fixture.origin(SIBLING), "same-site", "cors"))
        self.assertEqual(observed.requested_method, "GET")
        self.assertEqual(observed.requested_headers, READ_MARKER)
        self.assertFalse(observed.synthetic_session_cookie)
        self.assertFalse(candidate_read_gate(observed, self.owner))
        self.assertEqual(self.fetch(mode="same-origin",
                                    headers={READ_MARKER: READ_MARKER_VALUE}), "TypeError")
        self.last()  # second attempt never reaches the fixture

    def test_top_level_same_origin_navigation_with_cookie_is_not_javascript_read(self):
        with self.page.expect_navigation(wait_until="domcontentloaded"):
            self.page.evaluate("""url => {
                const link = document.createElement("a");
                link.href = url; link.textContent = "fixture navigation";
                document.body.appendChild(link); link.click();
            }""", self.owner + STATUS)
        observed = self.last()
        self.assertEqual((observed.origin, observed.site, observed.mode, observed.dest),
                         (None, "same-origin", "navigate", "document"))
        self.assertTrue(observed.synthetic_session_cookie)
        self.assertFalse(candidate_read_gate(observed, self.owner))

    def test_claim_post_sends_exact_origin_even_when_session_cookie_is_omitted(self):
        self.assertEqual(self.fetch(CLAIM, method="POST", mode="same-origin", credentials="omit",
                                    headers={"Content-Type": "application/json"},
                                    body='{"invite":"synthetic-placeholder"}'), "403")
        observed = self.last()
        self.assertEqual((observed.method, observed.origin, observed.site, observed.mode, observed.dest),
                         ("POST", self.owner, "same-origin", "same-origin", "empty"))
        self.assertFalse(observed.synthetic_session_cookie)
        self.assertFalse(candidate_read_gate(observed, self.owner))


if __name__ == "__main__":
    unittest.main(verbosity=2)

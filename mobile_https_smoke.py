"""Opt-in test-only HTTPS transport over a private ephemeral IPv4 loopback port.

No CLI, dependency setup, network address argument, production listener, UI or
pairing endpoint. Caller supplies synthetic backend/session fixtures and an
ephemeral certificate. The harness needs a fixture Origin and cookie on every
GET, including navigations; that's a test contract, not a production policy.
"""

from contextlib import contextmanager
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, HTTPServer
import re
import socket
import ssl
from threading import Thread

from mobile_gateway_core import MobileStatus, dispatch_mobile_status


_RESPONSE_LIMIT = 64 * 1024
_COOKIE = re.compile(r"__Host-mobile_fixture=([A-Za-z0-9_-]{43})")
_DENIED = b'{"status":"denied"}'


class _LoopbackHTTPS(HTTPServer):
    """Bind address is fixed here and never comes from a caller or request."""

    def __init__(self, handler, tls):
        self.tls = tls
        super().__init__(("127.0.0.1", 0), handler)

    def get_request(self):
        sock, addr = super().get_request()
        try:
            if addr[0] != "127.0.0.1":
                raise OSError("not a loopback peer")
            sock.settimeout(1)
            return self.tls.wrap_socket(sock, server_side=True), addr
        except (OSError, ValueError):
            sock.close()
            raise


def _handler(sessions, resolve_grants, backend):
    class _Handler(BaseHTTPRequestHandler):
        server_version = "MobileFixture/1"
        sys_version = ""

        def log_message(self, *_):
            # Do not log request targets/headers, cookies, or backend data.
            pass

        def _reply(self, status, payload=_DENIED):
            self.close_connection = True
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Connection", "close")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(payload)

        def send_error(self, code, message=None, explain=None):
            # Keep parser/unsupported-method responses generic; never reflect.
            self._reply(code)

        def do_GET(self):
            if self.client_address[0] != "127.0.0.1":
                self._reply(HTTPStatus.FORBIDDEN)
                return
            host = f"127.0.0.1:{self.server.server_port}"
            if (self.headers.get_all("Host", []) != [host]
                    or self.headers.get_all("Origin", []) != [f"https://{host}"]
                    or self.headers.get_all("Transfer-Encoding", [])
                    or self.headers.get_all("Content-Length", []) not in ([], ["0"])):
                self._reply(HTTPStatus.FORBIDDEN)
                return
            cookies = self.headers.get_all("Cookie", [])
            match = _COOKIE.fullmatch(cookies[0]) if len(cookies) == 1 and len(cookies[0]) <= 80 else None
            pieces = self.requestline.split(" ")
            # BaseHTTPRequestHandler may normalize the parsed path; policy
            # must see the original wire target or nothing.
            if match is None or len(pieces) != 3 or pieces[0] != "GET":
                self._reply(HTTPStatus.FORBIDDEN)
                return
            result = dispatch_mobile_status(
                sessions, resolve_grants, backend, "GET", pieces[1],
                session_secret=match[1], origin_acceptable=True)
            if type(result) is not MobileStatus or len(result.body) > _RESPONSE_LIMIT:
                self._reply(HTTPStatus.FORBIDDEN)
                return
            self._reply(HTTPStatus.OK, result.body)

        def _not_supported(self):
            self._reply(HTTPStatus.METHOD_NOT_ALLOWED)

        do_HEAD = do_POST = do_PUT = do_DELETE = do_OPTIONS = _not_supported

    return _Handler


@contextmanager
def loopback_https_fixture(cert_file, key_file, *, sessions, resolve_grants, backend):
    """Run and clean up a temporary TLS-protected fixture; yield its origin."""
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.minimum_version = ssl.TLSVersion.TLSv1_2
    tls.load_cert_chain(certfile=cert_file, keyfile=key_file)
    with _LoopbackHTTPS(_handler(sessions, resolve_grants, backend), tls) as server:
        if server.socket.family != socket.AF_INET or server.server_address[0] != "127.0.0.1":
            raise RuntimeError("refusing a non-loopback fixture")
        runner = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.025}, daemon=True)
        runner.start()
        try:
            yield f"https://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            runner.join(timeout=3)
            if runner.is_alive():
                raise RuntimeError("fixture listener did not shut down")

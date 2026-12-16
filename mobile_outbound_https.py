"""Opt-in native desktop transport to one *local* TLS coordinator.

No listener, automatic connection, DNS, proxy, CLI, redirect, retry or fallback.
A trusted local caller supplies a previously authenticated, pinned channel,
private client certificate/key files, dedicated CA and an independent, bounded,
in-memory verifier for SEND and original-reply rights to the exact operation,
prompt and route. No browser or relay field can substitute for that verifier.
The coordinator must require the desktop client certificate and atomically
recheck authorization when accepting a publication. It sees plaintext.

The publication linearization point is the synchronous take on a fresh,
verified connection after a positive ready receipt. No network I/O under the
identity or owner lock. Revocation cannot retract a completed handoff. A lost
receipt is terminal and even a positive one is not a phone delivery receipt.
"""
from contextlib import closing, contextmanager
from http.client import HTTPConnection, HTTPResponse
import json
import re
import socket
import ssl
from threading import Lock, Timer
from time import monotonic

from assistant_store import TURN_ID
from mobile_loopback_text_provider import _non_json_number, _unique_object
from mobile_model_call import MAX_REPLY_BYTES, MAX_REPLY_CHARS, _bounded_text
from mobile_model_context import MAX_CONTEXT_BYTES, MAX_TEXT_CHARS
from mobile_outbound_client import VerifiedDelivery, _ApprovedRoute
from mobile_outbound_identity import BoundOutboundIdentity
from mobile_outbound_turn import _MAX_LEASE_SECONDS


_SECONDS = 3.0
_MAX_BODY = 128 * 1024
_PATH = "/v1/desktop/"
_JSON = re.compile(r"application/json(?:;[ \t]*charset=utf-8)?", re.ASCII | re.IGNORECASE)


def _require(ok):
    if not ok:
        raise ConnectionError("desktop transport unavailable")


def _remaining(end):
    left = end - monotonic()
    _require(left > 0)
    return left


def _interrupt(sock):
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


def _scope(route):
    peer = route.peer
    return dict(deployment=peer.deployment, desktop=peer.desktop, device=peer.device,
                session=peer.session, workspace=route.workspace, thread_id=route.thread_id,
                generation=route.generation)


def _decode(response):
    headers = response.headers
    sizes = headers.get_all("Content-Length", [])
    types = headers.get_all("Content-Type", [])
    _require(response.status == 200 and not headers.defects
             and "Transfer-Encoding" not in headers and "Content-Encoding" not in headers
             and len(types) == 1 and _JSON.fullmatch(types[0])
             and len(sizes) == 1 and re.fullmatch(r"[1-9][0-9]{0,5}", sizes[0])
             and int(sizes[0]) <= _MAX_BODY)
    raw = response.read(int(sizes[0]))
    _require(len(raw) == int(sizes[0]))
    doc = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object,
                     parse_constant=_non_json_number)
    _require(type(doc) is dict)
    return doc


class LoopbackDesktopHTTPS:
    """One adapter per approved desktop lifecycle. Use open_loopback_desktop_https."""

    def __init__(self, *, enabled, identity, channel, port, ca_pem, certfile, keyfile, verify_delivery,
                 operation_control):
        if (enabled is not True or type(identity) is not BoundOutboundIdentity
                or type(port) is not int or port != identity.port or not identity.current(channel)
                or type(ca_pem) is not str or not ca_pem
                or not certfile or not keyfile or (operation_control is None and not callable(verify_delivery))):
            raise ValueError("invalid desktop transport configuration")
        native = None
        if operation_control is not None:
            from mobile_desktop_operation_permit import NativeDesktopOperationControl
            if type(operation_control) is NativeDesktopOperationControl:
                native = operation_control
            else:
                from mobile_local_operation_ipc import LocalDesktopOperationControl
                if type(operation_control) is not LocalDesktopOperationControl:
                    raise ValueError("invalid desktop operation control")
            if verify_delivery is not None:
                raise ValueError("invalid desktop operation control")
        # Do not inherit system trust roots, proxy settings or SSLKEYLOGFILE.
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        tls.minimum_version = ssl.TLSVersion.TLSv1_2
        tls.hostname_checks_common_name = False
        try:
            if native is not None and tls.cert_store_stats()["x509"]:
                raise ValueError("dedicated native server trust required")
            tls.load_verify_locations(cadata=ca_pem)
            if native is not None and (tls.cert_store_stats()["x509"] != 1
                                       or len(tls.get_ca_certs(binary_form=True)) != 1):
                raise ValueError("one dedicated native server CA required")
            # Supplying a password prevents an interactive OpenSSL prompt.
            tls.load_cert_chain(certfile, keyfile, password=b"")
        except (OSError, TypeError, ValueError):
            raise ValueError("invalid desktop TLS material") from None
        self._tls, self._port = tls, identity.port
        self._host = identity.coordinator.removeprefix("https://")
        self._identity, self._channel, self._operation_control = identity, channel, operation_control
        self._verify = verify_delivery if operation_control is None else operation_control.verify_delivery
        # Bind the native owner to this exact channel's local cutoff before
        # polling. No relay response can set, extend or replace this binding.
        self._store_retirement = channel._life.store
        self._native_control = native
        if native is not None:
            if not native._bind_transport(identity, self.endpoint, self._store_retirement):
                raise ValueError("native operation control must bind this exact transport")
            tls.minimum_version = ssl.TLSVersion.TLSv1_3
        self._route = self._pending = None
        self._flight = Lock()

    @property
    def endpoint(self):
        return f"https://{self._host}:{self._port}"

    @property
    def expires(self):
        """Presentation deadline only, never a network permit."""
        return self._identity.expires

    def matches_launch(self, launch):
        return (launch.transport is self and launch.peer is self._identity.peer
                and type(launch.workspace) is str and launch.workspace == self._identity.workspace
                and type(launch.coordinator) is str and launch.coordinator == self.endpoint
                and self._identity.current(self._channel))

    def retire(self):
        """Signal retirement without waiting for a running local handoff."""
        self._identity.retire()
        if self._native_control is not None:
            self._native_control.signal_retire()
        self._pending = None

    def close(self):
        """Permanently retire, draining local handoff only. No network I/O."""
        self._identity.revoke()
        if self._native_control is not None:
            self._native_control.close()
        self._pending = None

    @contextmanager
    def _once(self, route):
        if not self._flight.acquire(False):
            self.retire()
            raise ConnectionError("desktop transport unavailable")
        try:
            _require(type(route) is _ApprovedRoute and route.peer is self._identity.peer
                     and route.workspace == self._identity.workspace
                     and (self._route is None or self._route is route)
                     and self._identity.current(self._channel))
            self._route = route
            yield min(monotonic() + _SECONDS, route.expires, self._identity.expires)
        except Exception:
            self.close()
            raise ConnectionError("desktop transport unavailable") from None
        finally:
            self._flight.release()

    def _post(self, route, action, fields, end, take=None, *, permit=None):
        # HTTPConnection is only an HTTP codec. No implicit connect or tunnel:
        # literal IPv4 loopback is the sole dial target; DNS is for TLS and Host.
        _require(self._identity.current(self._channel))
        _remaining(end)
        conn = HTTPConnection(self._host, self._port)
        conn.auto_open = False
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as raw:
            raw.settimeout(_remaining(end))
            raw.connect(("127.0.0.1", self._port))
            with self._tls.wrap_socket(raw, server_hostname=self._host,
                                       do_handshake_on_connect=False) as sock:
                # A per-read timeout alone does not stop a trickling peer.
                timer = Timer(_remaining(end), _interrupt, args=(sock,))
                timer.daemon = True
                timer.start()
                try:
                    sock.do_handshake()
                    if self._native_control is not None:
                        _require(sock.version() == "TLSv1.3" and not sock.session_reused)
                    der = sock.getpeercert(binary_form=True)
                    _require(self._identity.check(route, der))
                    _remaining(end)
                    conn.sock = sock
                    if take is not None:
                        fields = dict(fields, reply=take(der))
                    data = json.dumps(fields, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                    _require(len(data) <= _MAX_BODY and self._identity.check(route, der))
                    if permit is None:
                        sock.settimeout(_remaining(end))
                        conn.request("POST", _PATH + action, body=data, headers={
                            "Host": f"{self._host}:{self._port}", "Content-Type": "application/json",
                            "Accept": "application/json", "Connection": "close",
                        })
                        with conn.getresponse() as response:
                            doc = _decode(response)
                    else:
                        # Data bytes are already assembled. A single nonblocking
                        # TLS write is the only operation under the egress fence;
                        # short writes / TLS WANT are terminal, never replayed.
                        packet = (f"POST {_PATH}{action} HTTP/1.1\r\nHost: {self._host}:{self._port}\r\n"
                                  "Content-Type: application/json\r\nAccept: application/json\r\n"
                                  f"Connection: close\r\nContent-Length: {len(data)}\r\n\r\n").encode("ascii") + data
                        sock.setblocking(False)
                        with permit.egress(route, self.endpoint) as live:
                            _require(live)
                            _remaining(end)
                            _require(sock.send(packet) == len(packet))
                        sock.settimeout(_remaining(end))
                        with closing(HTTPResponse(sock, method="POST")) as response:
                            response.begin()
                            doc = _decode(response)
                    _remaining(end)
                    _require(self._identity.check(route, der))
                    return doc
                finally:
                    timer.cancel()
                    conn.close()

    def poll_verified(self, route):
        with self._once(route) as end:
            self._pending = None
            control = self._operation_control
            if control is not None:
                _require(control.bind_route(route, retirement=self._store_retirement) is True)
            scope = _scope(route)
            doc = self._post(route, "poll", {"scope": scope}, end)
            if doc == {"scope": scope, "state": "idle"}:
                return None
            op, prompt = doc.get("operation_id"), doc.get("prompt")
            _require(set(doc) == {"scope", "state", "operation_id", "prompt",
                                  "send_allowed", "original_reply_allowed"}
                     and doc["scope"] == scope and doc["state"] == "delivery"
                     and doc["send_allowed"] is True and doc["original_reply_allowed"] is True
                     and type(op) is str and TURN_ID.fullmatch(op)
                     and _bounded_text(prompt, MAX_TEXT_CHARS, MAX_CONTEXT_BYTES) is not None)
            verdict = self._verify(route, op, prompt)
            if control is None:
                _require(verdict is True)
            else:
                from mobile_desktop_operation_permit import DesktopOperationPermit
                _require(type(verdict) is DesktopOperationPermit
                         and verdict.verify_delivery(route, op, prompt) is verdict)
            _remaining(end)
            expires = min(monotonic() + _MAX_LEASE_SECONDS, route.expires, self._identity.expires)
            permit = verdict if control is not None else None
            if permit is not None:
                expires = min(expires, permit.expires)
            item = VerifiedDelivery(route, op, prompt, float(expires), permit)
            self._pending = item
            _require(self._identity.current(self._channel))
            return item

    def publish(self, route, operation_id, take_reply):
        with self._once(route) as end:
            item, self._pending = self._pending, None
            _require(item is not None and item.route is route and type(operation_id) is str
                     and operation_id == item.operation_id and callable(take_reply))
            end = min(end, item.expires)
            permit = item.permit
            if permit is not None:
                from mobile_desktop_operation_permit import DesktopOperationPermit
                _require(type(permit) is DesktopOperationPermit and permit.live())
            fields = {"scope": _scope(route), "operation_id": operation_id}
            ready = self._post(route, "ready", fields, end)
            _require(ready.get("original_reply_allowed") is True
                     and ready == dict(fields, state="ready", original_reply_allowed=True))

            def take(der):
                verdict = self._verify(route, operation_id, item.prompt)
                _require(verdict is True if permit is None else verdict is permit and permit.live())
                with self._identity.handoff(route, der) as live:
                    _require(live)
                    _remaining(end)
                    reply = take_reply(route, operation_id)
                _require(_bounded_text(reply, MAX_REPLY_CHARS, MAX_REPLY_BYTES) is not None)
                return reply

            result = (self._post(route, "publish", fields, end, take) if permit is None
                      else self._post(route, "publish", fields, end, take, permit=permit))
            _require(result == dict(fields, state="accepted"))
            return True


def open_loopback_desktop_https(*, enabled=False, identity=None, channel=None, port=None,
                               ca_pem=None, certfile=None, keyfile=None, verify_delivery=None, operation_control=None):
    """Native dependency injection only. No network traffic at construction."""
    if enabled is not True:
        return None
    return LoopbackDesktopHTTPS(enabled=True, identity=identity, channel=channel, port=port,
                               ca_pem=ca_pem, certfile=certfile, keyfile=keyfile,
                               verify_delivery=verify_delivery, operation_control=operation_control)

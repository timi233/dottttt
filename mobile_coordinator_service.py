"""Explicit LOCAL first-party coordinator candidate (two separate TLS legs).

A trusted native caller supplies an independently enrolled desktop, confirms
one exact route out of band, and maintains both SEND and original-reply
authorization. The phone adapter owns pairing and revalidates its browser
session per operation. A phone grant is not a desktop client certificate, and
a valid desktop certificate does not grant any thread. No model, launcher,
LAN, automatic registration, external relay, or app startup hook here. The
coordinator sees plaintext. Only short-lived, one-generation state is held;
durable operation deduplication stays with the desktop's own store.
"""
from contextlib import contextmanager
from dataclasses import dataclass, field
from email.utils import formatdate
import os
import json
from pathlib import Path
import re
import socket
from socketserver import TCPServer
import ssl
from threading import Event, Lock, Thread, get_ident
from time import monotonic
from types import MappingProxyType

from mobile_coordinator_device_proof import open_desktop_verifier
from mobile_coordinator_mailbox import open_coordinator_mailbox, _scope, _timestamp
from mobile_first_party_host import (_asset_bundle, _bounded_recv, _LIMITS, _MAX_HEAD,
                                     _PHONE_ROOT, _Server, _tls_file)
from mobile_first_party_chat import REPLY_ROUTE, SEND_ROUTE
from mobile_first_party_send_bootstrap import BOOTSTRAP_ROUTE
from mobile_loopback_text_provider import _non_json_number, _unique_object
from mobile_outbound_client import _ApprovedRoute
from mobile_outbound_identity import _ORIGIN
from mobile_outbound_https import _MAX_BODY, _SECONDS
from mobile_outbound_owner import DesktopOutboundPeer, _SHARE_SECONDS
from mobile_readonly_protocol import MobileWireReply, _DENIED, _fields, _reply
from mobile_sessions import MAX_DEVICES, SessionContext


_LOOPBACK = "127.0.0.1"
_HEARTBEAT = 12.0  # Longer than one bounded native model turn; not instant disconnect detection.
_DESKTOP_SCOPE = ("deployment", "desktop", "workspace")
_STAGE_LABELS = ("deployment", "desktop", "device", "session", "workspace", "thread_id")
_STAGE_FIELDS = frozenset(_STAGE_LABELS)
_ACK = "/api/mobile/chat/ack"
_LINE = re.compile(rb"POST /v1/desktop/(poll|ready|publish) HTTP/1\.1")
_LENGTH = re.compile(r"[1-9][0-9]{0,5}")
_HEADERS = {"host", "content-type", "accept", "content-length", "connection", "accept-encoding"}


def _read_desktop(sock, authority, deadline):
    data = bytearray()
    end = -1
    while end < 0:
        if len(data) >= _MAX_HEAD:
            return None
        chunk = _bounded_recv(sock, min(2048, _MAX_HEAD - len(data)), deadline)
        if not chunk:
            return None
        data += chunk
        end = data.find(b"\r\n\r\n")
    lines = data[:end].split(b"\r\n")
    match = _LINE.fullmatch(lines[0])
    if match is None or not 2 <= len(lines) <= 7:
        return None
    headers = []
    for line in lines[1:]:
        key, sep, value = line.partition(b":")
        if not sep:
            return None
        headers.append((key.decode("ascii"), value.decode("ascii").strip(" \t")))
    fields = _fields(tuple(headers))
    if (fields is None or fields.keys() - _HEADERS
            or fields.get("host") != authority or fields.get("content-type") != "application/json"
            or fields.get("accept") != "application/json" or fields.get("connection") != "close"
            or fields.get("accept-encoding", "identity") != "identity"):
        return None
    length = fields.get("content-length", "")
    if not _LENGTH.fullmatch(length) or int(length) > _MAX_BODY:
        return None
    size = int(length)
    body = data[end + 4:]
    if len(body) > size:
        return None
    while len(body) < size:
        chunk = _bounded_recv(sock, min(4096, size - len(body)), deadline)
        if not chunk:
            return None
        body += chunk
    doc = json.loads(body.decode("utf-8"), object_pairs_hook=_unique_object,
                     parse_constant=_non_json_number)
    if type(doc) is dict:
        return match[1].decode("ascii"), doc
    return None


def _wire(reply):
    reason = "OK" if reply.status == 200 else "Forbidden"
    headers = "".join(f"{k}: {v}\r\n" for k, v in reply.headers)
    return (f"HTTP/1.1 {reply.status} {reason}\r\nConnection: close\r\n"
            f"Date: {formatdate(usegmt=True)}\r\n{headers}\r\n".encode("ascii") + reply.body)


def _tls(certfile, keyfile):
    code_root = Path(__file__).resolve().parent
    cert = _tls_file(certfile, secret=False, code_root=code_root)
    key = _tls_file(keyfile, secret=True, code_root=code_root)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.set_alpn_protocols(["http/1.1"])
    ctx.load_cert_chain(cert, key, password=b"")
    return ctx


class _DesktopServer(TCPServer):
    address_family = socket.AF_INET
    request_queue_size = 4

    def __init__(self, port, tls, name, service):
        self._tls, self._service = tls, service
        super().__init__((_LOOPBACK, port), None)
        self.authority = f"{name}:{self.server_address[1]}"

    def process_request(self, raw, peer):
        if peer[0] != _LOOPBACK:
            self.shutdown_request(raw)
            return
        start = monotonic()
        try:
            raw.settimeout(_SECONDS)
            with self._tls.wrap_socket(raw, server_side=True) as sock:
                parsed = _read_desktop(sock, self.authority, start + _SECONDS)
                doc = None if parsed is None else self._service._desktop(sock, *parsed, deadline=start + _SECONDS)
                wire = (_DENIED if doc is None else _reply(
                    200, json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8")))
                if doc is not None:
                    operation = doc.get("operation_id") if doc.get("state") == "delivery" else None
                    self._service._release(sock, _wire(wire), phase="unconfirmed",
                                           operation=operation, deadline=start + _SECONDS)
                else:
                    left = start + _SECONDS - monotonic()
                    if left > 0:
                        sock.settimeout(left)
                        sock.sendall(_wire(wire))
        except (OSError, ValueError, RecursionError):
            pass
        finally:
            self.shutdown_request(raw)

    def handle_error(self, *_):
        # Never echo raw requests, TLS failures, private data or details to logs.
        pass

    def service_actions(self):
        self._service._tick()


class _PhoneServer(_Server):
    def __init__(self, tls, service):
        self._service = service
        super().__init__(tls, Event())

    def _emit(self, conn, target, reply, body):
        if target not in (BOOTSTRAP_ROUTE, SEND_ROUTE, REPLY_ROUTE, _ACK) or reply.status != 200:
            return super()._emit(conn, target, reply, body)
        operation = None
        if target == BOOTSTRAP_ROUTE:
            # The read-only pointer obeys the same final live-mailbox fence
            # as reply text. Do not hand it off if ACK/revocation won.
            hint = json.loads(reply.body).get("recoverable_reply")
            operation = hint["operation_id"] if type(hint) is dict else None
        elif target == REPLY_ROUTE and "text" in json.loads(reply.body):
            operation = json.loads(body)["operation_id"]
        self._service._release(conn, _wire(reply), phase="reply",
                               operation=operation, deadline=monotonic() + _SECONDS)

    def configure_phone(self, pairing, chat):
        assets = dict(_asset_bundle(Path(__file__).resolve().parent))
        original = assets[_PHONE_ROOT]
        marker = b'data-attachment-panel="off"'
        if original.body.count(marker) != 1:
            raise ValueError("unsupported first-party phone assets")
        body = original.body.replace(marker, marker + b' data-chat-mode="coordinator"', 1)
        assets[_PHONE_ROOT] = MobileWireReply(original.status, tuple(
            (k, str(len(body)) if k == "Content-Length" else v) for k, v in original.headers
        ), body)
        self.configure(assets, pairing, chat)
        self._limits = MappingProxyType({**_LIMITS, _ACK: 128})


class _PhoneMailbox:
    """Closest-to-handoff check: synchronous take only, no wire under the fence."""

    def __init__(self, service):
        self._service = service

    def submit(self, phone, operation_id, prompt):
        return self._service._phone("submit", phone, operation_id, prompt)

    def status(self, phone, operation_id):
        return self._service._phone("status", phone, operation_id)

    def recoverable_reply(self, phone):
        return self._service._phone("recoverable_reply", phone)

    def read(self, phone, operation_id):
        return self._service._phone("read", phone, operation_id)

    def acknowledge(self, phone, operation_id):
        return self._service._phone("acknowledge", phone, operation_id) is True

    def revoke(self):
        # The service never approves a replacement grant, so a retained
        # façade can retire only the generation it originally belonged to.
        self._service.revoke()


@dataclass(frozen=True, slots=True, repr=False, eq=False)
class StagedCoordinatorScope:
    """One in-process operator permit, not a token or HTTP credential.

    Only the actual stage object held by its local coordinator can perform an
    action. The desktop runtime supplies the native, already approved route.
    The stop signal is fast; cancel() also drains the local commit fence.
    """

    _service: object
    _labels: tuple
    _origin: str
    _expires: float
    _cancelled: Event = field(default_factory=Event, init=False)

    @property
    def expires(self):
        return self._expires

    def live(self):
        """Cheap local stop signal and expiry; not a delivery authorization check."""
        return not self._cancelled.is_set() and monotonic() < self._expires

    def matches_scope(self, workspace, peer, coordinator, thread_id):
        return (self.live()
                and type(workspace) is str and type(peer) is DesktopOutboundPeer
                and type(coordinator) is str and coordinator == self._origin
                and type(thread_id) is str and self._labels == (
                    peer.deployment, peer.desktop, peer.device, peer.session, workspace, thread_id))

    def activate(self, route, *, expires=None):
        return self._service._activate_stage(self, route, expires)

    def signal_cancel(self):
        self._cancelled.set()

    def cancel(self):
        self.signal_cancel()
        self._service._cancel_stage(self)


class LoopbackCoordinator:
    def __init__(self, pin, verifier, *, enrolled_only=False):
        self._pin, self._proof = pin, verifier
        self._enrolled_only = enrolled_only is True
        self._native = os.getpid(), get_ident()
        self._lock = Lock()
        self._stop = Event()
        self._desktop_server = self._phone_server = self._pairing = self._enrolled_relay = None
        self._retired_devices = set()
        self._workers = {}
        self._scope = self._box = self._ref = self._seen = None
        self._spent = False
        self._generation_deadline = 0.0
        self._stage = self._derive_authorize = None
        self._stage_claimed = False
        self._stage_control = None
        self._phone_box = _PhoneMailbox(self)

    @property
    def port(self):
        return self._desktop_server.server_address[1]

    @property
    def desktop_origin(self):
        return "https://" + self._desktop_server.authority

    @property
    def phone_origin(self):
        server = self._phone_server
        return server.endpoint.origin if server is not None else None

    def desktop_verifier_for_enrolled_pairing(self, *, confirmed=False):
        """Native construction dependency only, never accessible over HTTPS.

        For the one expressly enrolled-only listener, pass this already opened
        verifier into the exact independently reviewed handset pairing. Do not
        recreate a verifier or share raw enrollment/credential records.
        """
        with self._lock:
            if (confirmed is not True or not self._enrolled_only or self._stop.is_set()
                    or self._spent or self._enrolled_relay is not None
                    or self._native != (os.getpid(), get_ident())):
                return None
            return self._proof

    def _start(self, server):
        def serve():
            try:
                server.serve_forever(poll_interval=.10)
            except OSError:
                pass
            finally:
                self.revoke()
                if type(server) is _PhoneServer:
                    server.ready.clear()
                    server.refuse_and_disconnect()
                server.server_close()
        worker = Thread(target=serve, name="dot-loopback-coordinator", daemon=True)
        worker.start()
        self._workers[server] = worker

    def open_phone(self, *, confirmed=False, certfile=None, keyfile=None, make_adapters=None):
        """Mount a separate same-origin HTTPS app, never the desktop mTLS listener.

        Pairing owner MUST revoke this service's grant before deleting the exact
        bound device/session or closing its pairing store. The protected pairing
        adapter alone does not synchronize service/mailbox with that separate DB.
        Do not reuse prior browser sessions on a new service run.
        """
        if confirmed is not True or not callable(make_adapters):
            return False
        # No callback from the browser; the host passes its own endpoint.
        with self._lock:
            if self._stop.is_set() or self._phone_server is not None or self._enrolled_only:
                return False
        server = _PhoneServer(_tls(certfile, keyfile), self)
        try:
            pairing, chat = make_adapters(server.endpoint, self.resolve)
            if (not callable(getattr(pairing, "device_live", None))
                    or not all(adapter.endpoint is server.endpoint and callable(adapter.reply)
                               for adapter in (pairing, chat))):
                return False
            server.configure_phone(pairing, chat)
            with self._lock:
                if self._stop.is_set() or self._phone_server is not None or self._enrolled_only:
                    return False
                server.ready.set()
                self._start(server)
                self._phone_server, self._pairing = server, pairing
            return True
        finally:
            if server is not self._phone_server:
                server.server_close()

    def _matches_desktop(self, scope):
        return all(scope[field] == getattr(self._pin, field) for field in _DESKTOP_SCOPE)

    def _set_box(self, scope, expires, authorize):
        if not self._paired(scope["device"]):
            return False
        ref = object()
        with self._route_authority(scope) as live:
            if live is not True or (self._stage is not None and not self._stage_current(self._stage)):
                return False
            box = open_coordinator_mailbox(enabled=True, scope=scope, desktop=self._proof.handle,
                                           phone=ref, expires=expires, authorize=authorize)
            if box is None:
                return False
            self._spent = True
            self._scope, self._box, self._ref = scope.copy(), box, ref
            self._generation_deadline = expires
            return True

    def approve_scope(self, scope, *, expires=None, authorize=None, confirmed=False):
        """Register one already approved generation in trusted local code.

        For an optional coordinated native desktop launch, use stage_scope.
        This method is not reachable from either network listener.
        """
        with self._lock:
            if (confirmed is not True or self._stop.is_set() or self._spent or self._enrolled_only
                    or not _scope(scope)
                    or scope["device"] in self._retired_devices or not self._matches_desktop(scope)):
                return False
            return self._set_box(scope, expires, authorize)

    def stage_scope(self, scope, *, expires=None, derive_authorize=None, confirmed=False):
        """Prepare one existing paired phone and selected route, without granting SEND.

        Trusted local operator code only; the six labels never come from a
        request. The independent, bounded derive_authorize(full_scope) returns
        a pure operation gate, not a blanket allow. It runs outside service
        and enrollment locks. The actual native review supplies generation.
        """
        if (confirmed is not True or type(scope) is not dict or scope.keys() != _STAGE_FIELDS
                or not all(type(k) is str for k in scope)
                or not _scope(dict(scope, generation="0" * 32)) or not callable(derive_authorize)
                or not _timestamp(expires)):
            return None
        scope = scope.copy()
        with self._lock:
            now = monotonic()
            relay = self._enrolled_relay
            if (self._stop.is_set() or self._spent or not self._matches_desktop(scope)
                    or scope["device"] in self._retired_devices or self._pairing is None and relay is None
                    or relay is not None and (not relay._matches_scope(scope) or derive_authorize != relay._derive)
                    or not now < expires <= now + _SHARE_SECONDS or not self._paired(scope["device"])):
                return None
            with self._route_authority(scope) as live:
                now = monotonic()
                if live is not True or not now < expires <= now + _SHARE_SECONDS:
                    return None
                stage = StagedCoordinatorScope(self, tuple(scope[field] for field in _STAGE_LABELS),
                                               self.desktop_origin, expires)
                self._stage, self._derive_authorize = stage, derive_authorize
                self._spent = True
                return stage

    def _stage_current(self, stage):
        return not self._stop.is_set() and stage is self._stage and stage.live()

    def _activate_stage(self, stage, route, expires):
        if (type(route) is not _ApprovedRoute
                or not stage.matches_scope(route.workspace, route.peer, self.desktop_origin, route.thread_id)
                or not _timestamp(route.expires) or (expires is not None and not _timestamp(expires))):
            return self._activate_local_generation(stage, None, None)
        return self._activate_local_generation(
            stage, route.generation, min(route.expires, expires if expires is not None else route.expires))

    def _reserve_local_stage_control(self, stage, control):
        with self._lock:
            if not self._stage_current(stage) or self._stage_claimed or self._stage_control is not None:
                return False
            self._stage_control = control
            return True

    def _activate_local_generation(self, stage, generation, expires, *, control=None):
        # Same-process native stage or its trusted anonymous same-launch
        # endpoint only. The six independently staged labels do not travel.
        with self._lock:
            if (not self._stage_current(stage) or self._stage_claimed
                    or self._stage_control is not control):
                return False
            self._stage_claimed = True
            if type(generation) is not str or not _timestamp(expires):
                self._retire()
                return False
            scope = dict(zip(_STAGE_LABELS, stage._labels), generation=generation)
            deadline = min(stage._expires, expires)
            if not _scope(scope) or monotonic() >= deadline:
                self._retire()
                return False
            derive, self._derive_authorize = self._derive_authorize, None
        try:
            authorize = derive(scope.copy())
        except Exception:
            authorize = None
        with self._lock:
            if self._stage_current(stage) and callable(authorize) and self._set_box(scope, deadline, authorize):
                return True
            if self._stage is stage:
                self._retire()
            return False

    def _cancel_stage(self, stage):
        with self._lock:
            if self._stage is stage:
                self._retire()

    def _retire(self):
        if self._enrolled_relay is not None:
            self._enrolled_relay._signal_cutoff()
        if self._box is not None:
            self._box.close()
        self._spent = True
        if self._stage is not None:
            self._stage.signal_cancel()
        self._stage = self._derive_authorize = self._stage_control = None
        self._scope = self._box = self._ref = self._seen = None

    def revoke(self):
        with self._lock:
            self._retire()

    def revoke_device(self, device_id):
        """Trusted pairing owner must call this before committing session revoke."""
        if type(device_id) is not str or not re.fullmatch(r"[0-9a-f]{32}", device_id):
            return False
        with self._lock:
            if ((self._scope is not None and self._scope["device"] == device_id)
                    or (self._stage is not None and self._stage._labels[2] == device_id)):
                self._retire()
            elif len(self._retired_devices) >= MAX_DEVICES:
                self._retire()
            else:
                self._retired_devices.add(device_id)
            return True

    @contextmanager
    def _route_authority(self, scope):
        relay = self._enrolled_relay
        if relay is not None:
            with relay._coordinator_guard(scope) as live:
                yield live
        else:
            with self._proof.activity() as live:
                yield live

    @contextmanager
    def _desktop_authority(self, sock, scope):
        if self._enrolled_relay is None:
            with self._proof.admission(sock, **{k: scope[k] for k in _DESKTOP_SCOPE}) as ref:
                yield ref
            return
        try:
            # Authenticate the actual TLS client in the data plane. The
            # enrolled join below reserves this same desktop registry and
            # its exact epoch, rather than opening a nested verifier Tx.
            own_tls = self._proof._accept(sock, **{k: scope[k] for k in _DESKTOP_SCOPE})
        except (AttributeError, OSError, TypeError, ValueError, KeyError):
            own_tls = False
        if not own_tls:
            yield None
            return
        with self._route_authority(scope) as live:
            yield self._proof.handle if live is True else None

    def _paired(self, device_id):
        try:
            if self._enrolled_relay is not None:
                # Only an early identity filter. All enrolled admissions and
                # releases require _route_authority's compound durable join.
                return device_id == self._enrolled_relay._device
            return self._pairing is None or self._pairing.device_live(device_id) is True
        except Exception:
            return False

    def _live(self):
        if self._stage is not None and not self._stage_current(self._stage):
            self._retire()
            return False
        if self._stop.is_set() or self._box is None:
            return False
        now = monotonic()
        if now >= self._generation_deadline or (self._seen is not None and now - self._seen >= _HEARTBEAT):
            self._retire()
            return False
        return True

    def _tick(self):
        with self._lock:
            if self._enrolled_relay is not None:
                self._enrolled_relay._finish_cutoff()
            if self._live():
                self._box.tick()

    def _desktop(self, sock, action, message, *, deadline):
        with self._lock:
            if (not self._live() or message.get("scope") != self._scope
                    or not self._paired(self._scope["device"])):
                return None
            with self._desktop_authority(sock, self._scope) as ref:
                if ref is not self._proof.handle or monotonic() >= deadline or not self._live():
                    return None
                result = self._box.desktop_exchange(ref, action, message)
                if result is not None:
                    self._seen = monotonic()
                return result

    def resolve(self, session):
        """Trusted phone adapter ONLY: take context from its authenticated session."""
        with self._lock:
            if (self._enrolled_relay is not None or type(session) is not SessionContext
                    or not self._live() or self._seen is None
                    or session.device_id != self._scope["device"]
                    or session.workspace_scope != self._scope["workspace"]
                    or not self._paired(session.device_id)):
                return None
            with self._proof.activity() as live:
                if live is not True:
                    self._retire()
                    return None
                if not self._live():
                    return None
                return self._scope["thread_id"], self._scope["generation"], self._phone_box, self._ref

    def _phone(self, action, ref, *values):
        with self._lock:
            if (self._enrolled_relay is not None or not self._live() or self._seen is None or ref is not self._ref
                    or not self._paired(self._scope["device"])):
                return None
            with self._proof.activity() as live:
                if live is not True:
                    self._retire()
                    return None
                if not self._live():
                    return None
                return getattr(self._box, action)(ref, *values)

    def _release(self, conn, packet, *, phase, operation, deadline):
        """Final synchronous take followed by ONE non-blocking TLS write.

        No socket waits or retries under authority. A short write, TLS WANT or
        exception closes the connection; a truncated response is not a receipt.
        Already-queued TCP/TLS data cannot be retracted by a later revocation.
        """
        conn.setblocking(False)
        with self._lock:
            if (not self._live() or not self._paired(self._scope["device"])
                    or monotonic() >= deadline):
                return
            with self._route_authority(self._scope) as live:
                if live is not True:
                    self._retire()
                    return
                if not self._live() or monotonic() >= deadline:
                    return
                box = self._box
                with box._gate:
                    if not box._live() or (box._op is not None and not box._current()):
                        return
                    if operation is not None and (operation != box._op or phase != box._state):
                        return
                    if monotonic() < deadline:
                        conn.send(packet)  # Deliberately ignore partial count, never resend.

    def close(self):
        with self._lock:
            self._stop.set()
            self._retire()
            workers, self._workers = self._workers, {}
            phone = self._phone_server
            self._phone_server = self._pairing = None
        if phone is not None:
            phone.ready.clear()
            phone.refuse_and_disconnect()
        for server, worker in workers.items():
            if worker.is_alive():
                server.shutdown()
                worker.join()
        if phone is not None:
            phone.join_workers(2)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def open_loopback_coordinator(*, enabled=False, confirmed=False, desktop_pin=None,
                              enrollment_directory=None, server_name=None, port=0,
                              certfile=None, keyfile=None, client_ca_pem=None, enrolled_only=False):
    """Start the exact literal IPv4 loopback desktop listener; default is inert.

    TLS assets and the bound enrollment registry are provided, never minted
    here. server_name is the fixed SNI/Host in the desktop pin, not a bind
    address or DNS lookup. Only trusted operator code can activate this API.
    Enrolled-only reserves this listener for the independent enrolled pairing
    path, irreversibly disabling the stock phone and direct scope paths.
    For loopback QA use synthetic records and an isolated certificate store.
    """
    if enabled is not True or confirmed is not True:
        return None
    if (type(server_name) is not str or len(server_name) > 253
            or not _ORIGIN.fullmatch("https://" + server_name)
            or not re.search("[a-z]", server_name.rsplit(".", 1)[-1])
            or type(port) is not int or not 0 <= port <= 65535
            or type(enrolled_only) is not bool
            or type(client_ca_pem) is not str or not 1 <= len(client_ca_pem) <= 65536):
        raise ValueError("invalid loopback coordinator settings")
    try:
        tls = _tls(certfile, keyfile)
        tls.load_verify_locations(cadata=client_ca_pem)
        tls.verify_mode = ssl.CERT_REQUIRED
        tls.num_tickets = 0  # The enrolled pin is checked on a fresh mTLS handshake each request.
        verifier = open_desktop_verifier(enabled=True, directory=enrollment_directory,
                                         expected=desktop_pin, tls_context=tls)
        if verifier is None:
            return None
        service = LoopbackCoordinator(desktop_pin, verifier, enrolled_only=enrolled_only)
        service._desktop_server = _DesktopServer(port, tls, server_name, service)
        try:
            service._start(service._desktop_server)
        except BaseException:
            service._desktop_server.server_close()
            raise
        return service
    except (OSError, ValueError, TypeError):
        raise ValueError("private coordinator could not start") from None

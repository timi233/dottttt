"""Sealed loopback identity rehearsal; intentionally not an enrollment service.

Reuses local native-owner pairing, session, grant and browser proof primitives.
A disposable mTLS desk cert is pinned independently. Nothing here provisions
production identities, permits cloud access, mounts a product route or claims
end-to-end encryption. The broker can observe the one fabricated text turn.
"""
from contextlib import ExitStack, contextmanager
from hashlib import sha256
from hmac import compare_digest
import json
from pathlib import Path
import re
from secrets import token_bytes, token_urlsafe
import ssl
from threading import RLock, Thread
from uuid import uuid4

from assistant_store import AssistantStore, TURN_ID
from evidence.mobile.outbound_coordinator_fixture import FixtureScope, _as_text
from evidence.mobile.outbound_enrollment_presentation import EnrollmentPresentation, TITLE, VIEW
from evidence.mobile.outbound_tls_roundtrip_fixture import (
    Bridge, DESK_HEADER, FixtureHandler, PHONE, PHONE_HEADER, WORK, _WORK_PATHS, _Server, require_isolation,
)
from mobile_first_party_chat import REPLY_ROUTE, SEND_ROUTE
from mobile_first_party_send_bootstrap import BOOTSTRAP_ROUTE, BROWSER_CSRF_HEADER, FirstPartyBrowserSend
from mobile_model_live_consent import MobileModelAuthority, MobileModelLiveConsent
from mobile_owner_workspace import open_mobile_owner_workspace
from mobile_pairing_owner import OwnerComparison, PairedPhone
from mobile_readonly_protocol import (
    CLAIM_ROUTE, REDEEM_ROUTE, MobileWireReply, ReadOnlyMobileProtocol, TrustedMobileEndpoint, _DENIED,
    _fetch_fields, _fields, _pair_secret, _reply, _same_origin_fetch, _unique_object,
)
from mobile_sessions import _digest
from server import Workbench


PAGE = "/_enrollment-proof/"
_PENDING_COOKIE = "__Host-dot-outbound-pending"
_PENDING = re.compile(_PENDING_COOKIE + r"=([A-Za-z0-9_-]{43})")
_COOKIE_FLAGS = "; Path=/; Secure; HttpOnly; SameSite=Strict"
_GET_DOCUMENT = b"<!doctype html><meta charset=utf-8><title>Disposable enrollment proof</title><main>Test only</main>"
_LENGTH = re.compile(r"[1-9][0-9]{0,4}\Z")
_PHONE_ROUTES = frozenset({CLAIM_ROUTE, REDEEM_ROUTE, BOOTSTRAP_ROUTE, SEND_ROUTE, REPLY_ROUTE})
_LIMIT = 32 * 1024 + 1024


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()


class _ChatBoundary:
    """Feed the stock proof gate into an in-memory fixture, not into a model."""
    def __init__(self, source):
        self.endpoint, self._workspace, self._consent = source.endpoint, source._workspace, source._consent
        self._source = source
        from threading import Lock
        self._gate = Lock()

    def _process(self, target, thread, operation, prompt, retained):
        return self._source.phone_operation(target, thread, operation, prompt, retained)


class _Identity:
    def __init__(self, workspace, endpoint, thread, turn, fixture_owner, *, presentation=False, consecutive_store=None):
        self._workspace, self.endpoint = workspace, endpoint
        self.thread, self.turn = thread, turn
        self._owner, self._lock = fixture_owner, RLock()
        self._sessions = workspace._sessions
        self._time = self._sessions._read_clock()
        self._sessions._now = lambda: self._time
        self._consent = MobileModelLiveConsent(workspace._grants, endpoint=endpoint, binding_key=token_bytes(32),
                                               enabled=True)
        self._pair = ReadOnlyMobileProtocol(endpoint, workspace.transport)
        # Only the evidence _ChatBoundary is supplied here. Do not use this
        # bypass of the production opener in any product listener.
        self._browser = FirstPartyBrowserSend(_ChatBoundary(self), thread)
        self._pending = self._authority = self._relay = None
        self._used = False
        self._realtime_presence = presentation is True
        self._consecutive_store = consecutive_store
        self._advanced, self._last_read = False, None
        self._turn_proofs = {}

    def advance(self, owner, seconds):
        if owner is not self._owner or type(seconds) is not int or not 0 <= seconds <= 10_000:
            return False
        with self._lock:
            self._time += seconds
            return True

    def invite(self, owner, *, confirmed=False):
        if owner is not self._owner or confirmed is not True:
            return None
        with self._lock:
            invitation = self._workspace.pairing.new_invitation(confirmed=True)
            if invitation is not None:
                self._pending = None
            return invitation

    def comparison(self, owner):
        if owner is not self._owner:
            return None
        with self._lock:
            return self._workspace.pairing.snapshot().comparison

    def approve(self, owner, shown, code, *, confirmed=False):
        if owner is not self._owner or confirmed is not True or type(shown) is not OwnerComparison:
            return False
        with self._lock:
            if self._pending is None or self._pending[2] != shown.pair_id:
                return False
            return self._workspace.pairing.approve(shown, code)

    def phones(self, owner):
        if owner is not self._owner:
            return ()
        with self._lock:
            return self._workspace.pairing.snapshot().phones

    def share(self, owner, phone, thread, *, confirmed=False):
        if (owner is not self._owner or confirmed is not True or type(phone) is not PairedPhone
                or thread != self.thread):
            return False
        with self._lock:
            return self._workspace.replace_status_scope(phone.device_id,
                                                         thread_ids=frozenset({thread}), confirmed=True)

    def _retain(self, phone):
        consent = self._consent

        def check(db):
            now = consent._now(db)
            if now is None:
                return None
            device = consent._device(db, phone.device_id, self.thread, now)
            grant = consent._consent(db, phone.device_id, self.thread, now)
            if device is None or grant is None:
                return None
            generation = grant["generation"]
            binding = consent._hmac(b"storage-binding", phone.device_id, self.thread, device, generation)
            return MobileModelAuthority(consent._issuer, phone.device_id, self.thread, device["session_digest"],
                                        generation, grant["expires_at"], binding)

        with consent._checked_section(check) as retained:
            return retained

    def grant(self, owner, phone, thread, *, confirmed=False, operation=None):
        if (owner is not self._owner or confirmed is not True or type(phone) is not PairedPhone
                or thread != self.thread):
            return False
        with self._lock, self._workspace._lock:
            expected = self.turn if self._consecutive_store is not None else None
            if ((expected is not None and type(operation) is not str) or operation != expected
                    or self._authority is not None or not self._workspace._ready()):
                return False
            if self._consent.grant_send(phone.device_id, thread, confirmed=True) is None:
                return False
            authority = self._retain(phone)
            if authority is None:
                self._consent.revoke_send(phone.device_id, thread)
                return False
            self._authority = authority
            # This fixture never replays a used turn as a new generation.
            if not self._used:
                scope = FixtureScope(self._consent._workspace, phone.device_id, thread, self.turn)
                self._relay = Bridge(scope, realtime=self._realtime_presence)
            return True

    def allow_next(self, owner, phone, thread, previous, operation, *, confirmed=False):
        """Only an explicit native review can rotate the one replay slot, once."""
        store = self._consecutive_store
        if (store is None or owner is not self._owner or confirmed is not True or type(phone) is not PairedPhone
                or thread != self.thread or type(operation) is not str or not TURN_ID.fullmatch(operation)):
            return False
        with self._lock, self._live() as relay:
            if (self._advanced or relay is None or relay.scope.device != phone.device_id
                    or previous != self.turn or operation == previous or self._last_read is None):
                return False
            with store._tx():
                first = store._db.execute("""
                    SELECT reply.text FROM assistant_turn_operations op
                    JOIN assistant_mobile_turn_origins binding ON binding.operation_id=op.id
                    JOIN assistant_messages reply ON reply.id=op.assistant_message_id AND reply.thread_id=op.thread_id
                    WHERE op.id=? AND op.thread_id=? AND op.state='complete' AND op.attempts=1 AND reply.role='assistant'
                """, (previous, thread)).fetchone()
                already_used = store._db.execute("SELECT 1 FROM assistant_turn_operations WHERE id=?",
                                                 (operation,)).fetchone()
            if (first is None or already_used is not None or self._last_read[0] != previous
                    or not compare_digest(self._last_read[1], sha256(first["text"].encode()).digest())):
                return False
            new_scope = FixtureScope(relay.scope.workspace, phone.device_id, thread, operation)
            replacement = Bridge(new_scope)
            relay.revoke()
            self._turn_proofs.clear()
            self.turn, self._relay, self._advanced, self._last_read = operation, replacement, True, None
            return True

    def _drop(self):
        self._turn_proofs.clear()
        self._last_read = None
        if self._relay is not None:
            self._relay.revoke()
        self._relay = self._authority = None

    def revoke(self, owner, phone, thread, *, confirmed=False, unpair=False):
        if (owner is not self._owner or confirmed is not True or type(unpair) is not bool
                or type(phone) is not PairedPhone or thread != self.thread):
            return False
        with self._lock, self._workspace._lock:
            authority = self._authority
            if unpair:
                changed = self._workspace.pairing.revoke(phone, confirmed=True)
            else:
                changed = self._consent.revoke_send(phone.device_id, thread)
            if authority is not None and authority._device_id == phone.device_id:
                self._drop()
            return changed

    def pairing(self, target, headers, fields, body):
        # This proof additionally binds the claimant to a provisional browser
        # cookie. It is session-only, never a write credential, and the broker
        # keeps only its digest in memory. Approval still belongs to the native owner.
        with self._lock:
            if target == CLAIM_ROUTE:
                if "cookie" in fields:
                    return _DENIED
                result = self._pair.reply(received_on=self.endpoint, method="POST",
                                         raw_target=target, headers=headers, body=body)
                if result.status != 200:
                    return result
                claimed = json.loads(result.body)
                owner_pending = self._workspace.pairing.snapshot().comparison
                if owner_pending is None:
                    return _DENIED
                secret = token_urlsafe(32)
                self._pending = (_digest("claim", claimed["claim"]), _digest("outbound-pending-cookie", secret),
                                 owner_pending.pair_id, owner_pending.expires_at)
                return MobileWireReply(result.status, result.headers + (
                    ("Set-Cookie", _PENDING_COOKIE + "=" + secret + _COOKIE_FLAGS),), result.body)
            secret = _pair_secret(body, "claim")
            cookie = _PENDING.fullmatch(fields.get("cookie", ""))
            pending = self._pending
            if (pending is None or self._time >= pending[3] or secret is None or cookie is None
                    or not compare_digest(pending[0], _digest("claim", secret))
                    or not compare_digest(pending[1], _digest("outbound-pending-cookie", cookie[1]))):
                return _DENIED
            # The native pairing primitive rejects Cookie on enrollment.
            # Only the exact provisional cookie already checked here is
            # removed from the canonical call; Host/Origin/body are unchanged.
            enrollment = tuple((k, v) for k, v in headers if k.lower() != "cookie")
            result = self._pair.reply(received_on=self.endpoint, method="POST",
                                      raw_target=target, headers=enrollment, body=body)
            if result.status != 200:
                return result
            self._pending = None
            return MobileWireReply(result.status, result.headers + (
                ("Set-Cookie", _PENDING_COOKIE + "=; Max-Age=0" + _COOKIE_FLAGS),), result.body)

    def browser(self, target, headers, body):
        # Serialize this trusted fixture's single chosen device with native
        # modifications; the stock proof also rechecks exact persistent grant.
        with self._lock:
            if self._consecutive_store is not None and target in (SEND_ROUTE, REPLY_ROUTE):
                fields = _fields(headers)
                active = self._turn_proofs.get(target)
                proof = None if fields is None else fields.get(BROWSER_CSRF_HEADER, "")
                if (active is None or active[0] != self.turn or type(proof) is not str
                        or re.fullmatch(r"[A-Za-z0-9_-]{66}", proof) is None or not compare_digest(active[1], proof)):
                    return _DENIED
                # Translate exactly this operation's temporary proof into
                # the stock browser gate's cookie/device/thread-bound proof.
                # Every other header, byte and native check is unchanged.
                headers = tuple((k, active[2] if k.lower() == BROWSER_CSRF_HEADER else v) for k, v in headers)
            result = self._browser.reply(received_on=self.endpoint, method="POST",
                                         raw_target=target, headers=headers, body=body)
            if self._consecutive_store is None or target != BOOTSTRAP_ROUTE or result.status != 200:
                return result
            with self._live() as relay:
                if relay is None:
                    return _DENIED
                doc = json.loads(result.body)
                for route, name in ((SEND_ROUTE, "send_csrf"), (REPLY_ROUTE, "reply_csrf")):
                    current = self._turn_proofs.get(route)
                    if current is None or current[0] != self.turn or not compare_digest(current[2], doc[name]):
                        current = self._turn_proofs[route] = (self.turn, token_urlsafe(49), doc[name])
                    doc[name] = current[1]
                return _reply(200, _json(doc))

    @contextmanager
    def _live(self, supplied=None):
        # Called with the fixture lock. Preserve state -> workspace -> DB ->
        # in-memory broker. Never keep it while returning network bytes.
        authority = self._authority
        if authority is None or (supplied is not None and (
                type(supplied) is not MobileModelAuthority or supplied._issuer is not authority._issuer
                or supplied._device_id != authority._device_id or supplied._thread_id != self.thread
                or supplied._generation != authority._generation
                or not compare_digest(supplied.origin_binding, authority.origin_binding))):
            yield None
            return
        with self._workspace._lock:
            if not self._workspace._ready():
                self._drop()
                yield None
                return
            with self._consent.revalidate(authority) as current:
                if current is None:
                    self._drop()
                yield self._relay if current is not None else None

    def phone_operation(self, route, thread, operation, prompt, authority):
        if thread != self.thread or _as_text(prompt) is None:
            return _DENIED
        with self._lock, self._live(authority) as relay:
            if relay is None or operation != relay.scope.turn:
                return _DENIED
            if route == SEND_ROUTE:
                code, view = relay.apply(PHONE + "send", {"text": prompt})
                if code == 200 and view["state"] in {"waiting", "unconfirmed", "processing", "reply"}:
                    self._used = True
                if code == 200:
                    return _reply(200, _json(view))
            elif route == REPLY_ROUTE:
                # A proof cannot read back a visible result using substituted
                # request text and the same selected operation number.
                if not compare_digest(relay.core._fingerprint or b"", sha256(prompt.encode()).digest()):
                    return _DENIED
                code, view = relay.apply(PHONE + "read", {})
                if code == 200:
                    if self._consecutive_store is not None:
                        self._last_read = (operation, sha256(view["text"].encode()).digest())
                    return _reply(200, _json(view))
        return _DENIED

    def desktop_operation(self, route, body, operation=None):
        with self._lock, self._live() as relay:
            expected = self.turn if self._consecutive_store is not None else None
            if relay is None or operation != expected:
                return _DENIED
            code, view = relay.apply(route, body)
            return _reply(200, _json(view)) if code == 200 else _DENIED

    def close(self):
        with self._lock:
            self._pending = None
            self._drop()
            self._workspace.stop()


class _IdentityHandler(FixtureHandler):
    def _write(self, replay):
        self.close_connection = True
        self.send_response_only(replay.status)
        for key, value in replay.headers:
            self.send_header(key, value)
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(replay.body)

    def do_GET(self):
        fields = self._headers()
        if (self.server.desktop is not None or fields is None
                or fields.get("content-length") not in (None, "0") or "content-type" in fields):
            return self._write(_DENIED)
        presentation = self.server.presentation
        if presentation is not None and self.path in presentation.assets:
            self._write(presentation.static(self.path))
        elif self.path == PAGE:
            self._send(200, _GET_DOCUMENT, "text/html; charset=utf-8")
        else:
            self._write(_DENIED)

    def do_POST(self):
        fields = self._headers()
        length = fields.get("content-length", "") if fields is not None else ""
        if (fields is None or not _LENGTH.fullmatch(length) or not 1 <= int(length) <= _LIMIT
                or fields.get("content-type") != "application/json"
                or PHONE_HEADER in fields or DESK_HEADER in fields):
            return self._write(_DENIED)
        try:
            presentation = self.server.presentation
            is_view = presentation is not None and self.path == VIEW
            if self.server.desktop is None:
                if ((self.path not in _PHONE_ROUTES and not is_view) or fields.get("origin") != self.server.origin
                        or not _same_origin_fetch(fields, _fetch_fields(fields), allowed_modes=("same-origin",))):
                    return self._write(_DENIED)
            else:
                cert = self.connection.getpeercert(binary_form=True)
                if (self.path not in _WORK_PATHS or not cert
                        or not compare_digest(sha256(cert).digest(), self.server.desktop)
                        or "cookie" in fields or "origin" in fields or _fetch_fields(fields)):
                    return self._write(_DENIED)

            body = self.rfile.read(int(length))
            if len(body) != int(length):
                return self._write(_DENIED)
            if self.server.desktop is None:
                headers = tuple(self.headers.raw_items())
                if is_view:
                    return self._write(presentation.view(self.server.identity, headers, body))
                if self.path in (CLAIM_ROUTE, REDEEM_ROUTE):
                    return self._write(self.server.identity.pairing(self.path, headers, fields, body))
                return self._write(self.server.identity.browser(self.path, headers, body))
            if self.server.identity._consecutive_store is not None:
                doc = json.loads(body.decode(), object_pairs_hook=_unique_object)
                fields = {"operation_id", "text"} if self.path == WORK + "finish" else {"operation_id"}
                if (type(doc) is not dict or set(doc) != fields or type(doc["operation_id"]) is not str
                        or not TURN_ID.fullmatch(doc["operation_id"])
                        or ("text" in doc and doc["text"] is not None and _as_text(doc["text"]) is None)):
                    return self._write(_DENIED)
                operation = doc.pop("operation_id")
                return self._write(self.server.identity.desktop_operation(self.path, doc, operation))
            if self.path == WORK + "finish":
                doc = json.loads(body.decode(), object_pairs_hook=_unique_object)
                if (type(doc) is not dict or set(doc) != {"text"}
                        or (doc["text"] is not None and _as_text(doc["text"]) is None)):
                    return self._write(_DENIED)
            elif body == b"{}":
                doc = {}
            else:
                return self._write(_DENIED)
            return self._write(self.server.identity.desktop_operation(self.path, doc))
        except (UnicodeError, ValueError, RecursionError):
            return self._write(_DENIED)


class _IdentityListener(_Server):
    def __init__(self, certificate, key, *, client_ca=None, desktop_pin=None):
        super().__init__(certificate, key, None)
        try:
            self.RequestHandlerClass = _IdentityHandler
            self.desktop = desktop_pin
            self.presentation = None
            if desktop_pin is not None:
                if type(desktop_pin) is not bytes or len(desktop_pin) != 32:
                    raise ValueError("a fixed test client certificate is required")
                self.tls.load_verify_locations(cafile=str(client_ca))
                self.tls.verify_mode = ssl.CERT_REQUIRED
            elif client_ca is not None:
                raise ValueError("the phone port does not accept desktop attestations")
        except BaseException:
            self.server_close()
            raise


def _listen(stack, listener, identity):
    listener.identity = identity
    runner = Thread(target=listener.serve_forever, kwargs={"poll_interval": .025}, daemon=True)
    runner.start()

    def stop():
        listener.shutdown()
        runner.join(3)

    stack.callback(stop)


@contextmanager
def isolated_enrollment(*, enabled=False, room=None, certificate=None, key=None, client_ca=None,
                        desktop_certificate=None, presentation=False, consecutive=False):
    if enabled is not True:
        yield None
        return
    require_isolation()
    if consecutive is True and presentation is True:
        raise ValueError("the evidence UI intentionally handles only a single turn")
    if not room.is_dir() or any(room.iterdir()):
        raise ValueError("a new disposable fixture directory is required")
    leaf = ssl.PEM_cert_to_DER_cert(Path(desktop_certificate).read_text(encoding="ascii"))
    pin = sha256(leaf).digest()
    with ExitStack() as stack:
        path = room / "fixture.sqlite"
        store = AssistantStore(path)
        stack.callback(store.close)
        workbench = Workbench(path)
        stack.callback(workbench.close)
        selected = store.new_thread(TITLE if presentation is True else "only the selected synthetic thread")
        other = store.new_thread("separate synthetic thread")["id"]
        owner, ready = object(), True
        workspace = open_mobile_owner_workspace(enabled=True, assistant=store, workbench=workbench,
                                                private_transport_ready=lambda: ready)
        if workspace is None:
            raise RuntimeError("fixture workspace did not open")
        stack.callback(workspace.stop)
        phone = _IdentityListener(certificate, key)
        stack.callback(phone.server_close)
        desktop = _IdentityListener(certificate, key, client_ca=client_ca, desktop_pin=pin)
        stack.callback(desktop.server_close)
        if presentation is True:
            phone.presentation = EnrollmentPresentation(selected)
        identity = _Identity(workspace, TrustedMobileEndpoint(phone.origin), selected["id"], str(uuid4()), owner,
                             presentation=presentation, consecutive_store=store if consecutive is True else None)
        stack.callback(identity.close)
        _listen(stack, phone, identity)
        _listen(stack, desktop, identity)
        try:
            yield identity, owner, phone, desktop, store, workbench, other
        finally:
            ready = False

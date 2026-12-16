"""Opt-in browser leg for a separately verified loopback coordinator.

No listener or desktop enrollment here. Reuse owner-confirmed pairing with a
*separate* coordinator session store and a cookie not valid on the direct
desktop service. The caller owns one stable, freshly reviewed scope, liveness,
and retirement of the mailbox. It must not derive scope from an HTTP field.
Use a dedicated origin, controlled assets, and the bounded HTTPS host.
"""
from base64 import urlsafe_b64decode
from dataclasses import replace
from hmac import compare_digest, digest
import json
from os import getpid
import re
from secrets import token_bytes
from time import time

from assistant_store import TURN_ID
from mobile_first_party_chat import MAX_BODY_BYTES, REPLY_ROUTE, SEND_ROUTE
from mobile_first_party_send_bootstrap import (
    BOOTSTRAP_HEADER, BOOTSTRAP_ROUTE, BROWSER_CSRF_HEADER, _b64, _body_selection,
)
from mobile_owner_workspace import ReadOnlyMobileTransport, ReadOnlyPairingCookie
from mobile_pairing_owner import PairedPhone
from mobile_readonly_protocol import (
    CLAIM_ROUTE, CLEAR_INVALID_HEADER, CLEAR_INVALID_ROUTE, COOKIE_NAME, REDEEM_ROUTE,
    ReadOnlyMobileProtocol, TrustedMobileEndpoint, _DENIED, _fetch_fields, _fields,
    _reply, _same_origin_fetch, _unique_object,
)
from mobile_sessions import MobileSessionStore, SessionSecrets, _digest


ACK_ROUTE = "/api/mobile/chat/ack"
COOKIE = "__Host-dot-mobile-coordinator"
_COOKIE = re.compile(COOKIE + r"=([A-Za-z0-9_-]{43})")
_EPOCH = re.compile(r"[a-f0-9]{32}")
_PROOF = re.compile(r"[A-Za-z0-9_-]{66}")
_ACTIONS = frozenset({SEND_ROUTE, REPLY_ROUTE, ACK_ROUTE})
_PAIR = frozenset({CLAIM_ROUTE, REDEEM_ROUTE, CLEAR_INVALID_ROUTE})
_SCOPE_STATES = frozenset({"waiting", "unconfirmed", "expired", "unknown", "acknowledged",
                           "pending_review", "declined"})
_SEND_STATES = _SCOPE_STATES | {"reply", "busy", "full"}
_TTL = 50


def _read_selection(body, thread):
    if len(body) > 128:
        return None
    doc = json.loads(body.decode("ascii"), object_pairs_hook=_unique_object)
    if type(doc) is dict and doc.keys() == {"thread_id", "operation_id"} and doc["thread_id"] == thread:
        op = doc["operation_id"]
        if type(op) is str and TURN_ID.fullmatch(op):
            return op
    return None


def _success(**payload):
    return _reply(200, json.dumps(payload, ensure_ascii=True, separators=(",", ":")).encode("ascii"))


def _envelope(fields, endpoint, body, permitted):
    return (fields is not None and fields.get("host") == endpoint.authority
            and fields.get("origin") == endpoint.origin
            and fields.get("content-type") == "application/json"
            and fields.get("content-length") == str(len(body))
            and _same_origin_fetch(fields, _fetch_fields(fields), allowed_modes=("same-origin",))
            and {name for name in fields if name.startswith("x-dot-")} == permitted)


class _Pairing:
    def __init__(self, endpoint, sessions):
        self.endpoint = endpoint
        self._sessions = sessions

        def claim(secret, *, origin_acceptable):
            return sessions.claim_invite(secret) if origin_acceptable is True else None

        def redeem(secret, *, origin_acceptable):
            value = sessions.redeem_claim(secret) if origin_acceptable is True else None
            if type(value) is SessionSecrets:
                return ReadOnlyPairingCookie(value.session_secret, value.absolute_expires_at)
            return None

        def clear(*, session_secret, origin_acceptable):
            return origin_acceptable is True and sessions.consume_invalid_browser_cookie_reset(session_secret)

        self._protocol = ReadOnlyMobileProtocol(
            endpoint, ReadOnlyMobileTransport(claim, redeem, lambda *_a, **_kw: None),
            reset_invalid_browser_cookie=clear,
        )
        self._pid = getpid()

    def device_live(self, device_id):
        """Trusted desktop handoff check; never an HTTP status endpoint."""
        if getpid() != self._pid or type(device_id) is not str or not _EPOCH.fullmatch(device_id):
            return False
        try:
            return self._sessions.device_snapshot_is_live(device_id)
        except Exception:
            return False

    def revoke(self, phone, *, confirmed=False, retire=None):
        """Native owner only: first synchronously fence the exact grant.

        retire(device_id) is a trusted callback. True confirms no live
        delivery/publication scope for that device remains. If retirement
        cannot be verified, do not report a revoked device.
        """
        if (confirmed is not True or type(phone) is not PairedPhone or not callable(retire)
                or not self.device_live(phone.device_id)):
            return False
        try:
            return retire(phone.device_id) is True and self._sessions.revoke(phone.device_id)
        except Exception:
            return False

    def reply(self, *, received_on, method, raw_target, headers, body=b""):
        if (getpid() != self._pid or received_on is not self.endpoint or method != "POST"
                or type(raw_target) is not str or raw_target not in _PAIR
                or type(body) is not bytes or not 1 <= len(body) <= 128):
            return _DENIED
        fields = _fields(headers)
        permitted = {CLEAR_INVALID_HEADER} if raw_target == CLEAR_INVALID_ROUTE else set()
        if not _envelope(fields, self.endpoint, body, permitted):
            return _DENIED
        if raw_target == CLEAR_INVALID_ROUTE:
            cookie = _COOKIE.fullmatch(fields.get("cookie", ""))
            if cookie is None:
                return _DENIED
            # Reuse the stale-cookie decision, not the direct desktop cookie.
            headers = tuple((name, COOKIE_NAME + "=" + cookie[1] if name.lower() == "cookie" else value)
                            for name, value in headers)
        result = self._protocol.reply(received_on=received_on, method=method, raw_target=raw_target,
                                      headers=headers, body=body)
        return replace(result, headers=tuple((name, COOKIE + value[len(COOKIE_NAME):]
                                               if name == "Set-Cookie" and value.startswith(COOKIE_NAME + "=")
                                               else value) for name, value in result.headers))


def _same_scope(current, captured):
    return (current is not None and current[:2] == captured[:2]
            and current[2] is captured[2] and current[3] is captured[3])


class _Chat:
    def __init__(self, endpoint, sessions, resolve):
        self.endpoint = endpoint
        self._sessions, self._resolve, self._secret, self._pid = sessions, resolve, token_bytes(32), getpid()

    def _scope(self, cookie):
        session = self._sessions.authorize_read(cookie)
        scope = self._resolve(session) if session is not None else None
        if (type(scope) is tuple and len(scope) == 4 and all(type(x) is str and _EPOCH.fullmatch(x)
                for x in scope[:2]) and all(callable(getattr(scope[2], key, None)) for key in ("submit", "status", "read", "acknowledge", "revoke"))
                and type(scope[3]) is object):
            return scope
        return None

    def _issue(self, cookie, thread, generation, route, issued, expires):
        prefix = b"\x01" + issued.to_bytes(8, "big") + expires.to_bytes(8, "big")
        context = b"\0".join((b"dot/coordinator/browser/v1", self.endpoint.origin.encode("ascii"),
                                _digest("session", cookie), thread.encode("ascii"), generation.encode("ascii"),
                                route.encode("ascii"), prefix))
        return _b64(prefix + digest(self._secret, context, "sha256"))

    def _verify(self, proof, cookie, thread, generation, route, now):
        if not _PROOF.fullmatch(proof):
            return False
        prefix = urlsafe_b64decode(proof + "==")[:17]
        issued, expires = int.from_bytes(prefix[1:9], "big"), int.from_bytes(prefix[9:], "big")
        return (issued <= now < expires == issued + _TTL
                and compare_digest(proof, self._issue(cookie, thread, generation, route, issued, expires)))

    def reply(self, *, received_on, method, raw_target, headers, body=b""):
        if (getpid() != self._pid or received_on is not self.endpoint or method != "POST"
                or type(raw_target) is not str or raw_target != BOOTSTRAP_ROUTE and raw_target not in _ACTIONS
                or type(body) is not bytes or not 1 <= len(body) <= MAX_BODY_BYTES):
            return _DENIED
        boot = raw_target == BOOTSTRAP_ROUTE
        fields = _fields(headers)
        if not _envelope(fields, self.endpoint, body, {BOOTSTRAP_HEADER if boot else BROWSER_CSRF_HEADER}):
            return _DENIED
        cookie = _COOKIE.fullmatch(fields.get("cookie", ""))
        if cookie is None or boot and (body != b"{}" or fields.get(BOOTSTRAP_HEADER) != "v1"):
            return _DENIED
        cookie = cookie[1]
        try:
            scope = self._scope(cookie)
            if scope is None:
                return _DENIED
            thread, generation, box, phone = scope
            now = int(time())
            if boot:
                issue = lambda route: self._issue(cookie, thread, generation, route, now, now + _TTL)
                payload = dict(thread_id=thread, generation=generation, expires_at=now + _TTL,
                               send_csrf=issue(SEND_ROUTE), reply_csrf=issue(REPLY_ROUTE), ack_csrf=issue(ACK_ROUTE))
                recover = getattr(box, "recoverable_reply", None)
                hint = recover(phone) if callable(recover) else None
                if (type(hint) is tuple and len(hint) == 2 and type(hint[0]) is str
                        and TURN_ID.fullmatch(hint[0]) and type(hint[1]) is bool):
                    # This is an identifier, never another credential. The
                    # live grant must still match after taking the snapshot.
                    if recover(phone) != hint or not _same_scope(self._scope(cookie), scope):
                        return _DENIED
                    payload["recoverable_reply"] = {"operation_id": hint[0], "can_continue": hint[1]}
                return _success(**payload)
            if not self._verify(fields.get(BROWSER_CSRF_HEADER, ""), cookie, thread,
                                generation, raw_target, now):
                return _DENIED
            if raw_target == SEND_ROUTE:
                selection = _body_selection(body, thread)
                if selection is None:
                    return _DENIED
                state = box.submit(phone, *selection)
                result = _success(state=state) if state in _SEND_STATES else _DENIED
            else:
                operation = _read_selection(body, thread)
                if operation is None:
                    return _DENIED
                state = box.status(phone, operation)
                if raw_target == ACK_ROUTE:
                    result = _success(state="acknowledged") if (
                        state == "acknowledged" or box.acknowledge(phone, operation)) else _DENIED
                elif state == "reply":
                    text = box.read(phone, operation)
                    result = _success(text=text) if type(text) is str else _DENIED
                else:
                    result = _success(state=state) if state in _SCOPE_STATES else _DENIED
            # Lost phone session / desktop lease / selected grant cannot
            # publish an old success even if an earlier operation was valid.
            # The shared mailbox also fences admission under its in-process
            # lock. The host owns final write/drain on service shutdown.
            if result is _DENIED:
                return result
            try:
                current = self._scope(cookie)
            except Exception:
                current = None
            if not _same_scope(current, scope):
                # Retire the captured old generation, never a replacement.
                # A low-level session revoke may race the mailbox mutation.
                # Do not leave that operation queued after a denied POST.
                box.revoke()
                return _DENIED
            return result
        except Exception:
            return _DENIED


def open_coordinator_phone_adapter(*, enabled=False, endpoint=None, sessions=None, resolve=None):
    """Return separate pair/chat adapters. Inert unless explicitly composed.

    resolve(SessionContext) must return (thread, generation, mailbox,
    opaque_phone_ref) only for the exact independently approved, online,
    desktop lease and exact current phone session. The adapter never creates
    a new route or mailbox from browser input. The trusted lifecycle owner
    retires the mailbox and revokes/destroys the separate session store on stop.
    A mailbox façade must provide revoke() for its exact old grant only.
    """
    if (enabled is not True or type(endpoint) is not TrustedMobileEndpoint
            or type(sessions) is not MobileSessionStore or not callable(resolve)):
        return None
    return _Pairing(endpoint, sessions), _Chat(endpoint, sessions, resolve)

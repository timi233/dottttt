"""Opt-in browser ingress for one explicitly selected first-party conversation.

Compose this in a trusted private HTTPS listener, not on the desktop's ordinary
HTTP service. Bootstrap uses the protected pairing cookie, a non-simple marker,
exact same-origin/browser checks, and an independently enabled live owner SEND
grant. It releases only browser-specific short-lived CSRF synchronizers, not
the original session/CSRF/consent secrets or the model's storage binding.
Do not cache, log, persist in the browser, or hand these tokens to another
origin. A listener must serve a vetted same-origin app with no untrusted script,
enforce TLS, byte/rate limits, and forward the raw envelope and its own
identity. This module opens no sockets and does not mount any route by default.
"""
from base64 import urlsafe_b64decode, urlsafe_b64encode
from binascii import Error as EncodingError
from hmac import compare_digest, digest
import json
from os import getpid
import re
from secrets import token_bytes

from assistant_store import TURN_ID
from mobile_first_party_chat import (
    CSRF_HEADER, MAX_BODY_BYTES, REPLY_ROUTE, SEND_ROUTE, FirstPartyMobileChat, _COOKIE, _THREAD,
)
from mobile_model_context import MAX_CONTEXT_BYTES, MAX_TEXT_CHARS
from mobile_model_live_consent import MobileModelAuthority
from mobile_readonly_protocol import (
    BROWSER_READ_HEADER, _DENIED, _fields, _fetch_fields, _reply, _same_origin_fetch, _unique_object,
)
from mobile_sessions import IDLE_SESSION_TTL_S, _digest


BOOTSTRAP_ROUTE = "/api/mobile/chat/bootstrap"
BOOTSTRAP_HEADER = "x-dot-mobile-chat-bootstrap"
BOOTSTRAP_VALUE = "v1"
BROWSER_CSRF_HEADER = "x-dot-mobile-chat-csrf"
BROWSER_CSRF_TTL_S = 60
_TOKEN = re.compile(r"[A-Za-z0-9_-]{66}")
_REQUEST_KEYS = frozenset({"thread_id", "operation_id", "prompt"})
_FOREIGN_CREDENTIAL_HEADERS = frozenset({
    BROWSER_READ_HEADER, CSRF_HEADER, "x-dot-mobile-status-bootstrap", "x-dot-mobile-status-proof",
})
_VERSION = b"\x01"
_DOMAIN = b"dottttt/browser-chat-csrf/v1\0"


def _b64(data):
    return urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _body_selection(body, thread):
    try:
        doc = json.loads(body.decode("utf-8"), object_pairs_hook=_unique_object)
        if type(doc) is not dict or set(doc) != _REQUEST_KEYS or any(type(v) is not str for v in doc.values()):
            return None
        operation, prompt = doc["operation_id"], doc["prompt"]
        if (doc["thread_id"] != thread or not TURN_ID.fullmatch(operation)
                or not prompt.strip() or "\x00" in prompt or len(prompt) > MAX_TEXT_CHARS
                or len(prompt.encode("utf-8")) > MAX_CONTEXT_BYTES):
            return None
        return operation, prompt
    except (UnicodeError, ValueError, RecursionError):
        return None


class FirstPartyBrowserSend:
    def __init__(self, chat, thread_id):
        self.endpoint = chat.endpoint
        self._chat = chat
        self._workspace = chat._workspace
        self._consent = chat._consent
        self._thread_id = thread_id
        self._secret = token_bytes(32)
        self._pid = getpid()

    def _mac(self, scope_key, action, prefix):
        # The scope key is derived by the exact live consent from its pinned
        # endpoint/workspace/device/session/CSRF digest/thread/generation. The
        # extra unstored listener secret fences adapter restart/rekey.
        private_key = digest(self._secret, _DOMAIN + scope_key, "sha256")
        return digest(private_key, _DOMAIN + action.encode("ascii") + b"\0" + prefix, "sha256")

    def _issue(self, scope_key, action, now, until):
        prefix = _VERSION + now.to_bytes(8, "big") + until.to_bytes(8, "big")
        return _b64(prefix + self._mac(scope_key, action, prefix))

    def _verify(self, token, scope_key, action, now, limit):
        if not _TOKEN.fullmatch(token):
            return False
        try:
            decoded = urlsafe_b64decode(token + "==")
        except (EncodingError, ValueError):
            return False
        if len(decoded) != 49 or decoded[:1] != _VERSION or _b64(decoded) != token:
            return False
        issued = int.from_bytes(decoded[1:9], "big")
        until = int.from_bytes(decoded[9:17], "big")
        if not issued <= now < until <= min(limit, issued + BROWSER_CSRF_TTL_S):
            return False
        return compare_digest(self._mac(scope_key, action, decoded[:17]), decoded[17:])

    def _resolve(self, db, *, action, session_digest, browser_csrf):
        """Private local DB transaction; no application access or I/O."""
        consent = self._consent
        now = consent._now(db)
        if now is None:
            return None
        entry = db.execute("SELECT device_id FROM mobile_device WHERE session_digest=?",
                           (session_digest,)).fetchone()
        if entry is None:
            return None
        device_id, thread = entry["device_id"], self._thread_id
        device = consent._device(db, device_id, thread, now)
        grant = consent._consent(db, device_id, thread, now)
        if device is None or grant is None:
            return None
        generation = grant["generation"]
        limit = min(device["idle_expires_at"], device["absolute_expires_at"], grant["expires_at"])
        scope_key = consent._hmac(b"browser-chat-csrf-key", device_id, thread, device, generation)
        if action == BOOTSTRAP_ROUTE:
            until = min(now + BROWSER_CSRF_TTL_S, limit)
            return {"thread_id": thread, "expires_at": until,
                    "send_csrf": self._issue(scope_key, SEND_ROUTE, now, until),
                    "reply_csrf": self._issue(scope_key, REPLY_ROUTE, now, until)}
        if not self._verify(browser_csrf, scope_key, action, now, limit):
            return None
        if action == SEND_ROUTE:
            # Bootstrap and reply do not refresh the idle timer. The proven
            # interactive send alone is allowed to do so.
            db.execute("UPDATE mobile_device SET idle_expires_at=? WHERE device_id=?",
                       (min(device["absolute_expires_at"], now + IDLE_SESSION_TTL_S), device_id))
        # Same binding as the coordinator's ordinary private-ingress path.
        # The browser never supplies or receives it. _process rechecks the
        # original retained generation around admission, inference and reads.
        binding = consent._hmac(b"storage-binding", device_id, thread, device, generation)
        return MobileModelAuthority(consent._issuer, device_id, thread, session_digest,
                                    generation, grant["expires_at"], binding)

    def reply(self, *, received_on, method, raw_target, headers, body=b""):
        if (self._pid != getpid() or received_on is not self.endpoint or type(method) is not str
                or method != "POST" or type(raw_target) is not str
                or raw_target not in (BOOTSTRAP_ROUTE, SEND_ROUTE, REPLY_ROUTE)
                or type(body) is not bytes or not 1 <= len(body) <= MAX_BODY_BYTES):
            return _DENIED
        fields = _fields(headers)
        if (fields is None or fields.get("host") != self.endpoint.authority
                or fields.get("origin") != self.endpoint.origin
                or fields.get("content-type") != "application/json"
                or fields.get("content-length") != str(len(body))
                or _FOREIGN_CREDENTIAL_HEADERS.intersection(fields)
                or not _same_origin_fetch(fields, _fetch_fields(fields), allowed_modes=("same-origin",))):
            return _DENIED
        cookie = _COOKIE.fullmatch(fields.get("cookie", ""))
        if cookie is None:
            return _DENIED
        browser_csrf = fields.get(BROWSER_CSRF_HEADER, "")
        selection = None
        if raw_target == BOOTSTRAP_ROUTE:
            if body != b"{}" or BROWSER_CSRF_HEADER in fields or fields.get(BOOTSTRAP_HEADER) != BOOTSTRAP_VALUE:
                return _DENIED
        elif (BOOTSTRAP_HEADER in fields or not _TOKEN.fullmatch(browser_csrf)
              or not (selection := _body_selection(body, self._thread_id))):
            return _DENIED

        # Preserve the ingress/coordinator order: gate -> workspace -> mobile
        # DB. The lock exits before model dispatch; lifecycle/consent is checked
        # again whenever the coordinator reads or writes the conversation.
        chat = self._chat
        if not chat._gate.acquire(False):
            return _DENIED
        try:
            with self._workspace._lock:
                if not self._workspace._ready():
                    return _DENIED
                def check(db):
                    return self._resolve(db, action=raw_target, session_digest=_digest("session", cookie[1]),
                                         browser_csrf=browser_csrf)
                with self._consent._checked_section(check) as live:
                    retained = live
                if not self._workspace._ready():
                    return _DENIED
        except Exception:
            return _DENIED
        finally:
            chat._gate.release()
        if raw_target == BOOTSTRAP_ROUTE:
            if type(retained) is dict:
                return _reply(200, json.dumps(retained, separators=(",", ":")).encode("ascii"))
        elif type(retained) is MobileModelAuthority:
            try:
                return chat._process(raw_target, self._thread_id, *selection, retained)
            except Exception:
                return _DENIED
        return _DENIED


def open_first_party_browser_send(*, enabled=False, chat=None, thread_id=None):
    """Bind the owner's one selected conversation; do nothing unless opted in."""
    if enabled is not True or type(chat) is not FirstPartyMobileChat or type(thread_id) is not str:
        return None
    if not _THREAD.fullmatch(thread_id):
        return None
    workspace = chat._workspace
    with workspace._lock:
        if not workspace._ready():
            return None
        try:
            # Scope is confirmed once, outside the request. GET/document
            # presentation, discovery, and new conversation are other routes.
            verified = workspace._backend.dashboard(chat._consent._workspace,
                              frozenset({thread_id}), frozenset())
            if verified != {"threads": [{"id": thread_id}], "alerts": []} or not workspace._ready():
                return None
            return FirstPartyBrowserSend(chat, thread_id)
        except Exception:
            return None

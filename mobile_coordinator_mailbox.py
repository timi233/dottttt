"""One short-lived, in-memory, first-party mailbox; not a network service.

Only the trusted coordinator can open one, AFTER independently authenticating
both ends and approving an exact scope. Plain object() handles are internal
references, not wire credentials. Never choose a mailbox based on a claimed
scope alone. The host must revoke on lost authority, session or desktop, tick
idle mailboxes, and never recreate a retired grant from a request. The phone
can replace its connection within the same verified live session only.

The coordinator sees plaintext. No disk, background execution, phone auth,
model or automatic dispatch here. No retries after claim. Releasing data at
the local lock boundary cannot retract a returned copy or prove receipt; the
transport must check again at handoff. Desktop authorization and durable
operation deduplication remain independent of these short-lived slots.
"""
from hashlib import sha256
from threading import Lock
from time import monotonic

from assistant_store import TURN_ID
from mobile_model_call import MAX_REPLY_BYTES, MAX_REPLY_CHARS, _bounded_text
from mobile_model_context import MAX_CONTEXT_BYTES, MAX_TEXT_CHARS
from mobile_outbound_owner import _MAX_OPERATIONS, _SHARE_SECONDS
from mobile_outbound_turn import _ID, _THREAD, _MAX_LEASE_SECONDS


_TURN_SECONDS = 30
_SCOPE = {"deployment", "desktop", "device", "session", "workspace", "thread_id", "generation"}
_FIELDS = {"poll": {"scope"}, "ready": {"scope", "operation_id"},
           "publish": {"scope", "operation_id", "reply"}}


def _shape(value, fields):
    return (type(value) is dict and len(value) == len(fields)
            and all(type(k) is str and k in fields for k in value))


def _scope(value):
    return _shape(value, _SCOPE) and all(
        type(v) is str and (_THREAD if k in ("thread_id", "generation") else _ID).fullmatch(v)
        for k, v in value.items())


def _timestamp(value):
    return type(value) in (int, float) and 0 <= value < 2**53


def _operation(value):
    return type(value) is str and TURN_ID.fullmatch(value) is not None


def open_coordinator_mailbox(*, enabled=False, scope=None, desktop=None, phone=None,
                             expires=None, authorize=None, clock=monotonic):
    """Pin an approved route (including the desktop's fresh generation).

    expires is a local monotonic deadline. authorize(operation_id, prompt)
    must verify BOTH send and original-reply rights for this pinned grant and
    exact text. Like clock, it must be trusted, bounded, non-reentrant and
    in-memory only. Synchronize final revocation through box.revoke().
    """
    if (enabled is not True or not _scope(scope)
            or type(desktop) is not object or type(phone) is not object or phone is desktop
            or not callable(clock) or not callable(authorize) or not _timestamp(expires)):
        return None
    try:
        now = clock()
    except Exception:
        return None
    if not _timestamp(now) or not now < expires <= now + _SHARE_SECONDS:
        return None
    return _Mailbox(scope.copy(), desktop, phone, expires, authorize, clock, now)


class _Mailbox:
    def __init__(self, scope, desktop, phone, expires, authorize, clock, now):
        self._scope, self._desktop, self._phone = scope, desktop, phone
        self._expires, self._authorize, self._clock, self._now = expires, authorize, clock, now
        self._gate = Lock()
        # Never evict a spent ID within this grant. Retain no terminal text.
        self._spent = {}
        self._clear()

    def _clear(self):
        self._op = self._prompt = self._reply = self._state = None
        self._until = self._lease = 0
        self._ready = self._read = False

    def _retire(self):
        self._clear()
        self._spent.clear()
        self._scope = self._desktop = self._phone = self._authorize = self._clock = None

    def close(self):
        with self._gate:
            self._retire()

    revoke = close

    def _finish(self, state):
        self._spent[self._op] = (sha256(self._prompt.encode()).digest(), state)
        self._clear()

    def _live(self):
        if self._scope is None:
            return False
        try:
            now = self._clock()
        except Exception:
            now = None
        if not _timestamp(now) or not self._now <= now < self._expires:
            self._retire()
            return False
        self._now = now
        if self._op is not None and (now >= self._until or
                                     (self._state == "unconfirmed" and now >= self._lease)):
            self._finish("expired" if self._state == "waiting" else "unknown")
        return True

    def _authorized(self, op, prompt):
        try:
            allowed = self._authorize(op, prompt)
        except Exception:
            self._retire()
            return False
        # A probe may overlap expiry. Never extend the original turn.
        if not self._live():
            return False
        if allowed is not True:
            if op == self._op:
                self._retire()
            return False
        return True

    def _current(self):
        op = self._op
        return op is not None and self._authorized(op, self._prompt) and op == self._op

    def tick(self):
        with self._gate:
            if self._live():
                self._current()

    def reconnect(self, phone):
        """Trusted phone link rollover, not a new login, session or grant."""
        with self._gate:
            if not self._live() or phone is not self._phone:
                return None
            if self._op is not None and not self._current():
                return None
            self._read = False
            self._phone = object()
            return self._phone

    def submit(self, phone, operation_id, prompt):
        """One active turn. Waiting does NOT imply a desktop save."""
        with self._gate:
            if (not self._live() or phone is not self._phone or not _operation(operation_id)
                    or _bounded_text(prompt, MAX_TEXT_CHARS, MAX_CONTEXT_BYTES) is None):
                return None
            spent = self._spent.get(operation_id)
            if spent is not None:
                return spent[1] if spent[0] == sha256(prompt.encode()).digest() else None
            if self._op is not None:
                if not self._current():
                    return None
                if operation_id != self._op:
                    return "busy"
                return self._state if prompt == self._prompt else None
            if len(self._spent) >= _MAX_OPERATIONS:
                return "full"
            if not self._authorized(operation_id, prompt):
                return None
            self._op, self._prompt = operation_id, prompt
            self._until = min(self._now + _TURN_SECONDS, self._expires)
            self._state = "waiting"
            return self._state

    def status(self, phone, operation_id):
        with self._gate:
            if not self._live() or phone is not self._phone or not _operation(operation_id):
                return None
            if operation_id == self._op and self._current():
                return self._state
            spent = self._spent.get(operation_id)
            return spent[1] if spent is not None else None

    def recoverable_reply(self, phone):
        """Pointer to the sole live reply and whether a new draft may be offered.

        The second field is capacity, not permission for any new SEND.
        """
        with self._gate:
            if (self._live() and phone is self._phone and self._state == "reply"
                    and self._current()):
                return self._op, len(self._spent) + 1 < _MAX_OPERATIONS
            return None

    def read(self, phone, operation_id):
        with self._gate:
            if (self._live() and phone is self._phone and _operation(operation_id)
                    and self._op == operation_id and self._state == "reply" and self._current()):
                self._read = True
                return self._reply
            return None

    def acknowledge(self, phone, operation_id):
        with self._gate:
            if (self._live() and phone is self._phone and _operation(operation_id)
                    and self._op == operation_id and self._read and self._current()):
                self._finish("acknowledged")
                return True
            return False

    def desktop_exchange(self, desktop, action, message):
        """Decoded LoopbackDesktopHTTPS message, not an HTTP parser.

        Caller passes one of poll, ready or publish after wire authentication,
        body limits and strict JSON checks. None means deny, never success.
        """
        with self._gate:
            if (not self._live() or desktop is not self._desktop
                    or type(action) is not str or action not in _FIELDS
                    or not _shape(message, _FIELDS[action]) or not _scope(message["scope"])
                    or message["scope"] != self._scope):
                return None
            scope = self._scope.copy()
            if action == "poll":
                if self._op is not None and not self._current():
                    return None
                if self._state != "waiting":
                    return dict(scope=scope, state="idle")
                self._state = "unconfirmed"
                self._lease = min(self._now + _MAX_LEASE_SECONDS, self._until)
                return dict(scope=scope, state="delivery", operation_id=self._op,
                            prompt=self._prompt, send_allowed=True, original_reply_allowed=True)
            op = message["operation_id"]
            if (not _operation(op) or op != self._op or self._state != "unconfirmed"
                    or not self._current()):
                return None
            if action == "ready":
                self._ready = True
                return dict(scope=scope, operation_id=op, state="ready", original_reply_allowed=True)
            reply = message["reply"]
            if not self._ready or _bounded_text(reply, MAX_REPLY_CHARS, MAX_REPLY_BYTES) is None:
                return None
            self._state, self._reply = "reply", reply
            return dict(scope=scope, operation_id=op, state="accepted")

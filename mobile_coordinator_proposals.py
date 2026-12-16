"""Opt-in native review queue, separate from the coordinator's desktop mailbox.

Only an already paired browser with a currently active, independently approved
scope can leave one exact bounded draft. This is untrusted input, not a grant.
Owner code must take a review, present it using the native console, and admit
its exact independent grant. No socket, listener, generic execution, disk or
model. New generations require new objects. Never print or persist drafts.
"""
from threading import Lock, Timer
from time import monotonic

from mobile_coordinator_mailbox import _operation, _scope, _timestamp
from mobile_model_call import _bounded_text
from mobile_model_context import MAX_CONTEXT_BYTES, MAX_TEXT_CHARS
from mobile_native_operation_authority import NativeOperationGrant, _Operator
from mobile_sessions import SessionContext


PENDING_REVIEW = "pending_review"
DECLINED = "declined"
_REVIEW_SECONDS = 45


class _Phone:
    """Phone adapter gets only these data-plane methods; no approval methods."""

    def __init__(self, gate):
        self._gate = gate

    def submit(self, ref, operation, prompt):
        return self._gate._submit(ref, operation, prompt)

    def status(self, ref, operation):
        return self._gate._status(ref, operation)

    def recoverable_reply(self, ref):
        return self._gate._recoverable_reply(ref)

    def read(self, ref, operation):
        return self._gate._forward(ref, operation, "read")

    def acknowledge(self, ref, operation):
        return self._gate._forward(ref, operation, "acknowledge") is True

    def revoke(self):
        self._gate.revoke()


class _Quarantine:
    def __init__(self, resolve, operator, clock):
        self._resolve, self._operator, self._clock = resolve, operator, clock
        self._gate = Lock()
        self._phone_ref, self._facade = object(), _Phone(self)
        self._scope = self._session = self._bound = None
        self._draft = self._review = self._grant = self._op = self._timer = None
        self._inherited_check = self._inherited_key = None
        self._last = 0
        self._state = "empty"

    def _require_inherited(self, check):
        """Private native bind before any live scope or phone proposal.

        An independently protected lane cannot fall back to direct admission.
        check must be a bounded read of local authority memory, never IPC.
        """
        if not callable(check):
            return None
        with self._gate:
            if self._scope is not None or self._inherited_key is not None or self._state != "empty":
                return None
            self._inherited_check, self._inherited_key = check, object()
            return self._inherited_key

    def _inherited_live(self):
        if self._inherited_check is None:
            return True
        try:
            return self._inherited_check() is True
        except Exception:
            return False

    def derive_authorize(self, scope):
        """Trusted stage builder; pin the exact seven labels, activate no rights."""
        if not _scope(scope):
            return None
        with self._gate:
            if self._scope is not None or self._state != "empty":
                return None
            self._scope = scope.copy()
            return self._authorize

    def _now(self):
        try:
            now = self._clock()
        except Exception:
            now = None
        if not _timestamp(now) or not self._last <= now < 2**52:
            self._finish("expired")
            return None
        self._last = now
        if self._draft is not None and now >= self._draft[2] and self._state == PENDING_REVIEW:
            self._finish("expired")
        return now

    def _cancel_timer(self):
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def _expire_idle(self):
        # One daemon timer, purely local memory; no polling or background I/O.
        with self._gate:
            self._timer = None
            self._now()

    def _finish(self, state):
        self._cancel_timer()
        # Keep only opaque operation ID and terminal state; no text/fingerprint.
        self._draft = self._review = self._grant = None
        self._state = state
        self._operator.revoke()

    def _binding(self, session):
        # Never call service/phone code while holding this lock: desktop may
        # hold the service lock while invoking our pure authorize callback.
        with self._gate:
            if (self._scope is None or self._state in ("revoking", "revoked") or type(session) is not SessionContext
                    or session.device_id != self._scope["device"]
                    or session.workspace_scope != self._scope["workspace"]):
                return None
            thread, generation = self._scope["thread_id"], self._scope["generation"]
        try:
            target = self._resolve(session)
        except Exception:
            target = None
        if (type(target) is not tuple or len(target) != 4 or target[:2] != (thread, generation)
                or type(target[3]) is not object):
            target = None
        with self._gate:
            if self._state in ("revoking", "revoked"):
                return None
            if target is None or (self._bound is not None and not all(
                    a is b for a, b in zip(self._bound[2:], target[2:]))):
                # Initial inactive share/desktop heartbeat is not authority.
                # If a previously issued binding disappears, retire it.
                if self._bound is not None:
                    self._finish("revoked")
                    self._bound = self._session = None
                return None
            self._bound, self._session = target, session
            self._now()
            return target

    def resolve(self, session):
        """Pass only SessionContext from the existing protected phone adapter."""
        target = self._binding(session)
        return (*target[:2], self._facade, self._phone_ref) if target is not None else None

    def _refresh(self):
        with self._gate:
            session = self._session
        return self._binding(session)

    def _submit(self, ref, operation, prompt):
        if (ref is not self._phone_ref or not _operation(operation)
                or _bounded_text(prompt, MAX_TEXT_CHARS, MAX_CONTEXT_BYTES) is None):
            return None
        target = self._refresh()
        if target is None:
            return None
        with self._gate:
            now = self._now()
            if now is None or self._bound is None:
                return None
            if self._state == "empty":
                self._draft = (operation, prompt, now + _REVIEW_SECONDS)
                self._op, self._state = operation, PENDING_REVIEW
                self._timer = Timer(_REVIEW_SECONDS, self._expire_idle)
                self._timer.daemon = True
                try:
                    self._timer.start()
                except RuntimeError:
                    self._finish("expired")
                    return None
                return PENDING_REVIEW
            if self._state in (PENDING_REVIEW, "admitting"):
                if operation != self._op:
                    return "busy"
                return (PENDING_REVIEW if now < self._draft[2] and prompt == self._draft[1]
                        else None)
            if (self._state != "admitted" or self._op != operation or not self._inherited_live()
                    or not self._grant.authorize(operation, prompt)):
                return None
        # A lost SEND response can be recovered for the exact admitted text.
        # Only inspect the existing turn; never call the mailbox submit again.
        return target[2].status(target[3], operation)

    def _status(self, ref, operation):
        target = self._refresh() if ref is self._phone_ref else None
        if target is None or not _operation(operation):
            return None
        with self._gate:
            self._now()
            if operation != self._op:
                return None
            state = self._state
            if state in (PENDING_REVIEW, DECLINED, "expired"):
                return state
            if state != "admitted" or not self._inherited_live():
                return None
        return target[2].status(target[3], operation)

    def _recoverable_reply(self, ref):
        target = self._refresh() if ref is self._phone_ref else None
        if target is None:
            return None
        with self._gate:
            if self._now() is None or self._state != "admitted":
                return None
            exact = self._op
        hint = getattr(target[2], "recoverable_reply", None)
        found = hint(target[3]) if callable(hint) else None
        return (exact, False) if type(found) is tuple and len(found) == 2 and found[0] == exact else None

    def _forward(self, ref, operation, method):
        target = self._refresh() if ref is self._phone_ref else None
        if target is None or not _operation(operation):
            return None
        with self._gate:
            if operation != self._op or self._state != "admitted" or not self._inherited_live():
                return None
        return getattr(target[2], method)(target[3], operation)

    def take_review(self):
        """Native operator only. Returns the existing authority's exact review."""
        if self._refresh() is None:
            return None
        with self._gate:
            self._now()
            if self._state != PENDING_REVIEW:
                return None
            if self._review is None:
                operation, prompt, _ = self._draft
                self._review = self._operator.propose(scope=self._scope, operation_id=operation,
                                                      prompt=prompt)
                if self._review is None:
                    self._finish(DECLINED)
            return self._review

    def _review_deadline(self, review):
        """Exact pending lifetime, so child authority cannot outlive this draft."""
        if self._refresh() is None:
            return None
        with self._gate:
            self._now()
            if review is not None and review is self._review and self._state == PENDING_REVIEW:
                return self._draft[2]
            return None

    def decline(self, review, *, confirmed=False):
        with self._gate:
            self._now()
            if (confirmed is not True or review is None or review is not self._review
                    or self._state != PENDING_REVIEW):
                return False
            self._finish(DECLINED)
            return True

    def admit(self, review, grant, *, _inherited_key=None):
        """Native-only, after independent human approval; True means queued only."""
        target = self._refresh()
        if target is None:
            return False
        with self._gate:
            self._now()
            if (self._bound is None or self._state != PENDING_REVIEW or review is None
                    or review is not self._review or type(grant) is not NativeOperationGrant
                    or grant._authority is not self._operator or _inherited_key is not self._inherited_key
                    or not self._inherited_live()):
                return False
            operation, prompt, until = self._draft
            if (not grant.matches_scope(self._scope) or not grant.authorize(operation, prompt)):
                return False
            self._grant, self._state = grant, "admitting"
        # The underlying service independently checks liveness/identity and the
        # exact native gate. No locks held while calling the service.
        try:
            accepted = target[2].submit(target[3], operation, prompt) == "waiting"
        except Exception:
            accepted = False
        stale = False
        with self._gate:
            now = self._now()
            if (accepted and self._state == "admitting" and now is not None and now < until
                    and self._inherited_live()):
                self._cancel_timer()
                self._state, self._draft, self._review = "admitted", None, None
                return True
            if self._state == "admitting":
                self._finish("expired")
            stale = accepted
        if stale:
            # An admitted message with a lost native receipt must not be retried.
            # A previous authorized/started handoff cannot be retracted.
            target[2].revoke()
        return False

    def _authorize(self, operation, prompt):
        with self._gate:
            now = self._now()
            return (now is not None and self._state in ("admitting", "admitted")
                    and self._grant is not None and self._inherited_live()
                    and (self._draft is None or now < self._draft[2])
                    and self._grant.authorize(operation, prompt))

    def verify_delivery(self, route, operation, prompt):
        """Desktop verifier from local owner code, independent of relay flags."""
        with self._gate:
            now = self._now()
            return (now is not None and self._state in ("admitting", "admitted")
                    and self._grant is not None and self._inherited_live()
                    and (self._draft is None or now < self._draft[2])
                    and self._grant.verify_delivery(route, operation, prompt))

    def tick(self):
        """Optional private maintenance; unattended TTL also clears on its own."""
        self._refresh()
        with self._gate:
            self._now()

    def revoke(self):
        """Retire native and phone data, and drain an already admitted scope."""
        with self._gate:
            # Stop new grants immediately, then drain the service's fence
            # outside our lock before retiring the underlying native ledger.
            target = self._bound
            self._state = "revoking"
            self._cancel_timer()
            self._draft = self._review = self._grant = None
        try:
            if target is not None:
                target[2].revoke()
        finally:
            with self._gate:
                self._finish("revoked")
                self._scope = self._bound = self._session = None


def open_quarantined_operations(*, enabled=False, resolve=None, operator=None, clock=monotonic):
    """Explicit optional wiring via open_phone's trusted make_adapters."""
    if enabled is not True or not callable(resolve) or type(operator) is not _Operator or not callable(clock):
        return None
    return _Quarantine(resolve, operator, clock)

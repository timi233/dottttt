"""One offline native operation decision, independent of all wire claims.

Only a trusted operator supplies the scope, operation ID and full prompt for
a native review. Keep both review and grant local; neither one is a protocol
credential. A browser payload, relay flags and IDs are never approvals.
There is no identity bootstrap, persistence, network, model, UI or dispatch.

Grant callbacks can check the same immutable operation repeatedly; they are
not replay protection. Existing coordinator and desktop operation ledgers
still own dispatch, duplicate prevention and exact original-reply storage.
A point check cannot retract bytes already taken or be cached as a later
permission. Retire the existing route before revoking the local grant, or
hold its short activity fence over the bounded handoff when composing one.
"""
from contextlib import contextmanager
from dataclasses import dataclass
from threading import RLock
from time import monotonic
from types import MappingProxyType

from mobile_coordinator_mailbox import _operation, _scope, _timestamp
from mobile_desktop_operation_permit import NativeOperationProjection, _project
from mobile_model_call import _bounded_text
from mobile_model_context import MAX_CONTEXT_BYTES, MAX_TEXT_CHARS


_REVIEW_SECONDS = 60
_GRANT_SECONDS = 45


def _route_parts(route):
    # Late imports keep the operator seam independent of launch assembly.
    from mobile_outbound_client import _ApprovedRoute
    from mobile_outbound_https import _scope as route_scope
    from mobile_outbound_owner import DesktopOutboundPeer

    if type(route) is not _ApprovedRoute or type(route.peer) is not DesktopOutboundPeer:
        return None
    return route_scope(route), route.expires


@dataclass(frozen=True, eq=False, repr=False, slots=True)
class NativeOperationReview:
    scope: MappingProxyType
    operation_id: str
    prompt: str
    expires: float


@dataclass(frozen=True, eq=False, repr=False, slots=True)
class NativeOperationGrant:
    _authority: object
    expires: float

    def matches_scope(self, scope):
        """Exact seven labels. Does not authenticate the supplied scope."""
        return _scope(scope) and self._authority._check(self, scope=scope)

    def authorize(self, operation_id, prompt):
        """Mailbox callback ONLY within this grant's independently pinned scope."""
        return (type(operation_id) is str and type(prompt) is str
                and self._authority._check(self, operation_id=operation_id, prompt=prompt))

    def coordinator_authorizer(self, scope):
        """Select an authorize callback for the exact native mailbox scope."""
        return self.authorize if self.matches_scope(scope) else None

    def verify_delivery(self, route, operation_id, prompt):
        """Desktop hook. The transport must own the passed native route."""
        parts = _route_parts(route)
        return (parts is not None and type(operation_id) is str and type(prompt) is str
                and _timestamp(parts[1]) and self._authority._check(
                    self, scope=parts[0], route_expires=parts[1], operation_id=operation_id, prompt=prompt))

    def desktop_verifier(self, route):
        """Bind the hook by exact native route object, not just equal labels."""
        parts = _route_parts(route)
        if (parts is None or not _timestamp(parts[1])
                or not self._authority._check(self, scope=parts[0], route_expires=parts[1])):
            return None

        def verify(supplied_route, operation_id, prompt):
            return supplied_route is route and self.verify_delivery(route, operation_id, prompt)

        return verify

    def export_exact_operation(self, review, scope, *, origin, expires=None):
        """Project once for the trusted same-host native control, never a wire grant."""
        return self._authority._export(self, review, scope, origin, expires)

    def projection_current(self, projection):
        with self._authority._lock:
            now = self._authority._active(self)
            return (now is not None and type(projection) is NativeOperationProjection
                    and self._authority._exported is projection and now < projection.expires)

    @contextmanager
    def activity(self):
        """Short lock for local handoff only. Never wait, call a model or block on I/O.

        Take this lock *inside* an existing route/transport fence and release it
        before calling any lifecycle endpoint. revoke() has no callbacks.
        """
        with self._authority._lock:
            yield self._authority._active(self) is not None


class _Operator:
    def __init__(self, clock):
        self._clock = clock
        self._lock = RLock()
        self._last = 0
        self._closed = False
        self._review = self._grant = None
        self._exported = None

    def _retire(self):
        self._closed = True
        self._review = self._grant = self._exported = None

    def _now(self):
        try:
            now = self._clock()
        except Exception:
            now = None
        if not _timestamp(now) or now < self._last or now > 2**52:
            self._retire()
            return None
        self._last = now
        return now

    def propose(self, *, scope=None, operation_id=None, prompt=None):
        """Native operator only. No grant until the exact review is confirmed."""
        scope = scope.copy() if type(scope) is dict and len(scope) == 7 else None
        if (not _scope(scope) or not _operation(operation_id)
                or _bounded_text(prompt, MAX_TEXT_CHARS, MAX_CONTEXT_BYTES) is None):
            return None
        with self._lock:
            if self._closed or self._review is not None:
                return None
            now = self._now()
            if now is None:
                return None
            self._review = NativeOperationReview(
                MappingProxyType(scope), operation_id, prompt, now + _REVIEW_SECONDS)
            return self._review

    def _pending_now(self, review):
        if self._closed or self._grant is not None or self._review is None or review is not self._review:
            return None
        now = self._now()
        if now is None or now >= review.expires:
            self._retire()
            return None
        return now

    def pending(self, review):
        """Presentation hint for the exact current native review; never a grant."""
        with self._lock:
            return self._pending_now(review) is not None

    def confirm(self, review, *, confirmed=False, allow_send=False, allow_original_reply=False):
        """Both rights must be affirmatively and independently selected."""
        with self._lock:
            now = self._pending_now(review)
            if now is None:
                return None
            if confirmed is not True or allow_send is not True or allow_original_reply is not True:
                self._retire()
                return None
            self._grant = NativeOperationGrant(self, min(review.expires, now + _GRANT_SECONDS))
            return self._grant

    def _active(self, candidate):
        if self._closed or self._grant is None or candidate is not self._grant:
            return None
        now = self._now()
        if now is None or now >= candidate.expires:
            self._retire()
            return None
        return now

    def _check(self, candidate, *, scope=..., route_expires=..., operation_id=..., prompt=...):
        with self._lock:
            now = self._active(candidate)
            if now is None:
                return False
            review = self._review
            return ((scope is ... or (_scope(scope) and scope == review.scope))
                    and (route_expires is ... or (_timestamp(route_expires) and now < route_expires))
                    and (operation_id is ... and prompt is ...
                         or (type(operation_id) is str and operation_id == review.operation_id
                             and type(prompt) is str and prompt == review.prompt)))

    def _export(self, grant, review, scope, origin, expires):
        if not _scope(scope):
            return None
        frozen = scope.copy()
        with self._lock:
            now = self._active(grant)
            if (now is None or self._exported or review is not self._review or frozen != self._review.scope):
                return None
            deadline = grant.expires if expires is None else expires
            if not _timestamp(deadline) or not now < deadline <= grant.expires:
                return None
            result = _project(frozen, origin, review.operation_id, review.prompt, deadline)
            if type(result) is not NativeOperationProjection:
                return None
            self._exported = result
            return result

    def revoke(self):
        """Irreversibly retire this authority after any bounded activity drains."""
        with self._lock:
            self._retire()


def open_native_operation_authority(*, enabled=False, clock=monotonic):
    return _Operator(clock) if enabled is True and callable(clock) else None

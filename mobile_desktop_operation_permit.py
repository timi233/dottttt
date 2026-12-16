"""Local exact-operation projection and child cutoff; no transport or keys.

Only the separately authenticated, native owner control may project a decision
or install this permit. These types, scope digests and UUIDs are not bearer
credentials. Never construct a projection from the mTLS data plane, browser,
argv or environment. No plaintext belongs in a control frame.
"""
from contextlib import contextmanager
from dataclasses import dataclass, field
from hashlib import sha256
from hmac import compare_digest
import re
from threading import Event, Lock
from time import monotonic
from uuid import UUID

from mobile_coordinator_mailbox import _operation, _scope, _timestamp
from mobile_local_stage_ipc import _commitment, _labels
from mobile_model_call import _bounded_text
from mobile_model_context import MAX_CONTEXT_BYTES, MAX_TEXT_CHARS


_MAX_SECONDS = 45
_ORIGIN = re.compile(r"https://[a-z0-9.-]{1,253}:([1-9][0-9]{0,4})")


def _scope_commitment(scope, origin):
    if not _scope(scope) or type(origin) is not str:
        return None
    from mobile_outbound_identity import _ORIGIN as host_origin
    bound = _ORIGIN.fullmatch(origin)
    host = origin.rsplit(":", 1)[0]
    if (bound is None or int(bound[1]) > 65535 or not host_origin.fullmatch(host)
            or not re.search("[a-z]", host.rsplit(".", 1)[-1])):
        return None
    labels = _labels({k: v for k, v in scope.items() if k != "generation"})
    return _commitment(labels, origin) if labels is not None else None


def _exact_digest(scope_commitment, generation, operation_id, prompt):
    count = _bounded_text(prompt, MAX_TEXT_CHARS, MAX_CONTEXT_BYTES)
    if count is None or not _operation(operation_id):
        return None
    return sha256(b"dot/local-native-operation/1\0" + scope_commitment + bytes.fromhex(generation)
                  + UUID(operation_id).bytes + count.to_bytes(4, "big") + prompt.encode("utf-8")).digest()


@dataclass(frozen=True, eq=False, repr=False, slots=True)
class NativeOperationProjection:
    scope_commitment: bytes
    generation: str
    operation_id: str
    digest: bytes
    expires: float
    send_allowed: bool
    original_reply_allowed: bool


def _project(scope, origin, operation_id, prompt, expires):
    bound = _scope_commitment(scope, origin)
    if bound is None:
        return None
    generation = scope["generation"]
    digest = _exact_digest(bound, generation, operation_id, prompt)
    if digest is None:
        return None
    return NativeOperationProjection(bound, generation, operation_id, digest, expires, True, True)


@dataclass(frozen=True, eq=False, repr=False, slots=True)
class DesktopOperationPermit:
    _projection: NativeOperationProjection
    _route: object
    _origin: str
    _stage: object = None
    _retirement: object = None
    _stopped: Event = field(default_factory=Event, init=False)
    _egress: object = field(default_factory=Lock, init=False)

    @property
    def expires(self):
        return self._projection.expires

    def live(self):
        """Only local monotonic time and one-way cutoff; no external lookup."""
        return (not self._stopped.is_set() and monotonic() < self.expires
                and (self._stage is None or self._stage.live())
                and (self._retirement is None or not self._retirement.retired.is_set()))

    def verify_delivery(self, route, operation_id, prompt):
        if (route is not self._route or not self.live() or not _operation(operation_id)
                or operation_id != self._projection.operation_id):
            return None
        frame = self._projection
        digest = _exact_digest(frame.scope_commitment, frame.generation, operation_id, prompt)
        return self if digest is not None and compare_digest(digest, frame.digest) and self.live() else None

    def matches_local(self, scope, peer, operation_id, prompt):
        # Verify outside the owner/store gates. They retain only this typed
        # exact permit and sample its inexpensive, irreversible cutoff.
        if (self._route.peer is not peer or self._route.thread_id != scope.thread_id
                or self._route.workspace != scope.workspace or self._route.generation != scope.generation):
            return False
        return self.verify_delivery(self._route, operation_id, prompt) is self

    def signal_cancel(self):
        self._stopped.set()

    def drain_egress(self):
        with self._egress:
            pass

    @contextmanager
    def model_egress(self, prompt):
        # No other conversation or historical text can travel on this permit.
        verified = self.verify_delivery(self._route, self._projection.operation_id, prompt) is self
        with self._egress:
            yield verified and self.live()

    @contextmanager
    def egress(self, route, origin):
        """Only one already-built nonblocking write. No store/owner lock inside."""
        with self._egress:
            yield route is self._route and origin == self._origin and self.live()


def install_desktop_operation_permit(projection, *, route, origin, stage=None, retirement=None):
    """Trusted child control after exact local stage and route approval only."""
    from mobile_outbound_client import _ApprovedRoute
    from mobile_outbound_https import _scope as route_scope
    from mobile_outbound_owner import DesktopOutboundPeer, _StoreRetirement
    from mobile_local_stage_ipc import LocalDesktopStage

    if (type(projection) is not NativeOperationProjection or type(route) is not _ApprovedRoute
            or type(route.peer) is not DesktopOutboundPeer
            or projection.send_allowed is not True or projection.original_reply_allowed is not True
            or not _operation(projection.operation_id)
            or type(projection.generation) is not str or projection.generation != route.generation
            or type(projection.scope_commitment) is not bytes or len(projection.scope_commitment) != 32
            or type(projection.digest) is not bytes or len(projection.digest) != 32
            or not _timestamp(projection.expires) or not _timestamp(route.expires)):
        return None
    now = monotonic()
    bound = _scope_commitment(route_scope(route), origin)
    if (bound is None or not compare_digest(bound, projection.scope_commitment)
            or not now < projection.expires <= min(route.expires, now + _MAX_SECONDS)):
        return None
    if stage is not None or retirement is not None:
        if (type(stage) is not LocalDesktopStage or type(retirement) is not _StoreRetirement
                or not stage.matches_scope(route.workspace, route.peer, origin, route.thread_id)
                or retirement.retired.is_set() or projection.expires > stage.expires):
            return None
    return DesktopOperationPermit(projection, route, origin, stage, retirement)

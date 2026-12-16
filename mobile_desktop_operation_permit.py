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
import os
import re
from threading import Event, Lock, get_ident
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
    _native_grant: object = field(default=None, kw_only=True)
    _stopped: Event = field(default_factory=Event, init=False)
    _egress: object = field(default_factory=Lock, init=False)

    @property
    def expires(self):
        return self._projection.expires

    def live(self):
        """Only local monotonic time and one-way cutoff; no external lookup."""
        return (not self._stopped.is_set() and monotonic() < self.expires
                and (self._stage is None or self._stage.live())
                and (self._retirement is None or not self._retirement.retired.is_set())
                and (self._native_grant is None or self._native_grant.projection_current(self._projection)))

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
    def _checked_egress(self, eligible):
        with self._egress:
            native = self._native_grant
            if native is None:
                yield eligible and self.live()
            else:
                # One already-built nonblocking write can be handed off;
                # a native revoke drains this take before returning.
                with native.activity() as active:
                    yield eligible and active and self.live()

    @contextmanager
    def model_egress(self, prompt):
        # No other conversation or historical text can travel on this permit.
        verified = self.verify_delivery(self._route, self._projection.operation_id, prompt) is self
        with self._checked_egress(verified) as live:
            yield live

    @contextmanager
    def egress(self, route, origin):
        """Only one already-built nonblocking write. No store lock inside."""
        with self._checked_egress(route is self._route and origin == self._origin) as live:
            yield live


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


class NativeDesktopOperationControl:
    """Portable same-process decision, independently native-approved.

    Owns no socket, POSIX registry, key, process IPC or trusted remote
    channel. Scope comes from the preselected native desktop profile, not
    from poll. Before any operation exists, idle poll is harmless. Nothing
    in this object can register a route on the coordinator or authorize a
    remote caller. Construct via the explicit native factory below.
    """

    def __init__(self, labels, origin, expires, authority, local_stage):
        self._labels, self._origin, self._expires = labels, origin, expires
        self._local_stage = local_stage
        self._authority = authority
        self._pid, self._owner = os.getpid(), get_ident()
        self._gate, self._stopped = Lock(), Event()
        self._identity = self._route = self._retirement = self._permit = None

    def _local(self):
        return os.getpid() == self._pid and get_ident() == self._owner

    def _live(self):
        return (os.getpid() == self._pid and not self._stopped.is_set()
                and monotonic() < self._expires and self._identity is not None
                and self._identity.live() and not self._retirement.retired.is_set()
                and (self._local_stage is None or self._local_stage.live()))

    def _bind_transport(self, identity, origin, retirement):
        from mobile_outbound_identity import BoundOutboundIdentity
        from mobile_outbound_owner import _StoreRetirement

        if (not self._local() or type(identity) is not BoundOutboundIdentity or type(retirement) is not _StoreRetirement
                or origin != self._origin or origin != f"{identity.coordinator}:{identity.port}"
                or identity._channel._life.store is not retirement or not identity.live()):
            return False
        peer = identity.peer
        scope = (peer.deployment, peer.desktop, peer.device, peer.session, identity.workspace)
        with self._gate:
            if (self._identity is not None or self._stopped.is_set()
                    or monotonic() >= self._expires or self._labels[:5] != scope):
                return False
            self._identity, self._retirement = identity, retirement
            return True

    def bind_route(self, route, *, retirement):
        """Transport-internal exact native route binding, not a wire grant."""
        from mobile_outbound_client import _ApprovedRoute
        from mobile_outbound_https import _scope as route_scope

        with self._gate:
            stage = self._local_stage
            if (not self._live() or type(route) is not _ApprovedRoute or retirement is not self._retirement
                    or route.peer is not self._identity.peer or not _timestamp(route.expires)
                    or monotonic() >= route.expires
                    or (self._route is not None and self._route is not route)):
                return False
            scope = route_scope(route)
            if (not _scope(scope)
                    or self._labels != _labels({k: v for k, v in scope.items() if k != "generation"})
                    or stage is not None and not stage.matches_scope(
                        route.workspace, route.peer, self._origin, route.thread_id)):
                return False
            self._route = route
            return True

    def prepare_review(self, *, operation_id, prompt):
        """Native only: show separately obtained exact NEW prompt to the owner."""
        from mobile_outbound_https import _scope as route_scope

        if not self._local():
            return None
        with self._gate:
            route = self._route
            if not self._live() or route is None or monotonic() >= route.expires:
                return None
        return self._authority.propose(scope=route_scope(route), operation_id=operation_id, prompt=prompt)

    def confirm(self, review, *, confirmed=False, allow_send=False, allow_original_reply=False):
        """No native model or reply authority until both actual rights are affirmed."""
        from mobile_outbound_https import _scope as route_scope

        if not self._local():
            return None
        with self._gate:
            route, identity, retirement = self._route, self._identity, self._retirement
            if not self._live() or route is None or self._permit is not None:
                return None
        grant = self._authority.confirm(review, confirmed=confirmed, allow_send=allow_send,
                                        allow_original_reply=allow_original_reply)
        if grant is None:
            return None
        stage = self._local_stage
        expires = min(grant.expires, route.expires, identity.expires, self._expires,
                      stage.expires if stage is not None else self._expires)
        projection = grant.export_exact_operation(review, route_scope(route), origin=self._origin, expires=expires)
        if projection is None:
            self.close()
            return None
        permit = DesktopOperationPermit(projection, route, self._origin, _stage=stage,
                                        _retirement=retirement, _native_grant=grant)
        attached = False
        with self._gate:
            if self._live() and self._route is route and self._permit is None:
                self._permit = permit
                attached = True
        if not attached or not permit.live():
            self.close()
            return None
        return grant

    def verify_delivery(self, route, operation, prompt):
        """Exact typed permit from earlier offline native choice; no review here."""
        with self._gate:
            permit = self._permit if self._live() and route is self._route else None
        return permit.verify_delivery(route, operation, prompt) if permit is not None else None

    def signal_retire(self):
        if os.getpid() == self._pid:
            self._stopped.set()
            permit = self._permit
            if permit is not None:
                permit.signal_cancel()

    def close(self):
        if os.getpid() != self._pid:
            return
        self.signal_retire()
        with self._gate:
            permit, self._permit = self._permit, None
            self._route = None
        self._authority.revoke()
        if permit is not None:
            permit.drain_egress()

    def revoke(self, *, confirmed=False):
        if confirmed is not True or not self._local():
            return False
        self.close()
        return True  # Local cutoff only, not a coordinator acknowledgement.


def open_native_desktop_operation_control(*, enabled=False, confirmed=False, scope=None, origin=None,
                                          expires=None, local_stage=None):
    """Opt in from native desktop code without reading POSIX enrollment assets."""
    if enabled is not True or confirmed is not True:
        return None
    from mobile_native_operation_authority import open_native_operation_authority

    labels = _labels(scope)
    if labels is None or _scope_commitment(dict(scope, generation="0" * 32), origin) is None:
        return None
    now = monotonic()
    if type(expires) is not float or not now < expires <= now + 120:
        return None
    if local_stage is not None:
        from mobile_coordinator_service import LoopbackCoordinator, StagedCoordinatorScope

        if (type(local_stage) is not StagedCoordinatorScope or type(local_stage._service) is not LoopbackCoordinator
                or local_stage._service._stage is not local_stage or not local_stage.live()
                or local_stage._labels != labels or local_stage._origin != origin):
            return None
    return NativeDesktopOperationControl(labels, origin, expires, open_native_operation_authority(enabled=True),
                                         local_stage)

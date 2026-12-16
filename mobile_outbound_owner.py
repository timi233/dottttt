"""Explicit native share for one outbound peer and one existing local thread.

In-memory only; this is NOT a peer verifier, pairing flow, wire API or
credential issuer. A trusted desktop runtime (not implemented here) must bind
one owner to its open workspace, pin one peer object for a separately verified
live connection, render the exact proposed share in a native review, and
call disconnect/expire/close on loss of liveness/tick/shutdown. No raw relay
fields, direct-listener grants, or browser cookie can establish any of these
trusted facts. A reply returned here is not permission to release it to a
transport. That still needs a separate revocation fence.
"""
from contextlib import contextmanager
from dataclasses import dataclass
import re
from threading import Event, Lock
from time import monotonic
from uuid import uuid4

from assistant_store import TURN_ID
from mobile_backend_local import bind_local_status_backend
from mobile_loopback_text_provider import LoopbackMobileTextProvider
from mobile_model_call import _bounded_text
from mobile_model_context import MAX_CONTEXT_BYTES, MAX_TEXT_CHARS
from mobile_outbound_workspace import _LocalOutboundWorkspace
from mobile_outbound_turn import (
    TrustedOutboundLease, TrustedOutboundScope, _ID, _THREAD, _MAX_LEASE_SECONDS,
    open_desktop_outbound_turns,
)


_REVIEW_SECONDS = 60
_SHARE_SECONDS = 120
_MAX_OPERATIONS = 16  # Keep a bounded set of used IDs; never evict within a grant.


# Only an explicitly public, printable alias may appear in a native review.
# A model file path, URL, or free-form note is not a model identifier.
_ALIAS = re.compile(r"(?:[A-Za-z0-9][A-Za-z0-9._-]*/)?[A-Za-z0-9][A-Za-z0-9._-]*(?::[A-Za-z0-9][A-Za-z0-9._-]*)?")


def valid_outbound_model(name, port):
    return (type(name) is str and 1 <= len(name) <= 128 and _ALIAS.fullmatch(name) is not None
            and type(port) is int and 1 <= port <= 65535)


def matches_outbound_model(provider, name, port):
    return (type(provider) is LoopbackMobileTextProvider and provider._enabled is True
            and type(provider._model) is str and type(provider._port) is int
            and provider._model == name and provider._port == port)


def _id(value, pattern):
    return type(value) is str and len(value) <= 80 and pattern.fullmatch(value) is not None


@dataclass(frozen=True, slots=True, repr=False, eq=False)
class DesktopOutboundPeer:
    """Opaque local handle pinned *after* independent peer verification.

    Creating this record does not verify anything. No wire serialization.
    A reconnect must use a different instance, even for the same device.
    """

    deployment: str
    desktop: str
    device: str
    session: str


@dataclass(frozen=True, slots=True, repr=False, eq=False)
class _ShareReview:
    peer: DesktopOutboundPeer
    thread_id: str
    expires: float


@dataclass(frozen=True, slots=True, repr=False, eq=False)
class _ConfirmedShare:
    peer: DesktopOutboundPeer
    thread_id: str
    generation: str
    expires: float


@dataclass(frozen=True, slots=True, repr=False, eq=False)
class _DeliveryRef:
    """Names one currently retained delivery. Does not carry the body."""


class _StoreRetirement:
    """One-way cancellation only, never evidence of authority.

    Lock order during a synchronous take: identity -> owner -> store fence.
    No transport, callbacks or model calls under the store fence. Keep it
    separate from the identity handoff lock, which may already be held.
    """

    def __init__(self):
        self.retired = Event()
        self.gate = Lock()

    def drain(self):
        # Wait only for a previously admitted local store action.
        with self.gate:
            pass


class _DesktopOutboundOwner:
    def __init__(self, workspace, assistant, workbench, local_model, retirement, workspace_target,
                 staged_scope, staged_deadline, require_permit):
        self._workspace_target = workspace_target
        self._staged_scope, self._staged_deadline = staged_scope, staged_deadline
        self._retirement = retirement
        self._require_permit, self._permit = require_permit, None
        self._workspace, self._assistant, self._workbench = workspace, assistant, workbench
        self._provider = local_model
        self._target = local_model._model, local_model._port
        self._backend = bind_local_status_backend(workspace_scope=workspace, assistant=assistant,
                                                  workbench=workbench)
        self._gate, self._closed = Lock(), False
        # An old provider call can outlive a revoke. Don't claim the next
        # grant's operation while it occupies the same local provider.
        self._submitting = Lock()
        self._pending = self._share = self._scope = self._turns = self._delivery = self._lease = None
        self._used = set()

    def _retire_locked(self):
        self._share = self._scope = self._turns = self._delivery = self._lease = self._permit = None
        self._used.clear()

    def _check_workspace_locked(self):
        # Poll, inference and a final SQLite read can all outlive the last
        # runtime tick. Check the original file + directory and owner-only
        # permissions at each admission and again at the outbound handoff.
        # This is a sampled check, not a lock against external filesystem
        # changes. Never call back into the runtime while holding the gate.
        target = self._workspace_target
        if (not self._closed and target is not None
                and not target.matches_file(self._workbench.db_path, verify_private=True)):
            self._closed = True

    def _expire_locked(self, now):
        # Polling may outlive an otherwise current review. Recheck here too,
        # before accepting a delivery, using the store or releasing a reply.
        # A coordinator may revoke during inference without a desktop UI
        # tick. Sample its exact in-process cutoff before each short SQLite
        # admission and final take. The probe is only Event + clock.
        stage = self._staged_scope
        if (self._workbench.stop.is_set() or self._retirement.retired.is_set()
                or (stage is not None and (now >= self._staged_deadline or not stage.live()))
                or not matches_outbound_model(self._provider, *self._target)):
            self._closed = True
        if self._closed:
            self._pending = None
            self._retire_locked()
            return
        if self._pending is not None and now >= self._pending.expires:
            self._pending = None
        if self._share is not None and now >= self._share.expires:
            self._retire_locked()
        if self._lease is not None and (
                not self._lease.started <= now < self._lease.expires
                or (self._permit is not None and not self._permit.live())):
            self._delivery = self._lease = self._permit = None

    def expire(self):
        """Trusted lifecycle tick; drop references without reading or sending."""
        with self._gate:
            self._expire_locked(monotonic())

    def propose_share(self, *, peer, thread_id):
        """Return the exact local review to show; does not authorize anything."""
        target = self._workspace_target
        if (type(peer) is not DesktopOutboundPeer
                or not all(_id(v, _ID) for v in (peer.deployment, peer.desktop, peer.device, peer.session))
                or not _id(thread_id, _THREAD)
                or (target is not None and (target.peer is not peer or target.thread_id != thread_id))):
            return None
        with self._gate:
            now = monotonic()
            self._expire_locked(now)
            if self._closed or self._pending is not None or self._share is not None:
                return None
            projection = self._backend.dashboard(self._workspace, frozenset({thread_id}), frozenset())
            if projection["threads"] != [{"id": thread_id}]:
                return None
            self._pending = _ShareReview(peer, thread_id, now + _REVIEW_SECONDS)
            return self._pending

    @contextmanager
    def _retain(self, share):
        # The adapter owns the SAME gate throughout this check and its short
        # SQLite action; return before any provider or transport call starts.
        with self._retirement.gate:
            self._check_workspace_locked()
            self._expire_locked(monotonic())
            yield self._lease if self._share is share else None

    def confirm_share(self, review, *, confirmed=False):
        """Native owner only: explicit approval of the exact review object."""
        if confirmed is not True or type(review) is not _ShareReview:
            return None
        with self._gate:
            now = monotonic()
            self._expire_locked(now)
            if self._closed or self._pending is not review:
                return None
            self._pending = None
            peer = review.peer
            # Local generation label, not a bearer token. A reopened process
            # cannot re-emit an earlier generation from an in-memory counter.
            share = _ConfirmedShare(peer, review.thread_id, uuid4().hex, now + _SHARE_SECONDS)
            scope = TrustedOutboundScope(
                peer.deployment, peer.desktop, self._workspace, peer.device, peer.session,
                share.thread_id, share.generation, self._assistant, self._workbench, self._provider)
            # Scope is reachable only from our adapter or retained live lease.
            self._turns = open_desktop_outbound_turns(
                enabled=True, scope=scope, authority_gate=self._gate,
                retain_current=lambda: self._retain(share))
            self._scope = scope
            self._share = share
            return share

    def share_snapshot_is_live(self, share):
        """Read-only presentation hint. Never an authorization check.

        Native UI ticks must not contend with the delivery gate: delivery
        deliberately fails closed when that gate is busy. A stale UI snapshot
        cannot authorize any operation or retain an expired delivery.
        """
        return (type(share) is _ConfirmedShare and self._share is share
                and not self._closed and not self._retirement.retired.is_set()
                and not self._workbench.stop.is_set()
                and monotonic() < share.expires)

    def current_share(self, share):
        """A lifecycle check only. Never use this as a delivery permit."""
        with self._gate:
            self._expire_locked(monotonic())
            return self._share is not None and self._share is share

    def accept_verified_delivery(self, *, share, peer, operation_id, prompt, verified_until=None, permit=None):
        """Pin an already verified live delivery. Does not save or dispatch."""
        if (not _id(operation_id, TURN_ID)
                or _bounded_text(prompt, MAX_TEXT_CHARS, MAX_CONTEXT_BYTES) is None):
            return None
        from mobile_desktop_operation_permit import DesktopOperationPermit

        snapshot = self._scope
        if (self._require_permit or permit is not None) and (
                type(permit) is not DesktopOperationPermit or type(snapshot) is not TrustedOutboundScope
                or (self._require_permit and (permit._retirement is not self._retirement
                    or permit._stage is not self._staged_scope))
                or not permit.matches_local(snapshot, peer, operation_id, prompt)):
            return None
        with self._gate:
            self._check_workspace_locked()
            now = monotonic()
            self._expire_locked(now)
            if (self._share is None or share is not self._share or peer is not share.peer
                    or self._scope is not snapshot or (permit is not None and not permit.live())):
                return None
            deadline = now + _MAX_LEASE_SECONDS
            if verified_until is not None:
                if type(verified_until) is not float or not now < verified_until <= deadline:
                    return None
                deadline = verified_until
            if self._lease is not None:
                return (self._delivery if permit is self._permit and operation_id == self._lease.operation_id
                        and prompt == self._lease.prompt and deadline >= self._lease.expires else None)
            if operation_id in self._used or len(self._used) >= _MAX_OPERATIONS:
                return None
            if permit is not None:
                deadline = min(deadline, permit.expires)
            if deadline <= now:
                return None
            self._used.add(operation_id)
            self._permit = permit
            self._delivery = _DeliveryRef()
            self._lease = TrustedOutboundLease(
                self._scope, operation_id, prompt, now,
                min(deadline, share.expires), True, True)
            return self._delivery

    def _selection(self, delivery):
        with self._gate:
            self._expire_locked(monotonic())
            if self._delivery is not None and delivery is self._delivery:
                return self._turns, self._lease.operation_id, self._lease.prompt, self._permit
            return None

    def submit(self, delivery):
        if not self._submitting.acquire(False):
            return None
        try:
            choice = self._selection(delivery)
            if choice is not None:
                turns, operation, prompt, permit = choice
                return turns.submit(operation_id=operation, prompt=prompt, _operation_permit=permit)
            return None
        finally:
            self._submitting.release()

    def status(self, delivery):
        choice = self._selection(delivery)
        if choice is not None:
            turns, operation, prompt, _ = choice
            return turns.status(operation_id=operation, prompt=prompt)
        return None

    def original_reply(self, delivery):
        """Guarded local read; never publish it without a separate live fence."""
        choice = self._selection(delivery)
        if choice is not None:
            turns, operation, prompt, _ = choice
            return turns.original_reply(operation_id=operation, prompt=prompt)
        return None

    def release_delivery(self, delivery):
        """Drop this exact delivery/receipt; later replays cannot reopen it."""
        with self._gate, self._retirement.gate:
            if self._delivery is not None and delivery is self._delivery:
                self._check_workspace_locked()
            self._expire_locked(monotonic())
            if self._delivery is not None and delivery is self._delivery:
                self._delivery = self._lease = self._permit = None
                return True
            return False

    def revoke(self, share):
        with self._gate:
            self._expire_locked(monotonic())
            if (self._share is not None and share is self._share
                    or self._pending is not None and share is self._pending):
                self._pending = None
                self._retire_locked()
                return True
            return False

    def disconnect(self, peer):
        """Retire matching connected peer; an old disconnect cannot affect a new peer."""
        with self._gate:
            self._expire_locked(monotonic())
            if (self._share is not None and peer is self._share.peer
                    or self._pending is not None and peer is self._pending.peer):
                self._pending = None
                self._retire_locked()
                return True
            return False

    def close(self):
        with self._gate:
            self._closed = True
            self._expire_locked(monotonic())


def open_desktop_outbound_owner(*, enabled=False, workspace=None, assistant=None,
                                workbench=None, local_model=None, _retirement=None,
                                _workspace_target=None, _staged_scope=None, _staged_deadline=None):
    """Called once by trusted native startup. Default construction is inert."""
    if enabled is not True:
        return None
    if type(local_model) is not LoopbackMobileTextProvider or not local_model._enabled:
        raise ValueError("explicit local model required")
    if _retirement is None:
        _retirement = _StoreRetirement()
    if type(_retirement) is not _StoreRetirement:
        raise ValueError("invalid store retirement signal")
    if _workspace_target is not None and (
            type(_workspace_target) is not _LocalOutboundWorkspace or _workspace_target.workspace != workspace):
        raise ValueError("invalid selected workspace")
    require_permit = False
    if _staged_scope is not None:
        from mobile_coordinator_service import StagedCoordinatorScope
        from mobile_local_stage_ipc import LocalDesktopStage
        if type(_staged_scope) not in (StagedCoordinatorScope, LocalDesktopStage) or type(_staged_deadline) is not float:
            raise ValueError("invalid selected coordinator scope")
        require_permit = type(_staged_scope) is LocalDesktopStage
    return _DesktopOutboundOwner(workspace, assistant, workbench, local_model, _retirement,
                                 _workspace_target, _staged_scope, _staged_deadline, require_permit)

"""One explicitly approved desktop share, driven by a trusted outbound adapter.

No network implementation, user interface, credentials or automatic startup.
The native caller must independently authenticate the enrollment and pin a
fresh peer and adapter per connection; it must show the exact review (including
the coordinator's ability to see plaintext) and close the client on loss of
authority/connection or shutdown. No untrusted Python callbacks or wire objects.

poll_verified(route) returns None for idle, raises on disconnect, or supplies a
VerifiedDelivery only after independent verification of this precise live
route, operation and text, SEND and original-reply rights. Its deadline is a
local monotonic time, never a remote timestamp. publish(route, operation_id,
take_reply) checks that the destination is still live, then calls take_reply
synchronously with that same route and operation at the actual handoff. It
must not enqueue data, retry or accept None. Both adapter calls must be
bounded. They run outside owner/store locks. A positive local handoff is
NOT proof of phone receipt. Bytes already handed off cannot be recalled.
"""
from dataclasses import dataclass
from threading import Lock, current_thread

from mobile_outbound_owner import DesktopOutboundPeer, open_desktop_outbound_owner


@dataclass(frozen=True, slots=True, repr=False, eq=False)
class DesktopShareReview:
    peer: DesktopOutboundPeer
    workspace: str
    thread_id: str
    expires: float


@dataclass(frozen=True, slots=True, repr=False, eq=False)
class _ApprovedRoute:
    """Native object identity. Not a wire definition or a credential."""
    peer: DesktopOutboundPeer
    workspace: str
    thread_id: str
    generation: str
    expires: float


@dataclass(frozen=True, slots=True, repr=False, eq=False)
class VerifiedDelivery:
    route: _ApprovedRoute
    operation_id: str
    prompt: str
    expires: float
    permit: object = None


class _ReplyHandoff:
    """Exactly one synchronous take, even if retained by a broken adapter."""

    def __init__(self, owner, delivery, route, operation):
        self._thread = current_thread()
        self._owner, self._delivery = owner, delivery
        self._route, self._operation = route, operation
        self.taken = False

    def close(self):
        self._owner = self._delivery = self._thread = self._route = self._operation = None

    def __call__(self, route, operation_id):
        if current_thread() is not self._thread:
            return None
        owner, delivery = self._owner, self._delivery
        matches = (route is self._route and type(operation_id) is str
                   and operation_id == self._operation)
        self.close()
        if not matches:
            return None
        # Resolve at the handoff, not before a potentially slow publish.
        # SQLite checks for a newer user message and the exact bound attempt.
        # Consume the same opaque lease under the owner's revocation gate
        # AFTER that read. A revoke/expiry during or after the read wins
        # until this atomic release; no model or transport call runs under it.
        reply = owner.original_reply(delivery)
        if reply is None or not owner.release_delivery(delivery):
            return None
        self.taken = True
        return reply


class _DesktopOutboundClient:
    def __init__(self, owner, pending, workspace, transport):
        self._owner, self._pending, self._transport = owner, pending, transport
        self._review = DesktopShareReview(pending.peer, workspace, pending.thread_id, pending.expires)
        self._active = None
        self._flight = Lock()

    @property
    def review(self):
        return self._review

    def confirm(self, review, *, confirmed=False):
        """Native-only decision. A declined review cannot later be accepted."""
        if review is not self._review:
            return False
        if confirmed is not True:
            self._owner.revoke(self._pending)
            return False
        share = self._owner.confirm_share(self._pending, confirmed=True)
        if share is None:
            return False
        route = _ApprovedRoute(share.peer, review.workspace, share.thread_id,
                               share.generation, share.expires)
        self._active = share, route
        return True

    def confirmed_route(self):
        """Trusted runtime only: snapshot of the real post-confirmation route."""
        active = self._active
        return active[1] if active is not None and self._owner.share_snapshot_is_live(active[0]) else None

    def active_deadline(self):
        """Present the current deadline without competing for the delivery gate."""
        route = self.confirmed_route()
        return route.expires if route is not None else None

    def close(self):
        """Permanent; a reconnect needs a new verified peer and owner review."""
        self._owner.close()

    revoke = disconnect = close

    def run_once(self):
        """One poll at most. Never loop, resume inference or infer delivery.

        True = reply taken and accepted by the adapter, False = idle,
        None = denied, busy or outcome unconfirmed. No payload in the status.
        """
        active = self._active
        if active is None or not self._flight.acquire(False):
            return None
        share, route = active
        try:
            if not self._owner.current_share(share):
                return None
            item = self._transport.poll_verified(route)
            if item is None:
                return False if self._owner.current_share(share) else None
            if (type(item) is not VerifiedDelivery or item.route is not route
                    or type(item.expires) is not float):
                self.close()
                return None
            delivery = self._owner.accept_verified_delivery(
                share=share, peer=route.peer, operation_id=item.operation_id,
                prompt=item.prompt, verified_until=item.expires, permit=item.permit)
            if delivery is None:
                return None
            try:
                if self._owner.submit(delivery) != "complete":
                    return None
                take = _ReplyHandoff(self._owner, delivery, route, item.operation_id)
                try:
                    accepted = self._transport.publish(route, item.operation_id, take)
                    return True if accepted is True and take.taken else None
                finally:
                    take.close()
            finally:
                self._owner.release_delivery(delivery)
        except Exception:
            # A lost transport receipt does not mean the handoff failed.
            # Retire the route; no exception text, retry or automatic regrant.
            self.close()
            return None
        finally:
            self._flight.release()


def open_desktop_outbound_client(*, enabled=False, workspace=None, assistant=None,
                                 workbench=None, local_model=None, peer=None,
                                 thread_id=None, transport=None, _workspace_target=None, _staged_scope=None):
    """Prepare a review for one existing conversation, not a running worker."""
    if enabled is not True:
        return None
    if not all(callable(getattr(transport, name, None)) for name in ("poll_verified", "publish")):
        raise ValueError("trusted verified outbound adapter required")
    from mobile_outbound_https import LoopbackDesktopHTTPS
    retirement = transport._store_retirement if isinstance(transport, LoopbackDesktopHTTPS) else None
    if _staged_scope is not None and retirement is None:
        raise ValueError("a staged coordinator requires the exact TLS adapter")
    owner = open_desktop_outbound_owner(enabled=True, workspace=workspace, assistant=assistant,
                                        workbench=workbench, local_model=local_model, _retirement=retirement,
                                        _workspace_target=_workspace_target, _staged_scope=_staged_scope,
                                        _staged_deadline=transport.expires if _staged_scope is not None else None)
    pending = owner.propose_share(peer=peer, thread_id=thread_id)
    if pending is None:
        owner.close()
        return None
    return _DesktopOutboundClient(owner, pending, workspace, transport)

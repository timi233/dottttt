"""Independent, one-operation Linux owner control on an inherited anonymous FD.

Not the stage/generation control. There is no listener, argv/env enablement,
external connection, credentials, prompt or reply here. A trusted supervisor
passes the other endpoint only to its exact native desktop child, closes its
duplicate immediately, and exports a current human-approved operation.
No IPC under desktop, store, or owner authority gates.
"""
from hashlib import sha256
from hmac import compare_digest
import os
import re
from select import select
import socket
from struct import Struct
from threading import Event, Lock, Thread
from time import monotonic
from uuid import UUID

from assistant_store import TURN_ID
from mobile_local_stage_ipc import _CREDS, _commitment, _labels, _shutdown, _supported


_ARM = Struct("!4s32s16s16s32sQB")
_CTL = Struct("!4s32s")
_OFFER, _INSTALL, _REVOKE, _DRAINED = b"OPA1", b"OPI1", b"OPR1", b"OPD1"
_GEN = re.compile(r"[0-9a-f]{32}")
_BOTH = 3
_NS, _MAX_VALIDITY, _WAIT, _STEP = 10**9, 45.0, 3.0, .05
_RESERVED, _RESERVE = {}, Lock()
_LIMIT_STAGES = 32


def _packet(sock, deadline, running, *, limit):
    try:
        while running():
            remaining = deadline - monotonic()
            if remaining <= 0:
                return None
            if select((sock,), (), (), min(remaining, _STEP))[0]:
                result = sock.recv(limit + 1)
                return result if 0 < len(result) <= limit else None
    except (OSError, ValueError):
        pass
    return None


def _send(sock, frame):
    try:
        return sock.send(frame) == len(frame)
    except OSError:
        return False


def _tag(arm):
    return sha256(b"dot/independent-local-operation/1\0" + arm).digest()


def _positive_lease(end, now, upper):
    return type(end) in (float, int) and now < end <= min(upper, now + _MAX_VALIDITY)


def _decode(frame):
    from mobile_desktop_operation_permit import NativeOperationProjection
    if type(frame) is not bytes or len(frame) != _ARM.size:
        return None
    phase, scope, epoch, raw_op, digest, stamp, rights = _ARM.unpack(frame)
    operation = str(UUID(bytes=raw_op))
    if phase != _OFFER or rights != _BOTH or not TURN_ID.fullmatch(operation):
        return None
    return NativeOperationProjection(scope_commitment=scope, generation=epoch.hex(),
        operation_id=operation, digest=digest, expires=stamp / _NS,
        send_allowed=True, original_reply_allowed=True)


def _encode(projection, upper):
    from mobile_desktop_operation_permit import NativeOperationProjection
    if (type(projection) is not NativeOperationProjection
            or type(projection.scope_commitment) is not bytes or len(projection.scope_commitment) != 32
            or type(projection.generation) is not str or not _GEN.fullmatch(projection.generation)
            or type(projection.operation_id) is not str or not TURN_ID.fullmatch(projection.operation_id)
            or type(projection.digest) is not bytes or len(projection.digest) != 32
            or projection.send_allowed is not True or projection.original_reply_allowed is not True
            or not _positive_lease(projection.expires, monotonic(), upper)):
        return None
    return _ARM.pack(_OFFER, projection.scope_commitment, bytes.fromhex(projection.generation),
                     UUID(projection.operation_id).bytes, projection.digest,
                     int(projection.expires * _NS), _BOTH)


class LocalOperationSupervisor:
    """Use on the trusted owner process, never as a browser/transport callback."""

    def __init__(self, sock, stage):
        self._sock, self._stage = sock, stage
        self._gate, self._closed, self._withheld = Lock(), Event(), Event()
        self._installed, self._drained = Event(), Event()
        self._phase = "new"
        self._projection = self._fingerprint = None
        self._worker = Thread(target=self._receive, name="dot-local-operation-supervisor", daemon=True)

    def __enter__(self):
        try:
            self._worker.start()
        except RuntimeError:
            self.close()
            raise
        return self

    def __exit__(self, *_):
        self.close()
        self._worker.join(_WAIT + _STEP)

    def allows(self, projection):
        """Fast exact local receipt snapshot; the native grant is checked separately."""
        return (projection is not None and self._projection is projection and self._phase == "armed"
                and not self._withheld.is_set() and not self._closed.is_set()
                and self._stage.live() and monotonic() < projection.expires)

    def deadline(self):
        """Short operator control snapshot, not an operation right; no IPC."""
        stage = self._stage
        service = stage._service
        with service._lock:
            if (service._stage is stage and stage.live() and service._scope is not None
                    and monotonic() < service._generation_deadline):
                return service._generation_deadline
            return None

    def _accepts_scope(self, projection):
        from mobile_coordinator_service import StagedCoordinatorScope
        if type(self._stage) is not StagedCoordinatorScope:
            return False
        stage = self._stage
        service = stage._service
        # Only a short, independently established metadata snapshot.
        # Never hold this gate during IPC or native grant checks.
        with service._lock:
            scope = service._scope
            return (service._stage is stage and stage.live() and scope is not None
                    and projection.generation == scope["generation"]
                    and projection.expires <= service._generation_deadline
                    and compare_digest(projection.scope_commitment, _commitment(stage._labels, stage._origin)))

    def arm(self, grant, projection):
        from mobile_native_operation_authority import NativeOperationGrant
        frame = _encode(projection, self._stage.expires)
        if (frame is None or type(grant) is not NativeOperationGrant
                or not grant.projection_current(projection) or not self._accepts_scope(projection)):
            self.close()
            return False
        with self._gate:
            allowed = (self._phase == "new" and self._worker.is_alive()
                       and not self._withheld.is_set() and not self._closed.is_set())
            if allowed:
                self._projection, self._fingerprint = projection, _tag(frame)
                self._phase = "arming"
        if not allowed or not _send(self._sock, frame):
            self.close()
            return False
        seconds = max(0.0, min(_WAIT, projection.expires - monotonic()))
        if not self._installed.wait(seconds) or not self.allows(projection) or not grant.projection_current(projection):
            self.close()
            return False
        return True

    def signal_retire(self):
        """Immediate local denial. Does NOT mean the child has drained."""
        self._withheld.set()

    def retire(self):
        """Exact drained acknowledgement, or False (unconfirmed, no retry)."""
        self.signal_retire()
        with self._gate:
            fingerprint = self._fingerprint if self._phase == "armed" and not self._closed.is_set() else None
            if fingerprint is not None:
                self._phase = "retiring"
        try:
            return (fingerprint is not None and _send(self._sock, _CTL.pack(_REVOKE, fingerprint))
                    and self._drained.wait(_WAIT) and self._phase == "retired")
        finally:
            self.close()

    def _receive(self):
        try:
            while not self._closed.is_set():
                record = _packet(self._sock, self._stage.expires + _WAIT,
                                 lambda: not self._closed.is_set(), limit=_CTL.size)
                if record is None or len(record) != _CTL.size:
                    return
                phase, token = _CTL.unpack(record)
                with self._gate:
                    if (self._closed.is_set() or self._fingerprint is None
                            or not compare_digest(token, self._fingerprint)):
                        return
                    if (phase == _INSTALL and self._phase == "arming" and not self._withheld.is_set()
                            and self._stage.live() and monotonic() < self._projection.expires):
                        self._phase = "armed"
                        self._installed.set()
                    elif phase == _DRAINED and self._phase == "retiring":
                        self._phase = "retired"
                        self._drained.set()
                        return
                    else:
                        return
        finally:
            self.close()

    def close(self):
        self._withheld.set()
        self._closed.set()
        with self._gate:
            if self._phase != "retired":
                self._phase = "ended"
            self._projection = self._fingerprint = None
        self._installed.set()
        self._drained.set()
        _shutdown(self._sock)


class LocalDesktopOperationControl:
    """Native child, independently matched launch scope and actual confirmed route."""

    def __init__(self, sock, labels, origin, expires, stage):
        self._sock, self._labels, self._origin, self._expires = sock, labels, origin, expires
        self._stage = stage
        self._gate, self._closed = Lock(), Event()
        self._route = self._retirement = self._permit = None
        self._worker = Thread(target=self._receive, name="dot-local-operation-desktop", daemon=True)

    def bind_route(self, route, *, retirement):
        """Exact native route from existing transport, before its first POLL. No I/O."""
        from mobile_outbound_client import _ApprovedRoute
        from mobile_outbound_owner import DesktopOutboundPeer, _StoreRetirement
        if (type(route) is not _ApprovedRoute or type(route.peer) is not DesktopOutboundPeer
                or type(retirement) is not _StoreRetirement):
            return False
        peer = route.peer
        if self._labels != (peer.deployment, peer.desktop, peer.device, peer.session, route.workspace, route.thread_id):
            return False
        with self._gate:
            if (self._closed.is_set() or not self._stage.live()
                    or monotonic() >= self._expires or retirement.retired.is_set()):
                return False
            if self._route is None:
                self._route, self._retirement = route, retirement
            return self._route is route and self._retirement is retirement

    def verify_delivery(self, route, operation, prompt):
        """Independent memory-only gate; no epoch-control or relay fallback."""
        permit = self._permit
        return permit.verify_delivery(route, operation, prompt) if permit is not None and not self._closed.is_set() else None

    def _receive(self):
        from mobile_desktop_operation_permit import install_desktop_operation_permit
        try:
            alive = lambda: not self._closed.is_set()
            offer = _packet(self._sock, self._expires, alive, limit=_ARM.size)
            projection = _decode(offer)
            if projection is None or not compare_digest(
                    projection.scope_commitment, _commitment(self._labels, self._origin)):
                return
            with self._gate:
                route, retirement = self._route, self._retirement
                if (self._closed.is_set() or not self._stage.live()
                        or route is None or retirement.retired.is_set() or not _positive_lease(projection.expires, monotonic(), min(self._expires, route.expires))):
                    return
                permit = install_desktop_operation_permit(
                    projection, route=route, origin=self._origin, stage=self._stage, retirement=retirement)
                if permit is None:
                    return
                self._permit = permit
            fingerprint = _tag(offer)
            if (not permit.live() or not alive() or not _send(self._sock, _CTL.pack(_INSTALL, fingerprint))):
                return
            retire = _packet(self._sock, permit.expires, alive, limit=_CTL.size)
            # Close local authority on timeout, EOF, scope withdrawal, or any
            # incorrect second packet, even when there will be no drained ACK.
            self._cutoff()
            if (retire is not None and len(retire) == _CTL.size
                    and compare_digest(retire, _CTL.pack(_REVOKE, fingerprint))):
                retirement.drain()
                permit.drain_egress()
                # Unexpected traffic or EOF after the terminal request is
                # never an acknowledgement of a completed local drain.
                try:
                    extra = bool(select((self._sock,), (), (), 0)[0])
                except (OSError, ValueError):
                    extra = True
                if not extra:
                    _send(self._sock, _CTL.pack(_DRAINED, fingerprint))
        finally:
            self.close()

    def _cutoff(self):
        with self._gate:
            self._closed.set()
            permit, self._permit = self._permit, None
            if permit is not None:
                permit.signal_cancel()

    def close(self):
        self._cutoff()
        _shutdown(self._sock)


def adopt_local_operation_control(*, enabled=False, confirmed=False, inherited_fd=None, scope=None,
                                  coordinator=None, expires=None, stage=None):
    """Explicit trusted Linux composition, never constructed from wire fields."""
    if enabled is not True or confirmed is not True:
        return None
    from mobile_local_stage_ipc import LocalDesktopStage
    from mobile_outbound_runtime import _ORIGIN
    labels = _labels(scope)
    if (not _supported() or type(inherited_fd) is not int or inherited_fd < 3 or labels is None
            or type(coordinator) is not str or len(coordinator) > 269
            or not re.fullmatch(_ORIGIN.pattern + r":([1-9][0-9]{0,4})", coordinator)
            or int(coordinator.rsplit(":", 1)[-1]) > 65535
            or type(expires) not in (float, int) or not monotonic() < expires <= monotonic() + 120
            or type(stage) is not LocalDesktopStage or not stage.live() or stage._labels != labels
            or stage._origin != coordinator or expires > stage.expires):
        return None
    endpoint = None
    try:
        if not os.get_inheritable(inherited_fd):
            return None
        endpoint = socket.fromfd(inherited_fd, socket.AF_UNIX, socket.SOCK_SEQPACKET)
        if (endpoint.getsockopt(socket.SOL_SOCKET, socket.SO_TYPE) != socket.SOCK_SEQPACKET
                or endpoint.getsockname() != "" or endpoint.getpeername() != ""):
            return None
        peer = _CREDS.unpack(endpoint.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, _CREDS.size))
        if peer[:2] != (os.getppid(), os.geteuid()):
            return None
        endpoint.setblocking(False)
        os.close(inherited_fd)
        child = LocalDesktopOperationControl(endpoint, labels, coordinator, float(expires), stage)
        child._worker.start()
        endpoint = None
        return child
    except (OSError, RuntimeError):
        return None
    finally:
        if endpoint is not None:
            endpoint.close()


def open_local_operation_channel(*, enabled=False, confirmed=False, stage=None):
    """Return (supervisor context, only inherited child socket), or None.

    Do not pass this fd to any process except the exact trusted desktop child.
    Both sockets start non-inheritable. The already reserved stage connects
    independently through the unchanged generation channel.
    """
    if enabled is not True or confirmed is not True or not _supported():
        return None
    from mobile_coordinator_service import LoopbackCoordinator, StagedCoordinatorScope
    if (type(stage) is not StagedCoordinatorScope or type(stage._service) is not LoopbackCoordinator
            or stage._service._stage is not stage or stage._service._stage_control is None or not stage.live()):
        return None
    # Bounded commitments only, never retain a staged service or its reviews
    # (and indirectly its private text) in a process-wide registry.
    reservation = stage.expires, _commitment(stage._labels, stage._origin)
    with _RESERVE:
        now = monotonic()
        for old in tuple(_RESERVED):
            if now >= old[0]:
                del _RESERVED[old]
        if reservation in _RESERVED or len(_RESERVED) >= _LIMIT_STAGES or not stage.live():
            return None
        parent, child = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        parent.setblocking(False)
        _RESERVED[reservation] = True
    return LocalOperationSupervisor(parent, stage), child

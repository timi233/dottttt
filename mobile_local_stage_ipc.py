"""Linux same-launch anonymous control channel; generation and deadline only.

Trusted operator creates the pair for the exact supervised desktop executable.
The parent must close its duplicate child end after passing the fd. No
listener, named socket, credential, operation ID, prompt or reply in this
lane. The generation, same-kernel deadline and opaque scope commitment are
the only fields. Scopes are chosen independently, never from packets.
The existing desktop and coordinator operation verifiers remain mandatory.

Local cancellation is immediate; the peer detects EOF asynchronously. Do not
treat a local close as proof that a peer has completed remote retirement.
"""
from hashlib import sha256
from hmac import compare_digest
import os
import re
from select import select
import socket
from struct import Struct
import sys
from threading import Event, Lock, Thread
from time import monotonic


_FRAME = Struct("!4s16sQ32s")
_CREDS = Struct("3i")
_ACTIVATE, _ACCEPT = b"DDG1", b"DDA1"
_STEP, _ACK_SECONDS, _NS = .05, 3.0, 10 ** 9
_KEYS = ("deployment", "desktop", "device", "session", "workspace", "thread_id")
_ID, _HEX = re.compile(r"[A-Za-z0-9_-]{1,80}"), re.compile(r"[a-f0-9]{32}")


def _supported():
    return sys.platform.startswith("linux") and hasattr(socket, "SO_PEERCRED") and hasattr(socket, "SOCK_SEQPACKET")


def _labels(scope):
    if (type(scope) is not dict or scope.keys() != set(_KEYS)
            or any(type(key) is not str for key in scope)):
        return None
    values = tuple(scope[k] for k in _KEYS)
    return values if all(type(v) is str and pattern.fullmatch(v)
                         for v, pattern in zip(values, (_ID,) * 5 + (_HEX,))) else None


def _commitment(labels, origin):
    # All fields are fixed-position ASCII without NUL. This binds both
    # independently chosen scopes; it is NOT a secret or a permission token.
    return sha256(b"dot/local-native-stage/1\0" + b"\0".join(
        value.encode("ascii") for value in (*labels, origin))).digest()


def _receive(endpoint, deadline, live):
    # SEQPACKET keeps each record whole. EOF, short, oversize, unexpected
    # packets and timeouts cannot be interpreted as a valid partial ACK.
    try:
        while live():
            left = deadline - monotonic()
            if left <= 0:
                break
            if select((endpoint,), (), (), min(left, _STEP))[0]:
                packet = endpoint.recv(_FRAME.size + 1)
                return packet if len(packet) == _FRAME.size else None
    except (OSError, ValueError):
        pass
    return None


def _shutdown(endpoint):
    try:
        endpoint.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
    endpoint.close()


class LocalDesktopStage:
    """One trusted inherited child endpoint, consumed by the native runtime."""

    def __init__(self, endpoint, labels, origin, expires):
        self._endpoint, self._labels, self._origin, self._expires = endpoint, labels, origin, expires
        self._stop, self._gate = Event(), Lock()
        self._started = False

    @property
    def expires(self):
        return self._expires

    def live(self):
        return not self._stop.is_set() and monotonic() < self._expires

    def matches_scope(self, workspace, peer, coordinator, thread_id):
        from mobile_outbound_owner import DesktopOutboundPeer
        return (self.live() and coordinator == self._origin and type(peer) is DesktopOutboundPeer
                and self._labels == (peer.deployment, peer.desktop, peer.device, peer.session, workspace, thread_id))

    def activate(self, route, *, expires=None):
        from mobile_outbound_client import _ApprovedRoute
        from mobile_coordinator_mailbox import _timestamp
        with self._gate:
            if self._started:
                return False
            self._started = True
        if (type(route) is not _ApprovedRoute or not self.matches_scope(
                route.workspace, route.peer, self._origin, route.thread_id)
                or type(route.generation) is not str or not _HEX.fullmatch(route.generation)
                or not _timestamp(route.expires) or not _timestamp(expires)):
            self.cancel()
            return False
        deadline = min(expires, self._expires, route.expires)
        if monotonic() >= deadline:
            self.cancel()
            return False
        generation = bytes.fromhex(route.generation)
        try:
            commitment = _commitment(self._labels, self._origin)
            packet = _FRAME.pack(_ACTIVATE, generation, int(deadline * _NS), commitment)
            if self._endpoint.send(packet) == len(packet):
                ack = _receive(self._endpoint, min(deadline, monotonic() + _ACK_SECONDS), self.live)
                if ack is not None:
                    phase, echoed, stamp, proof = _FRAME.unpack(ack)
                    if (phase == _ACCEPT and echoed == generation and compare_digest(proof, commitment)
                            and monotonic() < stamp / _NS <= deadline and self.live()):
                        self._expires = stamp / _NS
                        Thread(target=self._watch, name="dot-stage-child-watch", daemon=True).start()
                        return self.live()
        except (OSError, RuntimeError, ValueError):
            pass
        self.cancel()
        return False

    def _watch(self):
        _receive(self._endpoint, self._expires, self.live)
        self.cancel()

    def signal_cancel(self):
        self._stop.set()  # No I/O or coordinator lock under runtime/store guards.

    def cancel(self):
        self.signal_cancel()
        _shutdown(self._endpoint)


def adopt_local_desktop_stage(*, enabled=False, confirmed=False, inherited_fd=None, scope=None,
                              coordinator=None, expires=None):
    """Trusted native composition only; this is not an env/CLI start switch."""
    if enabled is not True or confirmed is not True:
        return None
    from mobile_coordinator_mailbox import _timestamp
    from mobile_outbound_runtime import _ORIGIN
    labels = _labels(scope)
    if (not _supported() or type(inherited_fd) is not int or inherited_fd < 3
            or labels is None or type(coordinator) is not str or len(coordinator) > 269
            or not re.fullmatch(_ORIGIN.pattern + r":([1-9][0-9]{0,4})", coordinator)
            or int(coordinator.rsplit(":", 1)[-1]) > 65535 or not _timestamp(expires)
            or not monotonic() < expires <= monotonic() + 120):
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
        stage = LocalDesktopStage(endpoint, labels, coordinator, float(expires))
        endpoint = None  # The validated fd is now non-inheritable and owned.
        return stage
    except OSError:
        return None
    finally:
        if endpoint is not None:
            endpoint.close()


class _CoordinatorControl:
    def __init__(self, endpoint, stage):
        self._endpoint, self._stage = endpoint, stage
        self._stop = Event()
        self._worker = Thread(target=self._drive, name="dot-stage-parent", daemon=True)

    def _live(self):
        return not self._stop.is_set() and self._stage.live()

    def _watch(self, deadline):
        _receive(self._endpoint, deadline, self._live)
        self.close()

    def _drive(self):
        try:
            packet = _receive(self._endpoint, self._stage.expires, self._live)
            if packet is None:
                return
            phase, generation, stamp, proof = _FRAME.unpack(packet)
            deadline = min(stamp / _NS, self._stage.expires)
            commitment = _commitment(self._stage._labels, self._stage._origin)
            if (phase != _ACTIVATE or not compare_digest(proof, commitment)
                    or not monotonic() < deadline or not self._live()):
                return
            # Start the EOF fence before deriving the independent operation
            # verifier; that callback is trusted and runs outside service lock.
            watch = Thread(target=self._watch, args=(deadline,), name="dot-stage-parent-watch", daemon=True)
            watch.start()
            if (not self._stage._service._activate_local_generation(
                        self._stage, generation.hex(), deadline, control=self)
                    or not self._live() or monotonic() >= deadline):
                return
            ack = _FRAME.pack(_ACCEPT, generation, min(stamp, int(deadline * _NS)), commitment)
            if self._endpoint.send(ack) == len(ack):
                watch.join(max(0.0, deadline - monotonic()) + _STEP)
        except (OSError, RuntimeError, ValueError):
            pass
        finally:
            self.close()

    def __enter__(self):
        self._worker.start()
        return self

    def __exit__(self, *_):
        self.close()
        self._worker.join(_ACK_SECONDS)

    def close(self):
        self._stop.set()
        self._stage.signal_cancel()
        _shutdown(self._endpoint)
        self._stage.cancel()


def open_local_stage_channel(*, enabled=False, confirmed=False, stage=None):
    """Return (coordinator context, child socket), both non-inheritable.

    Use `with coordinator_context` and pass exactly child_socket.fileno() to
    the supervised native child (e.g. close_fds + pass_fds). Then close that
    extra child socket in the supervisor. Never forward it to other children.
    """
    if enabled is not True or confirmed is not True or not _supported():
        return None
    from mobile_coordinator_service import LoopbackCoordinator, StagedCoordinatorScope
    if (type(stage) is not StagedCoordinatorScope or type(stage._service) is not LoopbackCoordinator
            or stage._service._stage is not stage or not stage.live()):
        return None
    parent, child = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    parent.setblocking(False)
    control = _CoordinatorControl(parent, stage)
    if not stage._service._reserve_local_stage_control(stage, control):
        parent.close()
        child.close()
        return None
    return control, child

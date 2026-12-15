"""Native scope pinning for an *already authenticated* outbound channel.

This is neither enrollment nor a way to authenticate a phone. A trusted caller
supplies independent local configuration and the result of verifying the live
session, never labels from a poll, cookie, command line or web request. It must
retire the channel on disconnect or loss of authority. Each adapter connection
must still dial the approved port, validate TLS (including hostname), and supply
its actual peer DER.
A certificate pin alone does NOT establish SEND or original-reply rights.

No I/O, persistence, key material or automatic start. This is a cooperating
in-process boundary, not protection from arbitrary local Python code.
"""
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from hashlib import sha256
from hmac import compare_digest
import re
from threading import Lock
from time import monotonic

from mobile_outbound_client import _ApprovedRoute
from mobile_outbound_owner import DesktopOutboundPeer, _StoreRetirement
from mobile_outbound_runtime import _ORIGIN, _matches
from mobile_outbound_turn import _ID, _THREAD


_PIN = re.compile(r"[0-9a-f]{64}")
_MAX_SECONDS = 300
_MAX_CERT_BYTES = 64 * 1024


@dataclass(frozen=True, slots=True, repr=False, eq=False)
class OutboundIdentityPin:
    """Trusted local expectation. Not received from the coordinator."""
    peer: DesktopOutboundPeer
    workspace: str
    coordinator: str
    server_sha256: str
    port: int = field(kw_only=True)  # Independently expected HTTPS authority.


class _Lifetime:
    def __init__(self):
        self.gate = Lock()
        self.store = _StoreRetirement()
        self.retired = self.store.retired
        self.claimed = False
        self.route = None


@dataclass(frozen=True, slots=True, repr=False, eq=False)
class AuthenticatedChannel:
    """One native authentication result. expires uses the LOCAL monotonic clock."""
    peer: DesktopOutboundPeer
    workspace: str
    coordinator: str
    expires: float
    server_der: bytes
    port: int = field(kw_only=True)  # Actual independently verified port.
    _life: _Lifetime = field(default_factory=_Lifetime, init=False)

    def disconnect(self):
        """May be signalled independently, even before binding."""
        self._life.retired.set()


def _scope(value):
    peer = value.peer
    if (type(peer) is not DesktopOutboundPeer
            or type(value.port) is not int or not 1 <= value.port <= 65535
            or not _matches(_ORIGIN, value.coordinator, 261)
            # A numeric final label can be interpreted as an IP, not a DNS SNI.
            or not re.search("[a-z]", value.coordinator.rsplit(".", 1)[-1])
            or not all(_matches(_ID, label, 80) for label in (
                peer.deployment, peer.desktop, peer.device, peer.session, value.workspace))):
        return None
    return peer.deployment, peer.desktop, peer.device, value.workspace, value.coordinator, value.port, peer.session


def _pinned(digest, der):
    return (type(der) is bytes and 0 < len(der) <= _MAX_CERT_BYTES
            and compare_digest(sha256(der).hexdigest(), digest))


@dataclass(frozen=True, slots=True, repr=False, eq=False, init=False)
class BoundOutboundIdentity:
    """A single connection and, after the first check, one exact approved route."""
    peer: DesktopOutboundPeer
    _pin: OutboundIdentityPin
    _channel: AuthenticatedChannel
    _started: float

    def __init__(self, *, expected, channel):
        if type(expected) is not OutboundIdentityPin or type(channel) is not AuthenticatedChannel:
            raise ValueError("unverified outbound context")
        with channel._life.gate:
            now = monotonic()
            scope = _scope(expected)
            if (channel._life.claimed or channel._life.retired.is_set()
                    or scope is None or scope != _scope(channel)
                    or not _matches(_PIN, expected.server_sha256, 64)
                    or not _pinned(expected.server_sha256, channel.server_der)
                    or type(channel.expires) is not float or not now < channel.expires <= now + _MAX_SECONDS):
                raise ValueError("invalid or stale outbound context")
            channel._life.claimed = True
            # Neither caller's peer object can be substituted in a later review.
            object.__setattr__(self, "peer", replace(expected.peer))
            object.__setattr__(self, "_pin", expected)
            object.__setattr__(self, "_channel", channel)
            object.__setattr__(self, "_started", now)

    @property
    def workspace(self):
        return self._pin.workspace

    @property
    def coordinator(self):
        return self._pin.coordinator

    @property
    def port(self):
        return self._pin.port

    @property
    def server_sha256(self):
        return self._pin.server_sha256

    @property
    def expires(self):
        return self._channel.expires

    def live(self):
        """Nonblocking UI status, never a delivery permit."""
        life = self._channel._life
        now, route = monotonic(), life.route
        if not self._started <= now < self.expires or (route is not None and not now < route.expires):
            self.retire()
        return not life.retired.is_set()

    def current(self, channel):
        return channel is self._channel and self.live()

    def retire(self):
        """Stop new handoffs without waiting for one already admitted."""
        self._channel.disconnect()

    def revoke(self):
        """Retire, then drain admitted store calls and handoffs. No network here."""
        self.retire()
        with self._channel._life.gate:
            self._channel._life.route = None
        self._channel._life.store.drain()

    disconnect = close = revoke

    def rotate(self, *, expected, channel):
        """Retire first, even on failure. Rotation needs fresh auth and approval."""
        with self._channel._life.gate:
            if not self.live():
                return None
            self.retire()
            self._channel._life.route = None
        self._channel._life.store.drain()
        if type(expected) is not OutboundIdentityPin:
            return None
        before, after = _scope(self._pin), _scope(expected)
        if after is None or before[:-1] != after[:-1] or before[-1] == after[-1]:
            return None
        return bind_outbound_identity(enabled=True, expected=expected, channel=channel)

    def _accept(self, route, server_der, *, first):
        life = self._channel._life
        if (type(route) is _ApprovedRoute and route.peer is self.peer
                and _matches(_ID, route.workspace, 80) and route.workspace == self.workspace
                and _matches(_THREAD, route.thread_id, 32) and _matches(_THREAD, route.generation, 32)
                and type(route.expires) is float and monotonic() < route.expires < float("inf")
                and (life.route is route or (first and life.route is None))
                and _pinned(self.server_sha256, server_der) and not life.retired.is_set()):
            life.route = route
            return self.live()
        self.retire()
        return False

    def check(self, route, server_der):
        """Check before disclosure and after polling. Any mismatch is terminal."""
        with self._channel._life.gate:
            return self._accept(route, server_der, first=True)

    @contextmanager
    def handoff(self, route, server_der):
        """Only for a synchronous local take on the already checked route.

        No network, model, re-entry or waiting on another thread in this block.
        A racing revoke either prevents entry or drains this take. Bytes already
        released to the adapter cannot be recalled. This is NOT phone receipt.
        """
        with self._channel._life.gate:
            if self._accept(route, server_der, first=False):
                try:
                    yield True
                except BaseException:
                    self.retire()
                    raise
                return
        yield False


def bind_outbound_identity(*, enabled=False, expected=None, channel=None):
    """Fail closed. No fallback to labels from a peer or an older binding."""
    if enabled is not True:
        return None
    try:
        return BoundOutboundIdentity(expected=expected, channel=channel)
    except ValueError:
        return None

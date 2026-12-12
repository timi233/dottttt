"""Isolated state-machine fixture, NOT a transport, authenticator, or relay service.

All identities below are opaque objects supplied by a mutually trusted test
harness. No network, credential issuance, authentication, encryption, data
persistence, actual desktop storage, or model/tools run here. A coordinator
operator could read the messages; separate TLS legs would not imply E2EE.

The desktop may report a local save. The fixture does not verify disk writes
or promise exactly-once model computation across coordinator restarts. A real
desktop must independently authorize and durably fence the same operation.
The scheduler calls tick() when an otherwise idle clock moves. Erasing
references is not a secure memory wipe and cannot retract a returned copy.
"""
from dataclasses import dataclass
from enum import Enum
from hashlib import sha256
import re
from threading import Lock
from unicodedata import category


LEASE_SECONDS = 10
HEARTBEAT_SECONDS = 3  # Intended fixture cadence, not an internally scheduled task.
GRANT_SECONDS = 120   # Fixture scope lifetime, not an invitation or login lifetime.
TURN_SECONDS = 30
MAX_TEXT_CHARS = 8_000
MAX_TEXT_BYTES = 32 * 1024
_ID = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")


@dataclass(frozen=True, repr=False, slots=True)
class FixtureScope:
    workspace: str
    device: str
    thread: str
    turn: str


@dataclass(frozen=True, repr=False, slots=True)
class FixtureIdentities:
    """Identity-verifier output for the harness only. Not wire credentials."""
    owner: object
    desktop: object
    phone: object


class State(Enum):
    OFFLINE = "offline"
    IDLE = "idle"
    WAITING = "waiting"           # coordinator holds input, no desktop receipt
    UNCONFIRMED = "unconfirmed"   # desktop claimed; durable save not confirmed
    RETRYABLE = "retryable"       # known not claimed, original body must be resubmitted
    PROCESSING = "processing"    # trusted desktop reported a save
    UNKNOWN = "unknown"          # possibly received; never dispatch again
    REPLY = "reply"              # live receipt available, not yet confirmed read
    ACKNOWLEDGED = "acknowledged"
    FAILED = "failed"            # trusted desktop reported no reply
    EXPIRED = "expired"          # expired before claim
    DENIED = "denied"            # no information about another scope


@dataclass(frozen=True, slots=True)
class View:
    state: State
    desktop_online: bool


@dataclass(frozen=True, repr=False, slots=True)
class PhoneConnection:
    link: object
    view: View


@dataclass(frozen=True, repr=False, slots=True)
class Dispatch:
    claim: object
    text: str


@dataclass(frozen=True, repr=False, slots=True)
class Receipt:
    ticket: object
    text: str


_DENIED = View(State.DENIED, False)


def _valid_scope(value):
    if type(value) is not FixtureScope:
        return False
    return all(type(field) is str and len(field) <= 64 and _ID.fullmatch(field)
               for field in (value.workspace, value.device, value.thread, value.turn))


def _as_text(value):
    # No serializable options, suffix, tool or resource fields. Valid text
    # remains literal even if it looks like a URL or command.
    if (type(value) is not str or not 1 <= len(value) <= MAX_TEXT_CHARS or not value.strip()
            or any(c not in "\r\n\t" and category(c) in {"Cc", "Cf", "Cs", "Zl", "Zp"} for c in value)):
        return None
    raw = value.encode("utf-8")
    return raw if len(raw) <= MAX_TEXT_BYTES else None


class _Fixture:
    """One fixed scope (including the operation ID) and one ephemeral slot.

    A phone reconnect must provide a fresh opaque fixture link. The old
    link cannot submit, inspect, acknowledge, or disconnect its successor.
    To avoid replay across revocation, any accepted turn is permanently
    retired for this fixture when its consent ends. A consent change before
    the first submit may keep the same selected turn with entirely new
    authorities. A live expiry/disconnect before claim allows original-only
    retry, but a lease loss after a claim is not a retryable dispatch.
    """
    def __init__(self, scope, identities, clock):
        self._scope, self._identities, self._clock = scope, identities, clock
        self._lock = Lock()
        self._now = 0
        self._closed = self._retired = False
        self._generation = self._desktop = self._claim = self._ticket = None
        self._phone_link = None
        self._authorized_until = self._desktop_until = self._turn_until = 0
        self._phase = State.IDLE
        self._fingerprint = self._text = self._reply = None
        self._read = self._started = False

    def _erase_content(self):
        self._text = self._reply = self._claim = self._ticket = None
        self._read = self._started = False

    def _drop_grant(self):
        self._retired = self._retired or self._fingerprint is not None
        self._generation = self._desktop = self._fingerprint = None
        self._phone_link = None
        self._authorized_until = self._desktop_until = self._turn_until = 0
        self._phase = State.IDLE
        self._erase_content()

    def _link_lost(self):
        if self._phase is State.WAITING:
            self._phase = State.RETRYABLE
        elif self._phase in (State.UNCONFIRMED, State.PROCESSING, State.REPLY):
            self._phase = State.UNKNOWN
        self._erase_content()

    def _step(self):
        # Called under the fixture lock. clock is a trusted, pure synthetic
        # callable. Invalid or decreasing time permanently fails closed.
        if self._closed:
            return False
        try:
            now = self._clock()
        except Exception:
            now = None
        if type(now) is not int or not self._now <= now < 2**62:
            self._closed = True
            self._drop_grant()
            return False
        self._now = now
        if self._generation is not None and now >= self._authorized_until:
            self._drop_grant()
            return True
        if self._desktop is not None and now >= self._desktop_until:
            self._desktop = None
            self._desktop_until = 0
            self._link_lost()
        if self._fingerprint is not None and now >= self._turn_until:
            if self._phase in (State.WAITING, State.RETRYABLE):
                self._phase = State.EXPIRED
            elif self._phase in (State.UNCONFIRMED, State.PROCESSING, State.REPLY):
                self._phase = State.UNKNOWN
            self._erase_content()
        return True

    def _match(self, identity, role, scope, generation):
        return (identity is role and _valid_scope(scope) and scope == self._scope
                and self._generation is not None and generation is self._generation)

    def _phone(self, identity, scope, generation, link):
        return (self._match(identity, self._identities.phone, scope, generation)
                and self._phone_link is not None and self._phone_link is link)

    def _desk(self, identity, scope, generation, lease):
        return (self._match(identity, self._identities.desktop, scope, generation)
                and self._desktop is not None and lease is self._desktop)

    def _view(self):
        online = self._desktop is not None
        return View(State.OFFLINE if self._phase is State.IDLE and not online else self._phase, online)

    def tick(self):
        """Run expiry with no returned scope, payload, or diagnostic data."""
        with self._lock:
            self._step()

    def grant(self, owner, scope, *, confirmed=False):
        with self._lock:
            if (not self._step() or owner is not self._identities.owner or not _valid_scope(scope)
                    or scope != self._scope or confirmed is not True or self._retired
                    or self._generation is not None):
                return None
            self._generation = object()
            self._authorized_until = self._now + GRANT_SECONDS
            return self._generation

    def revoke(self, owner, scope, generation, *, confirmed=False):
        with self._lock:
            if (not self._step() or confirmed is not True
                    or not self._match(owner, self._identities.owner, scope, generation)):
                return False
            self._drop_grant()
            return True

    def close(self, owner, *, confirmed=False):
        with self._lock:
            if owner is not self._identities.owner or confirmed is not True:
                return False
            self._closed = True
            self._drop_grant()
            return True

    def desktop_connect(self, desktop, scope, generation):
        with self._lock:
            if (not self._step() or not self._match(desktop, self._identities.desktop, scope, generation)
                    or self._desktop is not None):
                return None
            self._desktop = object()
            self._desktop_until = self._now + LEASE_SECONDS
            return self._desktop

    def heartbeat(self, desktop, scope, generation, lease):
        with self._lock:
            if not self._step() or not self._desk(desktop, scope, generation, lease):
                return False
            self._desktop_until = self._now + LEASE_SECONDS
            return True

    def desktop_disconnect(self, desktop, scope, generation, lease):
        with self._lock:
            if not self._step() or not self._desk(desktop, scope, generation, lease):
                return False
            self._desktop = None
            self._desktop_until = 0
            self._link_lost()
            return True

    def phone_connect(self, phone, scope, generation):
        with self._lock:
            if (not self._step() or not self._match(phone, self._identities.phone, scope, generation)
                    or self._phone_link is not None):
                return None
            self._phone_link = object()
            return PhoneConnection(self._phone_link, self._view())

    def phone_disconnect(self, phone, scope, generation, link):
        with self._lock:
            if not self._step() or not self._phone(phone, scope, generation, link):
                return False
            self._phone_link = None
            self._link_lost()
            return True

    def status(self, phone, scope, generation, link):
        with self._lock:
            if not self._step() or not self._phone(phone, scope, generation, link):
                return _DENIED
            return self._view()

    def submit(self, phone, scope, generation, link, text):
        with self._lock:
            if not self._step() or not self._phone(phone, scope, generation, link):
                return _DENIED
            raw = _as_text(text)
            if raw is None:
                return _DENIED
            fingerprint = sha256(raw).digest()  # Equality for retries only, not authentication/encryption.
            if self._fingerprint is not None and fingerprint != self._fingerprint:
                return _DENIED
            if self._desktop is not None and self._phase in (State.IDLE, State.RETRYABLE):
                if self._fingerprint is None:
                    self._fingerprint = fingerprint
                    self._turn_until = self._now + TURN_SECONDS
                self._text = text
                self._phase = State.WAITING
            # No desktop lease => no new admission, slot, or offline queue.
            return self._view()

    def claim(self, desktop, scope, generation, lease):
        with self._lock:
            if (not self._step() or not self._desk(desktop, scope, generation, lease)
                    or self._phase is not State.WAITING or self._phone_link is None):
                return None
            self._claim = object()
            out = Dispatch(self._claim, self._text)
            self._text = None
            self._phase = State.UNCONFIRMED
            return out

    def _active_claim(self, desktop, scope, generation, lease, claim):
        return (self._phone_link is not None and self._desk(desktop, scope, generation, lease)
                and self._claim is not None and self._claim is claim)

    def confirm_saved(self, desktop, scope, generation, lease, claim):
        """The mutually trusted fixture desktop reports a save, not mere receipt."""
        with self._lock:
            if (not self._step() or not self._active_claim(desktop, scope, generation, lease, claim)
                    or self._phase is not State.UNCONFIRMED):
                return False
            self._phase = State.PROCESSING
            return True

    def begin_model(self, desktop, scope, generation, lease, claim):
        """Last pre-call gate. No callback/model runs under the fixture lock."""
        with self._lock:
            if (not self._step() or not self._active_claim(desktop, scope, generation, lease, claim)
                    or self._phase is not State.PROCESSING or self._started):
                return False
            self._started = True
            return True

    def finish(self, desktop, scope, generation, lease, claim, reply):
        """Accept one bounded completion only if current in the lock."""
        with self._lock:
            if (not self._step() or not self._active_claim(desktop, scope, generation, lease, claim)
                    or self._phase is not State.PROCESSING or not self._started):
                return False
            if reply is not None and _as_text(reply) is None:
                return False
            self._erase_content()
            if reply is None:
                self._phase = State.FAILED
            else:
                self._reply, self._ticket = reply, object()
                self._phase = State.REPLY
            return True

    def read(self, phone, scope, generation, link):
        with self._lock:
            if (not self._step() or not self._phone(phone, scope, generation, link)
                    or self._desktop is None or self._phase is not State.REPLY):
                return None
            self._read = True
            return Receipt(self._ticket, self._reply)

    def acknowledge(self, phone, scope, generation, link, receipt):
        with self._lock:
            if (not self._step() or not self._phone(phone, scope, generation, link)
                    or self._phase is not State.REPLY or not self._read or self._ticket is not receipt):
                return False
            self._erase_content()
            self._phase = State.ACKNOWLEDGED
            return True


def open_fixture(*, enabled=False, scope=None, verified=None, clock=None):
    """Create one fixture with known verified roles, not a default app path."""
    if enabled is not True or not _valid_scope(scope) or type(verified) is not FixtureIdentities or not callable(clock):
        return None
    roles = (verified.owner, verified.desktop, verified.phone)
    if any(type(role) is not object for role in roles) or len(set(roles)) != 3:
        return None
    return _Fixture(scope, verified, clock)

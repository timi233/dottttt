"""One verified handset TLS request; not a credential, cookie or grant.

Opt-in owned listener seam only. The trusted adapter passes the actual
server-side connection, a fixed action already parsed there, and its original
monotonic request deadline. Never construct actions from claimed auth fields.
A fresh registered handshake is consumed once. Each authorization point needs
a separately trusted durable join of the exact current handset epoch, desktop
epoch and paired scope. A raw witness or saved principal is never authority.

A take can cover only a synchronous local action or final bounded egress,
with the join held throughout. No blocking socket work or model under it.
Successful mutation means the authorization fence completed cleanly, NOT
that a queue, provider or reply receipt succeeded. No network listener,
certificate provision, stock adapter change or automatic operation here.
"""
from contextlib import ExitStack, contextmanager, suppress
from dataclasses import dataclass
from enum import Enum
import os
from pathlib import Path
import ssl
from threading import Lock, current_thread
from time import monotonic, time
from weakref import WeakKeyDictionary, WeakSet

from mobile_enrolled_phone_identity import (
    EnrolledPhonePin, EnrolledPhonePrincipal, _PhoneVerifier, _listener_issuer, _REFUSED,
)
from mobile_first_party_chat import REPLY_ROUTE, SEND_ROUTE
from mobile_first_party_send_bootstrap import BOOTSTRAP_ROUTE
from mobile_readonly_protocol import CLAIM_ROUTE, CLEAR_INVALID_ROUTE, REDEEM_ROUTE


_CAP, _SECONDS = 16, 5.0
ENROLLED_TEXT_REQUEST_LIMIT = 13_000
_ATTEMPTED = WeakSet()
_ATTEMPT_LOCK = Lock()


class PhoneRequestAction(Enum):
    PAIR_CLAIM = CLAIM_ROUTE
    PAIR_REDEEM = REDEEM_ROUTE
    PAIR_CONFIRM = "/api/mobile/pair/confirm"
    ENROLLED_PAIR_PAGE = "/mobile/enrolled/pair/"
    ENROLLED_PAIR_SCRIPT = "/mobile/enrolled/pair/mobile_enrolled_pairing_presenter.mjs"
    ENROLLED_PAIR_READINESS = "/mobile/enrolled/pair/mobile_enrolled_conversation_readiness.mjs"
    ENROLLED_PAIR_CONTROLLER = "/mobile/enrolled/pair/mobile_enrolled_pairing_completion.mjs"
    ENROLLED_PAIR_TEXT = "/mobile/enrolled/pair/mobile_enrolled_text_panel.mjs"
    ENROLLED_PAIR_TEXT_CONTROLLER = "/mobile/enrolled/pair/mobile_enrolled_text_turn.mjs"
    ENROLLED_PAIR_HISTORY = "/mobile/enrolled/pair/mobile_enrolled_history_reader.mjs"
    ENROLLED_PAIR_STYLE = "/mobile/enrolled/pair/mobile_first_party_pair.css"
    PAIR_CLEAR = CLEAR_INVALID_ROUTE
    BOOTSTRAP = BOOTSTRAP_ROUTE
    ENROLLED_BOOTSTRAP = "/api/mobile/enrolled/chat/bootstrap"
    ENROLLED_HISTORY_BOOTSTRAP = "/api/mobile/enrolled/history/bootstrap"
    ENROLLED_HISTORY_READ = "/api/mobile/enrolled/history/read"
    ENROLLED_SEND = "/api/mobile/enrolled/chat/send"
    ENROLLED_REPLY = "/api/mobile/enrolled/chat/reply"
    SEND = SEND_ROUTE
    REPLY = REPLY_ROUTE
    ACK = "/api/mobile/chat/ack"


ENROLLED_PAIRING_ASSET_ACTIONS = frozenset((
    PhoneRequestAction.ENROLLED_PAIR_PAGE, PhoneRequestAction.ENROLLED_PAIR_SCRIPT,
    PhoneRequestAction.ENROLLED_PAIR_CONTROLLER, PhoneRequestAction.ENROLLED_PAIR_STYLE,
    PhoneRequestAction.ENROLLED_PAIR_HISTORY, PhoneRequestAction.ENROLLED_PAIR_TEXT,
    PhoneRequestAction.ENROLLED_PAIR_TEXT_CONTROLLER,
    PhoneRequestAction.ENROLLED_PAIR_READINESS,
))


class PhoneRequestPhase(Enum):
    MUTATION = "mutation"
    FINALIZATION = "finalization"


@dataclass(frozen=True, slots=True, eq=False, repr=False, weakref_slot=True)
class EnrolledPhoneRequestProof:
    principal: EnrolledPhonePrincipal
    action: PhoneRequestAction
    deadline: float


@dataclass(frozen=True, slots=True, repr=False, eq=False)
class PhoneRequestEpoch:
    """Input only to the owner-supplied durable join while a take is active."""

    directory: Path
    pin: EnrolledPhonePin
    epoch: bytes
    principal: EnrolledPhonePrincipal
    _owner: object = None
    _proof: object = None
    _thread: object = None

    def live_for(self, verifier):
        """Native join hint: exact, in-progress local witness; no DB checks here."""
        return (type(self._owner) is _PhoneRequestGate and self._thread is current_thread()
                and self._owner._epoch_live(self, verifier))


@dataclass(slots=True, repr=False)
class _Request:
    connection: object
    witness: PhoneRequestEpoch
    valid_from: int
    valid_until: int
    latest: float
    state: str = "captured"
    current: PhoneRequestEpoch | None = None


class _PhoneRequestGate:
    def __init__(self, verifier):
        self._verifier, self._pid = verifier, os.getpid()
        self._gate = Lock()
        self._closed = False
        self._requests = WeakKeyDictionary()

    def _wire(self, connection):
        verifier = self._verifier
        try:
            return (type(connection) in (ssl.SSLObject, ssl.SSLSocket)
                    and (type(connection) is ssl.SSLObject or connection.fileno() >= 0)
                    and connection.context is verifier._tls and connection.server_side
                    and connection.version() == "TLSv1.3" and connection.session_reused is False
                    and _listener_issuer(verifier._tls) == verifier._issuer)
        except _REFUSED + (AttributeError,):
            return False

    def capture_request(self, connection, *, action=None, deadline=None, same_principal=None):
        """Consume this exact actual connection, or nothing. Do not retry failure."""
        if self._pid != os.getpid() or not self._wire(connection):
            return None
        with _ATTEMPT_LOCK:
            if connection in _ATTEMPTED:
                return None
            _ATTEMPTED.add(connection)
        now = monotonic()
        if (type(action) is not PhoneRequestAction or type(deadline) is not float
                or not now < deadline <= now + _SECONDS):
            return None
        with self._gate:
            if self._closed:
                return None
            for old in tuple(self._requests):
                if not now < old.deadline:
                    self._requests.pop(old, None)
            if len(self._requests) >= _CAP:
                return None
        owner = self._verifier
        with owner.admission(connection, same_principal=same_principal) as principal:
            if type(principal) is not EnrolledPhonePrincipal:
                return None
            try:
                cert = connection.getpeercert()
                start, end = (ssl.cert_time_to_seconds(cert[name]) for name in ("notBefore", "notAfter"))
            except _REFUSED + (KeyError, AttributeError, OverflowError):
                return None
            witness = PhoneRequestEpoch(owner._directory, owner._pin, owner._epoch, principal)
            proof = EnrolledPhoneRequestProof(principal, action, deadline)
            with self._gate:
                if (self._closed or not monotonic() < deadline or len(self._requests) >= _CAP
                        or not start <= time() < end):
                    return None
                self._requests[proof] = _Request(connection, witness, start, end, monotonic())
                return proof

    def _start(self, proof, connection, action, principal, phase, durable_guard):
        if self._pid != os.getpid() or type(proof) is not EnrolledPhoneRequestProof:
            return None
        with self._gate:
            record = self._requests.get(proof)
            if record is None:
                return None
            expected = ("captured" if phase is PhoneRequestPhase.MUTATION else
                        "mutated" if phase is PhoneRequestPhase.FINALIZATION else None)
            if (self._closed or record.state != expected or record.connection is not connection
                    or proof.action is not action or proof.principal is not principal
                    or not callable(durable_guard) or not self._live(proof, record)):
                self._requests.pop(proof, None)
                return None
            prior = record.witness
            record.state = "taking"
            record.current = PhoneRequestEpoch(prior.directory, prior.pin, prior.epoch, prior.principal,
                                               self, proof, current_thread())
            return record

    def _live(self, proof, record):
        now = monotonic()
        if (not record.latest <= now < proof.deadline or not record.valid_from <= time() < record.valid_until
                or not self._wire(record.connection)):
            return False
        record.latest = now
        return True

    def _epoch_live(self, witness, verifier):
        if (verifier is not self._verifier or self._pid != os.getpid()
                or type(witness._proof) is not EnrolledPhoneRequestProof):
            return False
        with self._gate:
            record = self._requests.get(witness._proof)
            return (not self._closed and record is not None and record.current is witness
                    and record.state == "taking" and self._live(witness._proof, record))

    @contextmanager
    def take_request(self, proof, *, connection=None, action=None, phase=None, principal=None,
                     durable_guard=None):
        """Consume one phase; yield exact principal only under a live durable join.

        The owner callback must return a contextmanager that verifies the joined
        scope using the current registry state, yielding literal True while that
        authoritative transaction remains held. Never release an old result
        separately later. Mutation then finalization; failure consumes both.
        """
        record = self._start(proof, connection, action, principal, phase, durable_guard)
        if record is None:
            yield None
            return
        allowed = caller_failed = False
        try:
            with ExitStack() as joined:
                try:
                    live = joined.enter_context(durable_guard(record.current))
                    with self._gate:
                        ready = (live is True and not self._closed and self._requests.get(proof) is record
                                 and self._live(proof, record))
                except Exception:
                    ready = False
                if not ready:
                    # Nothing authorized; release even a refusing guard before
                    # yielding denial. The caller may send a fixed error.
                    with suppress(Exception):
                        joined.close()
                    yield None
                    return
                try:
                    yield proof.principal
                except BaseException:
                    caller_failed = True
                    raise
            allowed = not caller_failed
        finally:
            with self._gate:
                if self._requests.get(proof) is record:
                    record.current = None
                    if allowed and phase is PhoneRequestPhase.MUTATION and self._live(proof, record):
                        record.state = "mutated"
                    else:
                        self._requests.pop(proof, None)

    def close(self):
        """Drop local proofs. Not a durable revoke or receipt; no I/O."""
        if self._pid == os.getpid():
            with self._gate:
                self._closed = True
                self._requests.clear()


def open_enrolled_phone_request_gate(*, enabled=False, verifier=None):
    """Construct an opt-in gate for an existing independently verified listener."""
    return _PhoneRequestGate(verifier) if enabled is True and type(verifier) is _PhoneVerifier else None

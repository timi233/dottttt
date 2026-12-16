"""Optional local pairing seam for one already enrolled phone and desktop.

Owner methods are native-only; caller independently confirms the displayed code.
This module owns no sockets, credential issuance, chat, or default route. Return
values are bounded local response takes, not permission to enqueue later: an
eventual host must separately fence the actual TLS handoff. A lost response is
not a retryable redeem. Use only a dedicated, initially empty private store, not
one mounted by stock routes. No automatic recovery/reuse after process restart.
"""
from base64 import urlsafe_b64encode
from contextlib import ExitStack, closing, contextmanager
from hashlib import sha256
from hmac import compare_digest
import json
import os
from secrets import token_bytes
import sqlite3
from threading import Lock
from time import monotonic

from mobile_coordinator_device_proof import _DesktopVerifier, _issuer, _REGISTRY as _DESKTOP_DB
from mobile_enrolled_phone_identity import (
    PhoneListenerTrustProfile, _PhoneVerifier, _REGISTRY as _PHONE_DB, _listener_issuer,
)
from mobile_enrolled_phone_joined import _pin, _same_bytes, _REFUSED, open_enrolled_phone_joined
from mobile_enrolled_phone_request import (
    PhoneRequestAction as Action, PhoneRequestPhase as Phase, open_enrolled_phone_request_gate,
)
from mobile_pairing_owner import OwnerComparison, OwnerInvitation, PairedPhone
from mobile_readonly_protocol import (
    TrustedMobileEndpoint, _DENIED, _fields, _fetch_fields, _same_origin_fetch, _pair_secret, _reply,
)
from mobile_sessions import (
    MobileSessionStore, SessionSecrets, INVITE_TTL_S, ABSOLUTE_SESSION_TTL_S, IDLE_SESSION_TTL_S, _digest,
)


ENROLLED_COOKIE = "__Host-dot-mobile-enrolled"


class _Decline(ValueError):
    pass


def _token():
    return urlsafe_b64encode(token_bytes(32)).decode("ascii").rstrip("=")


class _EnrolledPairing:
    def __init__(self, *, endpoint, phone, listener, desktop, sessions, sources):
        self.endpoint, self._phone, self._listener = endpoint, phone, listener
        self._desktop, self._sessions, self._sources = desktop, sessions, sources
        self._pid, self._lock, self._closed = os.getpid(), Lock(), False
        self._phone_pin, self._desktop_pin = phone._pin, desktop._pin
        self._phone_epoch, self._desktop_epoch = phone._epoch, desktop._key
        self._principal = phone._handle
        self._commitment = sha256(b"dot-enrolled-pair-v1:" + phone._epoch + desktop._key).digest()
        self._gate = open_enrolled_phone_request_gate(enabled=True, verifier=phone)
        self._invite = self._claim = self._shown = self._paired = self._joined = None
        self._approved = False
        self._transport = None
        self._handles = None

    def _same_sources(self, active):
        return (self._sources[0].current() and self._sessions._path == self._sources[0].path
                and self._sessions._scope == self._phone_pin.workspace
                and (not active or (all(s.current() for s in self._sources[1:])
                     and self._phone._directory / _PHONE_DB == self._sources[1].path
                     and self._desktop._directory / _DESKTOP_DB == self._sources[2].path)))

    def _active(self, db):
        p, d = self._phone_pin, self._desktop_pin
        return (self._phone._pin is p and self._phone._handle is self._principal and self._desktop._pin is d
                and self._phone._epoch == self._phone_epoch and self._desktop._key == self._desktop_epoch
                and _listener_issuer(self._phone._tls) == self._phone._issuer == self._listener._issuer
                and self._phone._tls is self._listener._context
                and _issuer(self._desktop._tls) == self._desktop._issuer
                and self._listener._desktop_issuer_sha256 == sha256(self._desktop._issuer).hexdigest()
                and db.execute("""SELECT 1 FROM handset.phone_enrollment WHERE one=1 AND deployment=?
                    AND desktop=? AND workspace=? AND handset=? AND origin=? AND leaf=?
                    AND issuer=? AND epoch=? AND revoked=0""",
                    (p.deployment, p.desktop, p.workspace, p.handset, p.origin, bytes.fromhex(p.client_sha256),
                     bytes.fromhex(p.issuer_sha256), self._phone_epoch)).fetchall() == [(1,)]
                and db.execute("""SELECT 1 FROM desktop.enrolled WHERE one=1 AND deployment=? AND desktop=?
                    AND workspace=? AND digest=? AND enrollment=? AND revoked=0""",
                    (d.deployment, d.desktop, d.workspace, bytes.fromhex(d.client_sha256),
                     self._desktop_epoch)).fetchall() == [(1,)])

    @contextmanager
    def _tx(self, *, active=True):
        # Sole database with writes: SessionStore main. Attached enrollment
        # databases only reserve both authorities; never commit across files.
        if self._closed or os.getpid() != self._pid or not self._same_sources(active):
            raise _Decline
        now = self._sessions._read_clock() if active else None
        with closing(sqlite3.connect(self._sources[0].uri, uri=True, timeout=0, isolation_level=None)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            expected = {"main": str(self._sources[0].path)}
            if active:
                db.execute("ATTACH DATABASE ? AS handset", (self._sources[1].uri,))
                db.execute("ATTACH DATABASE ? AS desktop", (self._sources[2].uri,))
                expected.update(handset=str(self._sources[1].path), desktop=str(self._sources[2].path))
            if {schema: file for _, schema, file in db.execute("PRAGMA database_list")} != expected:
                raise _Decline
            db.execute("BEGIN IMMEDIATE")
            if not self._same_sources(active):
                raise _Decline
            if active:
                row = db.execute("SELECT workspace,last_time FROM main.mobile_meta WHERE one=1").fetchone()
                if row is None or row[0] != self._sessions._scope or type(row[1]) is not int or row[1] > now:
                    raise _Decline
                if not self._active(db):
                    raise _Decline
            yield db, now
            if not self._same_sources(active) or active and not self._active(db):
                raise _Decline
            db.commit()

    def _initialize(self):
        with self._tx() as (db, _):
            if any(db.execute(f"SELECT 1 FROM main.{table} LIMIT 1").fetchone() for table in
                   ("mobile_pair", "mobile_device", "mobile_cookie_reset")):
                raise _Decline
            # Unconditional CREATE deliberately refuses reuse of a prepared
            # file, even when it holds no surviving cookie.
            db.execute("""CREATE TABLE main.mobile_enrolled_binding(
                one INTEGER PRIMARY KEY CHECK(one=1), authority BLOB NOT NULL,
                device_id TEXT, session_digest BLOB, pending_until INTEGER)""")
            db.execute("INSERT INTO main.mobile_enrolled_binding VALUES (1, ?, NULL, NULL, NULL)",
                       (self._commitment,))

    def _reset(self):
        self._invite = self._claim = self._shown = None
        self._approved = False

    def _pending(self, now):
        if self._invite is not None and now < self._invite[1] and monotonic() < self._invite[2]:
            return bool(self._claim and self._shown)
        self._reset()
        return False

    def new_invitation(self, *, confirmed=False):
        if confirmed is not True or os.getpid() != self._pid:
            return None
        with self._lock:
            try:
                if self._paired is not None:
                    return None
                secret = _token()
                with self._tx() as (db, now):
                    db.execute("UPDATE main.mobile_meta SET last_time=? WHERE one=1", (now,))
                self._reset()
                self._invite = (_digest("invite", secret), now + INVITE_TTL_S, monotonic() + INVITE_TTL_S)
                return OwnerInvitation(secret)
            except _REFUSED:
                return None

    def pending_comparison(self):
        if os.getpid() != self._pid:
            return None
        with self._lock:
            try:
                with self._tx() as (_, now):
                    return self._shown if self._pending(now) and not self._approved else None
            except _REFUSED:
                return None

    def approve(self, shown, phone_code, *, confirmed=False):
        if (os.getpid() != self._pid or confirmed is not True or type(shown) is not OwnerComparison
                or type(phone_code) is not str
                or len(phone_code) != 6 or not phone_code.isascii() or not phone_code.isdecimal()):
            return False
        with self._lock:
            try:
                with self._tx() as (_, now):
                    accepted = (self._pending(now) and not self._approved and shown is self._shown
                                and compare_digest(phone_code, shown.code))
                self._approved = accepted or self._approved
                return accepted
            except _REFUSED:
                return False

    def reject(self, shown, *, confirmed=False):
        if os.getpid() != self._pid:
            return False
        with self._lock:
            if (not self._closed and confirmed is True
                    and type(shown) is OwnerComparison and shown is self._shown):
                self._reset()
                return True
            return False

    @contextmanager
    def _take(self, connection, proof, phase):
        slot = []

        @contextmanager
        def guard(witness):
            with self._tx() as (db, now):
                if (witness.principal is not self._principal or witness.pin is not self._phone_pin
                        or not _same_bytes(witness.epoch, self._phone_epoch, 32)
                        or not witness.live_for(self._phone)):
                    raise _Decline
                slot.append((db, now, witness))
                yield True
                if not witness.live_for(self._phone):
                    raise _Decline  # No DB commit when the phase expired/lost during its take.

        with self._gate.take_request(proof, connection=connection, action=proof.action, phase=phase,
                                     principal=self._principal, durable_guard=guard) as verified:
            if verified is not self._principal:
                raise _Decline
            yield slot[0]

    def _match_claim(self, digest, now):
        return self._pending(now) and self._approved and compare_digest(digest, self._claim)

    def _claim_reply(self, connection, proof, secret, release):
        presented = _digest("invite", secret)
        claim_secret = _token()
        code = f"{int.from_bytes(token_bytes(4), 'big') % 1_000_000:06d}"
        pair_id = token_bytes(16).hex()
        result = _reply(200, json.dumps({"claim": claim_secret, "code": code},
                                        separators=(",", ":")).encode("ascii"))
        try:
            for phase in (Phase.MUTATION, Phase.FINALIZATION):
                with self._take(connection, proof, phase) as (db, now, witness):
                    self._pending(now)
                    if (self._invite is None or self._claim is not None
                            or not compare_digest(presented, self._invite[0])):
                        raise _Decline
                    db.execute("UPDATE main.mobile_meta SET last_time=? WHERE one=1", (now,))
                    if phase is Phase.FINALIZATION and release is not None and not release.write_once(result, witness):
                        raise _Decline
        except _REFUSED:
            if release is not None and release.attempted:
                self._reset()  # A possibly observed precommit code may never become a valid challenge.
            raise
        self._claim = _digest("claim", claim_secret)
        self._shown = OwnerComparison(pair_id, code, self._invite[1])
        return result

    def _redeem_reply(self, connection, proof, secret, release):
        presented = _digest("claim", secret)
        with self._take(connection, proof, Phase.MUTATION) as (_, now, _):
            if not self._match_claim(presented, now):
                raise _Decline
        try:
            device, session, csrf = token_bytes(16).hex(), _token(), _token()
            digest = _digest("session", session)
            initial_state = b'{"state":"provisional"}' if release is not None else b'{"state":"paired"}'
            result = _reply(200, initial_state,
                            f"{ENROLLED_COOKIE}={session}; Path=/; Secure; HttpOnly; SameSite=Strict")
            # The approved, still-live exact handoff is the only phase that
            # writes a device. Session+binding share one file/one commit.
            with self._take(connection, proof, Phase.FINALIZATION) as (db, now, witness):
                if not self._match_claim(presented, now):
                    raise _Decline
                absolute = now + ABSOLUTE_SESSION_TTL_S
                db.execute("UPDATE main.mobile_meta SET last_time=? WHERE one=1", (now,))
                if release is None:
                    db.execute("INSERT INTO main.mobile_device VALUES (?,?,?,?,?)", (
                        device, digest, _digest("csrf", csrf), absolute, now + IDLE_SESSION_TTL_S,
                    ))
                else:
                    # A network candidate is not a SessionStore credential.
                    # No active device row or joined grant exists. A future
                    # fresh handset CONFIRM must separately activate it.
                    absolute = min(now + 60, self._invite[1])
                if db.execute("""UPDATE main.mobile_enrolled_binding SET device_id=?,session_digest=?,pending_until=?
                    WHERE one=1 AND authority=? AND device_id IS NULL AND session_digest IS NULL""",
                              (device, digest, None if release is None else absolute, self._commitment)).rowcount != 1:
                    raise _Decline
                if release is not None and not release.write_once(result, witness):
                    raise _Decline
            self._paired = SessionSecrets(device, session, csrf, absolute)
            return result
        finally:
            # Ambiguous finalization never re-arms the approved exchange.
            self._reset()

    def reply(self, *, received_on, connection, deadline, method, raw_target, headers, body=b""):
        """Consume one bounded local proof; not a live network send API."""
        return self._reply(received_on=received_on, connection=connection, deadline=deadline, method=method,
                           raw_target=raw_target, headers=headers, body=body, release=None)

    def _attach_transport(self, listener):
        from mobile_enrolled_pairing_listener import _EnrolledPairingListener
        if os.getpid() != self._pid or type(listener) is not _EnrolledPairingListener:
            return False
        with self._lock:
            if self._closed or self._transport is not None or self._paired is not None or self._invite is not None:
                return False
            self._transport = listener
            return True

    def _reply(self, *, received_on, connection, deadline, method, raw_target, headers, body, release):
        if (os.getpid() != self._pid or received_on is not self.endpoint or method != "POST"
                or type(raw_target) is not str or type(body) is not bytes or not 1 <= len(body) <= 128):
            return _DENIED
        action = next((a for a in (Action.PAIR_CLAIM, Action.PAIR_REDEEM) if a.value == raw_target), None)
        headers = _fields(headers)
        if (action is None or headers is None or headers.get("host") != self.endpoint.authority
                or headers.get("origin") != self.endpoint.origin or headers.get("content-type") != "application/json"
                or headers.get("content-length") != str(len(body)) or "cookie" in headers
                or any(k.startswith("x-dot-") for k in headers)
                or not _same_origin_fetch(headers, _fetch_fields(headers), allowed_modes=("same-origin",))):
            return _DENIED
        secret = _pair_secret(body, "invite" if action is Action.PAIR_CLAIM else "claim")
        if secret is None:
            return _DENIED
        try:
            proof = self._gate.capture_request(connection, action=action, same_principal=self._principal,
                                               deadline=deadline)
            if proof is not None and self._lock.acquire(False):
                try:
                    if self._closed or self._paired is not None:
                        return _DENIED
                    if self._transport is not None or release is not None:
                        from mobile_enrolled_pairing_listener import _PairingRelease
                        if (self._transport is None or type(release) is not _PairingRelease
                                or release.owner is not self._transport or release.connection is not connection
                                or release.deadline != deadline or release.target != raw_target):
                            return _DENIED
                    take = self._claim_reply if action is Action.PAIR_CLAIM else self._redeem_reply
                    return take(connection, proof, secret, release)
                finally:
                    self._lock.release()
        except _REFUSED:
            pass
        return _DENIED

    def _bound(self, db):
        return (self._paired is not None
                and db.execute("""SELECT 1 FROM main.mobile_enrolled_binding b
                    JOIN main.mobile_device d ON b.device_id=d.device_id AND b.session_digest=d.session_digest
                    WHERE b.one=1 AND b.authority=? AND b.pending_until IS NULL
                      AND d.device_id=? AND d.session_digest=?""",
                               (self._commitment, self._paired.device_id,
                                _digest("session", self._paired.session_secret))).fetchall() == [(1,)])

    def open_joined(self, *, confirmed=False):
        """Native only. Join only this pairing's exact committed handset+session."""
        if confirmed is not True or os.getpid() != self._pid:
            return None
        with self._lock:
            try:
                if self._transport is not None:
                    return None  # Existing isolated pairing cannot promote a network candidate.
                with self._tx() as (db, _):
                    if not self._bound(db):
                        return None
                if self._joined is None:
                    self._joined = open_enrolled_phone_joined(
                        enabled=True, confirmed=True, phone_verifier=self._phone, phone_listener=self._listener,
                        desktop_verifier=self._desktop, sessions=self._sessions, paired=self._paired)
                return self._joined
            except _REFUSED:
                return None

    def selected_phone(self):
        """Native-only exact target label, never exposed by the browser."""
        if os.getpid() != self._pid:
            return None
        with self._lock:
            try:
                with self._tx() as (db, _):
                    return PairedPhone(self._paired.device_id) if self._bound(db) else None
            except _REFUSED:
                return None

    def _retire(self):
        self._reset()
        if self._joined is not None:
            self._joined.close()
            self._joined = None
        if self._paired is None:
            return True
        # Revoke even after an enrollment was independently revoked. Retain
        # the inert file marker. No other device or pairing is touched.
        try:
            with self._tx(active=False) as (db, _):
                cookie = _digest("session", self._paired.session_secret)
                if db.execute("""UPDATE main.mobile_enrolled_binding SET device_id=NULL,session_digest=NULL,pending_until=NULL
                    WHERE one=1 AND authority=? AND device_id=? AND session_digest=?""",
                              (self._commitment, self._paired.device_id, cookie)).rowcount != 1:
                    raise _Decline
                db.execute("DELETE FROM main.mobile_device WHERE device_id=? AND session_digest=?",
                           (self._paired.device_id, cookie))
            self._paired = None
            return True
        except _REFUSED:
            return False

    def close(self):
        """Stop this one pairing. False means durable cleanup was not verified."""
        if os.getpid() != self._pid:
            return False
        with self._lock:
            if self._closed:
                return self._paired is None
            self._gate.close()
            result = self._retire()
            self._closed = True
            self._handles.close()
            return result

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def open_enrolled_pairing(*, enabled=False, confirmed=False, endpoint=None, phone_verifier=None,
                          phone_listener=None, desktop_verifier=None, sessions=None):
    """Opt in only with trusted typed inputs and a dedicated, fresh private store."""
    if (enabled is not True or confirmed is not True or os.name != "posix"
            or type(endpoint) is not TrustedMobileEndpoint or type(phone_verifier) is not _PhoneVerifier
            or type(phone_listener) is not PhoneListenerTrustProfile
            or type(desktop_verifier) is not _DesktopVerifier or type(sessions) is not MobileSessionStore):
        return None
    try:
        phone, desk = phone_verifier._pin, desktop_verifier._pin
        if (endpoint.origin != phone.origin or phone_listener._pin is not phone
                or (phone.deployment, phone.desktop, phone.workspace) != (desk.deployment, desk.desktop, desk.workspace)
                or phone.workspace != sessions._scope or phone_listener._context is desktop_verifier._tls
                or phone_listener._desktop_issuer_sha256 == phone.issuer_sha256):
            return None
        with ExitStack() as stack:
            sources = tuple(_pin(path, stack) for path in (sessions._path, phone_verifier._directory / _PHONE_DB,
                                                           desktop_verifier._directory / _DESKTOP_DB))
            if len({s.file_id for s in sources}) != 3:
                return None
            pairing = _EnrolledPairing(endpoint=endpoint, phone=phone_verifier, listener=phone_listener,
                                       desktop=desktop_verifier, sessions=sessions, sources=sources)
            pairing._initialize()
            pairing._handles = stack.pop_all()
            return pairing
    except _REFUSED:
        return None

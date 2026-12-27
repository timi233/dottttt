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
from dataclasses import dataclass
from hashlib import sha256
from hmac import compare_digest
import json
import os
import re
from secrets import token_bytes
import sqlite3
from threading import Lock
from time import monotonic, monotonic_ns

from mobile_coordinator_device_proof import _DesktopVerifier, _issuer, _REGISTRY as _DESKTOP_DB
from mobile_enrolled_phone_identity import (
    PhoneListenerTrustProfile, _PhoneVerifier, _REGISTRY as _PHONE_DB, _listener_issuer,
)
from mobile_enrolled_phone_joined import _pin, _same_bytes, _REFUSED, open_enrolled_phone_joined
from mobile_enrolled_phone_request import (
    ENROLLED_PAIRING_ASSET_ACTIONS, ENROLLED_TEXT_REQUEST_LIMIT,
    PhoneRequestAction as Action, PhoneRequestPhase as Phase,
    open_enrolled_phone_request_gate,
)
from mobile_pairing_owner import OwnerComparison, OwnerInvitation, PairedPhone
from mobile_readonly_protocol import (
    TrustedMobileEndpoint, _DENIED, _fields, _fetch_fields, _same_origin_fetch, _pair_secret, _reply, _unique_object,
)
from mobile_sessions import (
    MobileSessionStore, SessionSecrets, INVITE_TTL_S, ABSOLUTE_SESSION_TTL_S, IDLE_SESSION_TTL_S, _digest,
)


ENROLLED_COOKIE = "__Host-dot-mobile-enrolled"
CONFIRM_ROUTE = Action.PAIR_CONFIRM.value
ENROLLED_BOOTSTRAP_ROUTE = Action.ENROLLED_BOOTSTRAP.value
ENROLLED_BOOTSTRAP_HEADER = "x-dot-mobile-enrolled-bootstrap"
ENROLLED_HISTORY_BOOTSTRAP_ROUTE = Action.ENROLLED_HISTORY_BOOTSTRAP.value
ENROLLED_HISTORY_READ_ROUTE = Action.ENROLLED_HISTORY_READ.value
ENROLLED_HISTORY_BOOTSTRAP_HEADER = "x-dot-enrolled-history-bootstrap"
ENROLLED_HISTORY_READ_HEADER = "x-dot-enrolled-history-proof"
_HISTORY_ACTIONS = (Action.ENROLLED_HISTORY_BOOTSTRAP, Action.ENROLLED_HISTORY_READ)
_HISTORY_PROOF = re.compile(r"[0-9a-f]{64}")
_COOKIE = re.compile(ENROLLED_COOKIE + r"=([A-Za-z0-9_-]{43})")
_ATTEMPT = re.compile(r"[a-f0-9]{32}")
_RECOVERY_COOKIE_PREFIX = ENROLLED_COOKIE + "-a-"
_RECOVERY_COOKIE = re.compile(r"(" + _RECOVERY_COOKIE_PREFIX + r"[a-f0-9]{32})=([A-Za-z0-9_-]{43})")
_RECOVERY_BUDGET = 4  # Maximum offered candidates and cookies for this native owner's lifetime.
_RECOVERY_SECONDS = 300


def _recovery_cookies(header):
    """A bounded, single Cookie field. Never discard duplicates or choose first/last."""
    if header is None:
        return ()
    items = header.split("; ", _RECOVERY_BUDGET)
    if len(items) > _RECOVERY_BUDGET:
        raise _Decline
    found = {}
    for item in items:
        match = _RECOVERY_COOKIE.fullmatch(item)
        if match is None or match[1] in found:
            raise _Decline
        found[match[1]] = _digest("session", match[2])
    return tuple(found.items())


@dataclass(frozen=True, slots=True, repr=False)
class _Candidate:
    device: str
    attempt: str
    session: bytes
    csrf: bytes
    pending_until: int
    local_deadline: float
    cookie_name: str = ENROLLED_COOKIE


def _attempt(body):
    try:
        value = json.loads(body.decode("ascii"), object_pairs_hook=_unique_object)
    except (UnicodeError, ValueError, RecursionError):
        return None
    if type(value) is not dict or set(value) != {"attempt"}:
        return None
    token = value["attempt"]
    return token if type(token) is str and _ATTEMPT.fullmatch(token) else None


class _Decline(ValueError):
    pass


def _token():
    return urlsafe_b64encode(token_bytes(32)).decode("ascii").rstrip("=")


class _EnrolledPairing:
    def __init__(self, *, endpoint, phone, listener, desktop, sessions, sources, recover_abandoned):
        self._recover_abandoned = recover_abandoned
        self._close_clean = False
        self.endpoint, self._phone, self._listener = endpoint, phone, listener
        self._desktop, self._sessions, self._sources = desktop, sessions, sources
        self._pid, self._lock, self._closed = os.getpid(), Lock(), False
        self._phone_pin, self._desktop_pin = phone._pin, desktop._pin
        self._phone_epoch, self._desktop_epoch = phone._epoch, desktop._key
        self._principal = phone._handle
        p, d = self._phone_pin, self._desktop_pin
        scope = json.dumps((p.deployment, p.desktop, p.workspace, p.handset, p.origin, p.client_sha256,
                            p.issuer_sha256, d.client_sha256, listener._desktop_issuer_sha256),
                           separators=(",", ":"), ensure_ascii=True).encode("ascii")
        self._commitment = sha256(b"dot-enrolled-pair-v2:" + phone._epoch + desktop._key + scope).digest()
        self._gate = open_enrolled_phone_request_gate(enabled=True, verifier=phone)
        self._invite = self._claim = self._shown = self._paired = self._joined = None
        self._approved = False
        self._transport = self._candidate = self._activation = self._scope_owner = None
        self._text_channel = None
        self._last_wall = 0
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
    def _tx(self, *, active=True, app=None, read_fence=False):
        # Sole database with writes: SessionStore main. Other databases
        # only reserve the reviewed enrollment/selected app row at release.
        if app is not None:
            from mobile_enrolled_conversation_scope import _EnrolledConversationOwner
            if type(app) is not _EnrolledConversationOwner:
                raise _Decline
        if (self._closed or os.getpid() != self._pid or not self._same_sources(active)
                or app is not None and (not active or app is not self._scope_owner or not app._current())):
            raise _Decline
        now = self._sessions._read_clock() if active else None
        with closing(sqlite3.connect(self._sources[0].uri, uri=True, timeout=0, isolation_level=None)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            expected = {"main": str(self._sources[0].path)}
            if active:
                db.execute("ATTACH DATABASE ? AS handset", (self._sources[1].uri,))
                db.execute("ATTACH DATABASE ? AS desktop", (self._sources[2].uri,))
                expected.update(handset=str(self._sources[1].path), desktop=str(self._sources[2].path))
                if app is not None:
                    app_uri = (app._source.path.as_uri() + "?mode=ro"
                           if app._split_thread is not None else app._source.uri)
                    db.execute("ATTACH DATABASE ? AS app", (app_uri,))
                    expected["app"] = str(app._source.path)
            if {schema: file for _, schema, file in db.execute("PRAGMA database_list")} != expected:
                raise _Decline
            db.execute("BEGIN IMMEDIATE")
            if read_fence:
                # Reserve all reviewed files, but this connection performs
                # no writes. Rollback must release it without a post-offer
                # COMMIT needing an exclusive rollback-journal lock.
                db.execute("PRAGMA query_only=ON")
                if db.execute("PRAGMA query_only").fetchone() != (1,):
                    raise _Decline
            if not self._same_sources(active) or app is not None and not app._current():
                raise _Decline
            if active:
                row = db.execute("SELECT workspace,last_time FROM main.mobile_meta WHERE one=1").fetchone()
                if (row is None or row[0] != self._sessions._scope or type(row[1]) is not int
                        or now < max(row[1], self._last_wall)):
                    raise _Decline
                self._last_wall = now  # Once an expiry was observed, clock rollback cannot undo it.
                if not self._active(db):
                    raise _Decline
            yield db, now
            if (not self._same_sources(active) or active and not self._active(db)
                    or app is not None and not app._current()):
                raise _Decline
            if read_fence:
                db.rollback()
            else:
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
                device_id TEXT, session_digest BLOB, pending_until INTEGER,
                attempt_id TEXT, csrf_digest BLOB)""")
            db.execute("INSERT INTO main.mobile_enrolled_binding(one,authority) VALUES (1, ?)",
                       (self._commitment,))
            db.execute("""CREATE TABLE main.mobile_enrolled_chat_scope(
                one INTEGER PRIMARY KEY CHECK(one=1), authority BLOB NOT NULL,
                device_id TEXT NOT NULL, session_digest BLOB NOT NULL, attempt_id TEXT NOT NULL,
                workspace BLOB NOT NULL, thread_id TEXT NOT NULL, thread_stamp BLOB NOT NULL,
                generation BLOB NOT NULL, expires_at INTEGER NOT NULL)""")
            if self._recover_abandoned:
                # Digests in this fresh process-owned store are inert markers,
                # never session credentials. No reuse/rehydration at startup.
                db.execute("""CREATE TABLE main.mobile_enrolled_abandoned(
                    cookie_name TEXT PRIMARY KEY, authority BLOB NOT NULL,
                    attempt_id TEXT NOT NULL UNIQUE, session_digest BLOB NOT NULL UNIQUE,
                    recover_until INTEGER NOT NULL, recover_before_ns INTEGER NOT NULL)""")

    def _recovery_available(self, db):
        if not self._recover_abandoned:
            return True
        row = db.execute("SELECT count(*) FROM main.mobile_enrolled_abandoned").fetchone()
        return row is not None and type(row[0]) is int and 0 <= row[0] < _RECOVERY_BUDGET

    def _check_abandoned_cookies(self, db, now, cookies, *, for_pairing=False):
        if not cookies:
            return
        if not self._recover_abandoned:
            raise _Decline
        checked = monotonic_ns() if for_pairing else None
        for name, digest in cookies:
            row = db.execute("""SELECT session_digest,recover_until,recover_before_ns
                FROM main.mobile_enrolled_abandoned WHERE authority=? AND cookie_name=?""",
                             (self._commitment, name)).fetchone()
            if (row is None or not _same_bytes(digest, row[0], 32)
                    or for_pairing and not (now < row[1] and checked < row[2])):
                raise _Decline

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
                if self._paired is not None or self._candidate is not None:
                    return None
                secret = _token()
                with self._tx() as (db, now):
                    if not self._recovery_available(db):
                        raise _Decline
                    db.execute("UPDATE main.mobile_meta SET last_time=? WHERE one=1", (now,))
                self._reset()
                self._invite = (_digest("invite", secret), now + INVITE_TTL_S, monotonic() + INVITE_TTL_S)
                return OwnerInvitation(secret)
            except _REFUSED:
                return None

    def _unused_view_invitation(self, owner, ticket):
        """Under the pairing lock; exact memory-state only, never SQL."""
        channel = self._text_channel
        return (not self._closed and owner is self._scope_owner and owner._local()
                and self._transport is not None and ticket is not None and ticket is self._invite
                and self._claim is None and self._shown is None and not self._approved
                and self._candidate is None and self._paired is None and self._activation is None
                and self._joined is None and owner._grant is None and owner._shown is None
                and owner._history_grant is None and owner._history_shown is None
                and channel is not None and channel._owner is owner and channel._permission is None)

    def _track_view_invitation(self, owner, issued):
        """Remember only the exact newly displayed invitation, not its secret."""
        if (type(issued) is not OwnerInvitation or os.getpid() != self._pid
                or owner is not self._scope_owner or owner is None or not owner._local()):
            return None
        with self._lock:
            ticket = self._invite
            if (self._unused_view_invitation(owner, ticket)
                    and compare_digest(ticket[0], _digest("invite", issued.secret))):
                return ticket
            return None

    def _cancel_unused_view_invitation(self, owner, ticket, *, confirmed=False):
        """Native explicit exit only: never cancel a claim/approval or replacement."""
        if (confirmed is not True or os.getpid() != self._pid
                or owner is not self._scope_owner or owner is None or not owner._local()):
            return False
        with self._lock:
            if not self._unused_view_invitation(owner, ticket):
                return False
            self._reset()  # No durable candidate/phone exists; no SQLite open/write.
            return True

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

    def abandon_provisional(self, shown, *, confirmed=False):
        """Native only: clear this exact unactivated provisional pairing.

        The preview object, not a browser token or device label, binds this
        decision. It may refer to a still live or expired provisional row.
        A committed CONFIRM wins; this is never a device revoke.
        """
        if os.getpid() != self._pid or confirmed is not True or type(shown) is not _Candidate:
            return False
        with self._lock:
            if (self._closed or self._transport is None or shown is not self._candidate
                    or self._activation is not None or self._paired is not None):
                return False
            try:
                with self._tx() as (db, now):
                    if self._recover_abandoned and not self._recovery_available(db):
                        raise _Decline
                    count = db.execute("""UPDATE main.mobile_enrolled_binding
                        SET device_id=NULL,session_digest=NULL,pending_until=NULL,attempt_id=NULL,csrf_digest=NULL
                        WHERE one=1 AND authority=? AND device_id=? AND session_digest=? AND pending_until=?
                            AND attempt_id=? AND csrf_digest=?
                            AND NOT EXISTS (SELECT 1 FROM main.mobile_device)""",
                        (self._commitment, shown.device, shown.session, shown.pending_until,
                         shown.attempt, shown.csrf)).rowcount
                    if count != 1:
                        raise _Decline
                    if self._recover_abandoned:
                        if shown.cookie_name != _RECOVERY_COOKIE_PREFIX + shown.attempt:
                            raise _Decline
                        db.execute("""INSERT INTO main.mobile_enrolled_abandoned
                            (cookie_name,authority,attempt_id,session_digest,recover_until,recover_before_ns)
                            VALUES (?,?,?,?,?,?)""", (shown.cookie_name, self._commitment, shown.attempt,
                                shown.session, now + _RECOVERY_SECONDS,
                                monotonic_ns() + _RECOVERY_SECONDS * 1_000_000_000))
                # Never report abandonment, discard the old candidate or
                # allow a new invitation after an unconfirmed SQLite write.
                self._candidate = None
                self._reset()
                return True
            except _REFUSED:
                return False

    @contextmanager
    def _take(self, connection, proof, phase):
        slot = []

        @contextmanager
        def guard(witness):
            text_take = proof.action in (Action.ENROLLED_SEND, Action.ENROLLED_REPLY)
            history_take = proof.action in _HISTORY_ACTIONS
            relay_send = (proof.action is Action.ENROLLED_SEND and phase is Phase.MUTATION
                          and self._text_channel is not None and self._text_channel._relay is not None)
            uses_app = (history_take or proof.action in (Action.ENROLLED_BOOTSTRAP, Action.ENROLLED_REPLY) or relay_send
                        or proof.action is Action.ENROLLED_SEND and phase is Phase.FINALIZATION)
            if uses_app:
                if self._scope_owner is None:
                    raise _Decline
                transaction = self._tx(app=self._scope_owner, read_fence=history_take or text_take and not relay_send)
            else:
                recovery_egress = (self._recover_abandoned and proof.action is Action.PAIR_REDEEM
                                   and phase is Phase.FINALIZATION)
                transaction = self._tx(read_fence=text_take or recovery_egress
                                       or proof.action in ENROLLED_PAIRING_ASSET_ACTIONS)
            with transaction as (db, now):
                if (witness.principal is not self._principal or witness.pin is not self._phone_pin
                        or not _same_bytes(witness.epoch, self._phone_epoch, 32)
                        or not witness.live_for(self._phone)):
                    raise _Decline
                slot.append((db, now, witness))
                yield True
                if (proof.action is Action.PAIR_CONFIRM and phase is Phase.MUTATION
                        and self._activation is None and self._candidate is not None):
                    # Check candidate lifetime again after its first SQL
                    # writes but before commit. A stalled take cannot revive it.
                    sampled = self._sessions._read_clock()
                    self._last_wall = max(self._last_wall, sampled)
                    if (sampled < now or sampled >= self._candidate.pending_until
                            or monotonic() >= self._candidate.local_deadline):
                        raise _Decline
                if not witness.live_for(self._phone):
                    raise _Decline  # No DB commit when the phase expired/lost during its take.

        with self._gate.take_request(proof, connection=connection, action=proof.action, phase=phase,
                                     principal=self._principal, durable_guard=guard) as verified:
            if verified is not self._principal:
                raise _Decline
            yield slot[0]

    def _match_claim(self, digest, now):
        return self._pending(now) and self._approved and compare_digest(digest, self._claim)

    def _claim_reply(self, connection, proof, secret, release, abandoned=()):
        presented = _digest("invite", secret)
        claim_secret = _token()
        code = f"{int.from_bytes(token_bytes(4), 'big') % 1_000_000:06d}"
        pair_id = token_bytes(16).hex()
        payload = {"claim": claim_secret, "code": code}
        if release is not None:
            payload["attempt"] = pair_id  # Correlation only; never a pairing or login secret.
        result = _reply(200, json.dumps(payload, separators=(",", ":")).encode("ascii"))
        try:
            for phase in (Phase.MUTATION, Phase.FINALIZATION):
                with self._take(connection, proof, phase) as (db, now, witness):
                    self._check_abandoned_cookies(db, now, abandoned, for_pairing=True)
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
            digest, csrf_digest = _digest("session", session), _digest("csrf", csrf)
            attempt = self._shown.pair_id if release is not None else None
            payload = ({"state": "provisional", "attempt": attempt} if release is not None else {"state": "paired"})
            result = _reply(200, json.dumps(payload, separators=(",", ":")).encode("ascii"),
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
                        device, digest, csrf_digest, absolute, now + IDLE_SESSION_TTL_S,
                    ))
                    pending = None
                else:
                    # This cookie alone is not a SessionStore credential. Store
                    # only its digest+attempt until separate enrolled CONFIRM.
                    pending = min(now + 60, self._invite[1])
                    candidate = _Candidate(device, attempt, digest, csrf_digest, pending,
                                           min(monotonic() + pending - now, self._invite[2]))
                if db.execute("""UPDATE main.mobile_enrolled_binding
                    SET device_id=?,session_digest=?,pending_until=?,attempt_id=?,csrf_digest=?
                    WHERE one=1 AND authority=? AND device_id IS NULL AND session_digest IS NULL""",
                              (device, digest, pending, attempt, csrf_digest if attempt else None,
                               self._commitment)).rowcount != 1:
                    raise _Decline
                if release is not None and not release.write_once(result, witness):
                    raise _Decline
            if release is None:
                self._paired = SessionSecrets(device, session, csrf, absolute)
            else:
                self._candidate = candidate
            return result
        finally:
            # Ambiguous finalization never re-arms the approved exchange.
            self._reset()

    def _recovery_redeem_reply(self, connection, proof, secret, release, abandoned):
        # A provisional response can be delayed arbitrarily. A distinct
        # cookie name prevents it changing a later attempt. Never put a
        # cookie on wire before that exact still-unactivated row commits.
        presented = _digest("claim", secret)
        device, session, csrf = token_bytes(16).hex(), _token(), _token()
        digest, csrf_digest = _digest("session", session), _digest("csrf", csrf)
        with self._take(connection, proof, Phase.MUTATION) as (db, now, _):
            self._check_abandoned_cookies(db, now, abandoned, for_pairing=True)
            if not self._match_claim(presented, now) or not self._recovery_available(db):
                raise _Decline
            attempt = self._shown.pair_id
            name = _RECOVERY_COOKIE_PREFIX + attempt
            if db.execute("""SELECT 1 FROM main.mobile_enrolled_abandoned
                WHERE cookie_name=? OR session_digest=? OR attempt_id=?""",
                          (name, digest, attempt)).fetchone():
                raise _Decline
            pending = min(now + 60, self._invite[1])
            candidate = _Candidate(device, attempt, digest, csrf_digest, pending,
                                   min(monotonic() + pending - now, self._invite[2]), name)
            db.execute("UPDATE main.mobile_meta SET last_time=? WHERE one=1", (now,))
            if db.execute("""UPDATE main.mobile_enrolled_binding
                SET device_id=?,session_digest=?,pending_until=?,attempt_id=?,csrf_digest=?
                WHERE one=1 AND authority=? AND device_id IS NULL AND session_digest IS NULL
                    AND pending_until IS NULL AND attempt_id IS NULL AND csrf_digest IS NULL
                    AND NOT EXISTS (SELECT 1 FROM main.mobile_device)""",
                          (device, digest, pending, attempt, csrf_digest, self._commitment)).rowcount != 1:
                raise _Decline
            sampled = self._sessions._read_clock()
            self._last_wall = max(self._last_wall, sampled)
            if not now <= sampled < pending or not monotonic() < candidate.local_deadline:
                raise _Decline
        self._candidate = candidate
        self._reset()  # No REDEEM replay, even when the response never arrives.
        release.candidate_committed = True  # Historical mutation, not delivery or activation.
        payload = {"state": "provisional", "attempt": attempt}
        result = _reply(200, json.dumps(payload, separators=(",", ":")).encode("ascii"),
                        f"{name}={session}; Path=/; Secure; HttpOnly; SameSite=Strict")
        with self._take(connection, proof, Phase.FINALIZATION) as (db, now, witness):
            self._check_abandoned_cookies(db, now, abandoned, for_pairing=True)
            if (self._candidate is not candidate or self._activation is not None
                    or self._candidate_state(db, candidate) != pending
                    or not now < pending or not monotonic() < candidate.local_deadline
                    or db.execute("SELECT 1 FROM main.mobile_device LIMIT 1").fetchone() is not None
                    or not release.write_once(result, witness)):
                raise _Decline
        return result

    def _candidate_state(self, db, candidate):
        row = db.execute("""SELECT pending_until FROM main.mobile_enrolled_binding
            WHERE one=1 AND authority=? AND device_id=? AND attempt_id=? AND session_digest=? AND csrf_digest=?""",
                         (self._commitment, candidate.device, candidate.attempt,
                          candidate.session, candidate.csrf)).fetchone()
        if row is None:
            raise _Decline
        return row[0]

    def _confirmed(self, db, candidate, now):
        if (self._activation is None or self._candidate_state(db, candidate) is not None
                or monotonic() >= self._activation[2]):
            return False
        row = db.execute("""SELECT absolute_expires_at,idle_expires_at FROM main.mobile_device
            WHERE device_id=? AND session_digest=? AND csrf_digest=?""",
                         (candidate.device, candidate.session, candidate.csrf)).fetchone()
        return row is not None and row == self._activation[:2] and now < min(row)

    def _confirm_reply(self, connection, proof, attempt, cookie_digest, release, abandoned=()):
        candidate = self._candidate
        if (candidate is None or not compare_digest(attempt, candidate.attempt)
                or not _same_bytes(cookie_digest, candidate.session, 32)):
            raise _Decline
        activated = None
        with self._take(connection, proof, Phase.MUTATION) as (db, now, _):
            self._check_abandoned_cookies(db, now, abandoned)
            pending = self._candidate_state(db, candidate)
            if pending is None:
                if not self._confirmed(db, candidate, now):
                    raise _Decline
            else:
                if (self._activation is not None or pending != candidate.pending_until or not now < pending
                        or not monotonic() < candidate.local_deadline
                        or db.execute("SELECT 1 FROM main.mobile_device LIMIT 1").fetchone() is not None):
                    raise _Decline
                absolute, idle = now + ABSOLUTE_SESSION_TTL_S, now + IDLE_SESSION_TTL_S
                db.execute("UPDATE main.mobile_meta SET last_time=? WHERE one=1", (now,))
                db.execute("INSERT INTO main.mobile_device VALUES (?,?,?,?,?)",
                           (candidate.device, candidate.session, candidate.csrf, absolute, idle))
                if db.execute("""UPDATE main.mobile_enrolled_binding SET pending_until=NULL
                    WHERE one=1 AND authority=? AND device_id=? AND attempt_id=? AND session_digest=?
                        AND csrf_digest=? AND pending_until=?""",
                              (self._commitment, candidate.device, candidate.attempt, candidate.session,
                               candidate.csrf, pending)).rowcount != 1:
                    raise _Decline
                activated = (absolute, idle, monotonic() + IDLE_SESSION_TTL_S)
        # MUTATION really committed (or independently verified the existing
        # exact active receipt). Do not make any paired bytes before this point.
        if activated is not None:
            self._activation = activated
        release.pairing_committed = True
        result = _reply(200, json.dumps({"state": "paired", "attempt": attempt},
                                        separators=(",", ":")).encode("ascii"))
        with self._take(connection, proof, Phase.FINALIZATION) as (db, now, witness):
            self._check_abandoned_cookies(db, now, abandoned)
            if not self._confirmed(db, candidate, now) or not release.write_once(result, witness):
                raise _Decline
        return result

    def _boot_reply(self, connection, proof, cookie_digest, release, abandoned=()):
        candidate, owner = self._candidate, self._scope_owner
        if candidate is None or owner is None or not _same_bytes(cookie_digest, candidate.session, 32):
            raise _Decline
        original = None
        for phase in (Phase.MUTATION, Phase.FINALIZATION):
            with self._take(connection, proof, phase) as (db, now, witness):
                self._check_abandoned_cookies(db, now, abandoned)
                scope = owner._ready(db, now, candidate)
                if scope is None:
                    raise _Decline
                if phase is Phase.MUTATION:
                    original = scope
                    continue
                if scope is not original:
                    raise _Decline
                obj = {"state": "scope_ready", "thread_id": scope.thread, "expires_at": scope.expires}
                result = _reply(200, json.dumps(obj, separators=(",", ":")).encode("ascii"))
                if not release.write_once(result, witness, scope=scope):
                    raise _Decline
        return result

    def _history_reply(self, connection, proof, cookie_digest, read_proof, release, abandoned=()):
        candidate, owner = self._candidate, self._scope_owner
        if (candidate is None or owner is None or release is None
                or not _same_bytes(cookie_digest, candidate.session, 32)):
            raise _Decline
        original = None
        for phase in (Phase.MUTATION, Phase.FINALIZATION):
            with self._take(connection, proof, phase) as (db, now, witness):
                self._check_abandoned_cookies(db, now, abandoned)
                selected = owner._wire_history(db, now, candidate, read_proof=read_proof)
                if selected is None:
                    raise _Decline
                grant, body = selected
                if phase is Phase.MUTATION:
                    # Do not retain materialized history across the two takes.
                    original = grant
                    del selected, body
                    continue
                if grant is not original:
                    raise _Decline
                result = _reply(200, json.dumps(body, ensure_ascii=False,
                                               separators=(",", ":")).encode("utf-8"))
                if not release.write_once(result, witness, scope=grant._scope, history_permission=grant):
                    raise _Decline
        return result

    def _text_reply(self, connection, proof, selection, cookie_digest, release, abandoned=()):
        from mobile_enrolled_text import _wire_available, _wire_projection
        candidate, channel = self._candidate, self._text_channel
        if candidate is None or channel is None or not _same_bytes(cookie_digest, candidate.session, 32):
            raise _Decline
        operation, text, selector = selection
        reading = proof.action is Action.ENROLLED_REPLY
        with self._take(connection, proof, Phase.MUTATION) as (db, now, _):
            self._check_abandoned_cookies(db, now, abandoned)
            if reading:
                permit = channel._active(db, now, attached=True)
                job = channel._job
                if (permit is None or (job is None and operation is not None)
                        or job is not None and (operation not in (None, job.operation) or job.permission is not permit)):
                    raise _Decline
            else:
                job = channel._admit(db, now, operation, text, selector)
                if job is None:
                    raise _Decline
                permit = job.permission
        if not reading:
            channel._after_admit(job)
        with self._take(connection, proof, Phase.FINALIZATION) as (db, now, witness):
            self._check_abandoned_cookies(db, now, abandoned)
            if channel._job is not job or channel._active(db, now, attached=True) is not permit:
                raise _Decline
            if job is None:
                result = _wire_available(permit)
            else:
                original_requested = reading and operation is not None
                state = channel._project(db, job, reply=original_requested)
                if state is None:
                    raise _Decline
                disposition, original = state
                if original_requested and disposition == "complete" and original is None:
                    disposition = "unavailable"
                result = _wire_projection(job, disposition, original if original_requested else None)
            if not release.write_once(result, witness, scope=permit.scope, text_permission=permit):
                raise _Decline
        return result

    def reply(self, *, received_on, connection, deadline, method, raw_target, headers, body=b""):
        """Consume one bounded local proof; not a live network send API."""
        return self._reply(received_on=received_on, connection=connection, deadline=deadline, method=method,
                           raw_target=raw_target, headers=headers, body=body, release=None)

    def _attach_transport(self, listener):
        from mobile_enrolled_pairing_listener import _EnrolledPairingListener
        if os.getpid() != self._pid or type(listener) is not _EnrolledPairingListener:
            return False
        with self._lock:
            if (self._closed or self._transport is not None or self._paired is not None
                    or self._candidate is not None or self._invite is not None):
                return False
            self._transport = listener
            return True

    def _reply(self, *, received_on, connection, deadline, method, raw_target, headers, body, release):
        if (os.getpid() != self._pid or received_on is not self.endpoint or method != "POST"
                or type(raw_target) is not str or type(body) is not bytes or not 1 <= len(body) <= ENROLLED_TEXT_REQUEST_LIMIT):
            return _DENIED
        action = next((a for a in (Action.PAIR_CLAIM, Action.PAIR_REDEEM, Action.PAIR_CONFIRM,
                                   Action.ENROLLED_BOOTSTRAP, Action.ENROLLED_SEND, Action.ENROLLED_REPLY,
                                   *_HISTORY_ACTIONS)
                       if a.value == raw_target), None)
        history_action = action in _HISTORY_ACTIONS
        text_action = action in (Action.ENROLLED_SEND, Action.ENROLLED_REPLY)
        if text_action:
            if self._text_channel is None:
                return _DENIED
            from mobile_enrolled_text import TEXT_HEADER, _parse
            if len(body) > (ENROLLED_TEXT_REQUEST_LIMIT if action is Action.ENROLLED_SEND else 128):
                return _DENIED
            marker = TEXT_HEADER
        elif history_action:
            if self._transport is None or not self._transport._history_enabled or release is None or body != b"{}":
                return _DENIED
            marker = (ENROLLED_HISTORY_READ_HEADER if action is Action.ENROLLED_HISTORY_READ
                      else ENROLLED_HISTORY_BOOTSTRAP_HEADER)
        else:
            if len(body) > 128:
                return _DENIED
            marker = ENROLLED_BOOTSTRAP_HEADER if action is Action.ENROLLED_BOOTSTRAP else None
        headers = _fields(headers)
        if (action is None or headers is None or headers.get("host") != self.endpoint.authority
                or headers.get("origin") != self.endpoint.origin or headers.get("content-type") != "application/json"
                or headers.get("content-length") != str(len(body))
                or {k for k in headers if k.startswith("x-dot-")} != ({marker} if marker is not None else set())
                or marker is not None and not (bool(_HISTORY_PROOF.fullmatch(headers.get(marker, "")))
                    if action is Action.ENROLLED_HISTORY_READ else headers.get(marker) == "v1")
                or not _same_origin_fetch(headers, _fetch_fields(headers), allowed_modes=("same-origin",))):
            return _DENIED
        uses_session = history_action or text_action or action in (Action.PAIR_CONFIRM, Action.ENROLLED_BOOTSTRAP)
        cookie_digest, cookie_pairs = None, ()
        if self._recover_abandoned:
            if release is None:
                return _DENIED  # This option only exists on the separately owned TLS listener.
            try:
                cookie_pairs = _recovery_cookies(headers.get("cookie"))
            except _Decline:
                return _DENIED
        if uses_session:
            # Fresh mTLS and live bound activity, not a cookie-only status.
            if not self._recover_abandoned:
                cookie = _COOKIE.fullmatch(headers.get("cookie", ""))
                if cookie is None or release is None:
                    return _DENIED
                cookie_digest = _digest("session", cookie[1])
            elif not cookie_pairs:
                return _DENIED
            if text_action:
                selection = _parse(action, body)
                if selection is None:
                    return _DENIED
            elif action is Action.PAIR_CONFIRM:
                secret = _attempt(body)
                if secret is None:
                    return _DENIED
            elif body != b"{}":
                return _DENIED
        else:
            secret = _pair_secret(body, "invite" if action is Action.PAIR_CLAIM else "claim")
            if secret is None or not self._recover_abandoned and "cookie" in headers:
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
                    if uses_session:
                        if self._recover_abandoned:
                            name = self._candidate.cookie_name if self._candidate is not None else None
                            cookie_digest = next((digest for key, digest in cookie_pairs if key == name), None)
                            if cookie_digest is None:
                                return _DENIED
                            cookie_pairs = tuple((key, digest) for key, digest in cookie_pairs if key != name)
                        if text_action:
                            return self._text_reply(connection, proof, selection, cookie_digest, release, cookie_pairs)
                        if history_action:
                            read_proof = headers[marker] if action is Action.ENROLLED_HISTORY_READ else None
                            return self._history_reply(connection, proof, cookie_digest, read_proof, release, cookie_pairs)
                        if action is Action.ENROLLED_BOOTSTRAP:
                            return self._boot_reply(connection, proof, cookie_digest, release, cookie_pairs)
                        return self._confirm_reply(connection, proof, secret, cookie_digest, release, cookie_pairs)
                    if self._candidate is not None:
                        return _DENIED
                    if action is Action.PAIR_CLAIM:
                        return self._claim_reply(connection, proof, secret, release, cookie_pairs)
                    if self._recover_abandoned:
                        return self._recovery_redeem_reply(connection, proof, secret, release, cookie_pairs)
                    return self._redeem_reply(connection, proof, secret, release)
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
        if self._text_channel is not None:
            self._text_channel._stop_locked()
        if self._scope_owner is not None:
            self._scope_owner._stop_locked()
        if self._joined is not None:
            self._joined.close()
            self._joined = None
        target = self._candidate or self._paired
        if target is None:
            if not self._recover_abandoned:
                return True
            try:
                with self._tx(active=False) as (db, _):
                    db.execute("DELETE FROM main.mobile_enrolled_abandoned WHERE authority=?", (self._commitment,))
                return True
            except _REFUSED:
                return False
        if self._candidate is not None:
            device, cookie = target.device, target.session
        else:
            device, cookie = target.device_id, _digest("session", target.session_secret)
        # Revoke even after an enrollment was independently revoked. Retain
        # the inert file marker. No other device or pairing is touched.
        try:
            with self._tx(active=False) as (db, _):
                if db.execute("""UPDATE main.mobile_enrolled_binding SET device_id=NULL,session_digest=NULL,
                    pending_until=NULL,attempt_id=NULL,csrf_digest=NULL
                    WHERE one=1 AND authority=? AND device_id=? AND session_digest=?""",
                              (self._commitment, device, cookie)).rowcount != 1:
                    raise _Decline
                if self._text_channel is not None:
                    db.execute("DELETE FROM main.mobile_enrolled_text_permission WHERE one=1 AND authority=?",
                               (self._commitment,))
                    if self._text_channel._relay is not None:
                        db.execute("DELETE FROM main.mobile_enrolled_relay_offer WHERE one=1 AND authority=?",
                                   (self._commitment,))
                db.execute("DELETE FROM main.mobile_enrolled_chat_scope WHERE one=1 AND authority=? "
                           "AND device_id=? AND session_digest=?", (self._commitment, device, cookie))
                db.execute("DELETE FROM main.mobile_device WHERE device_id=? AND session_digest=?",
                           (device, cookie))
                if self._recover_abandoned:
                    db.execute("DELETE FROM main.mobile_enrolled_abandoned WHERE authority=?", (self._commitment,))
            self._candidate = self._paired = self._activation = None
            return True
        except _REFUSED:
            return False

    def close(self):
        """Stop this one pairing. False means durable cleanup was not verified."""
        if os.getpid() != self._pid:
            return False
        with self._lock:
            if self._closed:
                if self._recover_abandoned:
                    return self._close_clean
                return self._paired is None and self._candidate is None
            self._gate.close()
            result = self._close_clean = self._retire()
            self._closed = True
            self._handles.close()
            return result

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def open_enrolled_pairing(*, enabled=False, confirmed=False, endpoint=None, phone_verifier=None,
                          phone_listener=None, desktop_verifier=None, sessions=None, recover_abandoned=False):
    """Optional same-browser flow requires an explicit native opt-in and fresh private store."""
    if (enabled is not True or confirmed is not True or type(recover_abandoned) is not bool or os.name != "posix"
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
                                       desktop=desktop_verifier, sessions=sessions, sources=sources,
                                       recover_abandoned=recover_abandoned)
            pairing._initialize()
            pairing._handles = stack.pop_all()
            return pairing
    except _REFUSED:
        return None

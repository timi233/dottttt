"""Opt-in enrolled current-only text pilot; not a general agent or stock route.

The native desktop separately allows a single interactive operation under one
existing conversation grant. That pilot limit is independent of expiry and
operation idempotency. Reconnect only polls the exact admitted durable turn;
there is no resend, restart dispatch, attachment, history or tool surface.
"""
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
import json
import re
from secrets import token_bytes
from threading import Lock, Thread
from time import monotonic

from assistant_store import TURN_ID
from mobile_enrolled_conversation_scope import EnrolledConversationGrant, _EnrolledConversationOwner
from mobile_enrolled_phone_joined import _REFUSED
from mobile_enrolled_phone_request import PhoneRequestAction as Action, PhoneRequestPhase as Phase
from mobile_loopback_text_provider import LocalMobileTextUnavailable, LoopbackMobileTextProvider, _one_prompt
from mobile_model_coordinator import MobileModelCoordinator, TrustedMobileModelRequest
from mobile_readonly_protocol import _reply, _unique_object


SEND_ROUTE, REPLY_ROUTE = Action.ENROLLED_SEND.value, Action.ENROLLED_REPLY.value
TEXT_HEADER = "x-dot-mobile-enrolled-text"
MAX_INPUT_BYTES = 2048
MAX_RESPONSE_BYTES = 8192
_SCOPE_SECONDS = 120
_PILOT_MAX_OPERATIONS = 1
_SELECTOR = re.compile(r"[0-9a-f]{32}")


@dataclass(frozen=True, slots=True, repr=False, eq=False)
class EnrolledTextPermission:
    scope: EnrolledConversationGrant
    binding: bytes
    selector: str
    expires: int
    deadline: float


@dataclass(frozen=True, slots=True, repr=False, eq=False)
class _Job:
    operation: str
    text: str
    permission: EnrolledTextPermission


def _is_operation(op):
    return type(op) is str and len(op) == 36 and TURN_ID.fullmatch(op) is not None


def _parse(action, body):
    try:
        obj = json.loads(body.decode("utf-8"), object_pairs_hook=_unique_object)
        if type(obj) is not dict:
            return None
        if action is Action.ENROLLED_REPLY:
            if body == b"{}":
                return (None, None, None)
            op = obj.get("operation_id")
            return (op, None, None) if set(obj) == {"operation_id"} and _is_operation(op) else None
        if set(obj) != {"operation_id", "text", "grant"} or not _is_operation(obj["operation_id"]):
            return None
        text, grant = obj["text"], obj["grant"]
        if type(grant) is not str or len(grant) != 32 or _SELECTOR.fullmatch(grant) is None:
            return None
        if (type(text) is not str or not text.strip() or "\0" in text or len(text) > MAX_INPUT_BYTES
                or len(text.encode("utf-8")) > MAX_INPUT_BYTES):
            return None
        return obj["operation_id"], text, grant
    except (UnicodeError, ValueError, RecursionError):
        return None


def _wire_available(permission):
    payload = {"state": "send_ready", "expires_at": permission.expires, "grant": permission.selector}
    return _reply(200, json.dumps(payload, separators=(",", ":")).encode("ascii"))


def _wire_projection(job, state, reply_text=None):
    payload = {"state": state, "operation_id": job.operation}
    if type(reply_text) is str:
        payload["text"] = reply_text
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(data) > MAX_RESPONSE_BYTES:
        data = json.dumps({"state": "unavailable", "operation_id": job.operation},
                          separators=(",", ":")).encode("ascii")
    return _reply(200, data)


class _EnrolledEgress:
    """Exact, one-use provider handoff; no waits while model bytes are offered."""
    def __init__(self, channel, job):
        self._channel, self._job, self._used = channel, job, False

    def live(self):
        channel = self._channel
        return (not self._used and not channel._closed and channel._job is self._job
                and channel._permission is self._job.permission)

    @contextmanager
    def model_egress(self, prompt):
        channel, job = self._channel, self._job
        pairing = channel._pairing
        if prompt != job.text or not self.live() or not pairing._lock.acquire(False):
            yield False
            return
        try:
            with pairing._tx(app=channel._owner, read_fence=True) as (db, now):
                if (not self.live() or channel._active(db, now, attached=True) is not job.permission
                        or not channel._project(db, job, egress=True) or not channel._release_current(job.permission)):
                    yield False
                    return
                self._used = True
                yield True  # Existing provider attempts ONE bounded nonblocking local send.
        finally:
            pairing._lock.release()


class _EnrolledText:
    def __init__(self, owner, provider):
        self._owner, self._provider = owner, provider
        self._pairing, self._store = owner._pairing, owner._app
        self._engine_gate = Lock()
        self._permission = self._job = self._worker = None
        self._accepted = 0
        self._queued = self._closed = False
        self._relay = None  # LOCAL mode is selected only by this existing factory.

    def _row(self, c, permit):
        return (self._pairing._commitment, c.device, c.session, permit.scope._generation,
                permit.binding, permit.selector, permit.expires)

    def _active(self, db, now, *, attached):
        permit, candidate = self._permission, self._pairing._candidate
        if (self._closed or permit is None or candidate is None or now >= permit.expires
                or monotonic() >= permit.deadline
                or self._owner._ready(db, now, candidate, attached=attached) is not permit.scope):
            return None
        row = db.execute("""SELECT authority,device_id,session_digest,scope_generation,binding,selector,expires_at
            FROM main.mobile_enrolled_text_permission WHERE one=1""").fetchone()
        return permit if row == self._row(candidate, permit) else None

    def _release_current(self, permit):
        return (permit is not None and self._permission is permit and not self._closed
                and monotonic() < permit.deadline and self._owner._release_current(permit.scope)
                and self._pairing._last_wall < permit.expires)

    def allow_send(self, scope, *, confirmed=False):
        """Separate native opt-in for exact approved conversation; no phone route."""
        if (confirmed is not True or not self._owner._local() or type(scope) is not EnrolledConversationGrant):
            return None
        pairing = self._pairing
        with pairing._lock:
            if (self._closed or self._permission is not None and self._permission.scope is self._owner._grant
                    or self._worker is not None and self._worker.is_alive()):
                return None
            try:
                with pairing._tx(app=self._owner) as (db, now):
                    c = pairing._candidate
                    if c is None or self._owner._ready(db, now, c) is not scope:
                        return None
                    expires = min(scope.expires, now + _SCOPE_SECONDS)
                    deadline = min(scope._deadline, monotonic() + expires - now)
                    binding = sha256(b"dot.enrolled.text.v1\0" + pairing._commitment + c.session
                                     + scope._generation + token_bytes(32)).digest()
                    permit = EnrolledTextPermission(scope, binding, token_bytes(16).hex(), expires, deadline)
                    db.execute("DELETE FROM main.mobile_enrolled_text_permission WHERE one=1 AND authority=?",
                               (pairing._commitment,))
                    db.execute("INSERT INTO main.mobile_enrolled_text_permission VALUES (1,?,?,?,?,?,?,?)",
                               self._row(c, permit))
                self._permission = permit
                self._job = None
                self._accepted = 0
                self._queued = False
                return permit
            except _REFUSED:
                return None

    def snapshot(self, scope):
        """Native metadata-only status; no cookie, generation, work or grant creation."""
        if not self._owner._local() or type(scope) is not EnrolledConversationGrant:
            return "unavailable"
        pairing = self._pairing
        with pairing._lock:
            try:
                with pairing._tx(app=self._owner, read_fence=True) as (db, now):
                    c = pairing._candidate
                    if self._closed or c is None or self._owner._ready(db, now, c) is not scope:
                        return "unavailable"
                    if self._active(db, now, attached=True) is None:
                        return "off"
                    return "used" if self._accepted >= _PILOT_MAX_OPERATIONS else "available"
            except _REFUSED:
                return "unavailable"

    def _retire_locked(self):
        self._permission = self._job = None
        self._queued = False

    def revoke_send(self, permission, *, confirmed=False):
        if (confirmed is not True or not self._owner._local()
                or type(permission) is not EnrolledTextPermission):
            return False
        pairing = self._pairing
        with pairing._lock:
            if self._closed or self._permission is not permission:
                return False
            self._retire_locked()
            try:
                with pairing._tx(active=False) as (db, _):
                    return db.execute("""DELETE FROM main.mobile_enrolled_text_permission
                        WHERE one=1 AND binding=?""", (permission.binding,)).rowcount == 1
            except _REFUSED:
                return False

    def close(self):
        if not self._owner._local():
            return False
        pairing = self._pairing
        with pairing._lock:
            self._stop_locked()
            try:
                with pairing._tx(active=False) as (db, _):
                    db.execute("DELETE FROM main.mobile_enrolled_text_permission WHERE one=1 AND authority=?",
                               (pairing._commitment,))
                return True
            except _REFUSED:
                return False

    def _stop_locked(self):
        self._closed = True
        self._retire_locked()

    def _admit(self, db, now, operation, text, selector):
        permit = self._active(db, now, attached=False)
        if (permit is None or selector != permit.selector or self._accepted >= _PILOT_MAX_OPERATIONS
                or self._job is not None):
            return None
        scope = permit.scope
        # The active joined transaction reserves handset, desktop, session
        # and native grant. Visit the actual app separately, write only there,
        # and recheck the selected row inside that app's SQLite transaction.
        with self._store._expect_existing_mobile_thread(scope.thread, scope._stamp):
            result = self._store.begin_mobile_model_turn(
                scope.thread, operation, text, origin_binding=permit.binding)
        if result["created"] is not True:
            return None  # This endpoint never uses SEND to replay a durable operation.
        self._accepted += 1
        job = self._job = _Job(operation, text, permit)
        self._queued = True
        return job

    def _after_admit(self, job):
        pass  # LOCAL already committed in the owning app; RELAY commits in the enclosing Tx.

    def _project(self, db, job, *, reply=False, egress=False):
        return self._store._enrolled_turn_projection(
            db, job.permission.scope.thread, job.operation, job.permission.binding, job.text,
            reply=reply, egress=egress)

    def _dispatch_due(self):
        # The listener invokes this AFTER the request's pairing lock and
        # transactions exit. Lacking a browser receipt does not retry or
        # prevent the one already admitted operation from running once.
        pairing = self._pairing
        with pairing._lock:
            job = self._job
            if (self._closed or not self._queued or job is None or job.permission is not self._permission):
                return
            self._queued = False  # Rule out rearming on any subsequent STATUS/REPLY/reconnect.
            self._worker = Thread(target=self._run_once, args=(job,), name="dot-enrolled-current-text", daemon=True)
            try:
                self._worker.start()
            except RuntimeError:
                self._worker = None

    def _run_once(self, job):
        permission, pairing = job.permission, self._pairing
        scope = permission.scope

        @contextmanager
        def authorize(request):
            if (type(request) is not TrustedMobileModelRequest or request.thread_id != scope.thread
                    or request.operation_id != job.operation or request.text != job.text
                    or request.origin_binding != permission.binding or request.prior_user_texts):
                yield None
                return
            with pairing._lock:
                with pairing._tx(read_fence=True) as (db, now):
                    live = self._job is job and self._active(db, now, attached=False) is permission
                    yield permission.binding if live else None

        permit = _EnrolledEgress(self, job)
        def provider(context):
            # Reuse the real provider's exact current-only parser, bounded
            # one-slot TCP model path and guarded one-write branch. The
            # default provider need not import this source-only experiment.
            if not self._provider._enabled or not permit.live():
                raise LocalMobileTextUnavailable("disabled")
            return self._provider._call((_one_prompt(context),), None, permit)

        runner = MobileModelCoordinator(
            self._store, authority_gate=self._engine_gate, authorize=authorize,
            local_provider=provider, enabled=True, _retry_busy_completion=True)
        try:
            with self._store._expect_existing_mobile_thread(scope.thread, scope._stamp):
                runner.resume(TrustedMobileModelRequest(scope.thread, job.operation, job.text,
                                                        permission.binding), expected_attempts=0)
        except _REFUSED:
            pass


def open_enrolled_text_channel(*, enabled=False, confirmed=False, owner=None, local_model=None):
    """Only native startup with an explicit loopback text provider can mount this pilot."""
    if (enabled is not True or confirmed is not True or type(owner) is not _EnrolledConversationOwner
            or type(local_model) is not LoopbackMobileTextProvider or local_model._enabled is not True
            or not owner._local() or owner._split_thread is not None):
        return None
    pairing = owner._pairing
    with pairing._lock:
        if pairing._text_channel is not None or pairing._scope_owner is not owner:
            return None
        try:
            with pairing._tx(app=owner) as (db, _):
                db.execute("""CREATE TABLE main.mobile_enrolled_text_permission(
                    one INTEGER PRIMARY KEY CHECK(one=1), authority BLOB NOT NULL,
                    device_id TEXT NOT NULL, session_digest BLOB NOT NULL, scope_generation BLOB NOT NULL,
                    binding BLOB NOT NULL, selector TEXT NOT NULL, expires_at INTEGER NOT NULL)""")
            pairing._text_channel = _EnrolledText(owner, local_model)
            return pairing._text_channel
        except _REFUSED:
            return None

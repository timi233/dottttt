"""Explicit enrolled-to-existing-mailbox relay slice, never local inference.

Only a vetted same-process joined desktop/handset profile can select this
destination today. Desktop workspace is the sole writer of the actual task.
Metadata records one prepared native offer; no prompt or reply is persisted
in the coordinator database. Existing mTLS poll/ready/publish and original
reply semantics stay exactly those of the mailbox. Network restart recovery
and cross-host route authority are not introduced by this adapter.
"""
from contextlib import ExitStack, contextmanager
from hashlib import sha256
import sys
from threading import Event
from time import monotonic

from mobile_coordinator_mailbox import _timestamp
from mobile_coordinator_service import LoopbackCoordinator
from mobile_enrolled_conversation_scope import EnrolledConversationGrant, _EnrolledConversationOwner
from mobile_enrolled_phone_joined import _REFUSED
from mobile_enrolled_text import _EnrolledText, _Job
from mobile_native_operation_authority import open_native_operation_authority
from mobile_outbound_owner import DesktopOutboundPeer
from mobile_readonly_protocol import _DENIED


_ROUTE = ("deployment", "desktop", "device", "session", "workspace", "thread_id")


class _EnrolledMailboxText(_EnrolledText):
    def __init__(self, owner, service, peer, scope):
        super().__init__(owner, None)
        self._relay = self
        self._service, self._scope = service, scope
        self._device = peer.device
        self._labels = (peer.deployment, peer.desktop, peer.device, peer.session,
                        owner._pairing._sessions._scope, scope.thread)
        self._operator = open_native_operation_authority(enabled=True)
        self._generation = self._native_grant = self._review_ticket = self._stage_handle = None
        self._split = owner._split_thread is not None
        self._operation_control = self._projection = None
        self._cutoff = Event()
        self._cutoff_cleaned = False

    def _matches_scope(self, route):
        return (type(route) is dict and set(route) in (set(_ROUTE), {*_ROUTE, "generation"})
                and all(route.get(k) == v for k, v in zip(_ROUTE, self._labels))
                and ("generation" not in route or route["generation"] == self._generation))

    def _derive(self, route):
        # Called only by the already approved native stage activation, never
        # by a poll or text body. The actual service must recheck it afterward.
        if (type(route) is not dict or set(route) != {*_ROUTE, "generation"}
                or not self._matches_scope({k: route[k] for k in _ROUTE})):
            return None
        with self._pairing._lock:
            if (self._closed or self._cutoff.is_set() or self._generation is not None
                    or self._split and self._operation_control is None):
                return None
            self._generation = route["generation"]
        return self._authorize

    def _authorize(self, operation, text):
        # Pure mailbox callback, no reentering the coordinator or a registry
        # transaction. Its caller owns the compound role/scope check.
        job, native = self._job, self._native_grant
        return (not self._closed and not self._cutoff.is_set() and job is not None and native is not None
                and self._permission is job.permission and job.operation == operation
                and job.text == text and native.authorize(operation, text)
                and (not self._split or self._operation_control.allows(self._projection)))

    @contextmanager
    def _coordinator_guard(self, route):
        # Single global order for RELAY: service -> pairing -> joined SQLite
        # -> mailbox. Never call the independent verifier's own SQLite Tx.
        pairing = self._pairing
        with pairing._lock, ExitStack() as active:
            if self._closed or self._cutoff.is_set() or not self._matches_scope(route):
                yield False
                return
            try:
                db, now = active.enter_context(pairing._tx(app=self._owner, read_fence=True))
                candidate = pairing._candidate
                live = (candidate is not None and candidate.device == self._device
                        and self._owner._ready(db, now, candidate) is self._scope)
                job = self._job
                if live and self._native_grant is not None:
                    live = (job is not None and self._active(db, now, attached=True) is job.permission
                            and self._offer_phase(db, job) == "queued"
                            and self._authorize(job.operation, job.text))
            except _REFUSED:
                active.close()
                yield False
                return
            if not live:
                active.close()
            yield live

    def stage(self, *, expires=None, confirmed=False):
        """Inert until the real desktop native review supplies its generation."""
        if confirmed is not True or not self._owner._local() or not _timestamp(expires):
            return None
        stage = self._service.stage_scope(dict(zip(_ROUTE, self._labels)),
            expires=min(expires, self._scope._deadline), confirmed=True, derive_authorize=self._derive)
        if stage is not None:
            with self._pairing._lock:
                if self._closed or self._cutoff.is_set():
                    stage.signal_cancel()
                    return None
                self._stage_handle = stage
        return stage

    def bind_inherited_operations(self, channels, custody, *, confirmed=False):
        """Native-only; exact parent-owned GEN and OP twins of the same child."""
        # The existing supervisor is the Linux pidfd/anonymous-FD contract.
        # Local readiness/evidence is not an installed Windows counterpart.
        if confirmed is not True or sys.platform != "linux":
            return False
        from mobile_native_child_supervisor import NativeChildChannels, OwnedNativeChild
        from mobile_local_operation_ipc import LocalOperationSupervisor

        if (not self._split or not self._owner._local()
                or type(channels) is not NativeChildChannels or type(custody) is not OwnedNativeChild
                or channels._owned is not custody or not channels._claimed or not channels._started
                or channels._closed.is_set() or custody._owner != self._owner._pid
                or custody._receipt is not None):
            return False
        control = channels.operation_control
        if type(control) is not LocalOperationSupervisor or not control._worker.is_alive():
            return False
        service = self._service
        with service._lock, self._pairing._lock:
            if (self._closed or self._cutoff.is_set() or self._operation_control is not None
                    or service._stage_control is None or service._stage_claimed
                    or control._stage is not self._stage_handle
                    or self._stage_handle is not service._stage):
                return False
            self._operation_control = control
            return True

    def allow_send(self, scope, *, confirmed=False):
        if scope is not self._scope:
            return None
        with self._service._lock:
            if self._cutoff.is_set():
                return None
            return super().allow_send(scope, confirmed=confirmed)

    def _wire_take(self, **request):
        service = self._service
        with service._lock:
            if not service._live() or service._enrolled_relay is not self or self._cutoff.is_set() or service._seen is None:
                return _DENIED
            return self._pairing._reply(**request)

    def _offer_row(self, job):
        pair, candidate = self._pairing, self._pairing._candidate
        return (pair._commitment, self._device, candidate.session, job.permission.binding,
                self._generation, job.operation, sha256(job.text.encode("utf-8")).digest())

    def _offer_phase(self, db, job):
        row = db.execute("""SELECT authority,device_id,session_digest,permission,route_generation,
            operation_id,prompt_digest,phase FROM main.mobile_enrolled_relay_offer WHERE one=1""").fetchone()
        return row[-1] if row is not None and row[:-1] == self._offer_row(job) else None

    def _admit(self, db, now, operation, text, selector):
        permit = self._active(db, now, attached=True)
        if (permit is None or self._accepted or permit.selector != selector or self._job is not None
                or not self._matches_scope(self._service._scope) or self._generation is None
                or db.execute("SELECT 1 FROM main.mobile_enrolled_relay_offer").fetchone() is not None):
            return None
        job = _Job(operation, text, permit)
        db.execute("INSERT INTO main.mobile_enrolled_relay_offer VALUES (1,?,?,?,?,?,?,?,'prepared')",
                   self._offer_row(job))
        return job

    def _after_admit(self, job):
        # Enclosing SQLite COMMIT is complete before custody of the original
        # text moves to the short-lived in-memory native review.
        self._job, self._accepted = job, 1

    def _dispatch_due(self):
        # No local provider, no auto-release before native operation review.
        pass

    def pending_review(self):
        """Native coordinator operator only. No raw proposal ever on a phone READ."""
        if not self._owner._local():
            return None
        service, pair = self._service, self._pairing
        with service._lock, pair._lock:
            try:
                with pair._tx(app=self._owner, read_fence=True) as (db, now):
                    job = self._job
                    scope = service._scope
                    if (job is None or self._cutoff.is_set()
                            or not self._matches_scope(scope) or not service._live()
                            or self._active(db, now, attached=True) is not job.permission
                            or self._offer_phase(db, job) != "prepared"):
                        return None
                if self._review_ticket is None:
                    self._review_ticket = self._operator.propose(scope=scope, operation_id=job.operation, prompt=job.text)
                ticket = self._review_ticket
                return ticket if self._operator.pending(ticket) else None
            except _REFUSED:
                return None

    def queue(self, review, *, confirmed=False, allow_send=False, allow_original_reply=False):
        """Only the exact reviewed offer once; desktop still grants independently."""
        if not self._owner._local():
            return False
        service, pair = self._service, self._pairing
        with service._lock, pair._lock:
            job = self._job
            if (job is None or self._cutoff.is_set() or self._native_grant is not None or not service._live()
                    or review is None or review is not self._review_ticket):
                return False
            self._review_ticket = None
            native = self._operator.confirm(review, confirmed=confirmed, allow_send=allow_send,
                                            allow_original_reply=allow_original_reply)
            if native is None:
                self._retire_locked()
                return False
            scope = service._scope.copy()
            deadline = min(service._generation_deadline, job.permission.deadline)
            control = self._operation_control

        # OP is a real one-use interprocess ACK, never service/SQLite-locked.
        projection = None
        if self._split:
            if control is not None:
                projection = native.export_exact_operation(
                    review, scope, origin=service.desktop_origin, expires=min(deadline, native.expires))
            if projection is None or not control.arm(native, projection) or not control.allows(projection):
                service.revoke()  # Never move a missing receipt to a local execution path.
                return False

        with service._lock, pair._lock:
            try:
                with pair._tx(app=self._owner) as (db, now):
                    if (self._cutoff.is_set() or self._job is not job or not service._live()
                            or service._scope != scope
                            or self._split and not control.allows(projection)
                            or not native.matches_scope(scope) or not native.authorize(job.operation, job.text)
                            or self._active(db, now, attached=True) is not job.permission
                            or self._offer_phase(db, job) != "prepared"):
                        raise ValueError("exact relay offer no longer available")
                    used = db.execute("UPDATE main.mobile_enrolled_relay_offer SET phase='queued' "
                                      "WHERE one=1 AND operation_id=? AND phase='prepared'", (job.operation,))
                    if used.rowcount != 1:
                        raise ValueError("relay offer already spent")
                self._native_grant, self._projection = native, projection
                # One handoff after main committed. No phone retry or fallback.
                with pair._tx(app=self._owner, read_fence=True) as (db, now):
                    if (self._offer_phase(db, job) != "queued" or not service._live()
                            or self._active(db, now, attached=True) is not job.permission
                            or not self._authorize(job.operation, job.text)):
                        raise ValueError("queued relay offer became inactive")
                    if service._box.submit(service._ref, job.operation, job.text) != "waiting":
                        raise ValueError("exact mailbox did not accept offer")
                return True
            except _REFUSED:
                self._retire_locked()
                return False

    def retire_inherited(self, *, confirmed=False):
        """Local stop first; true ONLY when the actual child confirms a drain."""
        if confirmed is not True or not self._split or not self._owner._local():
            return False
        control = self._operation_control
        self._service.revoke()
        return control is not None and control.retire() is True

    def _project(self, db, job, *, reply=False, egress=False):
        if egress:
            return None  # Relay does not have a model/provider.
        phase = self._offer_phase(db, job)
        if phase == "prepared":
            return "pending", None
        service = self._service
        if phase != "queued" or service._box is None:
            return None
        status = service._box.status(service._ref, job.operation)
        if status == "reply":
            text = service._box.read(service._ref, job.operation) if reply else None
            return "complete", text
        if status in ("waiting", "unconfirmed"):
            return "pending", None  # Neither establishes a durable desktop result.
        return "unknown", None

    def _release_current(self, permit):
        return not self._cutoff.is_set() and super()._release_current(permit)

    def _signal_cutoff(self):
        # Called with the coordinator lock held. Do not acquire a blocking
        # pairing lock: this caller may already hold it. The signal stops new
        # releases immediately; the next safe local tick can clear references.
        self._cutoff.set()
        stage = self._stage_handle
        if stage is not None:
            stage.signal_cancel()
        self._finish_cutoff()

    def _finish_cutoff(self):
        if self._cutoff.is_set() and not self._cutoff_cleaned and self._pairing._lock.acquire(False):
            try:
                self._retire_locked()
            finally:
                self._pairing._lock.release()

    def _retire_scope_locked(self, scope):
        # Pairing scope owner already holds the pairing lock. Never reenter
        # the coordinator here; the staged cutoff is a pure local Event.
        if scope is self._scope:
            self._retire_locked()

    def _retire_locked(self):
        self._cutoff.set()
        if self._stage_handle is not None:
            self._stage_handle.signal_cancel()
        if self._operation_control is not None:
            self._operation_control.signal_retire()
        super()._retire_locked()
        self._review_ticket = self._native_grant = None
        self._operator.revoke()
        self._cutoff_cleaned = True


def open_enrolled_mailbox_text_channel(*, enabled=False, confirmed=False, owner=None, coordinator=None,
                                       peer=None, scope=None):
    """Alternative RELAY initialization; cannot overlap or fall back to LOCAL."""
    # The enrolled listener is Linux-only today; refuse before examining
    # even a correctly typed owner or opening durable relay state.
    if (enabled is not True or confirmed is not True or sys.platform != "linux"
            or type(owner) is not _EnrolledConversationOwner
            or type(coordinator) is not LoopbackCoordinator or type(peer) is not DesktopOutboundPeer
            or type(scope) is not EnrolledConversationGrant or not owner._local()):
        return None
    pair = owner._pairing
    if (pair._desktop is not coordinator._proof or owner._host._history_enabled
            or owner._host._private_binding is not None):
        return None  # Exactly the same committed desk enrollment, not matching labels alone.
    with coordinator._lock, pair._lock:
        if (not coordinator._enrolled_only or coordinator._native != (owner._pid, owner._owner)
                or coordinator._stop.is_set() or coordinator._spent or coordinator._pairing is not None
                or coordinator._phone_server is not None or coordinator._enrolled_relay is not None
                or pair._text_channel is not None or pair._scope_owner is not owner):
            return None
        pin = coordinator._pin
        if (peer.deployment, peer.desktop, pair._sessions._scope) != (pin.deployment, pin.desktop, pin.workspace):
            return None
        try:
            with pair._tx(app=owner) as (db, now):
                c = pair._candidate
                if c is None or c.device != peer.device or owner._ready(db, now, c) is not scope:
                    return None
                db.execute("""CREATE TABLE main.mobile_enrolled_text_permission(
                    one INTEGER PRIMARY KEY CHECK(one=1), authority BLOB NOT NULL,
                    device_id TEXT NOT NULL, session_digest BLOB NOT NULL, scope_generation BLOB NOT NULL,
                    binding BLOB NOT NULL, selector TEXT NOT NULL, expires_at INTEGER NOT NULL)""")
                db.execute("""CREATE TABLE main.mobile_enrolled_relay_offer(
                    one INTEGER PRIMARY KEY CHECK(one=1), authority BLOB NOT NULL,
                    device_id TEXT NOT NULL, session_digest BLOB NOT NULL, permission BLOB NOT NULL,
                    route_generation TEXT NOT NULL, operation_id TEXT NOT NULL UNIQUE,
                    prompt_digest BLOB NOT NULL, phase TEXT NOT NULL CHECK(phase IN ('prepared','queued')))""")
            relay = _EnrolledMailboxText(owner, coordinator, peer, scope)
            # The intermediary terminates both TLS legs and sees plaintext.
            # A prepared native-local history intent never travels here.
            owner._retire_history_locked()
            pair._text_channel = coordinator._enrolled_relay = relay
            return relay
        except _REFUSED:
            return None

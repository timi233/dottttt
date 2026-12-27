"""Native consent for metadata-only bootstrap of one enrolled conversation.

This is not a chat grant, browser status API, process launcher or default
integration. Only an existing exact private AssistantStore and Workbench can
be bound, on their native owner's thread. Reuse the enrolled listener's
durable pairing checks; the same SQLite reservation also checks the app row.
Only the separate pairing database is written. The optional history review
and hash-bound native intent perform no writes; a separately enabled direct
listener may read only the exact approved rows in a joined read reservation.
Treat this as source-only loopback; owner must control workspace files and
prevent rollback/replacement.
"""
from contextlib import ExitStack
from dataclasses import dataclass, field
from hashlib import sha256
from hmac import compare_digest
import os
from pathlib import Path
import re
from secrets import token_bytes
from threading import get_ident
from time import monotonic

from assistant_store import existing_thread_stamp
from mobile_backend_local import _main_database, bind_local_status_backend
from mobile_enrolled_pairing_listener import _EnrolledPairingListener
from mobile_enrolled_phone_joined import _pin, _REFUSED
from mobile_pairing_owner import PairedPhone
from mobile_first_party_host import HISTORY_SECONDS, _history_refs, _reviewed_history_rows


_THREAD = re.compile(r"[a-f0-9]{32}")
_MAX_SCOPE_TTL = 120


@dataclass(frozen=True, slots=True, eq=False, repr=False)
class EnrolledConversationReview:
    phone: PairedPhone
    thread: str
    title: str
    _stamp: bytes = field(repr=False)


@dataclass(frozen=True, slots=True, eq=False, repr=False)
class EnrolledConversationGrant:
    phone: PairedPhone
    thread: str
    expires: int
    _stamp: bytes
    _generation: bytes
    _deadline: float


@dataclass(frozen=True, slots=True, eq=False, repr=False)
class EnrolledHistoryReview:
    """Native local-only preview, never a response or portable capability."""
    phone: PairedPhone
    thread: str
    title: str
    messages: tuple
    _scope: EnrolledConversationGrant
    _binding: tuple
    _refs: tuple
    _deadline: float


@dataclass(frozen=True, slots=True, eq=False, repr=False)
class EnrolledHistoryGrant:
    """Exact ephemeral intent; optional distinct direct-reader proof, no text."""
    phone: PairedPhone
    thread: str
    expires: int
    _scope: EnrolledConversationGrant
    _binding: tuple
    _refs: tuple
    _deadline: float
    _view_scope: str | None = None
    _read_proof: str | None = None


def _thread_id(thread):
    return type(thread) is str and _THREAD.fullmatch(thread) is not None


class _EnrolledConversationOwner:
    def __init__(self, listener, app, work, source, *, relay_thread=None):
        self._host, self._app, self._work, self._source = listener, app, work, source
        self._pairing = listener._pairing
        self._split_thread = relay_thread
        self._assistant_db, self._work_db = (app._db, work.db) if relay_thread is None else (None, None)
        self._pid, self._owner = os.getpid(), get_ident()
        self._workspace = sha256(os.fsencode(str(source.path))
                                 + repr(source.file_id).encode("ascii")).digest()
        self._handles = self._shown = self._grant = None
        self._history_shown = self._history_grant = None
        self._closed = False

    def _local(self):
        return os.getpid() == self._pid and get_ident() == self._owner

    def _current(self):
        try:
            if self._closed or os.getpid() != self._pid or not self._host._current() or not self._source.current():
                return False
            if self._split_thread is not None:
                # Only app file/row metadata survives split setup here. The
                # inherited native child owns all app write and model authority.
                return self._app is None and self._work is None
            return (not self._work.stop.is_set()
                    and self._app._db is self._assistant_db and self._work.db is self._work_db
                    # Pure CPython connection-lifetime checks; no DB query or
                    # runtime lock reentry while the compound DB take is held.
                    and type(self._assistant_db.in_transaction) is bool
                    and type(self._work_db.in_transaction) is bool)
        except _REFUSED:
            return False

    def _identity(self, db, thread, *, native_title=False):
        if self._split_thread is not None and thread != self._split_thread:
            return None
        if native_title:
            row = db.execute("""SELECT rowid, created_at, title FROM app.assistant_threads
                            WHERE id=? AND length(title) BETWEEN 1 AND 256 AND length(created_at) BETWEEN 1 AND 64""",
                             (thread,)).fetchone()
        else:
            row = db.execute("""SELECT rowid, created_at FROM app.assistant_threads
                            WHERE id=? AND length(created_at) BETWEEN 1 AND 64""", (thread,)).fetchone()
        if row is None or type(row[0]) is not int or row[0] <= 0 or type(row[1]) is not str:
            return None
        stamp = existing_thread_stamp(thread, *row[:2])
        if native_title:
            return (stamp, row[2]) if type(row[2]) is str and "\x00" not in row[2] else None
        return stamp

    def _phone(self, db, now):
        pairing = self._pairing
        candidate = pairing._candidate
        if candidate is not None and pairing._confirmed(db, candidate, now):
            return candidate
        return None

    def phone(self, *, wait=True):
        """Native only. A nonblocking check treats a busy owner as unavailable."""
        if not self._local():
            return None
        pairing = self._pairing
        if not pairing._lock.acquire(blocking=wait):
            return None
        try:
            with pairing._tx(app=self) as (db, now):
                c = self._phone(db, now)
                return PairedPhone(c.device) if c is not None else None
        except _REFUSED:
            return None
        finally:
            pairing._lock.release()

    def review(self, phone, thread_id):
        """Capture exact current app row and label on this native owner."""
        if not self._local() or type(phone) is not PairedPhone or not _thread_id(thread_id):
            return None
        with self._pairing._lock:
            self._shown = None  # A new click invalidates any older dialog.
            try:
                with self._pairing._tx(app=self) as (db, now):
                    c = self._phone(db, now)
                    if c is None or phone.device_id != c.device:
                        return None
                    chosen = self._identity(db, thread_id, native_title=True)
                    if chosen is None:
                        return None
                    stamp, title = chosen
                self._shown = EnrolledConversationReview(phone, thread_id, title, stamp)
                return self._shown
            except _REFUSED:
                return None

    def grant(self, shown, *, confirmed=False, duration=_MAX_SCOPE_TTL):
        """Replace only this profile's scope after explicit native comparison."""
        if (not self._local() or confirmed is not True or type(shown) is not EnrolledConversationReview
                or type(duration) is not int or not 1 <= duration <= _MAX_SCOPE_TTL):
            return None
        pairing = self._pairing
        with pairing._lock:
            if shown is not self._shown:
                return None
            self._shown = None
            try:
                with pairing._tx(app=self) as (db, now):
                    c = self._phone(db, now)
                    if (c is None or shown.phone.device_id != c.device
                            or self._identity(db, shown.thread, native_title=True) != (shown._stamp, shown.title)):
                        return None
                    expires = min(now + duration, *pairing._activation[:2])
                    deadline = min(monotonic() + expires - now, pairing._activation[2])
                    grant = EnrolledConversationGrant(shown.phone, shown.thread, expires, shown._stamp,
                                                      token_bytes(32), deadline)
                    db.execute("DELETE FROM main.mobile_enrolled_chat_scope WHERE one=1 AND authority=? AND workspace=?",
                               (pairing._commitment, self._workspace))
                    db.execute("INSERT INTO main.mobile_enrolled_chat_scope VALUES (1,?,?,?,?,?,?,?,?,?)",
                               self._row(grant, c))
                    if deadline <= monotonic() or expires <= pairing._sessions._read_clock():
                        raise ValueError("native scope expired during grant")
                self._retire_relay_locked(self._grant)
                self._retire_history_locked()
                self._grant = grant
                return grant
            except _REFUSED:
                return None

    def _row(self, grant, candidate):
        return (self._pairing._commitment, candidate.device, candidate.session, candidate.attempt,
                self._workspace, grant.thread, grant._stamp, grant._generation, grant.expires)

    def _ready(self, db, now, candidate, *, attached=True):
        grant = self._grant
        if (not self._current() or grant is None or grant.phone.device_id != candidate.device
                or now >= grant.expires or monotonic() >= grant._deadline
                or not self._pairing._confirmed(db, candidate, now)
                or attached and self._identity(db, grant.thread) != grant._stamp):
            return None
        row = db.execute("""SELECT authority,device_id,session_digest,attempt_id,workspace,thread_id,
                            thread_stamp,generation,expires_at FROM main.mobile_enrolled_chat_scope
                            WHERE one=1""").fetchone()
        return grant if row == self._row(grant, candidate) else None

    def _release_current(self, scope):
        """Same active transaction; repeat local cutoff closest to TLS release."""
        if (type(scope) is not EnrolledConversationGrant or scope is not self._grant
                or monotonic() >= scope._deadline or not self._current()):
            return False
        pairing = self._pairing
        wall = pairing._sessions._read_clock()
        if wall < pairing._last_wall:
            return False
        pairing._last_wall = wall
        return wall < scope.expires and monotonic() < scope._deadline

    def _retire_history_locked(self):
        self._history_shown = self._history_grant = None

    def _history_binding(self, db, now, scope):
        # No existing coordinator path is a trusted transcript transport.
        # The split profile intentionally has no native app handle, and the
        # relay's TLS termination sees plaintext and could change its browser
        # code. Neither may even prepare a retrospective disclosure here.
        pairing = self._pairing
        channel = pairing._text_channel
        if (self._split_thread is not None or self._app is None
                or self._work is None or channel is not None and channel._relay is not None
                or type(scope) is not EnrolledConversationGrant or scope is not self._grant):
            return None
        candidate = self._phone(db, now)
        if candidate is None or self._ready(db, now, candidate) is not scope:
            return None
        return (self._workspace, pairing._commitment, pairing._phone_epoch, pairing._desktop_epoch,
                candidate.device, candidate.session, candidate.attempt, scope._stamp, scope._generation)

    def history_review(self, scope, *, preview_only=False):
        """Explicit native review of at most six recent, positively sourced text rows.

        Preview-only invalidates an earlier grantable review and never makes
        a new one. Actual reading requires separate direct listener opt-in,
        a subsequent native grant, the exact registered handset and cookie.
        """
        if not self._local() or type(preview_only) is not bool:
            return None
        pairing = self._pairing
        if not pairing._lock.acquire(False):
            return None
        try:
            self._history_shown = None
            if self._history_grant is not None:
                return None
            with pairing._tx(app=self, read_fence=True) as (db, now):
                binding = self._history_binding(db, now, scope)
                if binding is None:
                    return None
                stamp, title = self._identity(db, scope.thread, native_title=True)
                if stamp != scope._stamp:
                    return None
                rows = _reviewed_history_rows(db, scope.thread, joined_app=True)
                if rows is None or not self._release_current(scope):
                    return None
                shown = EnrolledHistoryReview(scope.phone, scope.thread, title,
                    tuple(row[-1] for row in rows), scope, binding, _history_refs(rows),
                    min(scope._deadline, monotonic() + 30))
            if not preview_only:
                self._history_shown = shown
            return shown
        except _REFUSED + (UnicodeError,):
            return None
        finally:
            pairing._lock.release()

    def dismiss_history_review(self, shown):
        if not self._local() or type(shown) is not EnrolledHistoryReview:
            return False
        with self._pairing._lock:
            if self._history_shown is not shown:
                return False
            self._history_shown = None
            return True

    def grant_history(self, shown, *, confirmed=False, duration=HISTORY_SECONDS):
        """Prepare a hash-bound intent after reviewing exact rows.

        The default-off listener preserves the local-only preparation.
        Only a separately trusted direct opt-in gives this intent independent
        read scope/proof values. Neither permits SEND or model context.
        """
        if (not self._local() or confirmed is not True or type(shown) is not EnrolledHistoryReview
                or type(duration) is not int or not 1 <= duration <= HISTORY_SECONDS):
            return None
        pairing = self._pairing
        if not pairing._lock.acquire(False):
            return None
        try:
            if shown is not self._history_shown or self._history_grant is not None:
                return None
            self._history_shown = None
            scope = shown._scope
            if not shown.messages or monotonic() >= shown._deadline:
                return None
            with pairing._tx(app=self, read_fence=True) as (db, now):
                binding = self._history_binding(db, now, scope)
                if binding is None or binding != shown._binding:
                    return None
                if self._identity(db, scope.thread, native_title=True) != (scope._stamp, shown.title):
                    return None
                rows = _reviewed_history_rows(db, scope.thread, joined_app=True)
                if (rows is None or _history_refs(rows) != shown._refs
                        or tuple(row[-1] for row in rows) != shown.messages or not self._release_current(scope)):
                    return None
                expires = min(now + duration, scope.expires, *pairing._activation[:2])
                deadline = min(scope._deadline, pairing._activation[2], monotonic() + expires - now)
                if expires <= pairing._sessions._read_clock() or deadline <= monotonic():
                    return None
                # The exact listener option is fixed at native assembly and
                # kept outside every browser and coordinator configuration.
                direct = self._direct_history()
                if self._host._history_enabled and not direct:
                    return None
                grant = EnrolledHistoryGrant(scope.phone, scope.thread, expires, scope,
                    binding, shown._refs, deadline,
                    token_bytes(32).hex() if direct else None,
                    token_bytes(32).hex() if direct else None)
            self._history_grant = grant
            return grant
        except _REFUSED + (UnicodeError,):
            return None
        finally:
            pairing._lock.release()

    def _direct_history(self):
        # Worker-safe local predicate. No owner-thread API or DB reentry.
        channel = self._pairing._text_channel
        return (self._host._history_enabled is True and self._pairing._transport is self._host
                and self._split_thread is None and self._app is not None
                and (channel is None or channel._relay is None) and self._current())

    def _release_history_current(self, grant):
        """Called during final joined take, closest to the single TLS write."""
        if (type(grant) is not EnrolledHistoryGrant or grant is not self._history_grant
                or grant._view_scope is None or grant._read_proof is None
                or not self._direct_history() or monotonic() >= grant._deadline
                or not self._release_current(grant._scope)):
            return False
        # _release_current advanced the pairing's checked wall floor.
        return self._pairing._last_wall < grant.expires and monotonic() < grant._deadline

    def _wire_history(self, db, now, candidate, *, read_proof):
        """Only the exact direct listener's joined read take may use this.

        Caller owns pairing lock and the query-only joined app reservation.
        It must re-run the check during its final take and release synchronously
        under that take. No context, background work or portable receipt.
        """
        grant = self._history_grant
        if (grant is None or candidate is not self._pairing._candidate
                or not self._direct_history() or grant._read_proof is None or grant._view_scope is None):
            return None
        if read_proof is not None and not compare_digest(read_proof, grant._read_proof):
            return None
        binding = self._history_binding(db, now, grant._scope)
        if (binding is None or binding != grant._binding or now >= grant.expires
                or monotonic() >= grant._deadline):
            self._retire_history_locked()
            return None
        rows = _reviewed_history_rows(db, grant.thread, selected=grant._refs, joined_app=True)
        if rows is None or _history_refs(rows) != grant._refs or not self._release_history_current(grant):
            self._retire_history_locked()
            return None
        out = {"thread_id": grant.thread, "history_scope": grant._view_scope,
               "expires_at": grant.expires}
        if read_proof is None:
            out["history_proof"] = grant._read_proof
        else:
            out["messages"] = [{"role": line.role, "text": line.text} for *_, line in rows]
        return grant, out

    def history_current(self, grant):
        """Content-free native liveness; never a disclosure authorization."""
        if not self._local() or type(grant) is not EnrolledHistoryGrant:
            return False
        pairing = self._pairing
        if not pairing._lock.acquire(False):
            return False
        live = False
        try:
            if grant is not self._history_grant:
                return False
            if grant._read_proof is not None and not self._direct_history():
                return False
            with pairing._tx(app=self, read_fence=True) as (db, now):
                scope = grant._scope
                binding = self._history_binding(db, now, scope)
                if (binding is None or binding != grant._binding or now >= grant.expires
                        or monotonic() >= grant._deadline):
                    return False
                rows = _reviewed_history_rows(db, scope.thread, selected=grant._refs, joined_app=True)
                if (rows is None or _history_refs(rows) != grant._refs or not self._release_current(scope)
                        or pairing._sessions._read_clock() >= grant.expires or monotonic() >= grant._deadline):
                    return False
            live = True
            return True
        except _REFUSED + (UnicodeError,):
            return False
        finally:
            if not live and self._history_grant is grant:
                self._retire_history_locked()
            pairing._lock.release()

    def revoke_history(self, grant, *, confirmed=False):
        if not self._local() or confirmed is not True or type(grant) is not EnrolledHistoryGrant:
            return False
        with self._pairing._lock:
            if self._history_grant is not grant:
                return False
            self._retire_history_locked()
            return True

    def _retire_relay_locked(self, grant):
        channel = self._pairing._text_channel
        if grant is not None and channel is not None and channel._relay is not None:
            channel._retire_scope_locked(grant)

    def revoke(self, grant, *, confirmed=False):
        """Revoke only the currently shown native grant, never a replacement."""
        if not self._local() or confirmed is not True or type(grant) is not EnrolledConversationGrant:
            return False
        pairing = self._pairing
        with pairing._lock:
            if self._closed or self._grant is not grant:
                return False
            # A native withdrawal also retires a comparison opened
            # before this revoke. A new explicit review can share again.
            self._retire_relay_locked(grant)
            self._retire_history_locked()
            self._shown = self._grant = None
            try:
                with pairing._tx(active=False) as (db, _):
                    return db.execute("""DELETE FROM main.mobile_enrolled_chat_scope WHERE one=1
                        AND authority=? AND workspace=? AND generation=?""",
                                      (pairing._commitment, self._workspace, grant._generation)).rowcount == 1
            except _REFUSED:
                return False

    def _stop_locked(self):
        if not self._closed:
            self._closed = True
            self._retire_relay_locked(self._grant)
            self._retire_history_locked()
            self._shown = self._grant = None
            if self._handles is not None:
                self._handles.close()

    def close(self):
        """Retire this share and release the native app pin; not an app shutdown."""
        if not self._local():
            return False
        pairing = self._pairing
        with pairing._lock:
            self._stop_locked()
            try:
                with pairing._tx(active=False) as (db, _):
                    db.execute("DELETE FROM main.mobile_enrolled_chat_scope WHERE one=1 AND authority=? AND workspace=?",
                               (pairing._commitment, self._workspace))
                return True
            except _REFUSED:
                return False

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def open_enrolled_conversation_owner(*, enabled=False, confirmed=False, listener=None, assistant=None, workbench=None):
    """A trusted local desktop may bind the listener to its already open private app."""
    if (enabled is not True or confirmed is not True or type(listener) is not _EnrolledPairingListener
            or not listener._current()):
        return None
    pairing = listener._pairing
    try:
        bind_local_status_backend(workspace_scope=pairing._sessions._scope, assistant=assistant, workbench=workbench)
        with assistant._tx():
            app_path = Path(_main_database(assistant._db))
        if app_path != workbench.db_path:
            return None
        with ExitStack() as stack:
            source = _pin(app_path, stack)
            if any(s.file_id == source.file_id for s in pairing._sources):
                return None
            owner = _EnrolledConversationOwner(listener, assistant, workbench, source)
            with pairing._lock:
                if (pairing._closed or pairing._scope_owner is not None or pairing._transport is not listener
                        or not owner._current()):
                    return None
                owner._handles = stack.pop_all()
                pairing._scope_owner = owner
            return owner
    except _REFUSED:
        return None


def open_split_enrolled_conversation_owner(*, enabled=False, confirmed=False, listener=None,
                                           workspace_db=None, confirmed_thread_id=None):
    """Trusted local profile only. Never create/open an app writer here.

    Only the explicitly selected existing row can participate. This profile
    holds file identity and joins its app path read-only for metadata, never
    to learn consent. A distinct native child must then independently activate
    and acknowledge both inherited controls before text can reach its app.
    """
    import sys
    if (enabled is not True or confirmed is not True or not sys.platform.startswith("linux")
            or type(listener) is not _EnrolledPairingListener or not listener._current()
            or listener._history_enabled or listener._private_binding is not None
            or not _thread_id(confirmed_thread_id)):
        return None
    pair = listener._pairing
    try:
        with ExitStack() as stack:
            source = _pin(workspace_db, stack)
            if any(item.file_id == source.file_id for item in pair._sources):
                return None
            owner = _EnrolledConversationOwner(listener, None, None, source, relay_thread=confirmed_thread_id)
            with pair._lock:
                if (pair._closed or pair._scope_owner is not None or pair._transport is not listener
                        or not owner._current()):
                    return None
                pair._scope_owner = owner
                try:
                    with pair._tx(app=owner, read_fence=True) as (db, _):
                        if owner._identity(db, confirmed_thread_id) is None:
                            raise ValueError("selected app row does not exist")
                except _REFUSED:
                    pair._scope_owner = None
                    return None
                owner._handles = stack.pop_all()
                return owner
    except _REFUSED:
        return None

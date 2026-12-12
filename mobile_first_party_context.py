"""Owner-only previous user text for one admitted first-party turn.

Pairing, status and SEND consent do not approve history. Only a trusted
local reviewer can opt in to exact bounded excerpts from the same active
device, thread and consent generation. These objects are never on the wire.
Authorizations serialize workspace -> live mobile authority -> app DB and
release every lock before asking the owner or processing text. Old assistant
replies have no safe context provenance and cannot qualify.
"""
from contextlib import contextmanager
from dataclasses import dataclass, replace
from hashlib import sha256
from hmac import compare_digest
import math
import os
import sqlite3
from queue import Empty, Queue
from threading import Lock, Thread
from time import monotonic
from types import MappingProxyType

from assistant_store import AssistantStore, utc
from mobile_backend_local import bind_local_status_backend, _main_database
from mobile_loopback_text_provider import LoopbackMobileTextProvider
from mobile_model_context import (
    MAX_CONTEXT_BYTES, MAX_CONTEXT_CHARS, MAX_PRIOR, MAX_TEXT_CHARS, MobileModelContext,
    SelectedPriorUserText, TrustedTurnSelection,
    _exact_bytes, _valid,
)
from mobile_model_live_consent import MobileModelAuthority
from mobile_model_owner_control import OwnerMobileModelControl

CONTEXT_APPROVAL_SECONDS = 30
MAX_ACTIVE_CONTEXT_APPROVALS = 8
NATIVE_HISTORY_REVIEW_SECONDS = 10
_REVIEW_FAILED = object()


@dataclass(frozen=True, repr=False)
class NativeHistoryCandidate:
    source: SelectedPriorUserText
    text: str


@dataclass(frozen=True, repr=False)
class NativeHistoryReview:
    selection: TrustedTurnSelection
    current_text: str
    candidates: tuple[NativeHistoryCandidate, ...]
    deadline: float | None = None  # Absolute monotonic cutoff supplied by native dispatch.
    _device_id: str | None = None  # Native cancellation binding only; never display or serialize.


@dataclass(frozen=True, repr=False)
class NativeHistoryDecision:
    """In-process owner review only. Return the exact displayed review object.

    Reviewers return None to proceed with current text alone, or return this
    decision after explicit confirmation. Never accept text, IDs, decisions,
    or purported owner interaction originating from the phone or model.
    """
    review: NativeHistoryReview
    selected: tuple[SelectedPriorUserText, ...]
    confirmed: bool


class _NativeHistoryRejected(Exception):
    """An opted-in review could not be safely used; do not invoke a model."""


class _ContextApproval:
    """Opaque in-process capability. Keep out of pages, requests and logs."""

    __slots__ = ()


@dataclass(frozen=True, repr=False)
class _Permit:
    authority: MobileModelAuthority
    selection: TrustedTurnSelection
    issued: float
    expires: float
    handle: _ContextApproval


def _now(value):
    return type(value) in (int, float) and value >= 0 and math.isfinite(value)


def _db_identity(connection):
    path = os.path.normcase(os.path.realpath(_main_database(connection), strict=True))
    info = os.stat(path)
    return path, info.st_dev, info.st_ino


class _FirstPartyContext:
    def __init__(self, owner_control, assistant):
        self._owner = owner_control._workspace
        self._consent = owner_control._consent
        self._assistant = assistant
        with assistant._tx():
            self._app_identity = _db_identity(assistant._db)
        self._permits = {}
        self._used_attempts = {}

    def _prune(self, now):
        if not _now(now):
            return False
        self._permits = {p.handle: p for p in self._permits.values() if p.issued <= now < p.expires}
        self._used_attempts = {a: times for a, times in self._used_attempts.items()
                               if times[0] <= now < times[1]}
        return True

    @staticmethod
    def _scope(authority, selection):
        return (type(authority) is MobileModelAuthority
                and _valid(selection) and bool(selection.prior_user_texts)
                and authority._thread_id == selection.thread_id)

    @contextmanager
    def _current(self, authority, selection):
        with self._consent.revalidate(authority) as live:
            if live is not authority:
                yield None
                return
            store = self._assistant
            with store._tx():
                db = store._db
                if _db_identity(db) != self._app_identity:
                    yield None
                    return
                moment = utc()
                bound = store._bound_mobile_turn(selection.thread_id, selection.operation_id,
                                                 live.origin_binding)
                if (bound["state"] != "running" or bound["attempt_id"] is None
                        or not compare_digest(bound["attempt_id"], selection.attempt_id)
                        or not bound["updated_at"] <= moment < bound["lease_until"]
                        or bound["expires_at"] <= moment
                        or store._turn_has_newer_user(bound)):
                    yield None
                    return
                current = db.execute("""
                    SELECT rowid, text FROM assistant_messages
                    WHERE id=? AND thread_id=? AND role='user'
                      AND length(CAST(text AS BLOB))<=?
                """, (bound["user_message_id"], selection.thread_id, MAX_CONTEXT_BYTES)).fetchone()
                if current is None:
                    yield None
                    return
                prompt = _exact_bytes(current["text"], selection.current_text_sha256)
                yield (db, bound, current, prompt) if prompt is not None else None

    @staticmethod
    def _previous_rows(authority, selection, db, bound, current, ids=()):
        # Both review and subsequent use use the same authority, provenance,
        # completed operation and earlier-row filters. Only fixed SQL and
        # parameter placeholders, never strings supplied by a caller.
        terms = " AND msg.id IN (" + ",".join("?" for _ in ids) + ")" if ids else ""
        return db.execute("""
            SELECT msg.id, msg.text FROM assistant_messages msg
            JOIN assistant_turn_operations prior
              ON prior.user_message_id=msg.id AND prior.thread_id=msg.thread_id
            JOIN assistant_mobile_turn_origins origin ON origin.operation_id=prior.id
            WHERE msg.thread_id=? AND msg.role='user' AND msg.rowid<?
              AND prior.state='complete' AND origin.origin_binding=?
              AND prior.updated_at<=? AND length(CAST(msg.text AS BLOB))<=?
              AND length(msg.text)<=?
        """ + terms + " ORDER BY msg.rowid DESC LIMIT ?", (
            selection.thread_id, current["rowid"], authority.origin_binding, bound["created_at"],
            MAX_CONTEXT_BYTES, MAX_TEXT_CHARS, *ids, MAX_PRIOR)).fetchall()

    def preview(self, authority, selection):
        """Only a native reviewer gets this bounded, immutable exact preview."""
        if (type(authority) is not MobileModelAuthority or not _valid(selection)
                or selection.prior_user_texts or authority._thread_id != selection.thread_id):
            return None
        with self._owner._lock:
            if not self._owner._ready():
                return None
            try:
                with self._current(authority, selection) as scoped:
                    if scoped is None:
                        return None
                    db, bound, current, prompt = scoped
                    chars, octets = len(current["text"]), len(prompt)
                    candidates = []
                    for row in self._previous_rows(authority, selection, db, bound, current):
                        text = row["text"]
                        digest = sha256(text.encode("utf-8")).hexdigest()
                        admitted = _exact_bytes(text, digest)
                        if (admitted is None or compare_digest(digest, selection.current_text_sha256)
                                or chars + len(text) > MAX_CONTEXT_CHARS
                                or octets + len(admitted) > MAX_CONTEXT_BYTES):
                            continue
                        chars += len(text)
                        octets += len(admitted)
                        candidates.append(NativeHistoryCandidate(SelectedPriorUserText(row["id"], digest), text))
                    out = NativeHistoryReview(selection, current["text"], tuple(reversed(candidates)))
                return out if self._owner._ready() else None
            except (sqlite3.Error, OSError, RuntimeError, ValueError, TypeError, KeyError, OverflowError):
                return None

    def _snapshot(self, authority, selection):
        with self._current(authority, selection) as scoped:
            if scoped is None:
                return None
            db, bound, current, prompt = scoped
            accepted = {p.message_id: p.text_sha256 for p in selection.prior_user_texts}
            if any(compare_digest(digest, selection.current_text_sha256) for digest in accepted.values()):
                return None
            prior = self._previous_rows(authority, selection, db, bound, current, tuple(accepted))
            if len(prior) != len(accepted):
                return None
            chars, octets = len(current["text"]), len(prompt)
            texts = []
            for row in reversed(prior):
                admitted = _exact_bytes(row["text"], accepted[row["id"]])
                if admitted is None:
                    return None
                chars += len(row["text"])
                octets += len(admitted)
                if chars > MAX_CONTEXT_CHARS or octets > MAX_CONTEXT_BYTES:
                    return None
                texts.append(row["text"])
            texts.append(current["text"])
            return MobileModelContext(tuple(MappingProxyType({"role": "user", "text": v}) for v in texts))

    def approve(self, authority, selection, *, confirmed=False):
        """Native owner only: exact prior excerpts reviewed for this live attempt."""
        if confirmed is not True or not self._scope(authority, selection):
            return None
        with self._owner._lock:
            try:
                now = monotonic()
                if not self._owner._ready() or not self._prune(now):
                    return None
                attempt = selection.operation_id, selection.attempt_id
                if (attempt in self._used_attempts
                        or any((p.selection.operation_id, p.selection.attempt_id) == attempt
                               for p in self._permits.values())
                        or len(self._permits) + len(self._used_attempts) >= MAX_ACTIVE_CONTEXT_APPROVALS
                        or self._snapshot(authority, selection) is None or not self._owner._ready()):
                    return None
                checked = monotonic()
                limit = now + CONTEXT_APPROVAL_SECONDS
                if not _now(checked) or not now <= checked < limit:
                    return None
                handle = _ContextApproval()
                self._permits[handle] = _Permit(authority, selection, now, limit, handle)
                return handle
            except (sqlite3.Error, OSError, RuntimeError, ValueError, TypeError, KeyError, OverflowError):
                return None

    def consume(self, authority, approval):
        """Return a single immutable provider input after rechecking the same attempt."""
        if type(approval) is not _ContextApproval or type(authority) is not MobileModelAuthority:
            return None
        with self._owner._lock:
            try:
                if not self._owner._ready() or not self._prune(monotonic()):
                    return None
                permit = self._permits.get(approval)
                if permit is None or permit.authority is not authority:
                    return None
                del self._permits[approval]
                self._used_attempts[(permit.selection.operation_id, permit.selection.attempt_id)] = (
                    permit.issued, permit.expires)
                snapshot = self._snapshot(authority, permit.selection)
                checked = monotonic()
                return snapshot if (_now(checked) and permit.issued <= checked < permit.expires
                                    and self._owner._ready()) else None
            except (sqlite3.Error, OSError, RuntimeError, ValueError, TypeError, KeyError, OverflowError):
                return None


def open_first_party_context(*, enabled=False, owner_control=None, assistant=None):
    """Native assembly only; disabled is inert, with no new database or network."""
    if enabled is not True:
        return None
    if type(owner_control) is not OwnerMobileModelControl or type(assistant) is not AssistantStore:
        return None
    workspace = owner_control._workspace
    with workspace._lock:
        try:
            if not workspace._ready():
                return None
            bind_local_status_backend(workspace_scope=workspace._grants._workspace,
                                      assistant=assistant, workbench=workspace._workbench())
            return _FirstPartyContext(owner_control, assistant)
        except (sqlite3.Error, OSError, RuntimeError, ValueError, TypeError):
            return None


class _NativeHistoryReviewer:
    """One bounded owner callback at a time for this native chat assembly."""

    def __init__(self, reader, callback, provider):
        if (type(reader) is not _FirstPartyContext or not callable(callback)
                or type(provider) is not LoopbackMobileTextProvider or not provider._enabled):
            raise ValueError("exact scoped history reader, local provider and native callback required")
        self._reader, self._callback, self._provider = reader, callback, provider
        self._slot = Lock()

    def for_send(self, authority):
        return _NativeHistoryDispatch(self, authority)

    def decide(self, review, deadline):
        if deadline <= monotonic() or not self._slot.acquire(False):
            raise _NativeHistoryRejected
        result = Queue(maxsize=1)

        def ask():
            decision = _REVIEW_FAILED
            try:
                decision = self._callback(review)
            except BaseException:
                # Thread-local review failures do not log private native data.
                pass
            finally:
                result.put_nowait(decision)
                self._slot.release()

        worker = Thread(target=ask, name="dot-native-history-review", daemon=True)
        try:
            worker.start()
        except BaseException:
            self._slot.release()
            raise
        try:
            decision = result.get(timeout=max(0, deadline - monotonic()))
        except Empty:
            raise _NativeHistoryRejected from None
        if monotonic() >= deadline or decision is _REVIEW_FAILED:
            raise _NativeHistoryRejected
        return decision


@dataclass(frozen=True, repr=False)
class _NativeHistoryDispatch:
    reviewer: _NativeHistoryReviewer
    authority: MobileModelAuthority

    def fits(self, store, provider, binding):
        return (type(self.reviewer) is _NativeHistoryReviewer
                and self.reviewer._reader._assistant is store
                and self.reviewer._provider is provider
                and type(self.authority) is MobileModelAuthority
                and compare_digest(self.authority.origin_binding, binding))

    def prepare(self, selection, *, remaining_seconds):
        reader = self.reviewer._reader
        deadline = monotonic() + min(NATIVE_HISTORY_REVIEW_SECONDS, remaining_seconds)
        review = reader.preview(self.authority, selection)
        if review is None or monotonic() >= deadline:
            raise _NativeHistoryRejected
        if not review.candidates:
            return None
        review = replace(review, deadline=deadline, _device_id=self.authority._device_id)
        decision = self.reviewer.decide(review, deadline)
        if decision is None:
            return None
        if (type(decision) is not NativeHistoryDecision or decision.review is not review
                or decision.confirmed is not True or type(decision.selected) is not tuple
                or not 1 <= len(decision.selected) <= len(review.candidates)):
            raise _NativeHistoryRejected
        allowed = {item.source for item in review.candidates}
        # Match exact selections only from this specific native preview. No
        # arbitrary text, dataclass subclass, or context supplied by a callback.
        if any(type(item) is not SelectedPriorUserText or type(item.message_id) is not str
               or type(item.text_sha256) is not str or item not in allowed for item in decision.selected):
            raise _NativeHistoryRejected
        approved = reader.approve(self.authority, replace(selection, prior_user_texts=decision.selected),
                                  confirmed=True)
        if approved is None or monotonic() >= deadline:
            raise _NativeHistoryRejected
        return approved

    def invoke(self, approval, current_context, *, still_within_budget, _on_dispatched=None):
        # Called only by the provider boundary. Final source snapshot happens
        # after its live probe, outside the coordinator lock/consent section.
        # The scope locks and app read are all released before the HTTP call.
        context = self.reviewer._reader.consume(self.authority, approval)
        if (context is None or context.history[-1] != current_context.history[-1]
                or not still_within_budget()):
            raise _NativeHistoryRejected
        return self.reviewer._provider._call_approved_history(context, _on_dispatched=_on_dispatched)

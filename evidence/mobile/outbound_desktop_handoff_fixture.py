"""Synthetic-only handoff through the real, unmodified AssistantStore.

An in-process test owner pins one database, scope and exact prompt digest.
The verified fixture-owner reference/epoch is test injection, not network
identity, authentication, cryptography, or permission recovery after a real
restart. All adapters for a running fixture workspace must share one
owner gate. The existing app store persists a binding, not revocation:
a real owner service must never re-inject a revoked epoch into a new
process. There is deliberately no route, scheduler, provider transport,
generic task API or explicit continuation function.
"""
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from hashlib import sha256
from hmac import compare_digest
from pathlib import Path
import re
import sqlite3
from threading import Lock

from assistant_store import AssistantStore, TURN_ID, utc
from evidence.mobile.outbound_coordinator_fixture import Dispatch, FixtureScope, _as_text, _valid_scope
from mobile_model_context import SelectedPriorUserText, TrustedTurnSelection, read_mobile_model_context


_THREAD = re.compile(r"[a-f0-9]{32}\Z")
_ERRORS = (OSError, ValueError, TypeError, KeyError, RuntimeError, sqlite3.Error)


@dataclass(frozen=True, repr=False, slots=True)
class FixtureApproval:
    scope: FixtureScope
    prompt_sha256: bytes
    verified_fixture_owner: bytes
    epoch: int


@dataclass(frozen=True, slots=True)
class SavedAck:
    """No origin binding, turn/attempt ID, prompt, reply or credential."""
    state: str
    duplicate: bool


@dataclass(frozen=True, repr=False, slots=True)
class LocalAdmission:
    ack: SavedAck
    _fresh: object | None


def _bytes32(value):
    return type(value) is bytes and len(value) == 32


def _database(store):
    # Canonical path + physical identity, not the coordinator's workspace label.
    with store._lock:
        names = [row[2] for row in store._db.execute("PRAGMA database_list") if row[1] == "main"]
    if len(names) != 1 or not names[0]:
        return None
    path = Path(names[0]).resolve(strict=True)
    info = path.stat()
    return path, info.st_dev, info.st_ino


def _scope(value):
    return _valid_scope(value) and _THREAD.fullmatch(value.thread) and TURN_ID.fullmatch(value.turn)


def _prompt(text):
    raw = _as_text(text)
    return sha256(raw).digest() if raw is not None else None


class _FixtureOwner:
    def __init__(self, database, scope, prompt_sha256, identity, owner_reference):
        self._database, self._scope = database, scope
        self._prompt_sha256, self._identity = prompt_sha256, identity
        self._owner_reference = owner_reference
        self._gate, self._epoch, self._active = Lock(), 0, None

    def approve(self, owner, approval, *, confirmed=False):
        if (owner is not self._identity or confirmed is not True or type(approval) is not FixtureApproval
                or not _scope(approval.scope) or approval.scope != self._scope
                or not _bytes32(approval.prompt_sha256)
                or not compare_digest(approval.prompt_sha256, self._prompt_sha256)
                or not _bytes32(approval.verified_fixture_owner)
                or not compare_digest(approval.verified_fixture_owner, self._owner_reference)
                or type(approval.epoch) is not int or not 1 <= approval.epoch < 2**63):
            return None
        with self._gate:
            if self._active is not None or approval.epoch <= self._epoch:
                return None
            _, device, inode = self._database
            scope = self._scope
            parts = (str(device).encode(), str(inode).encode(), scope.workspace.encode("ascii"),
                     scope.device.encode("ascii"), scope.thread.encode("ascii"), scope.turn.encode("ascii"),
                     approval.prompt_sha256, self._owner_reference, approval.epoch.to_bytes(8, "big"))
            # Domain-separated digest for AssistantStore's already-existing
            # origin field. This is not a remotely supplied proof or key.
            origin = sha256(b"dot.fixture.outbound.desktop.origin.v1\0" + b"".join(
                len(part).to_bytes(2, "big") + part for part in parts)).digest()
            handle = object()
            self._active, self._epoch = (handle, origin), approval.epoch
            return handle

    def revoke(self, owner, grant, *, confirmed=False):
        with self._gate:
            if (owner is not self._identity or confirmed is not True or self._active is None
                    or self._active[0] is not grant):
                return False
            self._active = None
            return True

    def _origin(self, grant, scope, text, store):
        if (not _scope(scope) or scope != self._scope or self._active is None
                or self._active[0] is not grant or _database(store) != self._database):
            return None
        fingerprint = _prompt(text)
        return (self._active[1] if fingerprint is not None
                and compare_digest(self._prompt_sha256, fingerprint) else None)


class _Adapter:
    def __init__(self, store, owner, synthetic_provider, now, hold_live, prior_user_texts):
        self._store, self._owner = store, owner
        self._provider, self._now = synthetic_provider, now
        self._fresh = self._running = None
        self._hold_live = hold_live
        self._prior_user_texts = prior_user_texts

    @contextmanager
    def _reviewed(self):
        # The combined enrollment fixture holds its native authority through
        # each short SQLite operation (before the local gate). The earlier
        # independent store fixture has no enrollment layer to revalidate.
        fence = nullcontext(True) if self._hold_live is None else self._hold_live()
        with fence as live:
            if live is not True:
                yield False
                return
            with self._owner._gate:
                yield True

    def _snapshot(self, scope, origin, text, moment):
        # The exact prompt is checked together with origin, operation and
        # current state in one snapshot. No turn_status()/history() export.
        with self._store._tx():
            row = self._store._bound_mobile_turn(scope.thread, scope.turn, origin)
            anchor = self._store._db.execute(
                """SELECT 1 FROM assistant_messages
                WHERE id=? AND thread_id=? AND role='user' AND text=? COLLATE BINARY""",
                (row["user_message_id"], scope.thread, text)).fetchone()
            if anchor is None or not row["created_at"] <= row["updated_at"] <= moment:
                return None
            ack = self._store._mobile_turn_ack(row, moment)
            state = ack["state"]
            if state == "complete" and self._store._turn_has_newer_user(row):
                state = "superseded"  # Match the exact receipt read fence.
            return state, ack["attempts"], row["attempt_id"]

    def _state(self, saved, grant):
        state, attempts, attempt = saved
        if state == "pending" and attempts == 0:
            return "saved_not_started"
        if state == "running":
            if self._running == (grant, attempt):
                return "processing"
            # Another live process may be running, or the old one crashed.
            # Do not pretend either a delivered reply or safe continuation.
            return "dispatch_unconfirmed"
        return state if state in ("complete", "unknown", "superseded", "expired", "failed") else "unknown"

    def accept(self, grant, scope, dispatch):
        """Once saved, return the state; only the original local admission can run."""
        if type(dispatch) is not Dispatch or type(dispatch.claim) is not object:
            return None
        try:
            with self._reviewed() as live:
                origin = self._owner._origin(grant, scope, dispatch.text, self._store) if live else None
                if origin is None:
                    return None
                moment = utc(self._now())
                admitted = self._store.begin_mobile_model_turn(
                    scope.thread, scope.turn, dispatch.text, origin_binding=origin, now=moment)
                # This runs after the real SQLite writer commits. An identical
                # re-offer is a read-only receipt path, never another permit.
                saved = self._snapshot(scope, origin, dispatch.text, moment)
                if saved is None:
                    return None
                fresh = None
                if admitted["created"] and saved == ("pending", 0, None):
                    fresh = object()
                    self._fresh = (grant, fresh)
                return LocalAdmission(SavedAck(self._state(saved, grant), not admitted["created"]), fresh)
        except _ERRORS:
            # An interrupted response can have a durable commit. Never
            # manufacture a timeout/failure receipt or attempt another save.
            return None

    def status(self, grant, scope, text):
        try:
            with self._reviewed() as live:
                origin = self._owner._origin(grant, scope, text, self._store) if live else None
                if origin is None:
                    return None
                saved = self._snapshot(scope, origin, text, utc(self._now()))
                return self._state(saved, grant) if saved is not None else None
        except _ERRORS:
            return None

    def run_fresh(self, grant, scope, text, permit):
        """One gated synthetic call, after a durable attempt-0 claim. No recovery dispatch."""
        if type(permit) is not object:
            return None
        active = None
        try:
            with self._reviewed() as live:
                origin = self._owner._origin(grant, scope, text, self._store) if live else None
                if origin is None or self._fresh != (grant, permit):
                    return None
                self._fresh = None
                moment = utc(self._now())
                if self._snapshot(scope, origin, text, moment) != ("pending", 0, None):
                    return None
                claimed = self._store.claim_mobile_model_turn(
                    scope.thread, scope.turn, origin_binding=origin, now=moment, expected_attempts=0)
                attempt = claimed["attempt_id"]
                if type(attempt) is not str or claimed["ack"]["attempts"] != 1:
                    return None
                active = self._running = (grant, attempt)

            # Revalidate after claiming, immediately before crossing the
            # provider boundary. The provider is never invoked under a lock.
            with self._reviewed() as live:
                if (not live or self._owner._origin(grant, scope, text, self._store) != origin
                        or self._snapshot(scope, origin, text, utc(self._now())) != ("running", 1, attempt)):
                    return None
                model_input = text
                if self._prior_user_texts is not None:
                    model_input = read_mobile_model_context(self._store, TrustedTurnSelection(
                        scope.thread, scope.turn, attempt, sha256(text.encode()).hexdigest(), self._prior_user_texts,
                    ), enabled=True)
                    if model_input is None:
                        return None
            try:
                reply = self._provider(model_input)  # Never supplement the exact selected input.
            except Exception:
                return None  # uncertain after dispatch; no retry or fabricated failure
            if _as_text(reply) is None:
                return None
            with self._reviewed() as live:
                moment = utc(self._now())
                if (not live or self._owner._origin(grant, scope, text, self._store) != origin
                        or self._snapshot(scope, origin, text, moment) != ("running", 1, attempt)):
                    return None
                completed = self._store.complete_mobile_model_turn(
                    scope.thread, scope.turn, attempt, reply, origin_binding=origin, now=moment)
                return "complete" if completed == {"state": "complete", "attempts": 1, "retryable": False} else None
        except _ERRORS:
            return None
        finally:
            if active is not None:
                with self._owner._gate:
                    if self._running is active:
                        self._running = None

    def read(self, grant, scope, text):
        try:
            with self._reviewed() as live:
                origin = self._owner._origin(grant, scope, text, self._store) if live else None
                if origin is None:
                    return None
                reply = self._store.read_completed_mobile_model_reply_for_count(
                    scope.thread, scope.turn, expected_attempts=1, expected_text=text,
                    origin_binding=origin, now=utc(self._now()))
                return reply if _as_text(reply) is not None else None
        except _ERRORS:
            return None


def open_fixture_owner(*, enabled=False, store=None, scope=None, owner_identity=None,
                       verified_fixture_owner=None, prompt_sha256=None):
    if (enabled is not True or type(store) is not AssistantStore or not _scope(scope)
            or not _bytes32(verified_fixture_owner) or type(owner_identity) is not object
            or not _bytes32(prompt_sha256)):
        return None
    try:
        identity = _database(store)
        return (_FixtureOwner(identity, scope, prompt_sha256, owner_identity, verified_fixture_owner)
                if identity is not None else None)
    except _ERRORS:
        return None


def _open_adapter(enabled, store, owner, synthetic_provider, now, hold_live, prior_user_texts=None):
    if (enabled is not True or type(store) is not AssistantStore or type(owner) is not _FixtureOwner
            or not callable(synthetic_provider) or not callable(now)):
        return None
    try:
        return (_Adapter(store, owner, synthetic_provider, now, hold_live, prior_user_texts)
                if _database(store) == owner._database else None)
    except _ERRORS:
        return None


def open_adapter(*, enabled=False, store=None, owner=None, synthetic_provider=None, now=utc):
    """Original independent storage fixture, with no enrollment or transport."""
    return _open_adapter(enabled, store, owner, synthetic_provider, now, None)


def open_enrolled_adapter(*, enabled=False, store=None, owner=None, synthetic_provider=None, now=utc, hold_live=None):
    """Joined evidence may not fall back to the independent storage fixture."""
    if not callable(hold_live):
        return None
    return _open_adapter(enabled, store, owner, synthetic_provider, now, hold_live)


def open_enrolled_context_adapter(*, enabled=False, store=None, owner=None, synthetic_provider=None,
                                  now=utc, hold_live=None, prior_user_texts=None):
    """Explicit evidence-only selection; never revert to an unscoped text call."""
    if (not callable(hold_live) or type(prior_user_texts) is not tuple
            or any(type(item) is not SelectedPriorUserText for item in prior_user_texts)):
        return None
    return _open_adapter(enabled, store, owner, synthetic_provider, now, hold_live, prior_user_texts)

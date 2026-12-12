"""Unmounted, owner-only previous user text for one admitted first-party turn.

Ordinary pairing, status, and SEND consent do not approve history. A trusted
native UI may display the exact candidate IDs/text and ask for a *separate*
explicit review of an immutable TrustedTurnSelection, after admission/claim.
Neither this object nor that selection is a transport request or response.

Assemble one instance for the native workspace. Use on a coordinator-owned
worker before provider invocation, OUTSIDE an already-entered consent transaction. This API serializes workspace -> live
mobile authorization -> app read, then releases every lock. Integration must
retain the original fenced completion/readback checks and must not append
other history, memory, attachments, tools, or replay context. No wire hook or
native UI calls this candidate today.

Only selected completed mobile-origin user messages from the same active
session/thread/consent generation qualify. Assistant output has no trusted
per-message context provenance and is not eligible.
"""
from dataclasses import dataclass
from hmac import compare_digest
import math
import os
import sqlite3
from time import monotonic
from types import MappingProxyType

from assistant_store import AssistantStore, utc
from mobile_backend_local import bind_local_status_backend, _main_database
from mobile_model_context import (
    MAX_CONTEXT_BYTES, MAX_CONTEXT_CHARS, MobileModelContext, TrustedTurnSelection,
    _exact_bytes, _valid,
)
from mobile_model_live_consent import MobileModelAuthority
from mobile_model_owner_control import OwnerMobileModelControl

CONTEXT_APPROVAL_SECONDS = 30
MAX_ACTIVE_CONTEXT_APPROVALS = 8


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

    def _snapshot(self, authority, selection):
        with self._consent.revalidate(authority) as live:
            if live is not authority:
                return None
            store = self._assistant
            with store._tx():
                db = store._db
                if _db_identity(db) != self._app_identity:
                    return None
                moment = utc()
                bound = store._bound_mobile_turn(selection.thread_id, selection.operation_id,
                                                 live.origin_binding)
                if (bound["state"] != "running" or bound["attempt_id"] is None
                        or not compare_digest(bound["attempt_id"], selection.attempt_id)
                        or not bound["updated_at"] <= moment < bound["lease_until"]
                        or bound["expires_at"] <= moment
                        or store._turn_has_newer_user(bound)):
                    return None
                current = db.execute("""
                    SELECT rowid, text FROM assistant_messages
                    WHERE id=? AND thread_id=? AND role='user'
                      AND length(CAST(text AS BLOB))<=?
                """, (bound["user_message_id"], selection.thread_id, MAX_CONTEXT_BYTES)).fetchone()
                if current is None:
                    return None
                prompt = _exact_bytes(current["text"], selection.current_text_sha256)
                if prompt is None:
                    return None
                accepted = {p.message_id: p.text_sha256 for p in selection.prior_user_texts}
                if any(compare_digest(digest, selection.current_text_sha256) for digest in accepted.values()):
                    return None
                keys = ",".join("?" for _ in accepted)
                previous = db.execute(f"""
                    SELECT msg.id, msg.text FROM assistant_messages msg
                    JOIN assistant_turn_operations prior
                      ON prior.user_message_id=msg.id AND prior.thread_id=msg.thread_id
                    JOIN assistant_mobile_turn_origins origin ON origin.operation_id=prior.id
                    WHERE msg.thread_id=? AND msg.role='user' AND msg.rowid<?
                      AND prior.state='complete' AND origin.origin_binding=?
                      AND prior.updated_at<=? AND length(CAST(msg.text AS BLOB))<=? AND msg.id IN ({keys})
                    ORDER BY msg.rowid
                """, (selection.thread_id, current["rowid"], live.origin_binding,
                      bound["created_at"], MAX_CONTEXT_BYTES, *accepted)).fetchall()
                if len(previous) != len(accepted):
                    return None
                chars, octets = len(current["text"]), len(prompt)
                texts = []
                for row in previous:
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

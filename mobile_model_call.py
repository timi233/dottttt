"""Opt-in in-process boundary for one trusted local mobile-model call.

No provider implementation, I/O, store, claim, retries, completion, or
transport response. The injected callable must be a trusted local, text-only
provider; this boundary does not sandbox arbitrary Python callables.
"""
from collections.abc import Callable
from dataclasses import dataclass
from hmac import compare_digest
import math
from threading import Lock
from time import monotonic
from types import MappingProxyType

from mobile_model_context import (
    MAX_CONTEXT_BYTES, MAX_CONTEXT_CHARS, MAX_PRIOR, MAX_TEXT_CHARS, MobileModelContext,
)


_AUTHORITY_BYTES = 32
_LOCK = type(Lock())
MAX_REPLY_CHARS = 16000
MAX_REPLY_BYTES = 32768


def _bounded_text(text, chars, octets):
    if type(text) is not str or len(text) > chars or not text.strip() or "\0" in text:
        return None
    try:
        size = len(text.encode("utf-8"))
    except UnicodeEncodeError:
        return None
    return size if size <= octets else None


def _sealed_context(value):
    if (type(value) is not MobileModelContext or type(value.history) is not tuple
            or not 1 <= len(value.history) <= MAX_PRIOR + 1):
        return None
    rows = []
    chars = octets = 0
    for record in value.history:
        if type(record) is not MappingProxyType:
            return None
        snapshot = dict(record)
        if (set(snapshot) != {"role", "text"} or type(snapshot["role"]) is not str
                or snapshot["role"] != "user"):
            return None
        message = snapshot["text"]
        size = _bounded_text(message, MAX_TEXT_CHARS, MAX_CONTEXT_BYTES)
        if size is None:
            return None
        chars += len(message)
        octets += size
        if chars > MAX_CONTEXT_CHARS or octets > MAX_CONTEXT_BYTES:
            return None
        # A mapping proxy supplied by another caller might wrap its mutable
        # dictionary. Only pass a fresh bounded copy to the provider.
        rows.append(MappingProxyType({"role": "user", "text": message}))
    return MobileModelContext(tuple(rows))


def _timestamp(value):
    try:
        return type(value) in (float, int) and value >= 0 and math.isfinite(value)
    except OverflowError:
        return False


def _token(value):
    return type(value) is bytes and len(value) == _AUTHORITY_BYTES


@dataclass(frozen=True, repr=False)
class InternalMobileModelDraft:
    """One candidate reply, still subject to a separate fenced publication."""

    text: str


@dataclass(frozen=True, repr=False, eq=False, kw_only=True)
class MobileModelCallBoundary:
    """Caller-local trusted configuration for one explicit model attempt.

    The caller and revoker must share the non-reentrant authority gate. The
    short probe runs under that gate, must not reacquire or retain it, and
    returns the *exact* immutable generation token of the live device,
    session, consent and attempt, or None. The expected token and monotonic
    deadline come from a trusted coordinator, never from a device. Do not
    hold any additional authority or store locks on entry. Busy or reentered
    gates fail closed rather than waiting. The provider never receives the
    gate, authority token, deadline, endpoint, or any device identifier.

    Revocation may happen after dispatch began; it cannot undo local
    computation, and this boundary does not cancel an in-flight callable.
    No result is published here. The eventual writer must recheck exact
    authorization and use fenced completion in its own short transaction.
    """

    authority_gate: object
    live_authority: Callable[[], bytes | None]
    local_provider: Callable[[MobileModelContext], str]
    enabled: bool = False
    clock: Callable[[], float] = monotonic

    def __post_init__(self):
        if type(self.authority_gate) is not _LOCK or not all(
                callable(fn) for fn in (self.live_authority, self.local_provider, self.clock)):
            raise TypeError("trusted callbacks and a standard non-reentrant authority gate required")

    def _live_at(self, token, deadline, *, not_before=0):
        # This also refuses entry by a caller that already holds the gate.
        if not self.authority_gate.acquire(blocking=False):
            return None
        try:
            before = self.clock()
            if not _timestamp(before) or not not_before <= before < deadline:
                return None
            current = self.live_authority()
            after = self.clock()
            if (_token(current) and compare_digest(current, token)
                    and _timestamp(after) and before <= after < deadline):
                return after
            return None
        finally:
            self.authority_gate.release()

    def run(self, context, *, expected_authority, deadline):
        """Return an internal draft or the same None denial, never a receipt."""
        if self.enabled is not True or not _token(expected_authority) or not _timestamp(deadline):
            return None
        try:
            scoped = _sealed_context(context)
            if scoped is None:
                return None
            admitted_at = self._live_at(expected_authority, deadline)
            if admitted_at is None:
                return None
            # The gate was physically released in _live_at's finally block.
            text = self.local_provider(scoped)
            if _bounded_text(text, MAX_REPLY_CHARS, MAX_REPLY_BYTES) is None:
                return None
            if self._live_at(expected_authority, deadline, not_before=admitted_at) is None:
                return None
            return InternalMobileModelDraft(text)
        except Exception:
            # Private provider/probe errors do not cross the boundary.
            # BaseException (process interrupt/cancellation) is not swallowed.
            return None

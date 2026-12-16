"""Opt-in composition for explicitly requested local model turns.

One trusted workspace must use the same non-reentrant process-local mutex for
all grants/revocations and the short calls below. The authority probe must
verify the exact device, session, consent generation, thread, and selected
prompt/history for this request and yield its current 32-byte binding, or
None. The context may hold a short persistent consent transaction across a
store call; it must not reacquire the process mutex or share the app DB.
This is not a session verifier or a wire API; do not construct requests from mobile input or let a phone select
its binding or history. There is no background or restart dispatch.

The provider is a trusted in-process, text-only callable. It is not sandboxed,
never receives the grant or any identifier, and is invoked outside all locks
acquired here. Revocation cannot undo computation already underway, but the
result is dropped and no reply is saved if its authority or lease is lost.
"""
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from hashlib import sha256
from hmac import compare_digest
import math
import re
import sqlite3
from threading import Lock
from time import monotonic, sleep

from assistant_store import AssistantStore, MAX_TURN_ATTEMPTS, TURN_ID, utc
from mobile_first_party_context import _NativeHistoryDispatch
from mobile_loopback_text_provider import LoopbackMobileTextProvider
from mobile_model_call import InternalMobileModelDraft, MobileModelCallBoundary
from mobile_model_context import (
    MAX_CONTEXT_BYTES, MAX_PRIOR, MAX_TEXT_CHARS, SelectedPriorUserText,
    TrustedTurnSelection, read_mobile_model_context,
)


_LOCK = type(Lock())
_THREAD = re.compile(r"[a-f0-9]{32}")
_DIGEST = re.compile(r"[a-f0-9]{64}")
_COMPLETION_BUSY_BACKOFF = (.025, .05, .10)
_MAX_BUDGET_SECONDS = 90  # Deliberately shorter than the store's 120 s lease.


@dataclass(frozen=True, repr=False)
class TrustedMobileModelRequest:
    thread_id: str
    operation_id: str
    text: str
    origin_binding: bytes
    prior_user_texts: tuple[SelectedPriorUserText, ...] = ()


@dataclass(frozen=True, repr=False)
class TrustedMobileCompletedReplyRequest:
    """Exact receipt selector, deliberately without a history selection."""

    thread_id: str
    operation_id: str
    original_prompt: str
    origin_binding: bytes


def _token(value):
    return type(value) is bytes and len(value) == 32


def _matches(pattern, value):
    return type(value) is str and len(value) <= 64 and pattern.fullmatch(value) is not None


def _timestamp(value):
    try:
        return type(value) in (float, int) and value >= 0 and math.isfinite(value)
    except OverflowError:
        return False


def _exact_prompt_digest(thread_id, operation_id, text, origin_binding):
    if (not _matches(_THREAD, thread_id) or not _matches(TURN_ID, operation_id)
            or not _token(origin_binding)
            or type(text) is not str or len(text) > MAX_TEXT_CHARS
            or not text.strip() or "\0" in text):
        return None
    try:
        encoded = text.encode("utf-8")
    except UnicodeEncodeError:
        return None
    return sha256(encoded).hexdigest() if len(encoded) <= MAX_CONTEXT_BYTES else None


def _prompt_digest(request):
    if (type(request) is not TrustedMobileModelRequest
            or type(request.prior_user_texts) is not tuple
            or len(request.prior_user_texts) > MAX_PRIOR):
        return None
    seen = set()
    for selected in request.prior_user_texts:
        if (type(selected) is not SelectedPriorUserText
                or not _matches(_THREAD, selected.message_id)
                or not _matches(_DIGEST, selected.text_sha256) or selected.message_id in seen):
            return None
        seen.add(selected.message_id)
    return _exact_prompt_digest(request.thread_id, request.operation_id, request.text,
                                request.origin_binding)


class _LiveMobileDispatches:
    """Process-local evidence of an actually sent provider request, not a permit."""

    def __init__(self):
        self._lock = Lock()
        self._dispatched = {}

    def add(self, key, started, deadline):
        with self._lock:
            self._dispatched[key] = (started, deadline)

    def discard(self, key):
        with self._lock:
            self._dispatched.pop(key, None)

    def contains(self, key, now):
        with self._lock:
            window = self._dispatched.get(key)
            return window is not None and _timestamp(now) and window[0] <= now < window[1]


class MobileModelCoordinator:
    """Separate state-only acknowledgements from a guarded, local reply read."""

    def __init__(self, store, *, authority_gate, authorize, local_provider,
                 enabled=False, clock=monotonic, budget_seconds=60, _dispatches=None,
                 _retry_busy_completion=False):
        if (type(store) is not AssistantStore or type(authority_gate) is not _LOCK
                or not all(callable(fn) for fn in (authorize, local_provider, clock))
                or not _timestamp(budget_seconds) or not 0 < budget_seconds <= _MAX_BUDGET_SECONDS
                or (_dispatches is not None and (type(_dispatches) is not _LiveMobileDispatches
                    or type(local_provider) is not LoopbackMobileTextProvider))):
            raise TypeError("trusted store, callbacks, shared gate and bounded model budget required")
        self._store, self._gate = store, authority_gate
        self._authorize, self._provider = authorize, local_provider
        self._enabled, self._clock, self._budget = enabled is True, clock, budget_seconds
        self._dispatches = _dispatches
        self._retry_busy_completion = _retry_busy_completion is True

    @contextmanager
    def _authorized(self, request):
        with self._authorize(request) as live:
            yield _token(live) and compare_digest(live, request.origin_binding)

    def _same_stored_prompt(self, request):
        # Keep status and explicit continuation read-only before claim. Calling
        # admission to compare would create a row for a nonexistent resume.
        with self._store._tx():
            row = self._store._bound_mobile_turn(request.thread_id, request.operation_id,
                                                request.origin_binding)
            anchor = self._store._one("messages", row["user_message_id"])
            return anchor["thread_id"] == request.thread_id and anchor["role"] == "user" and (
                anchor["text"] == request.text)

    def _ack(self, request):
        return self._store.mobile_model_turn_ack(
            request.thread_id, request.operation_id, origin_binding=request.origin_binding)

    def status(self, request):
        """An exact still-authorized status request never runs a provider."""
        if not self._enabled or _prompt_digest(request) is None or not self._gate.acquire(False):
            return None
        try:
            with self._authorized(request) as authorized:
                if authorized and self._same_stored_prompt(request):
                    return self._ack(request)
            return None
        except Exception:
            return None
        finally:
            self._gate.release()

    def original_reply_in_progress(self, request):
        """A lost SEND response is not a revoked grant or a completed answer.

        Only expose a live first lease after the provider request was sent.
        A pending review, a rejected attempt, and a lease from a previous
        process do not establish dispatch. Reads cannot run a provider,
        extend a lease, grant access or retry.
        """
        if (not self._enabled or self._dispatches is None or type(request) is not TrustedMobileCompletedReplyRequest
                or _exact_prompt_digest(request.thread_id, request.operation_id, request.original_prompt,
                                        request.origin_binding) is None
                or not self._gate.acquire(False)):
            return False
        try:
            with self._authorized(request) as authorized:
                if not authorized:
                    return False
                with self._store._tx():
                    row = self._store._bound_mobile_turn(request.thread_id, request.operation_id,
                                                         request.origin_binding)
                    now = utc()
                    if (row["attempts"] != 1 or row["updated_at"] > now
                            or self._store._mobile_turn_ack(row, now)["state"] != "running"
                            or not self._dispatches.contains((request.thread_id, request.operation_id,
                                                            row["attempt_id"]), self._clock())):
                        return False
                    anchor = self._store._one("messages", row["user_message_id"])
                    return (anchor["thread_id"] == request.thread_id and anchor["role"] == "user"
                            and anchor["text"] == request.original_prompt)
        except Exception:
            return False
        finally:
            self._gate.release()

    def read_completed_reply(self, request, *, expected_attempts):
        """Return only the current completed reply to a trusted local caller.

        This is not an authorized wire response. Only the exact displayed
        attempt count, persisted prompt/binding, and freshly retained consent
        permit a read. Busy, invalid, expired and revoked all return None.
        No provider, claim, or restart recovery can run from this method.
        """
        if (not self._enabled or type(request) is not TrustedMobileCompletedReplyRequest
                or type(expected_attempts) is not int or not 1 <= expected_attempts <= MAX_TURN_ATTEMPTS
                or _exact_prompt_digest(request.thread_id, request.operation_id, request.original_prompt,
                                        request.origin_binding) is None
                or not self._gate.acquire(False)):
            return None
        try:
            with self._authorized(request) as authorized:
                if not authorized:
                    return None
                return self._store.read_completed_mobile_model_reply_for_count(
                    request.thread_id, request.operation_id,
                    expected_attempts=expected_attempts, expected_text=request.original_prompt,
                    origin_binding=request.origin_binding)
        except Exception:
            return None
        finally:
            self._gate.release()

    def submit(self, request, *, first_party_history=None, _operation_permit=None):
        """Only a fresh operation can invoke an optional in-process native review."""
        if _operation_permit is not None:
            from mobile_desktop_operation_permit import DesktopOperationPermit
            if (type(_operation_permit) is not DesktopOperationPermit or not _operation_permit.live()
                    or first_party_history is not None or type(self._provider) is not LoopbackMobileTextProvider):
                return None
        return self._run(request, expected_attempts=0, initial=True,
                         first_party_history=first_party_history, _operation_permit=_operation_permit)

    def resume(self, request, *, expected_attempts):
        """Continue only when an authorized caller supplies the displayed count."""
        if type(expected_attempts) is not int or not 0 <= expected_attempts <= MAX_TURN_ATTEMPTS:
            return None
        return self._run(request, expected_attempts=expected_attempts, initial=False)

    def _run(self, request, *, expected_attempts, initial, first_party_history=None, _operation_permit=None):
        digest = _prompt_digest(request) if self._enabled else None
        if digest is None or (first_party_history is not None and (
                not initial or request.prior_user_texts
                or type(first_party_history) is not _NativeHistoryDispatch
                or not first_party_history.fits(self._store, self._provider, request.origin_binding)
                )) or not self._gate.acquire(False):
            return None
        aliases = {"origin_binding": request.origin_binding}
        thread, operation = request.thread_id, request.operation_id
        try:
            with self._authorized(request) as authorized:
                started = self._clock()
                if not authorized or not _timestamp(started):
                    return None
                deadline = started + self._budget
                if not _timestamp(deadline) or deadline <= started:
                    return None
                if initial:
                    admitted = self._store.begin_mobile_model_turn(
                        thread, operation, request.text, **aliases)
                    if not admitted["created"]:
                        return self._ack(request)
                elif not self._same_stored_prompt(request):
                    return None
                claim = self._store.claim_mobile_model_turn(
                    thread, operation, expected_attempts=expected_attempts, **aliases)
                attempt = claim["attempt_id"]
                if attempt is None:
                    return claim["ack"]
                count = claim["ack"]["attempts"]
                selection = TrustedTurnSelection(thread, operation, attempt, digest, request.prior_user_texts)
                context = read_mobile_model_context(self._store, selection, enabled=True)
                if context is None:
                    return None
        except Exception:
            return None
        finally:
            self._gate.release()

        def same_attempt():
            with self._store._tx():
                row = self._store._bound_mobile_turn(thread, operation, request.origin_binding)
                now = utc()
                if (row["attempts"] != count or type(row["attempt_id"]) is not str
                        or not compare_digest(row["attempt_id"], attempt)
                        or not row["updated_at"] <= now
                        or self._store._mobile_turn_ack(row, now)["state"] != "running"):
                    return False
                anchor = self._store._one("messages", row["user_message_id"])
                return (anchor["thread_id"] == thread and anchor["role"] == "user"
                        and anchor["text"] == request.text)

        def within_budget():
            moment = self._clock()
            return _timestamp(moment) and started <= moment < deadline

        approval = None
        if first_party_history is not None:
            try:
                moment = self._clock()
                if not _timestamp(moment) or not started <= moment < deadline:
                    return None
                # The reviewer is invoked only after a new claim and after
                # all initial locks are released. Replay/status/resume don't
                # ask for review and cannot dispatch a history permit.
                approval = first_party_history.prepare(selection, remaining_seconds=deadline - moment)
            except Exception:
                return None

        def live_attempt():
            # Boundary calls this under our same gate and the short authority
            # context exits before the model call starts.
            with self._authorized(request) as authorized:
                return request.origin_binding if authorized and same_attempt() else None

        with ExitStack() as lifecycle:
            on_dispatched = None
            if self._dispatches is not None:
                key = (thread, operation, attempt)

                def on_dispatched():
                    lifecycle.callback(self._dispatches.discard, key)
                    self._dispatches.add(key, started, deadline)

            provider = self._provider
            if approval is not None:
                def provider(current):
                    return first_party_history.invoke(approval, current,
                            still_within_budget=within_budget, _on_dispatched=on_dispatched)
            elif _operation_permit is not None:
                def provider(current):
                    return self._provider(current, _on_dispatched=on_dispatched, _operation_permit=_operation_permit)
            elif on_dispatched is not None:
                def provider(current):
                    return self._provider(current, _on_dispatched=on_dispatched)

            boundary = MobileModelCallBoundary(
                authority_gate=self._gate, live_authority=live_attempt, local_provider=provider,
                enabled=True, clock=self._clock)
            draft = boundary.run(context, expected_authority=request.origin_binding, deadline=deadline)
            if type(draft) is not InternalMobileModelDraft:
                return None
            pauses = _COMPLETION_BUSY_BACKOFF if self._retry_busy_completion else ()
            # A known original local reply already exists. Only retry the
            # short SQLite write after BUSY, never the provider or admission.
            # Release authority/app locks before each finite pause.
            for pause in (0, *pauses):
                if pause:
                    if not within_budget():
                        return None
                    sleep(pause)
                if not self._gate.acquire(False):
                    return None
                try:
                    with self._authorized(request) as authorized:
                        now = self._clock()
                        if not authorized or not _timestamp(now) or not started <= now < deadline:
                            return None
                        if not same_attempt():
                            return None
                        checked = self._clock()
                        if not _timestamp(checked) or not now <= checked < deadline:
                            return None
                        return self._store.complete_mobile_model_turn(
                            thread, operation, attempt, draft.text, **aliases)
                except sqlite3.OperationalError as exc:
                    code = getattr(exc, "sqlite_errorcode", None)
                    if not self._retry_busy_completion or type(code) is not int or (code & 0xff) != sqlite3.SQLITE_BUSY:
                        return None
                except Exception:
                    return None
                finally:
                    self._gate.release()
            return None

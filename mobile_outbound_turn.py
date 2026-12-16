"""Desktop-only seam for a future authenticated outbound transport. Off by default.

There is no network entry point here. The local owner service must
pin one scope per *confirmed* enrollment / device / session / SEND generation,
authenticate the delivery independently, and retire that scope irreversibly
on loss of authority, disconnect or restart. It must share the process gate
with revocation and retain the live decision across each short store call.
The probe takes no caller data; never construct its result from relay fields
or adapt a direct-listener cookie, endpoint, consent or binding.

Only the existing text coordinator invokes the pinned loopback model. Results
are local reads, NOT publication permits: a transport must separately fence
handoff against revocation. There is no background dispatch or retry.
"""
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
import re
from secrets import token_bytes
from threading import Lock
from time import monotonic

from assistant_store import AssistantStore
from mobile_backend_local import bind_local_status_backend
from mobile_loopback_text_provider import LoopbackMobileTextProvider
from mobile_model_coordinator import (
    MobileModelCoordinator, TrustedMobileCompletedReplyRequest, TrustedMobileModelRequest,
    _LiveMobileDispatches,
)


_ID = re.compile(r"[A-Za-z0-9_-]{1,80}")
_THREAD = re.compile(r"[a-f0-9]{32}")
_MAX_LEASE_SECONDS = 10


@dataclass(frozen=True, slots=True, repr=False, eq=False)
class TrustedOutboundScope:
    """Native identity by reference, not a serializable authorization."""

    deployment: str
    desktop: str
    workspace: str
    device: str
    session: str
    thread_id: str
    generation: str
    assistant: AssistantStore
    workbench: object
    local_model: LoopbackMobileTextProvider


@dataclass(frozen=True, slots=True, repr=False, eq=False)
class TrustedOutboundLease:
    """One independently authenticated delivery under a local monotonic lease."""

    scope: TrustedOutboundScope
    operation_id: str
    prompt: str
    started: float
    expires: float
    send_allowed: bool
    original_reply_allowed: bool


class _DesktopOutboundTurns:
    def __init__(self, scope, authority_gate, retain_current):
        self._scope = scope
        self._gate = authority_gate
        self._retain = retain_current
        self._sending = Lock()
        # Unique to this in-process scope activation, never a wire credential.
        # Reopening cannot resume operations of a prior grant, even with the
        # same labels. The store still rejects reuse of any old operation ID.
        self._binding = sha256(b"dot:outbound:desktop:v1\0" + token_bytes(32)).digest()
        self._coordinator = MobileModelCoordinator(
            scope.assistant, authority_gate=authority_gate, authorize=self._authorize,
            local_provider=scope.local_model, enabled=True, _dispatches=_LiveMobileDispatches())

    def close(self):
        """Retire permanently on disconnect. Call outside all owner/store locks."""
        with self._gate:
            self._retain = None

    @contextmanager
    def _authorize(self, request):
        # Called under the shared gate, before storage, on either side of
        # inference, at completion and on each read. No model call under it.
        if self._retain is None or request.thread_id != self._scope.thread_id:
            yield None
            return
        if type(request) is TrustedMobileModelRequest and not request.prior_user_texts:
            prompt = request.text
        elif type(request) is TrustedMobileCompletedReplyRequest:
            prompt = request.original_prompt
        else:
            yield None
            return
        with self._retain() as lease:
            now = monotonic()
            if (type(lease) is TrustedOutboundLease and lease.scope is self._scope
                    and lease.send_allowed is True and lease.original_reply_allowed is True
                    and type(lease.operation_id) is str and lease.operation_id == request.operation_id
                    and type(lease.prompt) is str and lease.prompt == prompt
                    and type(lease.started) is float and type(lease.expires) is float
                    and 0 <= lease.started <= now < lease.expires <= lease.started + _MAX_LEASE_SECONDS
                    and not self._scope.workbench.stop.is_set()):
                yield self._binding
            else:
                yield None

    def _request(self, operation_id, prompt):
        return TrustedMobileModelRequest(self._scope.thread_id, operation_id, prompt, self._binding)

    def _receipt(self, operation_id, prompt):
        return TrustedMobileCompletedReplyRequest(
            self._scope.thread_id, operation_id, prompt, self._binding)

    def submit(self, *, operation_id, prompt, _operation_permit=None):
        """Save and process a fresh turn only. Busy/uncertain is not a retry."""
        if not self._sending.acquire(False):
            return None
        try:
            result = self._coordinator.submit(self._request(operation_id, prompt),
                                              _operation_permit=_operation_permit)
            # A synchronous submit that returned cannot establish an active
            # dispatch from a duplicate row's unexpired SQLite claim.
            return result["state"] if result is not None and result["state"] != "running" else None
        finally:
            self._sending.release()

    def status(self, *, operation_id, prompt):
        """Only a live, dispatched first attempt can mean 'running'."""
        result = self._coordinator.status(self._request(operation_id, prompt))
        if result is None:
            return None
        if result["state"] == "running" and not self._coordinator.original_reply_in_progress(
                self._receipt(operation_id, prompt)):
            return None
        return result["state"]

    def original_reply(self, *, operation_id, prompt):
        return self._coordinator.read_completed_reply(
            self._receipt(operation_id, prompt), expected_attempts=1)


def open_desktop_outbound_turns(*, enabled=False, scope=None, authority_gate=None, retain_current=None):
    """Trusted desktop composition only. No grant, connection or DB is opened."""
    if enabled is not True:
        return None
    if (type(scope) is not TrustedOutboundScope
            or not all(type(v) is str and _ID.fullmatch(v) for v in (
                scope.deployment, scope.desktop, scope.workspace, scope.device, scope.session,
                scope.generation))
            or type(scope.thread_id) is not str or not _THREAD.fullmatch(scope.thread_id)
            or type(scope.local_model) is not LoopbackMobileTextProvider or not scope.local_model._enabled
            or type(authority_gate) is not type(Lock()) or not callable(retain_current)):
        raise ValueError("trusted outbound owner, shared gate and local model required")
    backend = bind_local_status_backend(
        workspace_scope=scope.workspace, assistant=scope.assistant, workbench=scope.workbench)
    projection = backend.dashboard(scope.workspace, frozenset({scope.thread_id}), frozenset())
    if scope.workbench.stop.is_set() or not projection or projection["threads"] != [{"id": scope.thread_id}]:
        raise ValueError("existing local conversation required")
    return _DesktopOutboundTurns(scope, authority_gate, retain_current)

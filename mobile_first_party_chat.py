"""Opt-in wire adapter for paired first-party phone text and one local reply.

This is suitable for composition by a trusted private HTTPS listener. It is
not a listener, public relay, credential bootstrap, task executor, or default
app route. A listener must bound reads and request rates, protect the TLS key,
preserve the raw target and all header occurrences, and pass its own exact
endpoint object. Do not log requests, session material or reply bodies.

The companion still needs separate SEND credential delivery; the read-only
STATUS proof is not accepted here. Ordinary sends stay current-only. A
separately wired trusted native review may approve exact earlier user text;
no wire parameters select it. No global memory, tools, attachments, or
body-controlled retries exist.
"""
from contextlib import contextmanager
import json
import re
from threading import Lock

from assistant_store import TURN_ID
from mobile_backend_local import bind_local_status_backend
from mobile_first_party_context import _NativeHistoryReviewer, open_first_party_context
from mobile_loopback_text_provider import LoopbackMobileTextProvider
from mobile_model_context import MAX_CONTEXT_BYTES, MAX_TEXT_CHARS
from mobile_model_coordinator import (
    MobileModelCoordinator, TrustedMobileCompletedReplyRequest, TrustedMobileModelRequest,
    _LiveMobileDispatches,
)
from mobile_model_owner_control import OwnerMobileModelControl
from mobile_readonly_protocol import (
    BROWSER_READ_HEADER, COOKIE_NAME, TrustedMobileEndpoint, _DENIED, _fields,
    _fetch_fields, _reply, _same_origin_fetch, _unique_object,
)


SEND_ROUTE = "/api/mobile/chat/send"
REPLY_ROUTE = "/api/mobile/chat/reply"
CSRF_HEADER = "x-dot-mobile-csrf"
MAX_BODY_BYTES = MAX_CONTEXT_BYTES + 1024
_THREAD = re.compile(r"[a-f0-9]{32}")
_REF = re.compile(r"[a-f0-9]{64}")
_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
_COOKIE = re.compile(re.escape(COOKIE_NAME) + r"=([A-Za-z0-9_-]{43})")
_FIELDS = frozenset({"thread_id", "operation_id", "prompt", "consent_reference"})
_STATES = frozenset({"pending", "running", "complete", "failed", "unknown", "superseded", "expired"})


def _request_selection(body):
    try:
        request = json.loads(body.decode("utf-8"), object_pairs_hook=_unique_object)
        if type(request) is not dict or set(request) != _FIELDS or any(type(v) is not str for v in request.values()):
            return None
        thread, operation = request["thread_id"], request["operation_id"]
        prompt, ref = request["prompt"], request["consent_reference"]
        if (not _THREAD.fullmatch(thread) or not TURN_ID.fullmatch(operation) or not _REF.fullmatch(ref)
                or not prompt.strip() or "\x00" in prompt
                or len(prompt) > MAX_TEXT_CHARS or len(prompt.encode("utf-8")) > MAX_CONTEXT_BYTES):
            return None
        return thread, operation, prompt, ref
    except (ValueError, UnicodeError, RecursionError):
        return None


def _wire_json(data):
    return _reply(200, json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


class FirstPartyMobileChat:
    def __init__(self, *, endpoint, assistant, owner_control, local_model, native_history_review=None):
        if (type(endpoint) is not TrustedMobileEndpoint
                or type(owner_control) is not OwnerMobileModelControl
                or type(local_model) is not LoopbackMobileTextProvider or not local_model._enabled
                or owner_control._consent._endpoint is not endpoint):
            raise ValueError("exact owner consent, receiving HTTPS endpoint and enabled local text model required")
        self.endpoint = endpoint
        self._workspace = owner_control._workspace
        self._consent = owner_control._consent
        with self._workspace._lock:
            if not self._workspace._ready():
                raise ValueError("private workspace is not ready")
            bind_local_status_backend(workspace_scope=self._workspace._grants._workspace,
                                      assistant=assistant, workbench=self._workspace._workbench())
        self._assistant = assistant
        self._provider = local_model
        self._gate = Lock()
        self._dispatches = _LiveMobileDispatches()
        self._history = None
        if native_history_review is not None:
            if not callable(native_history_review):
                raise ValueError("expected a trusted local owner history reviewer")
            reader = open_first_party_context(enabled=True, owner_control=owner_control, assistant=assistant)
            self._history = _NativeHistoryReviewer(reader, native_history_review, local_model)

    def reply(self, *, received_on, method, raw_target, headers, body=b""):
        """Handle only exact POST send/reply requests; all other input is denied."""
        if (received_on is not self.endpoint or type(method) is not str or method != "POST"
                or type(raw_target) is not str or raw_target not in (SEND_ROUTE, REPLY_ROUTE)
                or type(body) is not bytes or not 1 <= len(body) <= MAX_BODY_BYTES):
            return _DENIED
        fields = _fields(headers)
        if (fields is None or fields.get("host") != self.endpoint.authority
                or fields.get("origin") != self.endpoint.origin
                or fields.get("content-type") != "application/json"
                or fields.get("content-length") != str(len(body))
                or BROWSER_READ_HEADER in fields):
            return _DENIED
        fetch = _fetch_fields(fields)
        if fetch and not _same_origin_fetch(fields, fetch, allowed_modes=("same-origin", "cors")):
            return _DENIED
        cookie = _COOKIE.fullmatch(fields.get("cookie", ""))
        csrf = fields.get(CSRF_HEADER, "")
        selection = _request_selection(body)
        if cookie is None or not _TOKEN.fullmatch(csrf) or selection is None:
            return _DENIED
        thread, operation, prompt, ref = selection
        try:
            if not self._gate.acquire(False):
                return _DENIED
            try:
                # Serialize with the same owner lock used by local controls.
                # The consent SQLite transaction also fences independent
                # revokers which do not use this process's owner lock.
                with self._workspace._lock:
                    if not self._workspace._ready():
                        return _DENIED
                    with self._consent.submission(received_on=received_on, origin=fields["origin"],
                            session_secret=cookie[1], csrf_secret=csrf, thread_id=thread,
                            consent_reference=ref) as admitted:
                        retained = admitted
            finally:
                self._gate.release()
            if retained is None:
                return _DENIED
            return self._process(raw_target, thread, operation, prompt, retained)
        except Exception:
            return _DENIED

    def _process(self, target, thread, operation, prompt, retained):
        @contextmanager
        def authorize(request):
            # Lock order: coordinator gate -> workspace -> mobile DB -> app DB.
            # The context exits before inference and is checked again around
            # each publication/read. Do not send response bytes under locks.
            with self._workspace._lock:
                if (request.thread_id != thread or request.operation_id != operation
                        or not self._workspace._ready()):
                    yield None
                    return
                with self._consent.revalidate(retained) as live:
                    yield live.origin_binding if live is not None else None

        coordinator = MobileModelCoordinator(
            self._assistant, authority_gate=self._gate, authorize=authorize,
            local_provider=self._provider, enabled=True, _dispatches=self._dispatches,
        )
        if target == SEND_ROUTE:
            request = TrustedMobileModelRequest(thread, operation, prompt, retained.origin_binding)
            native_history = self._history.for_send(retained) if self._history is not None else None
            result = coordinator.submit(request, first_party_history=native_history)
            if type(result) is dict and type(result.get("state")) is str and result["state"] in _STATES:
                return _wire_json({"state": result["state"]})
        elif target == REPLY_ROUTE:
            request = TrustedMobileCompletedReplyRequest(thread, operation, prompt, retained.origin_binding)
            # A guarded read while the first send is still processing must
            # not look like a lost grant. Never use submit() to check this.
            if coordinator.original_reply_in_progress(request):
                return _wire_json({"state": "running"})
            # No client-visible attempt number or retry endpoint. Only the
            # result of this original interactive send may be returned.
            text = coordinator.read_completed_reply(request, expected_attempts=1)
            if type(text) is str:
                return _wire_json({"text": text})
        return _DENIED


def open_first_party_mobile_chat(*, enabled=False, endpoint=None, assistant=None,
                                owner_control=None, local_model=None, native_history_review=None):
    """By default, do not inspect arguments, open stores or dispatch messages."""
    if enabled is not True:
        return None
    return FirstPartyMobileChat(endpoint=endpoint, assistant=assistant,
                                owner_control=owner_control, local_model=local_model,
                                native_history_review=native_history_review)

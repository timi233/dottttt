"""Opt-in private browser proof bootstrap for one fixed local status scope.

This module does not create or mount a listener, expose assistant data, renew
sessions, perform a model call, or bridge a proof to the existing write API.
The trusted caller is responsible for actual fixed private TLS enforcement.
"""

import json
import re
import sqlite3

from mobile_grants import _ID, _match
from mobile_model_browser_proof import BrowserModelProofScope, BrowserModelProofs, ModelProofPurpose
from mobile_model_live_consent import MobileModelLiveConsent
from mobile_owner_workspace import _Workspace
from mobile_readonly_protocol import (
    COOKIE_NAME, TrustedMobileEndpoint, _DENIED, _fetch_fields, _fields,
    _reply, _same_origin_fetch,
)
from mobile_sessions import _digest

BOOTSTRAP = "/fixture/mobile-model/status/bootstrap"
STATUS = "/fixture/mobile-model/status/check"
MARKER = "x-dot-mobile-status-bootstrap"
MARKER_VALUE = "v1"
PROOF_HEADER = "x-dot-mobile-status-proof"
_COOKIE = re.compile(re.escape(COOKIE_NAME) + r"=([A-Za-z0-9_-]{43})")
_PROOF = re.compile(r"[A-Za-z0-9_-]{66}")
_READY = _reply(200, b'{"status":"ready"}')


class _Bootstrap:
    def __init__(self, workspace, consent, endpoint, thread_id):
        self.endpoint = endpoint
        self._workspace = workspace
        self._consent = consent
        self._thread_id = thread_id
        self._proofs = BrowserModelProofs(
            workspace_scope=consent._workspace, endpoint=endpoint, enabled=True,
        )

    def reply(self, *, received_on, method, raw_target, headers, body=b""):
        """A fixed test contract; consume only the original receiving envelope."""
        if (received_on is not self.endpoint or type(method) is not str or method != "POST"
                or type(raw_target) is not str or raw_target not in (BOOTSTRAP, STATUS)
                or type(body) is not bytes or body != b"{}"):
            return _DENIED
        fields = _fields(headers)
        if (fields is None or fields.get("host") != self.endpoint.authority
                or fields.get("origin") != self.endpoint.origin
                or fields.get("content-type") != "application/json"
                or fields.get("content-length") != "2"
                or fields.get(MARKER) != MARKER_VALUE
                or not _same_origin_fetch(fields, _fetch_fields(fields),
                                          allowed_modes=("same-origin",))):
            return _DENIED
        session = _COOKIE.fullmatch(fields.get("cookie", ""))
        if session is None:
            return _DENIED
        proof = fields.get(PROOF_HEADER)
        if raw_target == BOOTSTRAP:
            if proof is not None:
                return _DENIED
        elif proof is None or _PROOF.fullmatch(proof) is None:
            return _DENIED

        workspace = self._workspace
        consent = self._consent
        session_digest = _digest("session", session[1])
        thread_id = self._thread_id

        def check(db):
            now = consent._now(db)
            if now is None:
                return None
            # Resolve authorization and expiry in the same serialized snapshot.
            # No CSRF digest, consent reference or assistant state is selected.
            scope_row = db.execute("""SELECT d.device_id, d.session_digest,
                d.idle_expires_at, d.absolute_expires_at, c.generation, c.expires_at
              FROM mobile_device d
              JOIN mobile_object_grant g ON g.device_id=d.device_id
              JOIN mobile_model_send_consent c ON c.device_id=d.device_id AND c.thread_id=g.object_id
              WHERE d.session_digest=? AND g.kind='thread' AND g.object_id=?
                AND d.idle_expires_at>? AND d.absolute_expires_at>? AND c.expires_at>?""",
                (session_digest, thread_id, now, now, now)).fetchone()
            if scope_row is None:
                return None
            scope = BrowserModelProofScope(
                workspace_scope=consent._workspace, endpoint=self.endpoint,
                device_id=scope_row["device_id"], session_digest=scope_row["session_digest"],
                thread_id=thread_id, consent_generation=scope_row["generation"],
                session_expires_at=min(scope_row["idle_expires_at"], scope_row["absolute_expires_at"]),
                consent_expires_at=scope_row["expires_at"],
            )
            if raw_target == BOOTSTRAP:
                return self._proofs.issue(scope, purpose=ModelProofPurpose.STATUS, now=now)
            return self._proofs.verify(proof, scope, purpose=ModelProofPurpose.STATUS, now=now)

        with workspace._lock:
            if not workspace._ready():
                return _DENIED
            try:
                # _now may advance the rollback watermark. It does not renew
                # the device or touch the consent row. Never call _ready() from
                # inside this transaction: it can start its own revocation.
                with consent._checked_section(check) as result:
                    pass
            except (sqlite3.Error, TypeError, ValueError, OverflowError):
                return _DENIED
            if not workspace._ready():
                return _DENIED
        if raw_target == BOOTSTRAP and type(result) is str and _PROOF.fullmatch(result):
            return _reply(200, json.dumps({"proof": result}, separators=(",", ":")).encode("ascii"))
        return _READY if raw_target == STATUS and result is True else _DENIED


def open_browser_model_status_bootstrap(*, enabled=False, workspace=None, consent=None,
                                       endpoint=None, thread_id=None):
    """Bind one locally chosen object. Receiving and issuing are disabled by default."""
    if enabled is not True:
        return None
    if (type(workspace) is not _Workspace or type(consent) is not MobileModelLiveConsent
            or type(endpoint) is not TrustedMobileEndpoint or consent._endpoint is not endpoint
            or not consent._enabled or consent._grants is not workspace._grants
            or not _match(_ID, thread_id)):
        return None
    with workspace._lock:
        if not workspace._ready():
            return None
        try:
            # Establish the fixed existing thread once using the local minimal
            # projection. Incoming requests never touch the assistant DB.
            projected = workspace._backend.dashboard(consent._workspace, frozenset({thread_id}), frozenset())
            if projected != {"threads": [{"id": thread_id}], "alerts": []} or not workspace._ready():
                return None
            return _Bootstrap(workspace, consent, endpoint, thread_id)
        except (sqlite3.Error, TypeError, ValueError, RuntimeError):
            return None

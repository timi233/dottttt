"""Unmounted browser purpose proof for one approved local attachment batch.

This helper is not a listener, a host registration, a device wizard, a file
reader or a new grant. Trusted assembly pins literal loopback HTTPS, one
existing native admission scope, one task and its exact expected count.
A future listener must preserve raw request metadata, bound read/rate, verify
TLS/endpoint, and never log bodies, cookies, proofs or response data.
"""
from base64 import b64decode, b64encode
import json
from os import getpid

from mobile_first_party_attachments import (
    MobileAttachmentReceipt, _AttachmentAdmission, _BROWSER_PROOF, _event_id,
)
from mobile_readonly_protocol import (
    TrustedMobileEndpoint, _COOKIE, _DENIED, _fields, _fetch_fields, _reply,
    _same_origin_fetch, _unique_object,
)
from server import FILE_LIMIT


ATTACHMENT_BOOTSTRAP_ROUTE = "/api/mobile/attachments/bootstrap"
ATTACHMENT_UPLOAD_ROUTE = "/api/mobile/attachments/upload"
ATTACHMENT_BOOTSTRAP_HEADER = "x-dot-mobile-attachments-bootstrap"
ATTACHMENT_UPLOAD_HEADER = "x-dot-mobile-attachments-proof"
ATTACHMENT_RESULT_BOOTSTRAP_ROUTE = "/api/mobile/attachments/result/bootstrap"
ATTACHMENT_RESULT_READ_ROUTE = "/api/mobile/attachments/result/read"
ATTACHMENT_RESULT_BOOTSTRAP_HEADER = "x-dot-mobile-attachment-result-bootstrap"
ATTACHMENT_RESULT_READ_HEADER = "x-dot-mobile-attachment-result-proof"
_MAX_BASE64 = 4 * ((FILE_LIMIT + 2) // 3)
MAX_ATTACHMENT_BODY_BYTES = _MAX_BASE64 + 4096
_FIELDS_FOR_UPLOAD = frozenset({"event_id", "filename", "data"})


def _envelope(body):
    try:
        doc = json.loads(body.decode("utf-8"), object_pairs_hook=_unique_object)
        if type(doc) is not dict or set(doc) != _FIELDS_FOR_UPLOAD:
            return None
        event, filename, coded = doc["event_id"], doc["filename"], doc["data"]
        if (not _event_id(event) or type(filename) is not str or not 1 <= len(filename) <= 255
                or type(coded) is not str or not 4 <= len(coded) <= _MAX_BASE64 or not coded.isascii()):
            return None
        raw = b64decode(coded, validate=True)
        if not 1 <= len(raw) <= FILE_LIMIT or b64encode(raw).decode("ascii") != coded:
            return None
        return event, filename, raw
    except (ValueError, UnicodeError, RecursionError):
        return None


def _json(data):
    return _reply(200, json.dumps(data, ensure_ascii=True, separators=(",", ":")).encode("ascii"))


class _FirstPartyBrowserAttachmentProtocol:
    def __init__(self, endpoint, admission, port):
        self.endpoint = endpoint
        self._admission, self._port = admission, port
        self._pid = getpid()

    def reply(self, *, received_on, method, raw_target, headers, body=b""):
        if (received_on is not self.endpoint or self._pid != getpid()
                or type(method) is not str or method != "POST" or type(raw_target) is not str
                or raw_target not in (ATTACHMENT_BOOTSTRAP_ROUTE, ATTACHMENT_UPLOAD_ROUTE,
                                      ATTACHMENT_RESULT_BOOTSTRAP_ROUTE, ATTACHMENT_RESULT_READ_ROUTE)
                or type(body) is not bytes or not 1 <= len(body) <= MAX_ATTACHMENT_BODY_BYTES):
            return _DENIED
        fields = _fields(headers)
        if (fields is None or fields.get("host") != self.endpoint.authority
                or fields.get("origin") != self.endpoint.origin
                or fields.get("content-type") != "application/json"
                or fields.get("content-length") != str(len(body))
                or not _same_origin_fetch(fields, _fetch_fields(fields), allowed_modes=("same-origin",))):
            return _DENIED
        custom = {key for key in fields if key.startswith("x-dot-")}
        cookie = _COOKIE.fullmatch(fields.get("cookie", ""))
        if cookie is None:
            return _DENIED
        try:
            if raw_target == ATTACHMENT_BOOTSTRAP_ROUTE:
                if custom != {ATTACHMENT_BOOTSTRAP_HEADER} or body != b"{}":
                    return _DENIED
                kind = fields[ATTACHMENT_BOOTSTRAP_HEADER]
                if kind not in ("v1", "panel-v1"):
                    return _DENIED
                out = self._admission._browser_bootstrap(self._port, cookie[1], panel=kind == "panel-v1")
                return _json(out) if type(out) is dict else _DENIED
            if raw_target == ATTACHMENT_RESULT_BOOTSTRAP_ROUTE:
                if (custom != {ATTACHMENT_RESULT_BOOTSTRAP_HEADER}
                        or fields[ATTACHMENT_RESULT_BOOTSTRAP_HEADER] != "v1" or body != b"{}"):
                    return _DENIED
                out = self._admission._browser_result(self._port, cookie[1])
                return _json(out) if type(out) is dict else _DENIED
            if raw_target == ATTACHMENT_RESULT_READ_ROUTE:
                if (custom != {ATTACHMENT_RESULT_READ_HEADER} or body != b"{}"
                        or not _BROWSER_PROOF.fullmatch(fields[ATTACHMENT_RESULT_READ_HEADER])):
                    return _DENIED
                out = self._admission._browser_result(self._port, cookie[1],
                                                       proof=fields[ATTACHMENT_RESULT_READ_HEADER])
                return _json(out) if type(out) is dict else _DENIED
            if custom != {ATTACHMENT_UPLOAD_HEADER}:
                return _DENIED
            proof = fields[ATTACHMENT_UPLOAD_HEADER]
            parsed = _envelope(body) if _BROWSER_PROOF.fullmatch(proof) else None
            if parsed is None:
                return _DENIED
            result = self._admission._browser_receive(self._port, cookie[1], proof, *parsed)
            if type(result) is MobileAttachmentReceipt:
                return _json({"expected": result.expected, "received": result.received,
                              "state": result.state, "duplicate": result.duplicate})
        except Exception:
            return _DENIED
        return _DENIED


def open_first_party_browser_attachments(*, enabled=False, endpoint=None, admission=None,
                                         task_id=None, expected=None):
    """Explicit local composition only; do nothing with unconfigured input."""
    if enabled is not True or type(endpoint) is not TrustedMobileEndpoint or type(admission) is not _AttachmentAdmission:
        return None
    if endpoint.authority != "127.0.0.1" and not endpoint.authority.startswith("127.0.0.1:"):
        return None  # No DNS or private-network policy is implied by this adapter.
    try:
        port = admission._bind_browser(endpoint, task_id, expected)
        return _FirstPartyBrowserAttachmentProtocol(endpoint, admission, port) if port is not None else None
    except Exception:
        return None

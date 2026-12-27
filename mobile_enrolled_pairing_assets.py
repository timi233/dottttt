"""Fixed reviewed pairing assets. Private to the opt-in enrolled listener."""
from dataclasses import dataclass
from hashlib import sha256
import os
from pathlib import Path
import stat
from types import MappingProxyType

from mobile_enrolled_phone_request import PhoneRequestAction as Action
from mobile_readonly_protocol import MobileWireReply, TrustedMobileEndpoint, _fetch_fields, _fields


MAX_ASSET_WIRE = 12_288  # One bounded TLS write, including the HTTP envelope.
_MAX_BODY = 10_240
_MARKER = b'data-enrolled-origin=""'
_READINESS_MARKER = b'data-enrolled-readiness="off"'
_HISTORY_MARKER = b'data-enrolled-history="off"'
_CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
        "base-uri 'none'; form-action 'none'; frame-ancestors 'none'; object-src 'none'")
_META = frozenset(("sec-fetch-site", "sec-fetch-mode", "sec-fetch-dest"))
_ASSET_SPECS = (
    (Action.ENROLLED_PAIR_PAGE, "mobile_enrolled_pairing_presenter.html", "text/html",
     "b64799b40aca97200e9482d9dab6f9ae4488e8f67d943daabfc22e845329d955", "navigate", "document"),
    (Action.ENROLLED_PAIR_SCRIPT, "mobile_enrolled_pairing_presenter.mjs", "text/javascript",
     "0a4df519b71669f912a43f1d268c2433aa0e51d790faf8d3be1d609215dba1fd", "cors", "script"),
    (Action.ENROLLED_PAIR_READINESS, "mobile_enrolled_conversation_readiness.mjs", "text/javascript",
     "22a908c00d3f83eabf985e6ba693a5bf088bb1d76bb104de5d69d94a2c093a2e", "cors", "script"),
    (Action.ENROLLED_PAIR_CONTROLLER, "mobile_enrolled_pairing_completion.mjs", "text/javascript",
     "6fb1a67bb9ce4282b1be6ea0d6dab2c37394c06a5f1a773aef4b7a6c32d4f64e", "cors", "script"),
    (Action.ENROLLED_PAIR_STYLE, "mobile_first_party_pair.css", "text/css",
     "bcf8bd519cf6759cca441f71704a7ac60c5e5ce35b5a39aceb11826bde1be77d", "no-cors", "style"),
)

_HISTORY_ASSET = (Action.ENROLLED_PAIR_HISTORY, "mobile_enrolled_history_reader.mjs", "text/javascript",
                  "34e5f6ad52baecd7fb33db067bd68505ce8c1ec34b833f124884e36c43c1fa27", "cors", "script")


@dataclass(frozen=True, slots=True, repr=False)
class _PairingAsset:
    action: Action
    reply: MobileWireReply
    mode: str
    dest: str


def _read_reviewed(path, digest):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as asset:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or not 1 <= info.st_size <= _MAX_BODY):
            raise ValueError("not a reviewed pairing asset")
        body = asset.read(_MAX_BODY + 1)
    if len(body) != info.st_size or sha256(body).hexdigest() != digest:
        raise ValueError("pairing asset changed")
    return body


def _load_pairing_assets(endpoint, *, readiness_confirmed=False, history_confirmed=False):
    # Only the native verified endpoint supplies the HTTPS origin. No caller
    # can add paths or bytes; the reviewed resources stay in RAM for this run.
    if (type(endpoint) is not TrustedMobileEndpoint or type(readiness_confirmed) is not bool
            or type(history_confirmed) is not bool):
        return None
    try:
        current = {}
        root = Path(__file__).resolve().parent
        specs = _ASSET_SPECS + (_HISTORY_ASSET,) if history_confirmed else _ASSET_SPECS
        for action, name, mime, digest, mode, dest in specs:
            body = _read_reviewed(root / name, digest)
            if action is Action.ENROLLED_PAIR_PAGE:
                if body.count(_MARKER) != 1 or body.count(_READINESS_MARKER) != 1 or body.count(_HISTORY_MARKER) != 1:
                    return None
                body = body.replace(_MARKER, b'data-enrolled-origin="' + endpoint.origin.encode("ascii") + b'"')
                if readiness_confirmed:
                    body = body.replace(_READINESS_MARKER, b'data-enrolled-readiness="on"')
                if history_confirmed:
                    body = body.replace(_HISTORY_MARKER, b'data-enrolled-history="on"')
            if len(body) > _MAX_BODY:
                return None
            reply = MobileWireReply(200, (
                ("Content-Type", mime + "; charset=utf-8"),
                ("Content-Length", str(len(body))),
                ("Cache-Control", "no-store"),
                ("Content-Security-Policy", _CSP),
                ("X-Content-Type-Options", "nosniff"),
                ("X-Frame-Options", "DENY"),
                ("Referrer-Policy", "no-referrer"),
                ("Cross-Origin-Resource-Policy", "same-origin"),
                ("Permissions-Policy", "camera=(), microphone=(), geolocation=()"),
            ), body)
            current[action.value] = _PairingAsset(action, reply, mode, dest)
        return MappingProxyType(current)
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def _allows_asset(asset, endpoint, headers):
    # This metadata distinguishes an explicit/direct page navigation or its
    # own-origin subresource. It is not authentication: the caller must still
    # take the exact pinned mTLS request under both live enrollment rows.
    fields = _fields(headers)
    if (fields is None or fields.get("host") != endpoint.authority
            or fields.get("origin") not in (None, endpoint.origin)
            or "referer" in fields or "range" in fields
            or any(k.startswith("x-dot-") for k in fields)
            or fields.get("sec-fetch-mode") != asset.mode or fields.get("sec-fetch-dest") != asset.dest):
        return False
    present = _fetch_fields(fields)
    site = fields.get("sec-fetch-site")
    if asset.action is Action.ENROLLED_PAIR_PAGE:
        return (site in ("none", "same-origin") and
                (present == _META or present == _META | {"sec-fetch-user"} and fields["sec-fetch-user"] == "?1"))
    return site == "same-origin" and present == _META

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
_CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
        "base-uri 'none'; form-action 'none'; frame-ancestors 'none'; object-src 'none'")
_META = frozenset(("sec-fetch-site", "sec-fetch-mode", "sec-fetch-dest"))
_ASSET_SPECS = (
    (Action.ENROLLED_PAIR_PAGE, "mobile_enrolled_pairing_presenter.html", "text/html",
     "bc6661459de57987d9547b54fddd80b3b097f5d527a1f38d8beaa961e9ac46f1", "navigate", "document"),
    (Action.ENROLLED_PAIR_SCRIPT, "mobile_enrolled_pairing_presenter.mjs", "text/javascript",
     "8e940ad8cae25cea79478c8fd824ae6324c373586a4ce2873187ca041ec8a379", "cors", "script"),
    (Action.ENROLLED_PAIR_CONTROLLER, "mobile_enrolled_pairing_completion.mjs", "text/javascript",
     "6fb1a67bb9ce4282b1be6ea0d6dab2c37394c06a5f1a773aef4b7a6c32d4f64e", "cors", "script"),
    (Action.ENROLLED_PAIR_STYLE, "mobile_first_party_pair.css", "text/css",
     "e6087e2ee02e3f2308e7e9a93707c1c62a7c3d035416a07b0668f027bbf1d937", "no-cors", "style"),
)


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


def _load_pairing_assets(endpoint):
    # Only the native verified endpoint supplies the HTTPS origin. No caller
    # can add paths or bytes; the reviewed resources stay in RAM for this run.
    if type(endpoint) is not TrustedMobileEndpoint:
        return None
    try:
        current = {}
        root = Path(__file__).resolve().parent
        for action, name, mime, digest, mode, dest in _ASSET_SPECS:
            body = _read_reviewed(root / name, digest)
            if action is Action.ENROLLED_PAIR_PAGE:
                if body.count(_MARKER) != 1:
                    return None
                body = body.replace(_MARKER, b'data-enrolled-origin="' + endpoint.origin.encode("ascii") + b'"')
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

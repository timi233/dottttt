"""Optional short-lived browser proof for an already trusted model scope.

No route, session lookup, idle refresh, store, provider or action. A proof
must never substitute for live device/session/consent authorization, CSRF,
exact endpoint/Origin/Host checks or operation idempotency. The caller must
construct the scope from verified local state, not from a request or proof.
"""
from base64 import urlsafe_b64decode, urlsafe_b64encode
from binascii import Error as BadEncoding
from dataclasses import dataclass, field
from enum import Enum
from hmac import compare_digest, digest
from os import getpid
import re
from secrets import token_bytes

from mobile_readonly_protocol import TrustedMobileEndpoint


MAX_BROWSER_MODEL_PROOF_S = 60
_LIMIT = (1 << 63) - 1
_DOMAIN = b"dottttt/mobile-model-browser-proof/v1\0"
_VERSION = b"\x01"
_PREFIX_SIZE, _MAC_SIZE = 17, 32
_TOKEN = re.compile(r"[A-Za-z0-9_-]{66}")
_WORKSPACE = re.compile(r"[A-Za-z0-9_-]{1,80}")
_ID = re.compile(r"[a-f0-9]{32}")


class ModelProofPurpose(Enum):
    """Distinct MAC domains, not permissions."""
    SUBMIT = b"submit"
    CONTINUE = b"continue"
    STATUS = b"status"
    READ_REPLY = b"read-reply"


def _exact(pattern, value):
    return type(value) is str and len(value) <= 80 and pattern.fullmatch(value) is not None


def _uint(value):
    return type(value) is int and 0 <= value <= _LIMIT


def _digest32(value):
    return type(value) is bytes and len(value) == _MAC_SIZE


def _encoded(raw):
    return urlsafe_b64encode(raw).decode("ascii").rstrip("=")


@dataclass(frozen=True, repr=False, eq=False, kw_only=True)
class BrowserModelProofScope:
    """Trusted local snapshot. Do not build or serialize it from browser input.

    session_expires_at is the earlier of the session's idle and absolute
    expiry; consent_expires_at is the exact owner's current consent expiry.
    Both use integer UTC seconds. This object does not prove either is live.
    """

    workspace_scope: str
    endpoint: TrustedMobileEndpoint
    device_id: str
    session_digest: bytes
    thread_id: str
    consent_generation: int
    session_expires_at: int
    consent_expires_at: int


@dataclass(frozen=True, repr=False, eq=False, kw_only=True)
class BrowserModelProofs:
    """Default-off primitive with an unstored, fresh key per runtime instance.

    Replace this object (and stop using the old one) on restart/rekey. A
    fork-inherited instance also fails closed. The caller supplies a trusted
    rollback-checked time, the same pinned HTTPS listener identity and a fresh
    verified scope on BOTH issue and verify. Tokens are replayable within
    their short lifetime; they do not confer authority or identify one turn.

    Never log the proof, key, or input scope. Only the format byte and time
    bounds are public beside the opaque MAC. No cookies, raw CSRF/consent
    references, device IDs or session digests are included in the token.
    """

    workspace_scope: str
    endpoint: TrustedMobileEndpoint
    enabled: bool = False
    _key: bytes | None = field(init=False, repr=False)
    _pid: int | None = field(init=False, repr=False)

    def __post_init__(self):
        if (not _exact(_WORKSPACE, self.workspace_scope)
                or type(self.endpoint) is not TrustedMobileEndpoint):
            raise ValueError("fixed local workspace and HTTPS listener required")
        key = token_bytes(_MAC_SIZE) if self.enabled is True else None
        if key is not None and not _digest32(key):
            raise RuntimeError("proof key unavailable")
        object.__setattr__(self, "_key", key)
        object.__setattr__(self, "_pid", getpid() if key is not None else None)

    def _scope_cap(self, scope, purpose, now):
        if (self.enabled is not True or not _digest32(self._key) or self._pid != getpid()
                or type(scope) is not BrowserModelProofScope or type(purpose) is not ModelProofPurpose
                or not _uint(now) or scope.endpoint is not self.endpoint
                or not _exact(_WORKSPACE, scope.workspace_scope)
                or scope.workspace_scope != self.workspace_scope
                or not _exact(_ID, scope.device_id) or not _exact(_ID, scope.thread_id)
                or not _digest32(scope.session_digest) or not _uint(scope.consent_generation)
                or scope.consent_generation == 0 or not _uint(scope.session_expires_at)
                or not _uint(scope.consent_expires_at)):
            return None
        cap = min(scope.session_expires_at, scope.consent_expires_at)
        return cap if now < cap else None

    def _mac(self, scope, purpose, prefix):
        parts = (purpose.value, scope.workspace_scope.encode("ascii"),
                 self.endpoint.origin.encode("ascii"), bytes.fromhex(scope.device_id),
                 scope.session_digest, bytes.fromhex(scope.thread_id),
                 scope.consent_generation.to_bytes(8, "big"), prefix)
        framed = b"".join(len(part).to_bytes(2, "big") + part for part in parts)
        return digest(self._key, _DOMAIN + framed, "sha256")

    def issue(self, scope, *, purpose, now):
        """Mint a bounded proof, or None; never mint for an expired scope."""
        cap = self._scope_cap(scope, purpose, now)
        if cap is None:
            return None
        end = min(now + MAX_BROWSER_MODEL_PROOF_S, cap)
        prefix = _VERSION + now.to_bytes(8, "big") + end.to_bytes(8, "big")
        return _encoded(prefix + self._mac(scope, purpose, prefix))

    def verify(self, proof, scope, *, purpose, now):
        """Check an exact canonical proof against fresh, already live scope."""
        cap = self._scope_cap(scope, purpose, now)
        if cap is None or type(proof) is not str or len(proof) != 66 or not _TOKEN.fullmatch(proof):
            return False
        try:
            decoded = urlsafe_b64decode(proof + "==")
        except (BadEncoding, ValueError):
            return False
        if (len(decoded) != _PREFIX_SIZE + _MAC_SIZE or decoded[:1] != _VERSION
                or _encoded(decoded) != proof):  # Reject alternative encodings of the same bytes.
            return False
        prefix, supplied = decoded[:_PREFIX_SIZE], decoded[_PREFIX_SIZE:]
        issued = int.from_bytes(prefix[1:9], "big")
        expires = int.from_bytes(prefix[9:17], "big")
        if not (issued <= now < expires <= min(issued + MAX_BROWSER_MODEL_PROOF_S, cap)):
            return False
        return compare_digest(self._mac(scope, purpose, prefix), supplied)

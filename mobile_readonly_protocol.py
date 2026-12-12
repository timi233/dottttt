"""Transport-neutral HTTP decisions for the private, read-only mobile API.

This module owns no sockets, TLS, routes, scanning, forwarding or owner actions.
A separate trusted TLS listener must preserve raw targets and header multiplicity,
bound wire reads and attempts, and never log request bodies, cookies or replies.
The listener supplies the endpoint object from its verified HTTPS configuration,
not from a header, forwarded metadata, or any value provided by a client.
"""
from collections.abc import Callable
from dataclasses import dataclass
from ipaddress import IPv4Address, IPv6Address
import json
import re

from mobile_gateway_core import MobileStatus
from mobile_owner_workspace import ReadOnlyMobileTransport, ReadOnlyPairingCookie
from mobile_sessions import PairClaim


COOKIE_NAME = "__Host-dot-mobile"
CLAIM_ROUTE = "/api/mobile/pair/claim"
REDEEM_ROUTE = "/api/mobile/pair/redeem"
CLEAR_INVALID_ROUTE = "/api/mobile/pair/clear-invalid"
CLEAR_INVALID_HEADER = "x-dot-mobile-clear-invalid"
_EXPIRED_COOKIE = (f"{COOKIE_NAME}=; Path=/; Max-Age=0; Expires=Thu, 01 Jan 1970 00:00:00 GMT; "
                   "Secure; HttpOnly; SameSite=Strict")
BROWSER_READ_HEADER = "x-dot-mobile-read"
BROWSER_READ_VALUE = "v1"
_BROWSER_METADATA = frozenset({"sec-fetch-site", "sec-fetch-mode", "sec-fetch-dest"})
_MAX_BODY = 128
_MAX_OUTPUT = 64 * 1024
_SECRET = re.compile(r"[A-Za-z0-9_-]{43}")
_CODE = re.compile(r"[0-9]{6}")
_HEADER_NAME = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]{1,64}")
_HEADER_VALUE = re.compile(r"[ -~]{0,1024}")
_DNS_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_AUTHORITY = re.compile(r"(\[[0-9a-f:]+\]|[a-z0-9.-]+)(?::([1-9][0-9]{0,4}))?")
_COOKIE = re.compile(COOKIE_NAME + r"=([A-Za-z0-9_-]{43})")
_TASK = re.compile(r"/api/tasks/[0-9a-f]{32}")
_PROPOSALS = re.compile(r"/api/assistant/threads/[0-9a-f]{32}/proposals")


def _canonical_authority(authority):
    match = _AUTHORITY.fullmatch(authority)
    if match is None:
        return False
    host, port = match.groups()
    if port is not None and (int(port) > 65535 or port == "443"):
        # Canonical browser origin serialization omits the default port.
        return False
    if host.startswith("["):
        try:
            return host[1:-1] == IPv6Address(host[1:-1]).compressed
        except ValueError:
            return False
    if re.fullmatch(r"[0-9.]+", host):
        try:
            return host == str(IPv4Address(host))
        except ValueError:
            return False
    labels = host.split(".")
    return (len(host) <= 253 and all(_DNS_LABEL.fullmatch(label) for label in labels)
            and bool(re.search(r"[a-z]", labels[-1]))
            and re.fullmatch(r"0x[0-9a-f]+", labels[-1]) is None)


@dataclass(frozen=True, eq=False)
class TrustedMobileEndpoint:
    """A trusted TLS listener's canonical fixed origin; compared by identity."""
    origin: str

    def __post_init__(self):
        if (type(self.origin) is not str or not 9 <= len(self.origin) <= 270
                or not self.origin.startswith("https://")
                or not _canonical_authority(self.origin[8:])):
            raise ValueError("a canonical fixed HTTPS origin is required")

    @property
    def authority(self):
        return self.origin[8:]


@dataclass(frozen=True, repr=False)
class MobileWireReply:
    status: int
    headers: tuple[tuple[str, str], ...]
    body: bytes


def _reply(status, body, cookie=None):
    headers = (
        ("Content-Type", "application/json"),
        ("Cache-Control", "no-store"),
        ("X-Content-Type-Options", "nosniff"),
        ("Content-Security-Policy", "default-src 'none'"),
        ("Referrer-Policy", "no-referrer"),
        ("Content-Length", str(len(body))),
    )
    if cookie is not None:
        headers += (("Set-Cookie", cookie),)
    return MobileWireReply(status, headers, body)


_DENIED = _reply(403, b'{"status":"denied"}')


def _fields(headers):
    # The listener passes the original header lines as a tuple of pairs.
    # A dict or join would erase duplicate Host/Origin/Cookie/length evidence.
    if type(headers) is not tuple or not 2 <= len(headers) <= 32:
        return None
    fields = {}
    total = 0
    for line in headers:
        if type(line) is not tuple or len(line) != 2:
            return None
        name, value = line
        if (type(name) is not str or type(value) is not str
                or not 1 <= len(name) <= 64 or len(value) > 1024
                or not _HEADER_NAME.fullmatch(name) or not _HEADER_VALUE.fullmatch(value)):
            return None
        name = name.lower()
        if (name in fields or name.startswith("x-forwarded-")
                or name in {"forwarded", "transfer-encoding", "content-encoding", "expect",
                            "authorization", "proxy-authorization", "upgrade"}):
            return None
        total += len(name) + len(value) + 4
        if total > 8192:
            return None
        fields[name] = value
    return fields


def _fetch_fields(fields):
    return {name for name in fields if name.startswith("sec-fetch-")}


def _same_origin_fetch(fields, present, *, allowed_modes):
    # Reject navigations, embeds, partial/duplicate metadata, and contradictions.
    return (present == _BROWSER_METADATA and fields["sec-fetch-site"] == "same-origin"
            and fields["sec-fetch-mode"] in allowed_modes and fields["sec-fetch-dest"] == "empty")


@dataclass(frozen=True, eq=False)
class BrowserStatusReadPolicy:
    """Explicit owner opt-in for the bound endpoint's read-only browser fetch.

    Fetch Metadata and the marker are not authentication. The exact protected
    session cookie remains mandatory, as do trusted HTTPS endpoint and Host.
    No CORS, preflight, fallback, or write permission is supplied here.
    """
    endpoint: TrustedMobileEndpoint

    def __post_init__(self):
        if type(self.endpoint) is not TrustedMobileEndpoint:
            raise TypeError("browser read policy requires a trusted endpoint")


def _status_operation(raw_target):
    op = {"/api/assistant": "dashboard_projected", "/api/tasks": "tasks_projected"}.get(raw_target)
    if op is not None:
        return op
    if _TASK.fullmatch(raw_target):
        return "task_projected"
    if _PROPOSALS.fullmatch(raw_target):
        return "proposals_projected"
    return None


def _unique_object(items):
    out = dict(items)
    if len(out) != len(items):
        raise ValueError("duplicate field")
    return out


def _pair_secret(raw, key):
    # Body length is checked before decoding. The one field's decoded value
    # must be an ASCII URL-safe token, not an arbitrary JSON type.
    try:
        fields = json.loads(raw.decode("ascii"), object_pairs_hook=_unique_object)
    except (UnicodeError, ValueError, RecursionError):
        return None
    if type(fields) is not dict or set(fields) != {key}:
        return None
    value = fields[key]
    return value if type(value) is str and _SECRET.fullmatch(value) else None


@dataclass(frozen=True, repr=False)
class ReadOnlyMobileProtocol:
    """Bind exactly one trusted endpoint and one local read-only capability."""
    endpoint: TrustedMobileEndpoint
    transport: ReadOnlyMobileTransport
    browser_read_policy: BrowserStatusReadPolicy | None = None
    reset_invalid_browser_cookie: Callable | None = None

    def __post_init__(self):
        if type(self.endpoint) is not TrustedMobileEndpoint or type(self.transport) is not ReadOnlyMobileTransport:
            raise TypeError("trusted endpoint and read-only owner capability are required")
        policy = self.browser_read_policy
        if policy is not None and (type(policy) is not BrowserStatusReadPolicy or policy.endpoint is not self.endpoint):
            raise TypeError("browser read policy must bind to the trusted receiving endpoint")
        if self.reset_invalid_browser_cookie is not None and not callable(self.reset_invalid_browser_cookie):
            raise TypeError("cookie clearing requires an explicit stale-session capability")

    def _clear_invalid_cookie(self, fields, fetch_fields, body):
        if (self.reset_invalid_browser_cookie is None or fields.get("origin") != self.endpoint.origin
                or fields.get(CLEAR_INVALID_HEADER) != "v1"
                or any(name.startswith("x-dot-") and name != CLEAR_INVALID_HEADER for name in fields)
                or not _same_origin_fetch(fields, fetch_fields, allowed_modes=("same-origin",))
                or fields.get("content-type") != "application/json" or fields.get("content-length") != "2"
                or body != b"{}"):
            return _DENIED
        match = _COOKIE.fullmatch(fields.get("cookie", ""))
        if (match is None or self.reset_invalid_browser_cookie(session_secret=match[1],
                                                               origin_acceptable=True) is not True):
            return _DENIED
        return _reply(200, b'{"state":"cleared"}', _EXPIRED_COOKIE)

    def _allows_read_origin(self, fields, fetch_fields):
        origin = fields.get("origin")
        if fetch_fields or BROWSER_READ_HEADER in fields:
            # A browser-shaped request is never retried as a programmatic call.
            # Real same-origin GET fetch may omit Origin, but any present value
            # must match. Host, session and object scope are checked separately.
            return (self.browser_read_policy is not None and origin in (None, self.endpoint.origin)
                    and fields.get(BROWSER_READ_HEADER) == BROWSER_READ_VALUE
                    and _same_origin_fetch(fields, fetch_fields, allowed_modes=("same-origin",)))
        return origin == self.endpoint.origin

    def reply(self, *, received_on, method, raw_target, headers, body=b""):
        if (received_on is not self.endpoint or type(method) is not str or method not in ("GET", "POST")
                or type(raw_target) is not str or not 1 <= len(raw_target) <= 96 or type(body) is not bytes):
            return _DENIED
        fields = _fields(headers)
        if fields is None or fields.get("host") != self.endpoint.authority:
            return _DENIED
        fetch_fields = _fetch_fields(fields)
        try:
            if method == "GET":
                operation = _status_operation(raw_target)
                if (operation is None or not self._allows_read_origin(fields, fetch_fields) or body
                        or fields.get("content-length") not in (None, "0") or "content-type" in fields):
                    return _DENIED
                match = _COOKIE.fullmatch(fields.get("cookie", ""))
                if match is None:
                    return _DENIED
                result = self.transport.status(raw_target, session_secret=match[1], origin_acceptable=True)
                if (type(result) is not MobileStatus or result.operation != operation
                        or type(result.body) is not bytes or not 2 <= len(result.body) <= _MAX_OUTPUT):
                    return _DENIED
                return _reply(200, result.body)
            if raw_target == CLEAR_INVALID_ROUTE:
                return self._clear_invalid_cookie(fields, fetch_fields, body)
            # Pairing is still strict exact Origin with no cookie, never the
            # browser-read rule. Ordinary fetch's cors mode is OK only when
            # browser metadata independently reports the *same origin*.
            if (fields.get("origin") != self.endpoint.origin or BROWSER_READ_HEADER in fields
                    or fetch_fields and not _same_origin_fetch(fields, fetch_fields,
                                                               allowed_modes=("same-origin", "cors"))
                    or raw_target not in {CLAIM_ROUTE, REDEEM_ROUTE} or fields.get("content-type") != "application/json"
                    or not 1 <= len(body) <= _MAX_BODY or fields.get("content-length") != str(len(body))
                    or "cookie" in fields):
                return _DENIED
            if raw_target == CLAIM_ROUTE:
                secret = _pair_secret(body, "invite")
                if secret is not None:
                    result = self.transport.claim(secret, origin_acceptable=True)
                    if (type(result) is PairClaim and type(result.claim_secret) is str
                            and _SECRET.fullmatch(result.claim_secret) and type(result.comparison_code) is str
                            and _CODE.fullmatch(result.comparison_code)):
                        payload = {"claim": result.claim_secret, "code": result.comparison_code}
                        return _reply(200, json.dumps(payload, separators=(",", ":")).encode("ascii"))
            else:
                secret = _pair_secret(body, "claim")
                if secret is not None:
                    result = self.transport.redeem(secret, origin_acceptable=True)
                    if (type(result) is ReadOnlyPairingCookie and type(result.session_secret) is str
                            and _SECRET.fullmatch(result.session_secret)):
                        # Intentionally a browser-session cookie; app-side idle
                        # and absolute expiry still apply. No device ID or CSRF.
                        cookie = f"{COOKIE_NAME}={result.session_secret}; Path=/; Secure; HttpOnly; SameSite=Strict"
                        return _reply(200, b'{"state":"paired"}', cookie)
        except Exception:  # Exceptions are never echoed or turned into logs.
            return _DENIED
        return _DENIED

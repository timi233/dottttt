"""Socket-free preflight of the proposed outbound coordinator's two TLS legs.

Only local, separately approved evidence. This doesn't resolve the authority,
connect a handset or server, change a trust store, bind a port, issue identities,
or enable any product setting. A current route, private scope, trust on each
physical phone and authenticated enrollment are distinct release gates.
"""
from dataclasses import dataclass
from hashlib import sha256
from hmac import compare_digest
import re
import ssl

from mobile_private_phone_preflight import (
    PrivatePhonePreflightError, _asset_path, _asset_snapshot, _check_key_permissions,
    _exact_peer_san, _fingerprint_stat, _MAX_HANDSHAKE_BYTES, _MAX_HANDSHAKE_STEPS,
)


_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_AUTHORITY = re.compile(r"https://(" + _LABEL + r"(?:\." + _LABEL + r")+)(?::([1-9][0-9]{0,4}))?")
_PIN = re.compile(r"[0-9a-f]{64}")
# Trust input is a cert-only PEM bundle. In particular, never silently take
# a mixed certificate/private-key file as a trust configuration.
_PEM_BEGIN = b"-----BEGIN CERTIFICATE-----"
_PEM_END = b"-----END CERTIFICATE-----"
_PEM_LINE = re.compile(rb"[a-zA-Z0-9+/=]{1,80}")


class OutboundTLSPreflightError(ValueError):
    """Only fixed error codes; never paths, key data, PEM or OpenSSL output."""


@dataclass(frozen=True, repr=False)
class TLSMaterial:
    certificate: object
    private_key: object


@dataclass(frozen=True)
class OutboundTLSPreflight:
    browser_tls: str
    desktop_tls: str
    desktop_without_certificate_rejected: bool
    # These cannot be inferred from a TLS state machine run in memory.
    network_route_verified: bool = False
    physical_browser_trust_verified: bool = False
    actual_enrollment_verified: bool = False
    ingress_enabled: bool = False


def _fail(code):
    raise OutboundTLSPreflightError(code) from None


def _host(selected, reviewed):
    if (type(selected) is not str or type(reviewed) is not str or selected != reviewed
            or len(selected) > 267):
        _fail("coordinator_authority_not_confirmed")
    check = _AUTHORITY.fullmatch(selected)
    if check is None:
        _fail("canonical_https_dns_authority_required")
    name, port = check.groups()
    tld = name.rsplit(".", 1)[1]
    if (len(name) > 253 or tld in ("localhost", "local") or not re.search("[a-z]", tld)
            or re.fullmatch(r"0x[0-9a-f]*", tld)
            or (port is not None and (port == "443" or int(port) > 65535))):
        _fail("canonical_https_dns_authority_required")
    return name


def _assets(coordinator, desktop, browser_trust, desktop_trust, enrolled_client_ca, verify_local_key):
    if type(coordinator) is not TLSMaterial or type(desktop) is not TLSMaterial:
        _fail("separate_coordinator_and_desktop_tls_material_required")
    try:
        pairs = tuple(_asset_path(value) for value in (
            coordinator.certificate, coordinator.private_key, desktop.certificate, desktop.private_key,
            browser_trust, desktop_trust, enrolled_client_ca,
        ))
        paths = [p for p, _ in pairs]
        if any(paths.count(paths[i]) != 1 for i in (1, 3)):
            _fail("separate_private_keys_required")
        for i in (1, 3):
            _check_key_permissions(*pairs[i], verify_local_key)
        return pairs
    except PrivatePhonePreflightError as error:
        # Existing helper errors are fixed codes; still suppress raw exception
        # context and do not reveal which supplied path had the problem.
        _fail("local_tls_asset_refused:" + str(error))
    except OSError:
        _fail("local_tls_asset_refused")


def _cert_only(data):
    inside, count, payload = False, 0, False
    for line in data.splitlines():
        if not inside:
            if not line.strip():
                continue
            if line != _PEM_BEGIN:
                return False
            inside, payload = True, False
        elif line == _PEM_END and payload:
            count += 1
            if count > 1024:
                return False
            inside = False
        elif _PEM_LINE.fullmatch(line):
            payload = True
        else:
            return False
    return not inside and count > 0


def _trust(ctx, path, size_hint, code):
    try:
        with path.open("rb") as handle:
            data = handle.read(size_hint + 1)
        if len(data) != size_hint or not _cert_only(data):
            _fail(code)
        ctx.load_verify_locations(cadata=data.decode("ascii"))
        roots = frozenset(ctx.get_ca_certs(binary_form=True))
        if not roots:
            _fail(code)
        return roots
    except (OSError, ValueError):
        _fail(code)


def _context(*, server_side):
    protocol = ssl.PROTOCOL_TLS_SERVER if server_side else ssl.PROTOCOL_TLS_CLIENT
    policy = ssl.SSLContext(protocol)
    # Some packaged runtimes preload roots even on a fresh SSLContext. The
    # proof would otherwise silently verify credentials against extra trust.
    if policy.get_ca_certs(binary_form=True) or policy.keylog_filename is not None:
        _fail("offline_runtime_has_implicit_tls_trust_or_key_logging")
    policy.minimum_version = ssl.TLSVersion.TLSv1_2
    if not server_side:
        policy.verify_mode = ssl.CERT_REQUIRED
        policy.check_hostname = True
        policy.hostname_checks_common_name = False
    return policy


def _load_identity(ctx, cert, key, code):
    try:
        ctx.load_cert_chain(cert, key, password=b"")
    except (OSError, ValueError):
        _fail(code)


def _negotiate(browser_or_desktop, coordinator, host):
    inp_c, out_c = ssl.MemoryBIO(), ssl.MemoryBIO()
    inp_s, out_s = ssl.MemoryBIO(), ssl.MemoryBIO()
    client = browser_or_desktop.wrap_bio(inp_c, out_c, server_hostname=host)
    server = coordinator.wrap_bio(inp_s, out_s, server_side=True)
    peers = ((client, out_c, inp_s), (server, out_s, inp_c))
    done = [False, False]
    wire_bytes = 0
    for _ in range(_MAX_HANDSHAKE_STEPS):
        for index, (peer, output, opposite) in enumerate(peers):
            if not done[index]:
                try:
                    peer.do_handshake()
                    done[index] = True
                except (ssl.SSLWantReadError, ssl.SSLWantWriteError):
                    pass
            if output.pending:
                wire_bytes += output.pending
                if wire_bytes > _MAX_HANDSHAKE_BYTES:
                    _fail("offline_handshake_budget_exceeded")
                opposite.write(output.read())
        if all(done):
            return client, server
    _fail("offline_handshake_budget_exceeded")


def _server_identity(client, host, *, pin=None, code):
    der = client.getpeercert(binary_form=True)
    if (client.version() not in ("TLSv1.2", "TLSv1.3") or not der
            or not _exact_peer_san(client.getpeercert(), host)):
        _fail(code)
    if pin is not None and not compare_digest(sha256(der).hexdigest(), pin):
        _fail("desktop_coordinator_leaf_pin_mismatch")


def preflight_outbound_tls(
    *, enabled=False, proposed_origin=None, reviewed_origin=None, coordinator=None, desktop=None,
    browser_trust=None, desktop_trust=None, enrolled_client_ca=None, coordinator_sha256=None,
    enrolled_desktop_sha256=None, verify_local_key=None,
):
    """Check both roles with supplied local plans/assets, never a real network.

    The caller supplies already approved exact authority/pins and separate
    existing assets from an isolated operator-controlled directory. This proof
    doesn't prove the planned trust roots match any device's trust store or
    that the production coordinator/adapter uses the same settings. It doesn't
    verify certificate revocation, hardware key storage, or phone enrollment.
    On Windows, verify_local_key must independently validate effective ACLs.
    """
    if enabled is not True:
        return None
    host = _host(proposed_origin, reviewed_origin)
    if not all(type(pin) is str and len(pin) == 64 and _PIN.fullmatch(pin)
               for pin in (coordinator_sha256, enrolled_desktop_sha256)):
        _fail("exact_independent_leaf_pins_required")
    if coordinator_sha256 == enrolled_desktop_sha256:
        _fail("separate_coordinator_and_desktop_leaf_pins_required")

    public_side, mutual_side = (_context(server_side=True) for _ in range(2))
    phone, unauthenticated, workstation = (_context(server_side=False) for _ in range(3))
    pairs = _assets(coordinator, desktop, browser_trust, desktop_trust, enrolled_client_ca, verify_local_key)
    cert, key, client_cert, client_key, phone_ca, desktop_ca, client_ca = [p for p, _ in pairs]
    for server_context in (public_side, mutual_side):
        _load_identity(server_context, cert, key, "coordinator_certificate_key_not_usable")
    _load_identity(workstation, client_cert, client_key, "desktop_certificate_key_not_usable")
    browser_roots, desk_roots = (
        _trust(client, path, pairs[i][1].st_size, code)
        for client, path, i, code in (
            (phone, phone_ca, 4, "browser_trust_bundle_invalid"),
            (workstation, desktop_ca, 5, "desktop_trust_bundle_invalid"),
        )
    )
    _trust(unauthenticated, desktop_ca, pairs[5][1].st_size, "desktop_trust_bundle_invalid")
    client_roots = _trust(mutual_side, client_ca, pairs[6][1].st_size, "client_issuer_bundle_invalid")
    if client_roots & (browser_roots | desk_roots):
        _fail("separate_server_and_desktop_client_trust_required")
    mutual_side.verify_mode = ssl.CERT_REQUIRED

    try:
        browser, _ = _negotiate(phone, public_side, host)
    except OSError:
        _fail("browser_server_chain_or_hostname_not_verified")
    _server_identity(browser, host, code="browser_exact_dns_san_required")
    try:
        desktop_peer, service = _negotiate(workstation, mutual_side, host)
    except OSError:
        _fail("desktop_mutual_tls_not_verified")
    _server_identity(desktop_peer, host, pin=coordinator_sha256, code="desktop_exact_dns_san_required")
    actual_desktop = service.getpeercert(binary_form=True)
    if not actual_desktop or not compare_digest(sha256(actual_desktop).hexdigest(), enrolled_desktop_sha256):
        _fail("enrolled_desktop_leaf_pin_mismatch")

    try:
        _negotiate(unauthenticated, mutual_side, host)
    except ssl.SSLError:
        # Positive handshake used identical coordinator and server trust. The
        # control only drops the client's certificate and private key.
        pass
    else:
        _fail("desktop_without_client_certificate_accepted")
    try:
        if any(_fingerprint_stat(_asset_snapshot(p)) != _fingerprint_stat(before) for p, before in pairs):
            _fail("local_tls_assets_changed")
    except (OSError, PrivatePhonePreflightError):
        _fail("local_tls_assets_changed")
    return OutboundTLSPreflight(browser.version(), desktop_peer.version(), True)

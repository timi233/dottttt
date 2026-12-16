"""Offline candidate: an independently enrolled handset mTLS identity.

The trusted native listener must own an immutable dedicated SSLContext, supply
the actual server-side TLS connection that carried this request, and enforce
its HTTPS authority separately. This is not integrated with the phone
listener. The operator supplies exact out-of-band enrollment scope, pin, CA
and a private POSIX registry. Never learn them from a first connection.
The underlying phone key/certificate (including physical-device uniqueness,
provisioning and CA trust) is NOT created or attested here.

One durable enrollment per directory; revocation is permanent in that
registry. Protect its local directory, ancestors and backups against changes
and rollback. Registry contains scope labels and public certificate hashes
but no key bytes, cookies, browser session IDs, prompt or response.
A principal is only an in-process binding identity, never a bearer grant.
Still check separate browser session and exact native grant for each action,
including final handoff. No listener, network, model or device control.
"""
from contextlib import closing, contextmanager
from dataclasses import dataclass
from hashlib import sha256
from hmac import compare_digest
import os
from pathlib import Path
import re
from secrets import token_bytes
import sqlite3
import ssl
from threading import Lock
from time import time
from weakref import WeakSet

from mobile_coordinator_device_proof import _issuer, _private, _REFUSED


_REGISTRY = "phone-enrollment.sqlite"
_ID = re.compile(r"[A-Za-z0-9_-]{1,80}")
_SHA = re.compile(r"[0-9a-f]{64}")
_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_ORIGIN = re.compile(r"https://(" + _LABEL + r"(?:\." + _LABEL + r")+)(?::([1-9][0-9]{0,4}))?")
_USED = WeakSet()
_LOCK = Lock()


@dataclass(frozen=True, slots=True, repr=False)
class EnrolledPhonePin:
    deployment: str
    desktop: str
    workspace: str
    handset: str
    origin: str
    client_sha256: str
    issuer_sha256: str


@dataclass(frozen=True, slots=True, eq=False, repr=False)
class EnrolledPhonePrincipal:
    """Stable native handle within one verifier. Not a cookie or wire token."""
    deployment: str
    desktop: str
    workspace: str
    handset: str
    origin: str



@dataclass(frozen=True, slots=True, eq=False, repr=False)
class PhoneListenerTrustProfile:
    """Trusted native composition only; not a header, challenge or browser input."""

    _pin: EnrolledPhonePin
    _context: ssl.SSLContext
    _issuer: bytes
    _desktop_issuer_sha256: str

def _scope(pin):
    return pin.deployment, pin.desktop, pin.workspace, pin.handset, pin.origin


def _canonical(origin):
    match = _ORIGIN.fullmatch(origin) if type(origin) is str and len(origin) <= 267 else None
    if match is None:
        return False
    host, port = match.groups()
    tld = host.rsplit(".", 1)[-1]
    return (len(host) <= 253 and tld not in ("localhost", "local")
            and re.search("[a-z]", tld) is not None and not re.fullmatch("0x[0-9a-f]*", tld)
            and (port is None or port != "443" and int(port) <= 65535))


def _valid(pin):
    return (type(pin) is EnrolledPhonePin
            and all(type(label) is str and _ID.fullmatch(label) for label in _scope(pin)[:4])
            and _canonical(pin.origin) and type(pin.client_sha256) is str and type(pin.issuer_sha256) is str
            and _SHA.fullmatch(pin.client_sha256) is not None and _SHA.fullmatch(pin.issuer_sha256) is not None
            and pin.client_sha256 != pin.issuer_sha256)


def _connect(directory, *, create=False):
    if os.name != "posix":
        raise ValueError("private POSIX enrollment directory required")
    root = Path(directory)
    if not root.is_absolute() or root.resolve(strict=True) != root or not _private(root, folder=True):
        raise ValueError("private POSIX enrollment directory required")
    asset = root / _REGISTRY
    for suffix in ("-journal", "-wal", "-shm"):
        try:
            if not _private(root / (_REGISTRY + suffix)) or create:
                raise ValueError("unexpected enrollment sidecar")
        except FileNotFoundError:
            pass
    if create:
        # Failed one-time preparation stays inert, not implicit re-enrollment.
        os.close(os.open(asset, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    if not _private(asset):
        raise ValueError("invalid enrollment file")
    db = sqlite3.connect(asset.as_uri() + "?mode=rw", uri=True, isolation_level=None, timeout=.5)
    try:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("BEGIN IMMEDIATE")
        return db
    except BaseException:
        db.close()
        raise


def enroll_phone_certificate(*, directory=None, expected=None, enabled=False, confirmed=False):
    """One separately authorized native enrollment; never invoked by a browser."""
    if enabled is not True or confirmed is not True or not _valid(expected):
        return False
    try:
        with closing(_connect(directory, create=True)) as db:
            db.execute("""CREATE TABLE phone_enrollment (
                one INTEGER PRIMARY KEY CHECK(one=1), deployment TEXT NOT NULL,
                desktop TEXT NOT NULL, workspace TEXT NOT NULL, handset TEXT NOT NULL, origin TEXT NOT NULL,
                leaf BLOB NOT NULL, issuer BLOB NOT NULL,
                epoch BLOB NOT NULL, revoked INTEGER NOT NULL CHECK(revoked IN (0,1)))""")
            db.execute("INSERT INTO phone_enrollment VALUES (1,?,?,?,?,?,?,?,?,0)",
                       (*_scope(expected), bytes.fromhex(expected.client_sha256),
                        bytes.fromhex(expected.issuer_sha256), token_bytes(32)))
            db.commit()
            return True
    except _REFUSED:
        return False


def _active(db, pin):
    rows = db.execute("SELECT one,deployment,desktop,workspace,handset,origin,leaf,issuer,epoch,revoked "
                      "FROM phone_enrollment LIMIT 2").fetchall()
    if len(rows) != 1:
        return None
    row, = rows
    leaf, issuer, epoch, revoked = row[6:]
    if (row[:6] == (1, *_scope(pin)) and type(leaf) is bytes and type(issuer) is bytes
            and compare_digest(leaf, bytes.fromhex(pin.client_sha256))
            and compare_digest(issuer, bytes.fromhex(pin.issuer_sha256))
            and type(epoch) is bytes and len(epoch) == 32 and revoked == 0):
        return epoch
    return None


def revoke_phone_certificate(*, directory=None, expected=None, confirmed=False):
    """Only committed True proves this durable cutoff. False requires local stop."""
    if confirmed is not True or not _valid(expected):
        return False
    try:
        with closing(_connect(directory)) as db:
            if _active(db, expected) is None:
                return False
            if db.execute("UPDATE phone_enrollment SET revoked=1 WHERE one=1 AND revoked=0").rowcount != 1:
                return False
            db.commit()
            return True
    except _REFUSED:
        return False



def _listener_issuer(context):
    # Force fresh TLS1.3 client proof: the trusted caller configures a new
    # dedicated context before accepting a connection and sends no tickets.
    if (type(context) is not ssl.SSLContext or context.minimum_version != ssl.TLSVersion.TLSv1_3
            or context.num_tickets != 0):
        return None
    return _issuer(context)

class _PhoneVerifier:
    def __init__(self, directory, expected, issuer, tls_context, epoch):
        self._directory, self._pin = directory, expected
        self._issuer, self._tls, self._epoch = issuer, tls_context, epoch
        self._handle = EnrolledPhonePrincipal(*_scope(expected))

    def _authenticate(self, connection):
        if (type(connection) not in (ssl.SSLObject, ssl.SSLSocket)
                or connection.context is not self._tls or not connection.server_side
                or connection.version() != "TLSv1.3" or connection.session_reused is not False
                or _listener_issuer(self._tls) != self._issuer):
            return False
        der, cert = connection.getpeercert(binary_form=True), connection.getpeercert()
        if (not der or len(der) > 65536 or not cert
                or not compare_digest(sha256(der).hexdigest(), self._pin.client_sha256)
                or not ssl.cert_time_to_seconds(cert["notBefore"]) <= time()
                < ssl.cert_time_to_seconds(cert["notAfter"])):
            return False
        with _LOCK:
            if connection in _USED:
                return False
            _USED.add(connection)
            return True

    @contextmanager
    def admission(self, connection, *, same_principal=None):
        """One fresh connection per request. Yield a local handle or None.

        Only a previously captured exact handle can constrain continuity.
        The handle or its labels alone never authorize. The trusted caller
        must enforce exact endpoint + browser + operation and keep its short
        synchronous take in this fence. No socket waits, SQLite reentry,
        model, other callbacks, or queued publication under this fence.
        Durable revoke cannot retract a previously completed local take.
        """
        db = handle = None
        try:
            try:
                if same_principal is None or same_principal is self._handle:
                    db = _connect(self._directory)
                    if _active(db, self._pin) == self._epoch and self._authenticate(connection):
                        handle = self._handle
            except _REFUSED + (KeyError, AttributeError, OverflowError):
                pass
            if handle is None and db is not None:
                db.close()
                db = None
            yield handle
        finally:
            if db is not None:
                db.close()



def approve_enrolled_phone_listener(*, enabled=False, confirmed=False, expected=None, tls_context=None,
                                    desktop_issuer_sha256=None):
    """Approve this exact native listener/TLS configuration before admission.

    The caller owns the dedicated server context and its endpoint. It must
    pass the actual independently reviewed desktop CA digest, not a value
    chosen by the handset. Capture only the reviewed phone CA.
    """
    if (enabled is not True or confirmed is not True or not _valid(expected)
            or type(desktop_issuer_sha256) is not str or _SHA.fullmatch(desktop_issuer_sha256) is None
            or desktop_issuer_sha256 == expected.issuer_sha256):
        return None
    try:
        if ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).cert_store_stats()["x509"]:
            return None
        issuer = _listener_issuer(tls_context)
        if issuer and compare_digest(sha256(issuer).hexdigest(), expected.issuer_sha256):
            return PhoneListenerTrustProfile(expected, tls_context, issuer, desktop_issuer_sha256)
    except _REFUSED:
        pass
    return None


def open_enrolled_phone_verifier(*, enabled=False, directory=None, listener=None):
    """Open only an already initialized enrollment matching the reviewed listener."""
    if enabled is not True or type(listener) is not PhoneListenerTrustProfile:
        return None
    check = approve_enrolled_phone_listener(
        enabled=True, confirmed=True, expected=listener._pin, tls_context=listener._context,
        desktop_issuer_sha256=listener._desktop_issuer_sha256)
    if check is None or check._issuer != listener._issuer:
        return None
    try:
        with closing(_connect(directory)) as db:
            epoch = _active(db, listener._pin)
            if epoch is not None:
                return _PhoneVerifier(Path(directory), listener._pin, listener._issuer, listener._context, epoch)
    except _REFUSED:
        pass
    return None

"""Offline candidate: a coordinator's independently enrolled desktop mTLS leg.

The operator supplies a dedicated, private local POSIX directory and the
expected leaf digest out of band. Never learn a pin from the first connection.
One bootstrap, no overwrite/rotation or automatic restart of a revoked pin.
The one-row registry contains no private keys, sessions, phone or chat data.
Protect the directory (including backups) from changes/rollback independently.

A trusted adapter owns a dedicated, immutable server SSLContext and presents
the actual TLS connection that delivered each request. One fresh handshake
per request, not a bearer proof. This checks client identity only, NOT request
framing, liveness, phone enrollment, routing, SEND or original-reply rights.
No listener, certificate issuance, automatic startup or network traffic here.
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
import stat
from threading import Lock
from time import time
from weakref import WeakSet


_ID = re.compile(r"[A-Za-z0-9_-]{1,80}")
_SHA = re.compile(r"[0-9a-f]{64}")
_REGISTRY = "desktop-enrollment.sqlite"
_REFUSED = (OSError, ValueError, TypeError, RuntimeError, sqlite3.Error)
# One TLS connection cannot be replayed by opening a second verifier.
_USED = WeakSet()
_USE_LOCK = Lock()


@dataclass(frozen=True, slots=True, repr=False)
class DesktopCertificatePin:
    deployment: str
    desktop: str
    workspace: str
    client_sha256: str  # SHA-256 of the DER client leaf, not the server or CA.


def _valid(pin):
    return (type(pin) is DesktopCertificatePin
            and all(type(x) is str and _ID.fullmatch(x) for x in
                    (pin.deployment, pin.desktop, pin.workspace))
            and type(pin.client_sha256) is str and _SHA.fullmatch(pin.client_sha256) is not None)


def _private(path, *, folder=False):
    info = path.lstat()
    kind = stat.S_ISDIR(info.st_mode) if folder else stat.S_ISREG(info.st_mode) and info.st_nlink == 1
    return kind and info.st_uid == os.geteuid() and not info.st_mode & 0o077


def _connect(directory, *, create=False):
    if os.name != "posix":
        raise ValueError("private POSIX coordinator required")
    folder = Path(directory)
    if (not folder.is_absolute() or folder != folder.resolve(strict=True)
            or not _private(folder, folder=True)):
        raise ValueError("private local enrollment directory required")
    path = folder / _REGISTRY
    for suffix in ("-journal", "-wal", "-shm"):
        try:
            if not _private(folder / (_REGISTRY + suffix)) or create:
                raise ValueError("untrusted enrollment sidecar")
        except FileNotFoundError:
            pass
    if create:
        # A failed bootstrap leaves an unusable file, never an invitation to
        # silently enroll the next peer.
        os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    if not _private(path):
        raise ValueError("private enrollment file required")
    db = sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, isolation_level=None, timeout=1)
    try:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("BEGIN IMMEDIATE")
        return db
    except BaseException:
        db.close()
        raise


def _active(db, pin):
    rows = db.execute("SELECT one, deployment, desktop, workspace, digest, enrollment, revoked "
                      "FROM enrolled LIMIT 2").fetchall()
    if len(rows) != 1:
        return None
    one, deployment, desktop, workspace, digest, key, revoked = rows[0]
    if (one == 1 and (deployment, desktop, workspace) == (pin.deployment, pin.desktop, pin.workspace)
            and type(digest) is bytes and compare_digest(digest, bytes.fromhex(pin.client_sha256))
            and type(key) is bytes and len(key) == 32 and revoked == 0):
        return key
    return None


def enroll_desktop_certificate(*, directory=None, expected=None, enabled=False, confirmed=False):
    """Single operator-local bootstrap only. No runtime auto-enrollment."""
    if enabled is not True or confirmed is not True or not _valid(expected):
        return False
    try:
        with closing(_connect(directory, create=True)) as db:
            db.execute("""CREATE TABLE enrolled (
                one INTEGER PRIMARY KEY CHECK(one=1), deployment TEXT NOT NULL,
                desktop TEXT NOT NULL, workspace TEXT NOT NULL, digest BLOB NOT NULL,
                enrollment BLOB NOT NULL, revoked INTEGER NOT NULL CHECK(revoked IN (0,1)))""")
            db.execute("INSERT INTO enrolled VALUES (1,?,?,?,?,?,0)",
                       (expected.deployment, expected.desktop, expected.workspace,
                        bytes.fromhex(expected.client_sha256), token_bytes(32)))
            db.commit()
            return True
    except _REFUSED:
        return False


def revoke_desktop_certificate(*, directory=None, expected=None, confirmed=False):
    """True only after previous takes drain and a durable revocation commits.

    False (including lock timeout) does not prove revocation. Disable the
    adapter separately on failure. Cannot undo an already completed take.
    """
    if confirmed is not True or not _valid(expected):
        return False
    try:
        with closing(_connect(directory)) as db:
            if _active(db, expected) is None:
                return False
            if db.execute("UPDATE enrolled SET revoked=1 WHERE one=1 AND revoked=0").rowcount != 1:
                return False
            db.commit()
            return True
    except _REFUSED:
        return False


def _issuer(ctx, *, _expected_sni=None):
    # Caller must use a dedicated client CA, no extra ambient trust.
    if (type(ctx) is not ssl.SSLContext or ctx.protocol != ssl.PROTOCOL_TLS_SERVER
            or ctx.verify_mode != ssl.CERT_REQUIRED or ctx.keylog_filename is not None
            or ctx.post_handshake_auth or ctx.sni_callback is not _expected_sni
            or ctx.cert_store_stats()["x509"] != 1):
        return None
    roots = ctx.get_ca_certs(binary_form=True)
    return roots[0] if len(roots) == 1 else None


class _DesktopVerifier:
    def __init__(self, directory, expected, key, tls_context, issuer):
        self._directory, self._pin, self._key = directory, expected, key
        self._tls, self._issuer = tls_context, issuer
        self.handle = object()  # Only to bind a trusted in-process mailbox.

    def _accept(self, connection, deployment, desktop, workspace):
        if (type(connection) not in (ssl.SSLObject, ssl.SSLSocket)
                or not all(type(x) is str for x in (deployment, desktop, workspace))
                or (deployment, desktop, workspace) !=
                (self._pin.deployment, self._pin.desktop, self._pin.workspace)
                or connection.context is not self._tls or not connection.server_side
                or connection.version() != "TLSv1.3" or connection.session_reused is not False
                or _issuer(self._tls) != self._issuer):
            return False
        der, cert = connection.getpeercert(binary_form=True), connection.getpeercert()
        if (not der or len(der) > 65536 or not cert
                or not compare_digest(sha256(der).hexdigest(), self._pin.client_sha256)
                or not ssl.cert_time_to_seconds(cert["notBefore"]) <= time()
                < ssl.cert_time_to_seconds(cert["notAfter"])):
            return False
        with _USE_LOCK:
            if connection in _USED:
                return False
            _USED.add(connection)
            return True

    @contextmanager
    def _fence(self, check):
        db = None
        allowed = False
        try:
            try:
                db = _connect(self._directory)
                allowed = _active(db, self._pin) == self._key and check()
            except _REFUSED + (KeyError, AttributeError, OverflowError):
                pass
            if not allowed and db is not None:
                db.close()
                db = None
            yield allowed
        finally:
            if db is not None:
                db.close()  # Release the short read-only admission transaction.

    @contextmanager
    def admission(self, connection, *, deployment, desktop, workspace):
        """Yield handle or None. No network, waiting, reentry or model under this fence.

        Check the separate phone and operation grants inside the same local
        take. Never store this result for a later request or a queued send.
        """
        with self._fence(lambda: self._accept(connection, deployment, desktop, workspace)) as active:
            yield self.handle if active else None

    @contextmanager
    def activity(self):
        """Fence a synchronous local release against a committed enrollment revoke.

        This revalidates this verifier's exact active enrollment epoch and client
        CA policy only. It does NOT authenticate a poll, phone or live desktop;
        independently verify the phone, original route and rights under this
        same short transaction. No network, waiting, nested fence or model here.
        A committed revoke denies new local releases, not data already taken.
        """
        with self._fence(lambda: _issuer(self._tls) == self._issuer) as active:
            yield active


def open_desktop_verifier(*, enabled=False, directory=None, expected=None, tls_context=None):
    """Open an existing enrollment only. Never create a missing registry."""
    if enabled is not True or not _valid(expected):
        return None
    try:
        if ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).cert_store_stats()["x509"]:
            return None  # Ambient runtime trust cannot serve as a local CA.
        issuer = _issuer(tls_context)
        if issuer:
            with closing(_connect(directory)) as db:
                key = _active(db, expected)
                if key is not None:
                    return _DesktopVerifier(Path(directory), expected, key, tls_context, issuer)
    except _REFUSED:
        pass
    return None

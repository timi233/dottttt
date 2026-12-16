"""Default-off durable check for an already-paired enrolled-phone pilot.

The native caller supplies the *existing* opened handset/desktop verifiers and
its private session store, with SessionSecrets from its trusted exact pairing
handoff. No caller-supplied DB paths, HTTP, issuer selection, grant issuance,
session refresh, packet release or work dispatch. This module never replaces
the independent TLS/CSRF/native grant checks. A retained principal isn't proof.

Local owner must protect the canonical registry and pairing sources against
same-UID races and backup rollback. Hold private file/directory descriptors to
pin ordinary existing identities, and check the named files before and after
opening/attaching. stdlib SQLite does not expose its actual opened descriptors:
this does NOT attest against hostile same-owner swap-away-and-back. Use only
existing local owner-private directories and never migrate/replace them while
an enrolled service runs.
"""
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from hashlib import sha256
from hmac import compare_digest
import os
from pathlib import Path
import re
import sqlite3
import stat
from threading import Event, Lock, get_ident

from mobile_coordinator_device_proof import _DesktopVerifier, _issuer, _private, _REGISTRY as _DESKTOP_DB
from mobile_enrolled_phone_identity import (PhoneListenerTrustProfile, _PhoneVerifier, _listener_issuer,
                                            _REGISTRY as _PHONE_DB)
from mobile_sessions import MobileSessionStore, SessionSecrets, _digest


_DEVICE = re.compile(r"[a-f0-9]{32}")
_SIDECARS = ("-journal", "-wal", "-shm")
_SCHEMAS = ("main", "handset", "paired")
_REFUSED = (OSError, ValueError, TypeError, RuntimeError, AttributeError, sqlite3.Error)


def _identity(info):
    return info.st_dev, info.st_ino


def _private_stat(info, *, directory=False):
    return (info.st_uid == os.geteuid() and not info.st_mode & 0o077
            and (stat.S_ISDIR(info.st_mode) if directory else
                 stat.S_ISREG(info.st_mode) and info.st_nlink == 1))


@dataclass(frozen=True, slots=True, repr=False)
class _PinnedSource:
    path: Path
    file_fd: int
    directory_fd: int
    file_id: tuple
    directory_id: tuple

    def current(self):
        try:
            if self.path.resolve(strict=True) != self.path:
                return False
            directory = self.path.parent.lstat()
            file = self.path.lstat()
            if (not _private_stat(directory, directory=True) or not _private_stat(file)
                    or _identity(directory) != self.directory_id or _identity(file) != self.file_id
                    or _identity(os.fstat(self.file_fd)) != self.file_id
                    or _identity(os.fstat(self.directory_fd)) != self.directory_id):
                return False
            for suffix in _SIDECARS:
                path = self.path.with_name(self.path.name + suffix)
                try:
                    if not _private(path):
                        return False
                except FileNotFoundError:
                    pass
            return True
        except (OSError, RuntimeError, ValueError):
            return False

    @property
    def uri(self):
        return self.path.as_uri() + "?mode=rw"


def _pin(path, stack):
    if type(path) is not type(Path()) or not path.is_absolute() or path.resolve(strict=True) != path:
        raise ValueError("canonical native registry required")
    directory_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    stack.callback(os.close, directory_fd)
    # Verify owner/mode before opening the SQLite asset at all. Open relative
    # to the pinned directory; O_NONBLOCK avoids waits on a replaced FIFO.
    dirinfo = os.fstat(directory_fd)
    fileinfo = os.stat(path.name, dir_fd=directory_fd, follow_symlinks=False)
    if not _private_stat(dirinfo, directory=True) or not _private_stat(fileinfo):
        raise ValueError("private native registry required")
    file_fd = os.open(path.name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=directory_fd)
    stack.callback(os.close, file_fd)
    if (os.get_inheritable(file_fd) or os.get_inheritable(directory_fd)
            or not _private_stat(os.fstat(file_fd)) or _identity(os.fstat(file_fd)) != _identity(fileinfo)):
        raise ValueError("native registry changed at pin")
    source = _PinnedSource(path, file_fd, directory_fd, _identity(fileinfo), _identity(dirinfo))
    if not source.current():
        raise ValueError("native registry changed at pin")
    return source


def _same_bytes(stored, expected, n):
    return (type(stored) is bytes and type(expected) is bytes and len(stored) == len(expected) == n
            and compare_digest(stored, expected))


class _JoinedEnrollment:
    def __init__(self, *, phone, desktop, sessions, paired, session_digest, sources, handles):
        self._phone, self._desktop, self._sessions = phone, desktop, sessions
        self._phone_pin, self._phone_epoch, self._principal = phone._pin, phone._epoch, phone._handle
        self._desktop_pin, self._desktop_epoch = desktop._pin, desktop._key
        self._phone_ca, self._desktop_ca = phone._issuer, desktop._issuer
        self._device, self._absolute, self._session_digest = paired.device_id, paired.absolute_expires_at, session_digest
        self._sources, self._handles = sources, handles
        self._stop, self._lock = Event(), Lock()
        self._pid, self._holder, self._last_clock = os.getpid(), None, 0

    def _same_sources(self):
        desktop, phone, paired = self._sources
        return (not self._stop.is_set() and self._phone._pin is self._phone_pin
                and self._phone._handle is self._principal and self._desktop._pin is self._desktop_pin
                and self._phone._directory / _PHONE_DB == phone.path
                and self._desktop._directory / _DESKTOP_DB == desktop.path
                and self._sessions._path == paired.path and self._sessions._scope == self._phone_pin.workspace
                and _same_bytes(self._phone._epoch, self._phone_epoch, 32)
                and _same_bytes(self._desktop._key, self._desktop_epoch, 32)
                and _listener_issuer(self._phone._tls) == self._phone_ca
                and _issuer(self._desktop._tls) == self._desktop_ca
                and all(source.current() for source in self._sources))

    def _active(self, db):
        desktop, phone = self._desktop_pin, self._phone_pin
        desk_rows = db.execute("SELECT one,deployment,desktop,workspace,digest,enrollment,revoked "
                               "FROM main.enrolled LIMIT 2").fetchall()
        if len(desk_rows) != 1:
            return False
        d, = desk_rows
        if (d[:4] != (1, desktop.deployment, desktop.desktop, desktop.workspace) or d[6] != 0
                or not _same_bytes(d[4], bytes.fromhex(desktop.client_sha256), 32)
                or not _same_bytes(d[5], self._desktop_epoch, 32)):
            return False
        phone_rows = db.execute("SELECT one,deployment,desktop,workspace,handset,origin,leaf,issuer,epoch,revoked "
                                "FROM handset.phone_enrollment LIMIT 2").fetchall()
        if len(phone_rows) != 1:
            return False
        p, = phone_rows
        if (p[:6] != (1, phone.deployment, phone.desktop, phone.workspace, phone.handset, phone.origin)
                or p[9] != 0 or not _same_bytes(p[6], bytes.fromhex(phone.client_sha256), 32)
                or not _same_bytes(p[7], bytes.fromhex(phone.issuer_sha256), 32)
                or not _same_bytes(p[8], self._phone_epoch, 32)):
            return False
        now = self._sessions._read_clock()
        if now < self._last_clock:
            return False
        self._last_clock = now  # Read-only local floor; normal paired auth maintains durable floor.
        rows = db.execute("""SELECT d.session_digest, d.absolute_expires_at, d.idle_expires_at,
                              m.workspace, m.last_time
                              FROM paired.mobile_device d CROSS JOIN paired.mobile_meta m
                              WHERE d.device_id=? AND m.one=1 LIMIT 2""", (self._device,)).fetchall()
        if len(rows) != 1:
            return False
        digest, absolute, idle, workspace, floor = rows[0]
        return (_same_bytes(digest, self._session_digest, 32) and type(absolute) is int
                and type(idle) is int and type(floor) is int and absolute == self._absolute
                and workspace == self._phone_pin.workspace and floor <= now < min(absolute, idle))

    def _transaction(self):
        if not self._same_sources():
            return None
        db = sqlite3.connect(self._sources[0].uri, uri=True, timeout=0, isolation_level=None)
        try:
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("ATTACH DATABASE ? AS handset", (self._sources[1].uri,))
            db.execute("ATTACH DATABASE ? AS paired", (self._sources[2].uri,))
            actual = {schema: file for _, schema, file in db.execute("PRAGMA database_list")}
            if actual != dict(zip(_SCHEMAS, (str(s.path) for s in self._sources))):
                db.close()
                return None
            db.execute("BEGIN IMMEDIATE")  # One compound writer reservation; never nested guards.
            db.execute("PRAGMA query_only=ON")
            if (db.execute("PRAGMA query_only").fetchone() != (1,)
                    or not self._same_sources() or not self._active(db) or not self._same_sources()):
                db.close()
                return None
            return db
        except BaseException:
            db.close()
            raise

    @contextmanager
    def activity(self):
        """Durable-current only; client keeps callback short and local.

        True means the originally paired row and both independent enrollment
        epochs are live within this one transaction. This is not authenticated
        request, browser, desktop operations or model authority. Do not do
        network I/O, waiting, database reentry, callbacks or queued egress here.
        """
        if os.getpid() != self._pid or self._stop.is_set() or not self._lock.acquire(False):
            yield False
            return
        self._holder = get_ident()
        db = None
        try:
            try:
                db = self._transaction()
            except _REFUSED:
                pass
            if db is not None and self._stop.is_set():
                db.close()
                db = None
            yield db is not None
        finally:
            try:
                if db is not None:
                    db.close()
            finally:
                self._holder = None
                try:
                    if self._stop.is_set():
                        self._handles.close()
                finally:
                    self._lock.release()

    def _current_witness(self, witness):
        try:
            from mobile_enrolled_phone_request import PhoneRequestAction, PhoneRequestEpoch
            return (type(witness) is PhoneRequestEpoch and witness.principal is self._principal
                    and witness.pin is self._phone_pin and witness.directory == self._phone._directory
                    and _same_bytes(witness.epoch, self._phone_epoch, 32) and witness.live_for(self._phone) is True
                    and witness._proof.action in (PhoneRequestAction.BOOTSTRAP, PhoneRequestAction.SEND,
                                                   PhoneRequestAction.REPLY, PhoneRequestAction.ACK))
        except (ImportError, AttributeError, RuntimeError, ValueError):
            return False

    @contextmanager
    def guard(self, witness, *, session_secret=None):
        """Supply to a real request gate via a trusted same-cookie closure."""
        proof = _digest("session", session_secret)
        if not _same_bytes(proof, self._session_digest, 32) or not self._current_witness(witness):
            yield False
            return
        with self.activity() as live:
            if live is True and self._current_witness(witness):
                yield True
                return
        yield False  # Do not retain the Tx while returning a refusal.

    def close(self):
        if os.getpid() != self._pid:
            return
        self._stop.set()
        if self._holder == get_ident():
            return  # Current take closes inherited handles on exit.
        with self._lock:
            self._handles.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def open_enrolled_phone_joined(*, enabled=False, confirmed=False, phone_verifier=None,
                               phone_listener=None, desktop_verifier=None, sessions=None, paired=None):
    """Pin an exact existing, already native-bound pairing; no migration or create.

    paired must originate from the trusted enrolled pairing path, not request
    JSON. That pairing path is not included or enabled by this module.
    """
    if enabled is not True or confirmed is not True:
        return None
    if (os.name != "posix" or type(phone_verifier) is not _PhoneVerifier
            or type(phone_listener) is not PhoneListenerTrustProfile
            or type(desktop_verifier) is not _DesktopVerifier or type(sessions) is not MobileSessionStore
            or type(paired) is not SessionSecrets or type(paired.device_id) is not str
            or not _DEVICE.fullmatch(paired.device_id) or type(paired.absolute_expires_at) is not int
            or not 0 < paired.absolute_expires_at <= 2**62):
        return None
    try:
        p, d = phone_verifier._pin, desktop_verifier._pin
        secret = _digest("session", paired.session_secret)
        if (secret is None or (p.deployment, p.desktop, p.workspace) != (d.deployment, d.desktop, d.workspace)
                or p.workspace != sessions._scope or phone_listener._pin is not p
                or phone_listener._context is not phone_verifier._tls
                or phone_listener._issuer != phone_verifier._issuer
                or phone_listener._desktop_issuer_sha256 != sha256(desktop_verifier._issuer).hexdigest()
                or phone_listener._desktop_issuer_sha256 == p.issuer_sha256):
            return None
        with ExitStack() as stack:
            sources = tuple(_pin(path, stack) for path in (desktop_verifier._directory / _DESKTOP_DB,
                                                           phone_verifier._directory / _PHONE_DB, sessions._path))
            if len({s.file_id for s in sources}) != len(sources):
                return None
            value = _JoinedEnrollment(phone=phone_verifier, desktop=desktop_verifier, sessions=sessions,
                                      paired=paired, session_digest=secret, sources=sources, handles=stack)
            with value.activity() as live:
                if live is not True:
                    return None
            value._handles = stack.pop_all()
            return value
    except _REFUSED:
        return None

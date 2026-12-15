"""Trusted owner composition for an explicitly enabled local workspace.

No listener, HTTP handler, UI wiring, configured inference, or public API.
A separately provisioned private transport supplies readiness and receives
only claim, redeem and projected status. It must verify TLS, origin, rate and
credential delivery itself, and notify this handle of a transport loss even
if no request arrives. Use one native owner/UI thread for native controls and
for normal start/stop; transport callbacks may run off-thread.
"""
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
import os
from pathlib import Path
import stat
from threading import RLock
from weakref import WeakKeyDictionary, ref

from mobile_backend_local import bind_local_status_backend
from mobile_gateway_core import dispatch_mobile_status
from mobile_grants import MobileGrantStore
from mobile_pairing_owner import OwnerMobilePairing
from mobile_sessions import MobileSessionStore


_guard = RLock()
_active = WeakKeyDictionary()
_DB_NAME = "sessions.sqlite"


def _plain(path, predicate):
    info = path.lstat()
    if (not predicate(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)):
        raise ValueError("unsafe mobile state entry")
    return info


def _private_path(app_db, verify_private_directory):
    app_db = Path(app_db).resolve(strict=True)
    # Parent is an already-configured local workspace, not a path from a
    # request. Derive an independent directory per canonical workspace file;
    # never open the Workbench database as the mobile credential store.
    identity = sha256(os.fsencode(os.path.normcase(str(app_db)))).hexdigest()
    directory = app_db.parent / (".dot-mobile-" + identity[:24])
    directory.mkdir(mode=0o700, exist_ok=True)
    info = _plain(directory, stat.S_ISDIR)
    if os.name == "nt":
        # Mode bits do not prove a Windows DACL is private. Until a trusted
        # bootstrap supplies a platform-specific local DACL verification,
        # refuse to create/open the mobile database on Windows.
        if verify_private_directory is None or verify_private_directory(directory) is not True:
            raise ValueError("private mobile directory ACL not verified")
    elif info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o077:
        raise ValueError("mobile directory must be private to the owner")
    path = directory / _DB_NAME
    for suffix in ("", "-journal", "-wal", "-shm"):
        candidate = path.with_name(path.name + suffix)
        try:
            entry = _plain(candidate, stat.S_ISREG)
        except FileNotFoundError:
            continue
        if entry.st_nlink != 1 or (os.name != "nt"
                and (entry.st_uid != os.geteuid() or stat.S_IMODE(entry.st_mode) & 0o077)):
            raise ValueError("unsafe mobile database entry")
    return path, identity


@dataclass(frozen=True, repr=False)
class ReadOnlyPairingCookie:
    """Private cookie material, without a write-CSRF secret or device ID."""
    session_secret: str
    absolute_expires_at: int


@dataclass(frozen=True, repr=False)
class ReadOnlyMobileTransport:
    """Capability bundle for trusted in-process dispatch, not a wire protocol."""
    claim: Callable
    redeem: Callable
    status: Callable


class _Workspace:
    def __init__(self, workbench, sessions, grants, backend, readiness):
        self._lock = RLock()
        self._workbench = ref(workbench)
        self._sessions = sessions
        self._grants = grants
        self._backend = backend
        self._readiness = readiness
        self._closed = False
        self._revoked = False
        self.pairing = OwnerMobilePairing(sessions, private_transport_ready=self._ready,
                                          _owner_scope=self._pairing_scope)
        self.transport = ReadOnlyMobileTransport(self._claim, self._redeem, self._status)

    def _stop_locked(self):
        self._closed = True
        if not self._revoked:
            try:
                self._sessions.revoke_all()
            except Exception:
                # Permanent fail-closed ingress, but keep the owner binding
                # reserved until cleanup succeeds on an explicit retry.
                return False
            self._revoked = True
        return True

    @contextmanager
    def _pairing_scope(self):
        # Native pairing actions use the same lifecycle fence as transport
        # requests. A stale view cannot read or revoke a new owner's state in
        # the same on-disk credential database after this workspace retires.
        with self._lock:
            yield not self._closed

    def _ready(self):
        with self._lock:
            if self._closed:
                return False
            try:
                live = self._readiness() is True
            except Exception:
                live = False
            if not live:
                self._stop_locked()
            return live and not self._closed

    def _read_only(self, run, *, origin_acceptable):
        if origin_acceptable is not True:
            return None
        with self._lock:
            if not self._ready():
                return None
            try:
                result = run()
            except Exception:
                return None
            # A transport that stopped during an operation does not get an
            # old secret or status from this handle. The lock serializes
            # checked ingress with explicit owner stop/revocation.
            return result if self._ready() else None

    def _claim(self, invite, *, origin_acceptable=False):
        return self._read_only(lambda: self._sessions.claim_invite(invite),
                               origin_acceptable=origin_acceptable)

    def _redeem(self, claim, *, origin_acceptable=False):
        def exchange():
            value = self._sessions.redeem_claim(claim)
            if value is not None:
                return ReadOnlyPairingCookie(value.session_secret, value.absolute_expires_at)
        return self._read_only(exchange, origin_acceptable=origin_acceptable)

    def _status(self, raw_target, *, session_secret=None, origin_acceptable=False):
        return self._read_only(
            lambda: dispatch_mobile_status(self._sessions, self._grants.resolve,
                                           self._backend, "GET", raw_target,
                                           session_secret=session_secret, origin_acceptable=True),
            origin_acceptable=origin_acceptable)

    def reset_invalid_browser_cookie(self, *, session_secret, origin_acceptable=False):
        # No projected status/credentials or owner grant. A database error,
        # unavailable lease, or lost transport can never approve clearing.
        return self._read_only(lambda: self._sessions.consume_invalid_browser_cookie_reset(session_secret),
                               origin_acceptable=origin_acceptable) is True

    def replace_status_scope(self, device_id, *, thread_ids=frozenset(),
                             task_ids=frozenset(), proposal_ids=frozenset(), confirmed=False):
        """Native owner only; exact objects, no source/chat/approval/write grants."""
        if confirmed is not True:
            return False
        with self._lock:
            if not self._ready():
                return False
            return (self._grants.replace(device_id, thread_ids=thread_ids, task_ids=task_ids,
                                         proposal_ids=proposal_ids) and self._ready())

    def stop(self):
        """Latch closed and revoke. Also call on transport loss without traffic."""
        with self._lock:
            done = self._stop_locked()
        if done:
            with _guard:
                key = self._workbench()
                if key is not None and _active.get(key) is self:
                    del _active[key]
        return done


def open_mobile_owner_workspace(*, enabled=False, assistant=None, workbench=None,
                                private_transport_ready=None, verify_private_directory=None):
    """Return an owner-only handle, or None without side effects when disabled.

    Only trusted native app startup may call this. Readiness is the separately
    provisioned transport's current readiness, not a browser parameter or
    preference. On Windows a trusted verifier must check the derived local
    directory's effective ACL; this helper does not change Windows permissions.
    Stop this handle before closing the local owners. Explicit restart always
    requires new pairing, even if the previous process did not shut down cleanly.
    """
    if enabled is not True:
        return None
    if not callable(private_transport_ready):
        raise ValueError("trusted private transport readiness required")
    if os.name == "nt" and not callable(verify_private_directory):
        raise ValueError("a trusted Windows local ACL verifier is required")
    try:
        ready = private_transport_ready() is True
    except Exception:
        ready = False
    if not ready:
        raise ValueError("private transport not ready")

    # Prove the owners agree before opening any persistence. This temporary
    # scope object contains no credentials or state. The final scope is bound
    # to the canonical already-open workspace below.
    bind_local_status_backend(workspace_scope="validate_local_owner_binding",
                              assistant=assistant, workbench=workbench)
    with _guard:
        if workbench in _active:
            raise ValueError("mobile workspace is already active")
        path, scope = _private_path(workbench.db_path, verify_private_directory)
        backend = bind_local_status_backend(workspace_scope=scope, assistant=assistant, workbench=workbench)
        sessions = MobileSessionStore(path, scope)
        grants = MobileGrantStore(sessions)
        sessions.revoke_all()
        handle = _Workspace(workbench, sessions, grants, backend, private_transport_ready)
        if not handle._ready():
            raise ValueError("private transport stopped during binding")
        _active[workbench] = handle
        return handle

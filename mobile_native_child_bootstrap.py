"""Linux sealed metadata for a separately approved, fixed native child.

Values must match an independently protected native expectation in BOTH
processes, not an expected record reconstructed from this descriptor, argv,
environment, a relay or a phone. This is neither startup nor authentication
of application code, TLS enrollment, the workspace on disk or an operation.

Only the trusted supervisor creates the three anonymous roles for one
directly spawned child. No claim against arbitrary code in that supervisor or
the same UID (which could duplicate/reopen descriptors). On success the child
consumes BOOT, retaining GEN/OP for immediate existing lane adoption. Later
application launch must validate its actual workspace and enrolled assets.
No sockets are created, no processes are spawned, and there is no listener.
"""
from dataclasses import dataclass
import errno
from hmac import compare_digest
import json
import os
import re
import select
import socket
import stat
from struct import Struct
import sys
from threading import Lock
from time import monotonic

try:
    import fcntl
except ImportError:  # An ordinary non-Linux install remains inert.
    fcntl = None


_ROLE = "dot-native-child-bootstrap-v1"
_NAME = f"/memfd:{_ROLE} (deleted)"
_MAGIC = b"DOT-NATIVE-CHILD-BOOTSTRAP/1\0"
_ID = re.compile(r"[A-Za-z0-9_-]{1,80}")
_ID32 = re.compile(r"[0-9a-f]{32}")
_SHA = re.compile(r"[0-9a-f]{64}")
_HOST = re.compile(r"https://([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+):([1-9][0-9]{0,4})")
_CREDENTIALS = Struct("iII")
_LIMIT, _SECONDS = 1536, 120
_TAKE = Lock()
_TAKEN = False


@dataclass(frozen=True, eq=False, repr=False, slots=True)
class NativeChildBootstrap:
    deployment: str
    desktop: str
    device: str
    session: str
    workspace: str
    thread_id: str
    coordinator: str
    server_sha256: str
    desktop_sha256: str
    expires: float


def _supported():
    return (sys.platform.startswith("linux") and fcntl is not None
            and all(hasattr(os, name) for name in ("memfd_create", "pidfd_open", "MFD_ALLOW_SEALING", "MFD_CLOEXEC"))
            and all(hasattr(fcntl, name) for name in ("F_ADD_SEALS", "F_GET_SEALS", "F_SEAL_SEAL",
                                                   "F_SEAL_WRITE", "F_SEAL_GROW", "F_SEAL_SHRINK"))
            and hasattr(socket, "SO_PEERCRED") and hasattr(socket, "SOCK_SEQPACKET"))


def _valid(expected):
    if (type(expected) is not NativeChildBootstrap or type(expected.coordinator) is not str
            or len(expected.coordinator) > 267 or type(expected.expires) is not float
            or not all(type(value) is str and _ID.fullmatch(value)
                       for value in (expected.deployment, expected.desktop, expected.device,
                                     expected.session, expected.workspace))
            or type(expected.thread_id) is not str or _ID32.fullmatch(expected.thread_id) is None
            or not all(type(value) is str and _SHA.fullmatch(value) for value in
                       (expected.server_sha256, expected.desktop_sha256))
            or expected.server_sha256 == expected.desktop_sha256):
        return False
    bound = _HOST.fullmatch(expected.coordinator)
    now = monotonic()
    return (bound is not None and len(bound[1]) <= 253 and int(bound[2]) <= 65535
            and re.search(r"[a-z]", bound[1].rsplit(".", 1)[-1]) is not None
            and now < expected.expires <= now + _SECONDS)


def _descriptor(fd):
    return type(fd) is int and 3 <= fd < 2**31


def _owner(pid):
    return pid, os.geteuid(), os.getegid()


def _role_snapshot(fd, credentials, *, inherited):
    status = os.fstat(fd)
    if (not stat.S_ISSOCK(status.st_mode) or status.st_uid != credentials[1]
            or os.get_inheritable(fd) is not inherited):
        raise ValueError("unexpected native control descriptor")
    # Inspect only a CLOEXEC duplicate: the existing lane owns the original.
    probe_fd = os.dup(fd)
    try:
        probe = socket.socket(fileno=probe_fd)
    except BaseException:
        os.close(probe_fd)
        raise
    with probe:
        if (probe.family != socket.AF_UNIX or probe.type != socket.SOCK_SEQPACKET
                or probe.getsockname() != "" or probe.getpeername() != ""
                or _CREDENTIALS.unpack(probe.getsockopt(
                    socket.SOL_SOCKET, socket.SO_PEERCRED, _CREDENTIALS.size)) != credentials):
            raise ValueError("native control peer refused")
    return status.st_dev, status.st_ino


def _payload(expected, credentials, generation, operation):
    # Both sides render from approved inputs; untrusted descriptor bytes are
    # never parsed or used to populate this type. Positional roles are exact.
    labels = (expected.deployment, expected.desktop, expected.device, expected.session,
              expected.workspace, expected.thread_id, expected.coordinator,
              expected.server_sha256, expected.desktop_sha256, expected.expires.hex())
    return _MAGIC + json.dumps((credentials, generation, operation, labels), ensure_ascii=True,
                               separators=(",", ":")).encode("ascii")


def _seals():
    return fcntl.F_SEAL_SEAL | fcntl.F_SEAL_WRITE | fcntl.F_SEAL_GROW | fcntl.F_SEAL_SHRINK


def seal_native_child_bootstrap(*, enabled=False, confirmed=False, expected=None,
                                generation_fd=None, operation_fd=None):
    """Trusted parent only. Return one owned, non-inheritable sealed memfd."""
    if (enabled is not True or confirmed is not True or not _supported() or not _valid(expected)
            or not _descriptor(generation_fd) or not _descriptor(operation_fd)
            or generation_fd == operation_fd):
        return None
    boot = None
    try:
        credentials = _owner(os.getpid())
        generation = _role_snapshot(generation_fd, credentials, inherited=False)
        operation = _role_snapshot(operation_fd, credentials, inherited=False)
        if generation == operation:
            return None
        payload = _payload(expected, credentials, generation, operation)
        if len(payload) > _LIMIT:
            return None
        boot = os.memfd_create(_ROLE, os.MFD_CLOEXEC | os.MFD_ALLOW_SEALING | getattr(os, "MFD_NOEXEC_SEAL", 0))
        os.fchmod(boot, 0o400)
        if os.write(boot, payload) != len(payload):
            return None
        os.lseek(boot, 0, os.SEEK_SET)
        fcntl.fcntl(boot, fcntl.F_ADD_SEALS, _seals())
        if not _valid(expected):
            return None
        result, boot = boot, None
        return result
    except (OSError, ValueError, OverflowError):
        return None
    finally:
        if boot is not None:
            os.close(boot)


def _parent_alive(pid, pidfd):
    watcher = select.poll()
    watcher.register(pidfd, select.POLLIN)
    return os.getppid() == pid and not watcher.poll(0)


def _named_boot(fd):
    status = os.fstat(fd)
    return (stat.S_ISREG(status.st_mode) and not status.st_nlink and status.st_uid == os.geteuid()
            and os.get_inheritable(fd) and os.readlink(f"/proc/self/fd/{fd}") == _NAME)


def _only_inherited(allowed):
    """Require the exact allowlist at early child startup, except stdio."""
    actual = set()
    for entry in os.listdir("/proc/self/fd"):
        if not entry.isascii() or not entry.isdecimal():
            return False
        fd = int(entry)
        if fd < 3:
            continue
        try:
            if os.get_inheritable(fd):
                actual.add(fd)
        except OSError as error:
            # proc's own directory descriptor is already closed by listdir.
            if error.errno != errno.EBADF:
                return False
    return actual == allowed


def consume_native_child_bootstrap(*, enabled=False, confirmed=False, expected=None, bootstrap_fd=None,
                                   generation_fd=None, operation_fd=None):
    """Early single-threaded child only; consume BOOT on any recognized attempt.

    Never close unrelated descriptor shapes. GEN/OP are borrowed and remain
    for immediate existing adoption, which sets them non-inheritable or aborts
    the launch. Never start another process between these steps.
    """
    global _TAKEN
    if (enabled is not True or confirmed is not True or not _supported()
            or not _descriptor(bootstrap_fd)):
        return None
    parent = parentfd = None
    take = False
    try:
        with _TAKE:
            if not _named_boot(bootstrap_fd):
                return None
            take = True
            if _TAKEN:
                return None
            _TAKEN = True
            if (not _valid(expected) or not _descriptor(generation_fd) or not _descriptor(operation_fd)
                    or len({bootstrap_fd, generation_fd, operation_fd}) != 3
                    or not _only_inherited({bootstrap_fd, generation_fd, operation_fd})):
                return None
            parent = os.getppid()
            if parent <= 1:
                return None
            parentfd = os.pidfd_open(parent, 0)
            if not _parent_alive(parent, parentfd):
                return None
            os.set_inheritable(bootstrap_fd, False)
            credentials = _owner(parent)
            generation = _role_snapshot(generation_fd, credentials, inherited=True)
            operation = _role_snapshot(operation_fd, credentials, inherited=True)
            if generation == operation:
                return None
            size = os.fstat(bootstrap_fd)
            payload = _payload(expected, credentials, generation, operation)
            required = _seals()
            if (stat.S_IMODE(size.st_mode) != 0o400 or size.st_size != len(payload) or not 1 <= size.st_size <= _LIMIT
                    or fcntl.fcntl(bootstrap_fd, fcntl.F_GET_SEALS) & required != required
                    or os.lseek(bootstrap_fd, 0, os.SEEK_CUR) != 0):
                return None
            # Shared file offset also refuses accidental inherited replays with
            # the same open file description. A malicious owner can seek/reopen;
            # the trusted direct launcher must not duplicate or pass it again.
            actual = os.read(bootstrap_fd, size.st_size)
            if (_parent_alive(parent, parentfd) and _valid(expected)
                    and compare_digest(actual, payload)):
                return expected
            return None
    except (OSError, ValueError, OverflowError):
        return None
    finally:
        if parentfd is not None:
            os.close(parentfd)
        if take:
            os.close(bootstrap_fd)

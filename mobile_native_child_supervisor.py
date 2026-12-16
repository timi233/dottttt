"""Linux exact-child teardown for a *previously* trusted native launch.

This module does not start or authenticate an executable, construct the
native launch settings, or approve a desktop/operation. A future verified
launcher must supply its own stdlib Popen and transfer ownership of the
two parent copies immediately after passing them to that exact child.
There is no executable, command, PID, environment, or browser entry API.

The typed inherited reviewer is optional only for a launch with no operation
review attached. It is the only source for a positive DRAINED result. EOF,
a closed descriptor, a signal or even an observed child exit do not mean
desktop storage and egress finished draining.
"""
from contextlib import ExitStack
from dataclasses import dataclass
import os
from select import select
import signal
import socket
from subprocess import Popen
from threading import Event, Lock
from time import monotonic
from weakref import WeakSet

from mobile_local_stage_ipc import _CREDS, _supported


_TERM_SECONDS = 2.0
_KILL_SECONDS = 2.0
_OWNERS, _OWNERS_GATE = WeakSet(), Lock()


def _pidfds_supported():
    return (_supported() and all(hasattr(os, name) for name in ("pidfd_open", "P_PIDFD", "waitid"))
            and hasattr(signal, "pidfd_send_signal"))


def _endpoint_ids(endpoints):
    # This is a sanity check on the transferred parent copies, not a claim
    # that the verified child launch loaded a supplied role or configuration.
    if type(endpoints) is not tuple or len(endpoints) != 2:
        return None
    try:
        identities = []
        for copy in endpoints:
            if (type(copy) is not socket.socket or copy.family != socket.AF_UNIX or copy.fileno() < 3
                    or copy.get_inheritable()
                    or copy.getsockopt(socket.SOL_SOCKET, socket.SO_TYPE) != socket.SOCK_SEQPACKET
                    or copy.getsockname() != "" or copy.getpeername() != ""
                    or _CREDS.unpack(copy.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, _CREDS.size))
                    != (os.getpid(), os.geteuid(), os.getegid())):
                return None
            meta = os.fstat(copy.fileno())
            identities.append((meta.st_dev, meta.st_ino))
        return tuple(identities) if len(set(identities)) == 2 else None
    except OSError:
        return None


def _exact_inheritance(pid, endpoints, identities):
    # Read only these TWO kernel identities from the pinned direct child.
    # A caller must transfer while the child still holds the inherited
    # locators, before its protected bootstrap consumes them.
    path = os.open(f"/proc/{pid}/fd", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        for endpoint, expected in zip(endpoints, identities):
            actual = os.stat(str(endpoint.fileno()), dir_fd=path)
            if (actual.st_dev, actual.st_ino) != expected:
                return False
        return True
    finally:
        os.close(path)


class NativeChildChannels:
    """One exact captured pair of existing GEN and OP controls for a launch."""

    def __init__(self, generation, operation, endpoints):
        self._generation, self._operation, self._endpoints = generation, operation, endpoints
        self._stack = ExitStack()
        self._closed, self._context_gate = Event(), Lock()
        self._started = self._claimed = False
        self._owned = None

    @property
    def operation_control(self):
        return self._operation

    @property
    def child_endpoints(self):
        return self._endpoints

    def __enter__(self):
        try:
            with self._context_gate:
                if self._closed.is_set() or self._started:
                    raise RuntimeError("native child control is one-use")
                self._stack.enter_context(self._generation)
                self._stack.enter_context(self._operation)
                self._started = True
        except BaseException:
            self.close()
            raise
        return self

    def close(self):
        with self._context_gate:
            with _OWNERS_GATE:
                if self._closed.is_set():
                    return
                self._closed.set()
                owned = self._owned
            try:
                if owned is not None:
                    # Keep both project controls until exact retirement was
                    # attempted and the owned PID handle cleanup completed.
                    owned.close()
            finally:
                try:
                    self._stack.close()
                finally:
                    for endpoint in self._endpoints:
                        endpoint.close()
                    self._operation.close()
                    self._generation.close()

    def __exit__(self, *_):
        self.close()


def prepare_native_child_channels(*, enabled=False, confirmed=False, stage=None):
    """Reserve both existing control roles without starting a process.

    Caller must already hold the real independently staged coordinator grant.
    These sockets carry GEN/OP only, never startup settings or credentials.
    """
    if enabled is not True or confirmed is not True or not _pidfds_supported():
        return None
    from mobile_local_operation_ipc import open_local_operation_channel
    from mobile_local_stage_ipc import open_local_stage_channel

    pair = open_local_stage_channel(enabled=True, confirmed=True, stage=stage)
    if pair is None:
        return None
    gen, child_gen = pair
    handed_off = False
    try:
        pair = open_local_operation_channel(enabled=True, confirmed=True, stage=stage)
        if pair is None:
            return None
        op, child_op = pair
        handoff = NativeChildChannels(gen, op, (child_gen, child_op))
        handed_off = True
        return handoff
    finally:
        if not handed_off:
            child_gen.close()
            gen.close()


@dataclass(frozen=True, slots=True)
class NativeChildClose:
    operation_drain: str  # "drained", "unconfirmed", or "not_attached".
    process: str  # "exited", "terminated_owned", "killed_owned", or "unconfirmed".
    returncode: int | None


class OwnedNativeChild:
    """Own one direct child's pidfd; never look up, signal or wait a PID."""

    def __init__(self, process, pid, pidfd, review):
        self._process, self._pid, self._pidfd, self._review = process, pid, pidfd, review
        self._owner = os.getpid()
        self._gate, self._receipt = Lock(), None

    @property
    def pid(self):
        """Display only. All lifecycle operations use the sealed pidfd."""
        return self._pid

    def _reap(self, deadline):
        while True:
            try:
                info = os.waitid(os.P_PIDFD, self._pidfd, os.WEXITED | os.WNOHANG)
            except (ChildProcessError, OSError):
                # Another waiter or loss of ownership cannot prove exit status.
                return False, None
            if info is not None:
                if info.si_pid != self._pid:
                    return False, None
                if info.si_code == os.CLD_EXITED:
                    code = info.si_status
                elif info.si_code in (os.CLD_KILLED, os.CLD_DUMPED):
                    code = -info.si_status
                else:
                    return False, None
                # Inform the transferred Popen that this exact child was
                # already reaped through waitid, not Popen's numeric PID path.
                if self._process.pid == self._pid:
                    self._process.returncode = code
                return True, code
            seconds = deadline - monotonic()
            if seconds <= 0:
                return True, None
            try:
                if not select((self._pidfd,), (), (), seconds)[0]:
                    return True, None
            except (OSError, ValueError):
                return False, None

    def _signal(self, kind):
        try:
            signal.pidfd_send_signal(self._pidfd, kind, None, 0)
            return True
        except OSError:
            return False

    def _end_child(self):
        known, code = self._reap(monotonic())
        if not known:
            return "unconfirmed", None
        if code is not None:
            return "exited", code
        term = self._signal(signal.SIGTERM)
        known, code = self._reap(monotonic() + _TERM_SECONDS)
        if not known:
            return "unconfirmed", None
        if code is not None:
            return ("terminated_owned" if term else "exited"), code
        killed = self._signal(signal.SIGKILL)
        known, code = self._reap(monotonic() + _KILL_SECONDS)
        if not known or code is None:
            return "unconfirmed", None
        return ("killed_owned" if killed else "exited"), code

    def close(self):
        if os.getpid() != self._owner:
            # A forked copy must not act on the original supervisor's child.
            return NativeChildClose("unconfirmed", "unconfirmed", None)
        with self._gate:
            if self._receipt is not None:
                return self._receipt
            drain = "not_attached" if self._review is None else "unconfirmed"
            phase, code = "unconfirmed", None
            try:
                if self._review is not None:
                    try:
                        # Existing coordinator cutoffs and exact OP DRAINED
                        # must run while the child is still available.
                        if self._review.retire() is True:
                            drain = "drained"
                    except Exception:
                        pass  # An unavailable receipt is still unconfirmed.
                phase, code = self._end_child()
            finally:
                os.close(self._pidfd)
                self._receipt = NativeChildClose(drain, phase, code)
            return self._receipt

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def own_prelaunched_native_child(*, enabled=False, confirmed=False, process=None,
                                  child_endpoints=(), channels=None, inherited_review=None):
    """Transfer an exact already-spawned Popen and two parent descriptor copies.

    Only the trusted caller that created the verified launch may call this.
    On success it must stop waiting/signalling via Popen and transfer the
    child duplicates; they are closed before we return. On rejection no
    child or endpoint is touched and the original caller still owns them.
    A separately sealed BOOT fd remains with its producer, not this API.
    A future verified child must explicitly wait at a PRE-ADOPTION barrier:
    it may validate BOOT but must still hold the original GEN/OP locators
    until the parent transfers ownership here and releases that barrier.
    Do not rely on scheduling or re-find already consumed locators.
    Pass the exact prepared channels to tie DRAINED to this child's two
    inherited roles. Raw child endpoints only support lifecycle without
    an attached operation review.
    """
    if enabled is not True or confirmed is not True or not _pidfds_supported():
        return None
    from mobile_coordinator_inherited_review import _InheritedOperationReview
    if channels is not None:
        if (type(channels) is not NativeChildChannels or type(child_endpoints) is not tuple or child_endpoints
                or not channels._started or channels._claimed or channels._closed.is_set()):
            return None
        child_endpoints = channels.child_endpoints
    endpoints = _endpoint_ids(child_endpoints)
    if (type(process) is not Popen or not process._child_created or process.returncode is not None
            or type(process.pid) is not int or process.pid <= 0 or process.pid == os.getpid()
            or endpoints is None
            or inherited_review is not None and (type(inherited_review) is not _InheritedOperationReview
                or inherited_review._pid != os.getpid() or channels is None
                or inherited_review._control is not channels.operation_control)):
        return None
    with _OWNERS_GATE:
        if process in _OWNERS or (channels is not None and (channels._claimed or channels._closed.is_set())):
            return None
        pid, pidfd = process.pid, None
        try:
            pidfd = os.pidfd_open(pid, 0)
            # Linux pidfds are CLOEXEC. Reject an unexpected inheritable
            # descriptor. Bounded waitid(WNOHANG)+select works even on
            # kernels that do not have PIDFD_NONBLOCK.
            if os.get_inheritable(pidfd):
                return None
            # WNOWAIT proves this is OUR waitable child, not just a same-UID
            # peer or recycled PID. A running owned child returns None.
            flags = os.WEXITED | os.WNOHANG | os.WNOWAIT
            if (os.waitid(os.P_PIDFD, pidfd, flags) is not None
                    or not _exact_inheritance(pid, child_endpoints, endpoints)):
                return None
            if process.pid != pid or os.waitid(os.P_PIDFD, pidfd, flags) is not None:
                return None
            owner = OwnedNativeChild(process, pid, pidfd, inherited_review)
            _OWNERS.add(process)
            if channels is not None:
                channels._claimed, channels._owned = True, owner
            pidfd = None
        except (ChildProcessError, OSError):
            return None
        finally:
            if pidfd is not None:
                os.close(pidfd)
    for endpoint in child_endpoints:
        endpoint.close()
    return owner

"""Child-side backend preparation for a future trusted Linux launcher.

This does not consume BOOT data or adopt descriptor numbers. Trusted child
code must first authenticate the loopback TLS peer independently, adopt its
exact two protected parent-owned native lanes, and supply the private workspace
selection from trusted local configuration. An asserted boot packet, launch
label, stdout line or browser request cannot supply any of those inputs.

The returned launch uses the existing desktop Backend/runtime. Backend-ready
evidence is a one-use, in-process result for the exact bound loopback server.
It is not Tk-visible READY, installed-code attestation, user consent, authority
installation, or a wire message. The future fixed native child entry owns any
GUI-ready callback, protected announcement and process/FD lifecycle.
"""
from dataclasses import dataclass
import os
import re
import socket
import sqlite3
import sys
from threading import Lock, current_thread, get_ident, main_thread

from assistant_store import AssistantStore
from mobile_local_operation_ipc import LocalDesktopOperationControl
from mobile_local_stage_ipc import LocalDesktopStage
from mobile_outbound_https import LoopbackDesktopHTTPS
from mobile_outbound_identity import BoundOutboundIdentity
from mobile_outbound_owner import valid_outbound_model
from mobile_outbound_runtime import DesktopOutboundLaunch, DesktopOutboundRuntime, select_local_outbound_workspace


_THREAD = re.compile(r"[a-f0-9]{32}")
_LOOPBACK = "127.0.0.1"


@dataclass(frozen=True, slots=True, repr=False)
class NativeBackendReady:
    """Local backend observation. Not a transferable credential or an ACK."""

    port: int
    thread_id: str


def _controls_current(stage, operation):
    if (type(stage) is not LocalDesktopStage or type(operation) is not LocalDesktopOperationControl
            or operation._stage is not stage or operation._labels != stage._labels
            or operation._origin != stage._origin or operation._expires > stage.expires
            or not stage.live() or stage._started or operation._closed.is_set()
            or not operation._worker.is_alive() or operation._route is not None or operation._permit is not None):
        return False
    try:
        left, right = stage._endpoint, operation._sock
        if (type(left) is not socket.socket or type(right) is not socket.socket
                or left.family != socket.AF_UNIX or right.family != socket.AF_UNIX
                or left.getsockopt(socket.SOL_SOCKET, socket.SO_TYPE) != socket.SOCK_SEQPACKET
                or right.getsockopt(socket.SOL_SOCKET, socket.SO_TYPE) != socket.SOCK_SEQPACKET
                or left.get_inheritable() or right.get_inheritable()):
            return False
        a, b = os.fstat(left.fileno()), os.fstat(right.fileno())
        return (a.st_dev, a.st_ino) != (b.st_dev, b.st_ino)
    except (OSError, ValueError, AttributeError):
        return False


class _PreparedNativeDesktopChild:
    def __init__(self, transport, stage, operation):
        self._transport, self._stage, self._operation = transport, stage, operation
        self._launch = self._owner = None
        self._taken = False
        self._pid, self._thread = os.getpid(), get_ident()
        self._gate = Lock()

    @property
    def db(self):
        return self._launch.workspace_target.db

    @property
    def launch(self):
        return self._launch

    def _matches_owner(self, owner):
        target = self._launch.workspace_target
        return (type(owner) is DesktopOutboundRuntime and owner._launch is self._launch
                and owner._target is target and owner._staged_scope is self._stage
                and type(owner._assistant) is AssistantStore
                and owner._approved is False and not owner._stopped.is_set()
                and target.matches_file(owner._workbench.db_path, verify_private=True)
                and self._transport.matches_launch(self._launch)
                and _controls_current(self._stage, self._operation))

    def _same_thread_exists(self, owner):
        # Check existence only; do not read a title, prior messages or memory.
        try:
            with owner._assistant._tx():
                return owner._assistant._db.execute(
                    "SELECT 1 FROM assistant_threads WHERE id=?",
                    (self._launch.workspace_target.thread_id,)).fetchone() is not None
        except sqlite3.Error:
            return False

    def _capture_owner(self, runtime):
        # Existing server invokes this before its external on_ready callback.
        # No IPC, native UI operation or announcement on the backend thread.
        with self._gate:
            if (os.getpid() != self._pid or self._owner is not None or self._taken
                    or not self._matches_owner(runtime) or not runtime._store_matches_target()
                    or not self._same_thread_exists(runtime)):
                raise ValueError("本机桌面运行时与预先核对的工作区不一致。")
            self._owner = runtime

    def take_backend_ready(self, server):
        """Main-thread observation after the real native backend reports ready.

        Pass the actual owned server object, not an address/port from a pipe.
        This consumes only one valid backend observation. No public HTTP probe
        or desktop/model operation is launched here.
        """
        if os.getpid() != self._pid or get_ident() != self._thread:
            return None
        from server import ThreadingHTTPServer
        if type(server) is not ThreadingHTTPServer:
            return None
        with self._gate:
            owner = self._owner
            if (self._taken or owner is None or getattr(server, "desktop_outbound_owner", None) is not owner
                    or getattr(server, "workbench", None) is not owner._workbench
                    or getattr(getattr(server, "assistant", None), "store", None) is not owner._assistant
                    or not self._matches_owner(owner)):
                return None
            port = server.server_port
            if (type(port) is not int or not 1 <= port <= 65535 or not owner.owns_local_view(port)
                    or port in (self._transport._port, self._launch.model_port)
                    or server.server_address != (_LOOPBACK, port)):
                return None
            try:
                if (server.socket.family != socket.AF_INET or server.socket.getsockname() != (_LOOPBACK, port)
                        or server.socket.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN) != 1):
                    return None
            except OSError:
                return None
            if (not self._same_thread_exists(owner) or not _controls_current(self._stage, self._operation)
                    or not owner.owns_local_view(port)):
                return None
            self._taken = True
            return NativeBackendReady(port, self._launch.workspace_target.thread_id)


def prepare_native_desktop_child(*, enabled=False, confirmed=False, transport=None,
                                 stage=None, operation=None, workspace_db=None, thread_id=None,
                                 confirmed_thread_id=None, model_name=None, model_port=None):
    """Trusted native composition only, after independent TLS and FD adoption.

    transport must have been created with operation_control=operation (not with
    a user/parent-supplied verification callback). Controls and transport stay
    caller-owned; this never dials, starts a backend, or takes over any service.
    """
    if enabled is not True or confirmed is not True:
        return None
    if (not sys.platform.startswith("linux") or current_thread() is not main_thread()
            or type(transport) is not LoopbackDesktopHTTPS or type(transport._identity) is not BoundOutboundIdentity
            or transport._operation_control is not operation
            or transport._route is not None or transport._pending is not None
            or not transport._identity.current(transport._channel)
            or type(thread_id) is not str or not _THREAD.fullmatch(thread_id)
            or type(confirmed_thread_id) is not str or confirmed_thread_id != thread_id
            or not valid_outbound_model(model_name, model_port) or model_port == transport._port
            or not _controls_current(stage, operation)):
        return None
    identity = transport._identity
    if not stage.matches_scope(identity.workspace, identity.peer, transport.endpoint, thread_id):
        return None
    prepared = _PreparedNativeDesktopChild(transport, stage, operation)
    launch = DesktopOutboundLaunch(identity.workspace, identity.peer, transport.endpoint, transport, model_name,
                                   model_port, on_owner_ready=prepared._capture_owner, staged_scope=stage)
    prepared._launch = select_local_outbound_workspace(
        enabled=True, launch=launch, db=workspace_db, thread_id=thread_id, confirmed_thread_id=confirmed_thread_id)
    return prepared

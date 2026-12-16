"""Desktop-only outbound continuation on the existing, offline app workspace.

Only a native in-process caller may supply a separately authenticated transport
and a pinned peer. This module never authenticates, connects, listens, trusts a
phone's labels, or accepts configuration from CLI, environment or a Web request.
The supplied HTTPS origin describes disclosure; this module never opens it.
"""
from dataclasses import dataclass, field, replace
import os
import re
import sqlite3
from threading import Event, Lock, Thread
from time import monotonic
from uuid import uuid4

from mobile_loopback_text_provider import LoopbackMobileTextProvider
from mobile_outbound_client import open_desktop_outbound_client
from mobile_outbound_owner import DesktopOutboundPeer, matches_outbound_model, valid_outbound_model
from mobile_outbound_turn import _ID, _THREAD
from mobile_outbound_workspace import _LocalOutboundWorkspace, _private_file


# A plain DNS origin remains the injected test seam. A concrete TLS adapter
# instead binds its exact displayed authority, including its loopback port.
_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_ORIGIN = re.compile(r"https://(" + _LABEL + r"(?:\." + _LABEL + r")+)")
_POLL_DELAY = 0.30


def _matches(pattern, value, limit):
    return type(value) is str and len(value) <= limit and pattern.fullmatch(value) is not None


@dataclass(frozen=True, slots=True, repr=False, eq=False)
class DesktopOutboundLaunch:
    """Local dependency injection, not an approval. on_owner_ready is optional.

    The callback runs on the service startup thread and must return promptly.
    It may pass this opaque handle to the native main thread, not to the Web.
    staged_scope is the optional exact separately confirmed LOCAL coordinator
    owner grant. It cannot replace the transport's independent delivery verifier.
    """

    workspace: str
    peer: DesktopOutboundPeer
    coordinator: str
    transport: object
    model_name: str  # Displayable public alias only, never a secret, URL or path.
    model_port: int
    on_owner_ready: object = None
    workspace_target: _LocalOutboundWorkspace | None = field(default=None, kw_only=True)
    staged_scope: object = field(default=None, kw_only=True)


@dataclass(frozen=True, slots=True, repr=False, eq=False)
class DesktopOutboundReview:
    peer: DesktopOutboundPeer
    workspace: str
    thread_id: str
    thread_label: str
    generation: str
    expires: float  # Pending review only; active deadline is a distinct value.
    coordinator: str
    model_name: str
    model_port: int


def select_local_outbound_workspace(*, enabled=False, launch=None, db=None, thread_id=None,
                                    confirmed_thread_id=None):
    """Trusted offline selection, not a native SEND approval or identity issuer."""
    if enabled is not True:
        return None
    if (type(launch) is not DesktopOutboundLaunch or launch.workspace_target is not None
            or not _matches(_ID, launch.workspace, 80) or type(launch.peer) is not DesktopOutboundPeer
            or not _matches(_THREAD, thread_id, 32) or type(confirmed_thread_id) is not str
            or confirmed_thread_id != thread_id):
        raise ValueError("需要在本机明确确认一个私有工作区和会话。")
    try:
        path, file_id, directory_id = _private_file(db)
    except (OSError, RuntimeError, TypeError, ValueError):
        raise ValueError("手机续聊的私有工作区不可用。") from None
    return replace(launch, workspace_target=_LocalOutboundWorkspace(
        path, file_id, directory_id, thread_id, launch.workspace, launch.peer, launch.coordinator))


def _target_matches(launch, db):
    target = launch.workspace_target
    return (type(target) is _LocalOutboundWorkspace and target.matches_launch(launch)
            and target.matches_file(db, verify_private=True))


def _staged_matches(launch):
    stage, target = launch.staged_scope, launch.workspace_target
    if stage is None:
        return True
    from mobile_coordinator_service import StagedCoordinatorScope
    from mobile_local_stage_ipc import LocalDesktopStage
    if (type(stage) not in (StagedCoordinatorScope, LocalDesktopStage) or type(target) is not _LocalOutboundWorkspace
            or not _concrete_https(launch.transport)
            or not stage.matches_scope(launch.workspace, launch.peer, launch.coordinator, target.thread_id)):
        return False
    if type(stage) is StagedCoordinatorScope and stage._service._enrolled_only:
        from mobile_desktop_operation_permit import NativeDesktopOperationControl

        control = launch.transport._operation_control
        return type(control) is NativeDesktopOperationControl and control._local_stage is stage
    return True


def prepare_desktop_outbound(launch, *, workspace_db=None):
    """Validate before service startup, without polling or contacting the model."""
    if (type(launch) is not DesktopOutboundLaunch or type(launch.peer) is not DesktopOutboundPeer
            or type(launch.coordinator) is not str
            or not valid_outbound_model(launch.model_name, launch.model_port)
            or not all(_matches(_ID, item, 80) for item in (
                launch.workspace, launch.peer.deployment, launch.peer.desktop,
                launch.peer.device, launch.peer.session))
            or not all(callable(getattr(launch.transport, name, None)) for name in ("poll_verified", "publish"))
            or (launch.on_owner_ready is not None and not callable(launch.on_owner_ready))):
        raise ValueError("需要明确指定且已验证的本机出站会话配置。")
    if (_concrete_https(launch.transport) or launch.workspace_target is not None) and not _target_matches(launch, workspace_db):
        raise ValueError("手机续聊未确认这一个私有工作区和会话。")
    if _concrete_https(launch.transport):
        if not launch.transport.matches_launch(launch):
            raise ValueError("出站连接和将要授权的范围不一致。")
    elif not _matches(_ORIGIN, launch.coordinator, 261):
        raise ValueError("需要明确指定且已验证的本机出站会话配置。")
    if not _staged_matches(launch):
        raise ValueError("尚未独立确认这个本地转发授权。")
    model = LoopbackMobileTextProvider(launch.model_name, launch.model_port, enabled=True, timeout_seconds=8)
    return model


def _concrete_https(transport):
    from mobile_outbound_https import LoopbackDesktopHTTPS
    return isinstance(transport, LoopbackDesktopHTTPS)


class DesktopOutboundRuntime:
    """A single launch/connection's desktop-owned state, never a Web handle."""

    def __init__(self, launch, *, assistant, workbench, local_model, desktop_port):
        self._desktop_port = desktop_port
        self._launch, self._assistant, self._workbench, self._model = launch, assistant, workbench, local_model
        self._gate, self._stopped = Lock(), Event()
        self._selection = None
        self._approved = False
        self._target, self._staged_scope = launch.workspace_target, launch.staged_scope
        if not _staged_matches(launch):
            raise ValueError("尚未独立确认这个本地转发授权。")
        if self._target is not None or _concrete_https(launch.transport):
            if not _target_matches(launch, workbench.db_path) or not self._store_matches_target():
                raise ValueError("手机续聊的本机工作区不一致。")

    def owns_local_view(self, port):
        """Checks the existing service binding without dialing or probing it."""
        return type(port) is int and port == self._desktop_port and not self._stopped.is_set()

    def _store_matches_target(self):
        from mobile_backend_local import _main_database
        try:
            with self._assistant._tx():
                name = _main_database(self._assistant._db)
            return os.path.normcase(name) == os.path.normcase(str(self._target.db))
        except (AttributeError, OSError, TypeError, ValueError, sqlite3.Error):
            return False

    def _identity_current(self):
        launch = self._launch
        if self._selection is not None:
            review, _, pinned_launch, pinned_provider = self._selection
            if (launch is not pinned_launch or self._model is not pinned_provider
                    or review.model_name != launch.model_name or review.model_port != launch.model_port):
                return False
        stage = self._staged_scope
        if stage is not launch.staged_scope or (stage is not None and not stage.live()):
            return False
        if self._target is not launch.workspace_target or (self._target is not None
                and (not self._target.matches_launch(launch)
                     or not self._target.matches_file(self._workbench.db_path, verify_private=False))):
            return False
        if (not valid_outbound_model(launch.model_name, launch.model_port)
                or launch.model_port == self._desktop_port
                or not matches_outbound_model(self._model, launch.model_name, launch.model_port)):
            return False
        return not _concrete_https(launch.transport) or launch.transport.matches_launch(launch)

    def _retire_locked(self):
        selection, self._selection = self._selection, None
        stage = self._staged_scope
        if stage is not None and (selection is not None or self._stopped.is_set()):
            # Only an in-memory cutoff under the desktop gate. The worker
            # drains the exact coordinator grant outside it.
            stage.signal_cancel()
            self._stopped.set()
        if selection is not None:
            selection[1].close()
        if self._approved:
            # A reconnected session must supply a fresh verified peer and a
            # new launch; never re-grant against this adapter automatically.
            self._stopped.set()
            transport = self._launch.transport
            if _concrete_https(transport):
                transport.retire()

    def _deadline_locked(self, review):
        selection = self._selection
        if review is None or selection is None or review is not selection[0]:
            return None
        if self._stopped.is_set() or self._workbench.stop.is_set() or not self._identity_current():
            self._retire_locked()
            return None
        if not self._approved:
            deadline = review.expires if monotonic() < review.expires else None
        else:
            deadline = selection[1].active_deadline()
        stage, transport = self._staged_scope, self._launch.transport
        if deadline is not None and stage is not None:
            deadline = min(deadline, float(stage.expires))
        if deadline is not None and _concrete_https(transport):
            deadline = min(deadline, transport.expires)
        if deadline is None or monotonic() >= deadline:
            self._retire_locked()
            return None
        return deadline

    def _thread_title(self, thread_id):
        try:
            with self._assistant._tx():
                return self._assistant._one("threads", thread_id)["title"]
        except (ValueError, OSError, sqlite3.Error):
            return None

    def prepare_review(self, thread_id):
        if (not _matches(_THREAD, thread_id, 32)
                or (self._target is not None and thread_id != self._target.thread_id)):
            return None
        with self._gate:
            if self._stopped.is_set() or self._workbench.stop.is_set() or not self._identity_current():
                return None
            if self._selection is not None and self._deadline_locked(self._selection[0]) is not None:
                return None
            if self._stopped.is_set():
                return None
            title = self._thread_title(thread_id)
            if title is None:
                return None
            opt = self._launch
            client = open_desktop_outbound_client(
                enabled=True, workspace=opt.workspace, assistant=self._assistant, workbench=self._workbench,
                local_model=self._model, peer=opt.peer, thread_id=thread_id, transport=opt.transport,
                _workspace_target=self._target, _staged_scope=self._staged_scope)
            if client is None:
                return None
            deadline = client.review.expires
            if _concrete_https(opt.transport):
                deadline = min(deadline, opt.transport.expires)
            if self._staged_scope is not None:
                deadline = min(deadline, float(self._staged_scope.expires))
            if monotonic() >= deadline:
                client.close()
                return None
            review = DesktopOutboundReview(opt.peer, opt.workspace, thread_id, title, uuid4().hex,
                                           deadline, opt.coordinator.removeprefix("https://"),
                                           opt.model_name, opt.model_port)
            self._selection = review, client, opt, self._model
            return review

    def approve(self, review, *, confirmed=False):
        """Native review only. The original state, title and deadline must match."""
        with self._gate:
            if self._deadline_locked(review) is None or self._approved:
                return False
            client = self._selection[1]
            # The title lookup may wait for SQLite. Recheck the live binding
            # and deadline after it, before consuming the pending approval.
            if (confirmed is not True or self._thread_title(review.thread_id) != review.thread_label
                    or (self._target is not None and (not self._target.matches_file(
                        self._workbench.db_path, verify_private=True) or not self._store_matches_target()))
                    or self._deadline_locked(review) is None or not client.confirm(client.review, confirmed=True)):
                self._retire_locked()
                return False
            self._approved = True
            worker = Thread(target=self._run, args=(review, client), name="owned-desktop-outbound", daemon=True)
            try:
                worker.start()
            except RuntimeError:
                self._retire_locked()
                return False
            return True

    def deadline(self, review):
        with self._gate:
            return self._deadline_locked(review)

    def state(self, review):
        """Scope only; active does not mean connected or that a reply arrived."""
        with self._gate:
            if self._deadline_locked(review) is None:
                return "ended"
            return "active" if self._approved else "pending"

    def revoke(self, review):
        with self._gate:
            if self._deadline_locked(review) is None:
                return False
            self._retire_locked()
        if self._staged_scope is not None:
            self._staged_scope.cancel()
        return True

    def _activation_snapshot(self, review, client):
        # Run the stronger filesystem preflight outside the runtime gate. The
        # regular store/publication guards also independently recheck it.
        if not self._target.matches_file(self._workbench.db_path, verify_private=True):
            return None
        with self._gate:
            deadline = self._deadline_locked(review)
            if deadline is None or not self._approved or self._selection[1] is not client:
                return None
            route = client.confirmed_route()
            if route is None:
                return None
            return route, deadline

    def _run(self, review, client):
        # One worker and one turn at a time. No GUI/SQLite transaction is held
        # during adapter I/O, and application shutdown does not wait on it.
        try:
            stage = self._staged_scope
            if stage is not None:
                snapshot = self._activation_snapshot(review, client)
                if snapshot is None:
                    return
                route, deadline = snapshot
                # Only the already-approved native route reaches this local
                # control plane, never credentials, operation text or replies.
                try:
                    accepted = stage.activate(route, expires=deadline)
                except Exception:
                    # No admission on an unconfirmed local control outcome.
                    return
                if accepted is not True:
                    return
                after = self._activation_snapshot(review, client)
                if after is None or after[0] is not route:
                    return
            while self.state(review) == "active":
                client.run_once()
                if self._stopped.wait(_POLL_DELAY):
                    break
        finally:
            self.close()

    def close(self):
        with self._gate:
            self._stopped.set()
            # Retirement fences before application stores are closed. If code
            # is already inside the trusted transport it may return later,
            # but it cannot perform another store action under a stale grant.
            self._retire_locked()
        if self._staged_scope is not None:
            self._staged_scope.cancel()
        transport = self._launch.transport
        if _concrete_https(transport):
            transport.close()

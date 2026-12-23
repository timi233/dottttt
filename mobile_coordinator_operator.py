"""Explicit, local-only coordinator operator entry. Not an installed default.

An owner prepares an isolated 0700 directory containing only app.sqlite with
one empty selected conversation, and provides ALL existing TLS assets and an
independent desktop enrollment. No migration of a normal workspace, new keys,
credential issuance, external service or automatic model call. The only host
and desktop sockets are the existing products' literal IPv4 loopback sockets.

Trusted native operator sequence: open -> invite/confirm_pair -> explicitly
prepare_desktop for that paired phone -> approve_desktop using its exact native
review -> review_next on the trusted terminal. A browser cannot call any of
these methods. The coordinator and desktop Backend share this native process;
no remote channel, launcher default or production phone enrollment is implied.
"""
from contextlib import ExitStack, closing
from dataclasses import dataclass
from hashlib import sha256
from hmac import compare_digest
import os
from pathlib import Path
import re
import socket
import sqlite3
import ssl
from threading import Event, Thread, get_ident
from time import monotonic
from uuid import uuid4

from mobile_coordinator_device_proof import DesktopCertificatePin, _valid as _valid_pin
from mobile_coordinator_phone import open_coordinator_phone_adapter
from mobile_coordinator_proposals import open_quarantined_operations
from mobile_coordinator_service import open_loopback_coordinator
from mobile_desktop_phone_setup import _LocalPaths
from mobile_native_operation_authority import open_native_operation_authority
from mobile_operator_review_cli import review_operation
from mobile_outbound_https import open_loopback_desktop_https
from mobile_outbound_identity import AuthenticatedChannel, OutboundIdentityPin, bind_outbound_identity
from mobile_outbound_owner import DesktopOutboundPeer, valid_outbound_model
from mobile_outbound_runtime import DesktopOutboundLaunch, select_local_outbound_workspace
from mobile_outbound_workspace import _private_file
from mobile_pairing_owner import OwnerMobilePairing, PairedPhone
from mobile_sessions import MobileSessionStore


_WORKSPACE_FILES = frozenset({"app.sqlite"})
_MAX_WORKSPACE_BYTES = 1024 * 1024
_STAGE_SECONDS = 100.0
_DIGEST = re.compile(r"[a-f0-9]{64}")
_THREAD = re.compile(r"[a-f0-9]{32}")
_DESKTOP_ORIGIN = re.compile(r"([a-z0-9-]{1,63}(?:\.[a-z0-9-]{1,63})+)")
_LEGACY_TABLES = frozenset({
    "assistant_threads", "assistant_messages", "assistant_turn_operations",
    "assistant_mobile_turn_origins", "assistant_memory", "assistant_reminders",
    "assistant_reminder_cancellations", "assistant_alerts", "assistant_followups",
    "assistant_local_proposals", "assistant_drafts", "assistant_task_alerts",
})
_TABLES = _LEGACY_TABLES | {"assistant_native_turn_origins"}


@dataclass(frozen=True, slots=True, repr=False)
class OperatorTLS:
    certificate: Path
    private_key: Path


@dataclass(frozen=True, slots=True, repr=False)
class LoopbackOperatorSettings:
    # Force callers to choose an isolated workspace and trust assets; no defaults.
    workspace_directory: Path
    thread_id: str
    enrollment_directory: Path
    desktop_pin: DesktopCertificatePin
    coordinator_name: str
    coordinator_sha256: str
    coordinator_tls: OperatorTLS
    desktop_tls: OperatorTLS
    phone_tls: OperatorTLS
    desktop_client_ca: Path
    coordinator_server_ca: Path
    model_name: str
    model_port: int


def _fresh_workspace(directory, thread_id, *, active_run=False):
    path, file_id, folder_id = _private_file(Path(directory) / "app.sqlite")
    allowed = _WORKSPACE_FILES | ({".operator-pairing"} if active_run else set())
    if ({item.name for item in path.parent.iterdir()} != allowed
            or not 1 <= path.stat().st_size <= _MAX_WORKSPACE_BYTES):
        raise ValueError("需要一个独立目录，仅含一个新建空白对话的工作区。")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True, timeout=0)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        objects = db.execute("SELECT type,name FROM sqlite_master LIMIT 64").fetchall()
        names = {name for kind, name in objects if kind == "table"}
        if (len(objects) >= 64 or any(kind not in ("index", "table") for kind, _ in objects)
                or names not in (_LEGACY_TABLES, _TABLES)
                or db.execute("SELECT id FROM assistant_threads LIMIT 2").fetchall() != [(thread_id,)]):
            raise ValueError("试用目录必须只含一个已选空白对话。")
        tables = _TABLES if names == _TABLES else _LEGACY_TABLES
        for table in tables - {"assistant_threads"}:
            # Names are from the fixed product allowlist, never from the DB.
            if db.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone() is not None:
                raise ValueError("不会载入已有消息、记忆或后台任务的工作区。")
    if _private_file(path) != (path, file_id, folder_id):
        raise ValueError("工作区路径已更改。")
    return path, file_id, folder_id


def _asset(paths, path, *, key=False):
    file, meta = paths.check(path, private=key)
    paths.check(file.parent, directory=True, private=True)
    root = Path(__file__).resolve().parent
    if root in file.parents or not 1 <= meta.st_size <= 65536:
        raise ValueError("证书、私钥及信任根必须是独立的小型本地文件。")
    return file


def _assets(settings):
    with ExitStack() as stack:
        paths = _LocalPaths(stack)
        certs = []
        for pair in (settings.coordinator_tls, settings.desktop_tls, settings.phone_tls):
            if type(pair) is not OperatorTLS:
                raise ValueError("缺少已提供的证书与私钥。")
            certs += [_asset(paths, pair.certificate), _asset(paths, pair.private_key, key=True)]
        client_ca, server_ca = (_asset(paths, v) for v in
                                (settings.desktop_client_ca, settings.coordinator_server_ca))
        if len(set((*certs, client_ca, server_ca))) != 8:
            raise ValueError("中继、桌面及手机入口应分别使用独立证书，桌面两侧信任根不得混用。")
        for cert, expected in ((certs[0], settings.coordinator_sha256),
                               (certs[2], settings.desktop_pin.client_sha256)):
            der = ssl.PEM_cert_to_DER_cert(cert.read_text(encoding="ascii"))
            if not compare_digest(sha256(der).hexdigest(), expected):
                raise ValueError("提供的现有证书与独立登记的指纹不一致。")
        # Parse all supplied chains/keys and each dedicated root before any
        # listener. No encrypted-key prompts, ambient CA, or broken TLS assets.
        for offset in (0, 2, 4):
            tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            tls.load_cert_chain(certs[offset], certs[offset + 1], password=b"")
        pem = tuple(v.read_text(encoding="ascii") for v in (client_ca, server_ca))
        for root in pem:
            tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            if tls.cert_store_stats()["x509"]:
                raise ValueError("需要独立 TLS 信任环境。")
            tls.load_verify_locations(cadata=root)
            if len(tls.get_ca_certs(binary_form=True)) != 1:
                raise ValueError("每一侧必须提供一个专用根证书。")
        return (*certs, *pem)


def _verify_loopback_server(pin, name, server_ca, cert, key):
    """Fresh TLS exchange with the already configured server, no HTTP bytes.

    Prove the actual listener's server certificate, not the file alone.
    The desktop client pin and durable rights are checked independently by the
    existing server admission on each later request.
    """
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    if ctx.cert_store_stats()["x509"]:
        raise ValueError("需要无系统默认根注入的独立 TLS 环境。")
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.hostname_checks_common_name = False
    ctx.load_verify_locations(cadata=server_ca)
    if len(ctx.get_ca_certs(binary_form=True)) != 1:
        raise ValueError("必须提供一个专用中继服务端根证书。")
    ctx.load_cert_chain(cert, key, password=b"")
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as raw:
        raw.settimeout(2)
        raw.connect(("127.0.0.1", pin.port))
        with ctx.wrap_socket(raw, server_hostname=name) as tls:
            der = tls.getpeercert(binary_form=True)
            if (not der or len(der) > 65536 or tls.version() != "TLSv1.3" or tls.session_reused
                    or not compare_digest(sha256(der).hexdigest(), pin.server_sha256)):
                raise ValueError("中继未出示独立配置的证书。")
            return der


def _anchor_pairing_wal(path):
    """Use WAL only in this newly created, private operator pairing store.

    Ordinary browser auth still renews the stored session under its existing
    transaction. A zero-wait publisher snapshot must not mistake that normal
    commit for revocation. Keep a connection (no transaction/snapshot) open
    until all listeners drain, so SQLite does not remove/reopen WAL sidecars
    on every request. The native revoke-before-delete fence remains mandatory.
    """
    db = sqlite3.connect(path, timeout=1, isolation_level=None)
    try:
        if db.execute("PRAGMA journal_mode=WAL").fetchone() != ("wal",):
            raise ValueError("隔离配对库无法启用独立的并发读取。")
        if db.execute("SELECT one FROM mobile_meta WHERE one=1").fetchone() != (1,):
            raise ValueError("隔离配对库初始化未完成。")
        return db
    except BaseException:
        db.close()
        raise


class LoopbackOperator:
    def __init__(self, settings, workspace, sessions, service, pairing, gate, authority, assets, pairing_db):
        self._settings, self._workspace, self._service = settings, workspace, service
        self._pairing, self._gate, self._authority = pairing, gate, authority
        self._pairing_db = pairing_db
        self._owner = OwnerMobilePairing(sessions, private_transport_ready=lambda: self.phone_origin is not None)
        self._owner_thread, self._owner_pid = get_ident(), os.getpid()
        self._stop = Event()
        self._cert, self._key, self._ca = assets
        self._backend = self._identity = self._stage = self._review = self._selected = None
        self._grant_deadline, self._attempted = None, False
        self._operation_dialog = None
        self._watch = Thread(target=self._monitor, name="dot-local-operator-review-lifetime", daemon=True)
        self._watch.start()

    def _local(self):
        if get_ident() != self._owner_thread or os.getpid() != self._owner_pid:
            raise RuntimeError("在创建操作员入口的本机线程内操作。")

    @property
    def phone_origin(self):
        return None if self._stop.is_set() else self._service.phone_origin

    @property
    def desktop_port(self):
        self._local()
        backend = self._backend
        return backend._server.server_port if backend is not None and backend.desktop_outbound_owner else None

    def pairing_view(self):
        self._local()
        return self._owner.snapshot()

    def invite(self, *, confirmed=False):
        self._local()
        return self._owner.new_invitation(confirmed=confirmed) if not self._stop.is_set() else None

    def confirm_pair(self, shown, phone_code):
        self._local()
        return not self._stop.is_set() and self._owner.approve(shown, phone_code)

    def reject_pair(self, shown):
        self._local()
        return not self._stop.is_set() and self._owner.reject(shown)

    def revoke_phone(self, phone, *, confirmed=False):
        self._local()
        if confirmed is not True or self._stop.is_set() or type(phone) is not PairedPhone:
            return False

        def retire(device_id):
            # First drain the exact relay scope. The one selected gate for
            # that device is then cleared before deleting the browser session.
            if self._selected is None or self._selected.device_id != device_id:
                # This one-selection owner cannot have an active scope for a
                # different phone. Never retire an unrelated selected one.
                return True
            if not self._service.revoke_device(device_id):
                return False
            self._gate.revoke()
            return True

        revoked = self._pairing.revoke(phone, confirmed=True, retire=retire)
        if revoked and self._selected is not None and self._selected.device_id == phone.device_id:
            self._close_operation_dialog()
        return revoked

    def prepare_desktop(self, phone, *, confirmed=False):
        """Separately select this live paired phone, workspace and empty thread."""
        self._local()
        if (self._stop.is_set() or self._attempted or confirmed is not True
                or type(phone) is not PairedPhone or phone not in self._owner.snapshot().phones):
            return None
        self._attempted, self._selected = True, phone
        settings = self._settings
        enrolled = settings.desktop_pin
        db, _, _ = self._workspace
        try:
            if _fresh_workspace(db.parent, settings.thread_id, active_run=True) != self._workspace:
                raise ValueError("工作区路径已更改。")
            peer = DesktopOutboundPeer(enrolled.deployment, enrolled.desktop, phone.device_id, uuid4().hex)
            # The session label is a fresh nonsecret local route ID, not a
            # pairing cookie, session key or independently asserted wire ID.
            scope = dict(deployment=peer.deployment, desktop=peer.desktop, device=peer.device,
                         session=peer.session, workspace=enrolled.workspace, thread_id=settings.thread_id)
            deadline = monotonic() + _STAGE_SECONDS
            stage = self._service.stage_scope(scope, expires=deadline,
                                              derive_authorize=self._gate.derive_authorize, confirmed=True)
            if stage is None:
                raise ValueError("已配对设备或独立登记已失效。")
            self._stage = stage
            origin, port = "https://" + settings.coordinator_name, self._service.port
            expected = OutboundIdentityPin(peer, enrolled.workspace, origin, settings.coordinator_sha256, port=port)
            der = _verify_loopback_server(expected, settings.coordinator_name, self._ca, self._cert, self._key)
            channel = AuthenticatedChannel(peer, enrolled.workspace, origin, deadline, der, port=port)
            identity = bind_outbound_identity(enabled=True, expected=expected, channel=channel)
            if identity is None:
                raise ValueError("无法建立本地设备绑定。")
            self._identity = identity
            transport = open_loopback_desktop_https(
                enabled=True, identity=identity, channel=channel, port=port, ca_pem=self._ca,
                certfile=self._cert, keyfile=self._key, verify_delivery=self._gate.verify_delivery)
            launch = DesktopOutboundLaunch(enrolled.workspace, identity.peer, transport.endpoint, transport,
                                           settings.model_name, settings.model_port, staged_scope=stage)
            launch = select_local_outbound_workspace(enabled=True, launch=launch, db=db,
                                                     thread_id=settings.thread_id,
                                                     confirmed_thread_id=settings.thread_id)
            # Existing product Backend uses one private loopback server. The
            # optional model provider is reached only after exact native approval.
            from windows_launcher import Backend
            self._backend = Backend(db, 0, desktop_outbound=launch)
            self._backend.start()
            runtime = self._backend.desktop_outbound_owner
            self._review = runtime.prepare_review(settings.thread_id) if runtime is not None else None
            if self._review is None:
                raise ValueError("原生桌面未能确认这个对话。")
            return self._review
        except Exception:
            self._service.revoke()
            self._gate.revoke()
            if self._identity is not None:
                self._identity.revoke()
            if self._backend is not None:
                self._backend.close()
                self._backend = None
            return None

    def desktop_state(self, review):
        self._local()
        runtime = self._backend.desktop_outbound_owner if self._backend is not None else None
        return runtime.state(review) if runtime is not None and review is self._review else "ended"

    def approve_desktop(self, review, *, confirmed=False):
        self._local()
        runtime = self._backend.desktop_outbound_owner if self._backend is not None else None
        return (confirmed is True and runtime is not None and review is self._review
                and not self._stop.is_set() and runtime.approve(review, confirmed=True))

    def review_next(self, *, _terminal=None):
        """Run the existing trusted-console exact-operation review; default deny.

        Returns idle, queued, declined, or unavailable. 'queued' does not imply
        a model call, successful durable write, delivery or a phone receipt.
        _terminal is for an explicitly trusted native integration/test only.
        """
        self._local()
        if (self._operation_dialog is not None or self._stop.is_set()
                or self._stage is None or not self._stage.live()):
            return "unavailable"
        review = self._gate.take_review()
        if review is None:
            return "idle"
        try:
            grant = review_operation(self._authority, review, _terminal=_terminal)
        except Exception:
            grant = None
        return self._finish_operation_review(review, grant)

    def _finish_operation_review(self, review, grant):
        self._local()
        if grant is None:
            return "declined" if self._gate.decline(review, confirmed=True) else "unavailable"
        if self._stop.is_set() or self._stage is None or not self._stage.live():
            self._gate.revoke()
            return "unavailable"
        self._grant_deadline = grant.expires
        if not self._gate.admit(review, grant):
            self._gate.revoke()
            return "unavailable"
        return "queued"

    def review_next_dialog(self, *, enabled=False, parent=None, on_status=None):
        """Open an optional native review for the next pending operation only."""
        self._local()
        if (enabled is not True or (on_status is not None and not callable(on_status))
                or self._operation_dialog is not None or self._stop.is_set()
                or self._stage is None or not self._stage.live()):
            return None
        from mobile_native_operation_review_dialog import open_native_operation_review

        review = self._gate.take_review()
        if review is None:
            return None
        stage, phone = self._stage, self._selected
        settled = False

        def current(candidate):
            return (candidate is review and not self._stop.is_set() and stage is self._stage
                    and stage.live() and phone is self._selected)

        def result(candidate, grant):
            nonlocal settled
            if settled or candidate is not review:
                return
            settled = True
            self._operation_dialog = None
            status = self._finish_operation_review(review, grant)
            if on_status is not None:
                try:
                    on_status(status)
                except Exception:
                    # The observer reports state only. It must not change
                    # the consent decision or restart a queued operation.
                    pass

        dialog = open_native_operation_review(enabled=True, parent=parent, operator=self._authority,
                                              review=review, scope_current=current, on_result=result)
        if dialog is None:
            if not settled:
                # A disabled/unsupported viewer cannot keep a live grant.
                self._authority.confirm(review, confirmed=False)
                result(review, None)
            return None
        if not settled:
            self._operation_dialog = dialog
        return dialog

    def _close_operation_dialog(self):
        dialog, self._operation_dialog = self._operation_dialog, None
        if dialog is not None:
            dialog.close()

    def _monitor(self):
        # A lost desktop grant or idle completed operation also retires the
        # raw prompt kept by the native authority, even with no browser traffic.
        while not self._stop.wait(.20):
            stage, deadline = self._stage, self._grant_deadline
            if ((stage is not None and not stage.live())
                    or (deadline is not None and monotonic() >= deadline)):
                self._gate.revoke()
                break

    def close(self):
        self._local()
        if self._stop.is_set():
            return
        self._stop.set()
        self._close_operation_dialog()
        self._service.revoke()
        self._gate.revoke()
        self._watch.join()
        try:
            if self._identity is not None:
                self._identity.revoke()
            if self._backend is not None:
                self._backend.close()
        finally:
            try:
                self._service.close()
            finally:
                try:
                    self._owner.revoke_all(confirmed=True)
                finally:
                    self._pairing_db.close()

    def __enter__(self):
        self._local()
        return self

    def __exit__(self, *_):
        self.close()


def open_loopback_operator(*, enabled=False, confirmed=False, settings=None):
    """Trusted local entry, default off. Initial open does not enable any turn."""
    if enabled is not True or confirmed is not True:
        return None
    if (os.name != "posix" or type(settings) is not LoopbackOperatorSettings
            or not _valid_pin(settings.desktop_pin) or type(settings.thread_id) is not str
            or not _THREAD.fullmatch(settings.thread_id) or type(settings.coordinator_name) is not str
            or len(settings.coordinator_name) > 253 or not _DESKTOP_ORIGIN.fullmatch(settings.coordinator_name)
            or type(settings.coordinator_sha256) is not str or not _DIGEST.fullmatch(settings.coordinator_sha256)
            or not valid_outbound_model(settings.model_name, settings.model_port)):
        raise ValueError("需要明确的 POSIX 私有工作区、已登记设备及 TLS 配置。")
    workspace = _fresh_workspace(settings.workspace_directory, settings.thread_id)
    (relay_cert, relay_key, desktop_cert, desktop_key, phone_cert, phone_key,
     client_ca, server_ca) = _assets(settings)
    # Reserve a new separate pairing store; never reopen one from an earlier run.
    run = workspace[0].parent / ".operator-pairing"
    run.mkdir(mode=0o700)
    service = owner = pairing_db = None
    try:
        service = open_loopback_coordinator(enabled=True, confirmed=True, desktop_pin=settings.desktop_pin,
                    enrollment_directory=settings.enrollment_directory, server_name=settings.coordinator_name,
                    certfile=relay_cert, keyfile=relay_key, client_ca_pem=client_ca)
        if service is None:
            return None
        pairing_path = run / "pair.sqlite"
        sessions = MobileSessionStore(pairing_path, settings.desktop_pin.workspace)
        pairing_db = _anchor_pairing_wal(pairing_path)
        authority = open_native_operation_authority(enabled=True)
        bound = []

        def mount(endpoint, resolve):
            gate = open_quarantined_operations(enabled=True, resolve=resolve, operator=authority)
            pair, chat = open_coordinator_phone_adapter(enabled=True, endpoint=endpoint, sessions=sessions,
                                                        resolve=gate.resolve)
            bound.append((pair, gate))
            return pair, chat

        if not service.open_phone(confirmed=True, certfile=phone_cert, keyfile=phone_key, make_adapters=mount):
            return None
        (pair, gate), = bound
        owner = LoopbackOperator(settings, workspace, sessions, service, pair, gate, authority,
                                 (desktop_cert, desktop_key, server_ca), pairing_db)
        return owner
    finally:
        if owner is None:
            try:
                if service is not None:
                    service.close()
            finally:
                if pairing_db is not None:
                    pairing_db.close()

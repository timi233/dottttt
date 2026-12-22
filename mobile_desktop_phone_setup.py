"""Native desktop preflight for a future, separately approved phone listener.

Consumes the ordinary app's already-open store and its exact selected thread.
No Workbench, extra SQLite connection, listener, model traffic, pairing token,
certificate generation, trust-store import, network setting, or browser API.
Validated paths and the TLS fingerprint are transient owner-only evidence;
launch still needs revalidation, independent consent, and the actual bound port.
"""
from contextlib import ExitStack
from dataclasses import dataclass, field
from pathlib import Path
import os
import re
import sqlite3
import ssl
import stat

from assistant_store import AssistantStore
from mobile_loopback_text_provider import LoopbackMobileTextProvider
from mobile_private_phone_preflight import _verified_handshake


_LOOPBACK = "127.0.0.1"
_MODEL_URL = re.compile(r"http://127\.0\.0\.1:([1-9][0-9]{0,4})/v1/chat/completions")
_THREAD = re.compile(r"[a-f0-9]{32}")
_MAX_TLS_BYTES = 128 * 1024  # Same upper bound as the actual loopback host.
_REPARSE = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)


@dataclass(frozen=True, repr=False)
class DesktopPhoneContext:
    """Trusted values from the existing backend, not fields in a browser form."""
    assistant: AssistantStore
    workspace_db: str | Path
    selected_thread_id: str
    model: str | None
    model_url: str
    # Ordinary Unix preview only: never mistake a replacement at the same
    # pathname for the file observed when the native service started.
    unix_file_identity: tuple[int, int] | None = field(default=None, kw_only=True)


@dataclass(frozen=True, repr=False)
class DesktopPhoneTLSFiles:
    certificate: str | Path
    private_key: str | Path
    trust_bundle: str | Path


@dataclass(frozen=True)
class DesktopPhoneSetupView:
    state: str
    title: str
    detail: str
    tls_state: str
    destination_label: str = field(default="本机 HTTPS，端口尚未分配", init=False)
    pairing_state: str = field(default="not_started", init=False)


@dataclass(frozen=True, repr=False)
class PreparedDesktopPhoneSetup:
    """Evidence only. Not an authorization, launcher config, or durable setting."""
    workspace_db: Path
    thread_id: str
    model: str
    model_url: str
    tls_files: DesktopPhoneTLSFiles
    tls_version: str
    leaf_sha256: str
    _tls_file_stamps: tuple
    _workspace_file_identity: tuple
    tls_hostname: str = field(default=_LOOPBACK, init=False)
    port: None = field(default=None, init=False)


@dataclass(frozen=True)
class DesktopPhoneReadiness:
    """Operator-facing status only; no data or object that can start a host."""
    workspace_state: str
    title: str
    stopped_before_conversation: bool = field(default=False, kw_only=True)
    storage_stage: str | None = field(default=None, kw_only=True)
    pairing: str = "配对：未启动。本窗口没有可给手机使用的配对卡。"
    text: str = "手机续聊：Windows 安装版还没有能连接真机的入口，证书检查通过也不能连接。"
    attachments: str = "手机上传三份文件：尚不可用。桌面仍可处理支持的文本附件。"

    @property
    def detail(self):
        return "\n".join((self.pairing, self.text, self.attachments))


@dataclass(frozen=True)
class DesktopPhoneSetupResult:
    view: DesktopPhoneSetupView
    prepared: PreparedDesktopPhoneSetup | None = field(default=None, repr=False, compare=False)


_STATES = {
    "disabled": ("手机续聊尚未设置", "默认关闭。设置检查不会启动服务或配对设备。", "unchecked"),
    "confirm_conversation": ("先确认当前会话", "请在桌面上选定一个已有会话，再确认本次只检查这个会话。", "unchecked"),
    "local_model_required": ("需要现有的本机模型", "请先在桌面服务配置本机模型。这里不会连接模型或下载任何内容。", "unchecked"),
    "workspace_unavailable": ("当前会话或工作区不可用", "没有修改文件。请回到当前桌面会话再确认一次；工作区必须是现有私有本机目录。", "unchecked"),
    "tls_files_required": ("请选择已有的 TLS 文件", "需要证书、私钥、信任文件。可以用证书本身作为自签信任文件；不会导入系统信任。", "unchecked"),
    "tls_files_unavailable": ("TLS 文件不可用", "请选择本机普通文件，私钥须为所有者专用，且不能和证书、信任文件是同一个文件。", "not_verified"),
    "tls_not_verified": ("证书验证未通过", "请检查证书、私钥、信任文件是否匹配，以及证书是否包含本机地址 127.0.0.1。不会询问密钥口令。", "not_verified"),
    "changed_during_check": ("检查期间配置有变化", "未启动服务。请重新选择当前会话和 TLS 文件后再检查。", "not_verified"),
    "validated_local_only": ("本机准备检查通过", "证书已通过所选信任文件的检查。服务尚未启动、没有配对，也没有验证实体手机。", "offline_verified"),
}


def _result(state, prepared=None):
    title, detail, tls_state = _STATES[state]
    return DesktopPhoneSetupResult(DesktopPhoneSetupView(state, title, detail, tls_state), prepared)


def _raw_path(value):
    if not isinstance(value, (str, Path)):
        raise ValueError("expected existing local path")
    raw = os.fspath(value)
    if not 2 <= len(raw) <= 1024 or any(ord(c) < 32 or ord(c) == 127 for c in raw):
        raise ValueError("invalid local path")
    return raw


def _identity(info):
    return info.st_dev, info.st_ino


def _stamp(info):
    return (*_identity(info), info.st_mode, info.st_uid, info.st_nlink,
            info.st_size, info.st_mtime_ns, info.st_ctime_ns)


class _LocalPaths:
    def __init__(self, stack):
        self._stack = stack
        self._win = self._sid = None
        self._win_roots = set()

    def _windows_path(self, raw, *, directory, private):
        from mobile_windows_private_acl import _DIRECTORY, _Native, _local_shape, _private_sddl

        root, components = _local_shape(raw)
        if self._win is None:
            self._win = _Native()
        api = self._win
        if root.lower() not in self._win_roots:
            # Refuse UNC, mapped/non-NTFS/removable volumes before opening paths.
            if not api.fixed_ntfs(root):
                raise ValueError("local fixed NTFS required")
            self._win_roots.add(root.lower())
        walked = root
        for index in range(len(components) + 1):
            final = index == len(components)
            # Native handles disallow rename/delete until the complete offline
            # proof is finished. Do not follow a single intermediate reparse.
            handle = api.open(walked, read_acl=final and private)
            self._stack.callback(api.close, handle)
            attrs, links = api.info(handle)
            if attrs & _REPARSE or bool(attrs & _DIRECTORY) != (directory or not final):
                raise ValueError("links and reparse points are not local setup files")
            if final:
                if not directory and links != 1:
                    raise ValueError("hard-linked setup file")
                if private:
                    if self._sid is None:
                        self._sid = api.user_sid()
                    if not _private_sddl(api.sddl(handle), self._sid, directory=directory):
                        raise ValueError("private owner ACL required")
            else:
                walked = walked + ("" if index == 0 else "\\") + components[index]
        path = Path(raw)
        if path != path.resolve(strict=True):
            raise ValueError("canonical local path required")
        return path, path.lstat()

    def _posix_path(self, raw, *, directory, private):
        parts = raw.split("/")
        if parts[0] or len(parts) > 65 or any(not part or part in (".", "..") for part in parts[1:]):
            raise ValueError("canonical absolute local path required")
        path = Path("/")
        for index, component in enumerate(parts[1:], start=1):
            path /= component
            info = path.lstat()
            final = index + 1 == len(parts)
            if not (stat.S_ISDIR(info.st_mode) if directory or not final else stat.S_ISREG(info.st_mode)):
                raise ValueError("links and special files are not allowed")
        if info.st_uid != os.geteuid() or (not directory and info.st_nlink != 1):
            raise ValueError("owner's local file required")
        if stat.S_IMODE(info.st_mode) & (0o077 if private else 0o022):
            raise ValueError("setup files must not be writable by other users")
        return path, info

    def check(self, value, *, directory=False, private=False):
        raw = _raw_path(value)
        if os.name == "nt":
            return self._windows_path(raw, directory=directory, private=private)
        return self._posix_path(raw, directory=directory, private=private)

    def tls(self, selection, code_root):
        # Resolve no request sources. TLS paths must be provided deliberately
        # and live outside the shipped program directory.
        files = tuple(self.check(item, private=(index == 1 or os.name == "nt"))
                      for index, item in enumerate((selection.certificate, selection.private_key,
                                                   selection.trust_bundle)))
        for path, info in files:
            if (not stat.S_ISREG(info.st_mode) or not 1 <= info.st_size <= _MAX_TLS_BYTES
                    or path == code_root or code_root in path.parents):
                raise ValueError("bounded regular TLS assets required outside app directory")
        if _identity(files[1][1]) in (_identity(files[0][1]), _identity(files[2][1])):
            raise ValueError("private key must be separate")
        return files


def _current_thread_exists(context, path):
    # Use only the main database identity and existence of the exact selected
    # row. Do not open another DB or read a title, content, or attachment.
    with context.assistant._tx():
        db = context.assistant._db
        filename = next((row["file"] for row in db.execute("PRAGMA database_list") if row["name"] == "main"), "")
        if not filename or os.path.normcase(filename) != os.path.normcase(str(path)):
            return False
        return db.execute("SELECT 1 FROM assistant_threads WHERE id=?", (context.selected_thread_id,)).fetchone() is not None


def _offline_tls(cert, key, trust):
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.minimum_version = ssl.TLSVersion.TLSv1_2

    def reject_password():
        raise ValueError("password protected key is not a setup input")

    server.load_cert_chain(cert, key, password=reject_password)
    client = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    client.minimum_version = ssl.TLSVersion.TLSv1_2
    client.verify_mode = ssl.CERT_REQUIRED
    client.check_hostname = True
    client.hostname_checks_common_name = False
    client.load_verify_locations(cafile=trust)
    return _verified_handshake(server, client, _LOOPBACK)


def _confirmed(context, confirmed_thread_id):
    return (type(context) is DesktopPhoneContext and type(context.selected_thread_id) is str
            and _THREAD.fullmatch(context.selected_thread_id) is not None and type(confirmed_thread_id) is str
            and confirmed_thread_id == context.selected_thread_id)


class _WorkspacePathUnverified(ValueError):
    """The local file or directory check failed before any conversation lookup."""

    def __init__(self, stage):
        # Fixed stage only. No pathname, underlying OSError, SID or ACL detail.
        super().__init__(stage)
        self.stage = stage


def _check_workspace(paths, context):
    if type(context.assistant) is not AssistantStore:
        raise ValueError("expected existing local store")
    try:
        raw = _raw_path(context.workspace_db)
        directory, directory_info = paths.check(Path(raw).parent, directory=True, private=True)
    except (OSError, TypeError, ValueError, RuntimeError):
        # Establish the directory boundary first. A failure here never inspects
        # the primary file (even its metadata), SQLite, or the selected row.
        raise _WorkspacePathUnverified("directory") from None
    try:
        path, info = paths.check(raw, private=os.name == "nt" or context.unix_file_identity is not None)
        if context.unix_file_identity is not None and _identity(info) != context.unix_file_identity:
            raise ValueError("workspace changed since launch")
        if path.parent != directory:
            raise ValueError("workspace directory changed")
    except (OSError, TypeError, ValueError, RuntimeError):
        raise _WorkspacePathUnverified("database") from None
    if os.name != "nt":
        # Windows keeps the reviewed directory open without delete sharing.
        # POSIX has no such hold here; keep the original post-file directory
        # check as well, and require the same directory before reading SQLite.
        _, after_directory = paths.check(directory, directory=True, private=True)
        if _identity(after_directory) != _identity(directory_info):
            raise ValueError("workspace directory changed")
    if not _current_thread_exists(context, path) or _identity(path.lstat()) != _identity(info):
        raise ValueError("workspace or conversation changed")
    return path, info


def check_desktop_phone_readiness(*, enabled=False, context=None, confirmed_thread_id=None):
    """Read-only ordinary desktop setup check, not an approval or a live route probe."""
    if enabled is not True:
        return DesktopPhoneReadiness("unchecked", "尚未检查本机工作区")
    if not _confirmed(context, confirmed_thread_id):
        return DesktopPhoneReadiness("not_confirmed", "请先确认选中的现有会话")
    with ExitStack() as held:
        try:
            _check_workspace(_LocalPaths(held), context)
        except _WorkspacePathUnverified as failure:
            return DesktopPhoneReadiness("unavailable", "未能确认本机工作区是否私有",
                                         stopped_before_conversation=True, storage_stage=failure.stage)
        except (OSError, sqlite3.Error, TypeError, ValueError, RuntimeError):
            return DesktopPhoneReadiness("unavailable", "未能核对当前会话和私有工作区")
    return DesktopPhoneReadiness("local_scope_only", "已核对当前会话和工作区，尚不能连接手机")


def check_desktop_phone_setup(*, enabled=False, context=None, confirmed_thread_id=None, tls_files=None):
    """Return safe native UI text and, if checked, non-operational owner evidence."""
    if enabled is not True:
        return _result("disabled")
    if not _confirmed(context, confirmed_thread_id):
        return _result("confirm_conversation")
    match = _MODEL_URL.fullmatch(context.model_url) if type(context.model_url) is str else None
    try:
        # Constructor validates the existing config; the adapter is not invoked.
        if match is None:
            raise ValueError
        LoopbackMobileTextProvider(context.model, int(match[1]), enabled=False)
    except ValueError:
        return _result("local_model_required")
    with ExitStack() as held:
        paths = _LocalPaths(held)
        try:
            path, db = _check_workspace(paths, context)
        except _WorkspacePathUnverified:
            return DesktopPhoneSetupResult(DesktopPhoneSetupView(
                "workspace_unavailable", "未能确认本机工作区是否私有",
                "未检查会话和证书。可以返回桌面继续使用，不用重选会话、更换证书或修改工作区。", "unchecked"))
        except (OSError, sqlite3.Error, TypeError, ValueError, RuntimeError):
            return _result("workspace_unavailable")
        if type(tls_files) is not DesktopPhoneTLSFiles:
            return _result("tls_files_required")
        try:
            code_root = Path(__file__).resolve().parent
            before = paths.tls(tls_files, code_root)
        except (OSError, TypeError, ValueError, RuntimeError):
            return _result("tls_files_unavailable")
        cert, key, trust = (p for p, _ in before)
        try:
            version, leaf = _offline_tls(cert, key, trust)
        except (OSError, TypeError, ValueError):
            return _result("tls_not_verified")
        try:
            after = paths.tls(tls_files, code_root)
            previous_stamps, current_stamps = (tuple(_stamp(info) for _, info in samples) for samples in (before, after))
            if (previous_stamps != current_stamps or _identity(path.lstat()) != _identity(db)
                    or not _current_thread_exists(context, path)):
                return _result("changed_during_check")
        except (OSError, sqlite3.Error, TypeError, ValueError, RuntimeError):
            return _result("changed_during_check")
        return _result("validated_local_only", PreparedDesktopPhoneSetup(path, context.selected_thread_id,
            context.model, context.model_url, DesktopPhoneTLSFiles(cert, key, trust), version, leaf,
            current_stamps, _identity(db)))

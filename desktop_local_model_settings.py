"""Optional next-launch model preference; never contacts the model or starts it."""
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
from secrets import token_hex
import stat
import tempfile

# Reuse the fixed-volume, non-reparse, single-link and owner ACL proof.
from mobile_desktop_phone_setup import _LocalPaths


DEFAULT_MODEL_URL = "http://127.0.0.1:11434/v1/chat/completions"
_FOLDER, _FILENAME, _MAX_BYTES = "model-preferences", "startup-v1.json", 512
_TOKEN = r"[A-Za-z0-9](?:[A-Za-z0-9_.-]{0,62}[A-Za-z0-9])?"
_NAME = re.compile(rf"{_TOKEN}(?:/{_TOKEN})?(?::{_TOKEN})?", re.ASCII)
_PORT = re.compile(r"[1-9][0-9]{0,4}", re.ASCII)
_KEY_LIKE = re.compile(r"(?:sk[-_]|rk[-_]|hf_|gh[pousr]_|xox[baprs]-|AKIA[0-9A-Z]{16}$)", re.I)


@dataclass(frozen=True, repr=False)
class ModelSetting:
    name: str
    port: int
    attachment_review_mode: str = "off"

    @property
    def url(self):
        return f"http://127.0.0.1:{self.port}/v1/chat/completions"


@dataclass(frozen=True, repr=False)
class SavedModelSetting:
    status: str
    selection: ModelSetting | None = None
    revision: str | None = None


@dataclass(frozen=True, repr=False)
class ModelLaunch:
    name: str | None
    url: str
    source: str
    attachment_review_mode: str = "off"


def preview_model_setting(*, enabled, name, port, assistant_port, attachment_review_mode="off"):
    if type(enabled) is not bool or type(assistant_port) is not int:
        raise ValueError("无法检查本机模型设置。")
    if type(attachment_review_mode) is not str or attachment_review_mode not in ("off", "json", "gbnf"):
        raise ValueError("请选择列表中的附件问答模式。")
    if not enabled:
        return None
    if (type(name) is not str or not 1 <= len(name) <= 96 or _NAME.fullmatch(name) is None
            or _KEY_LIKE.match(name)):
        raise ValueError("请输入模型服务显示的名称，不要输入访问密钥、网址或文件路径。")
    if type(port) is not str or _PORT.fullmatch(port) is None or not 1 <= int(port) <= 65535:
        raise ValueError("端口应为 1 到 65535 的整数，例如 11434。")
    if int(port) == assistant_port:
        raise ValueError("模型端口不能与当前助理端口相同。请核对模型服务显示的端口。")
    return ModelSetting(name, int(port), attachment_review_mode)


def choose_model_launch(prefs, *, assistant_port, cli_model, cli_url):
    """An explicit flag takes precedence without changing previous CLI parsing."""
    if cli_model is not None or cli_url is not None:
        return ModelLaunch(cli_model, DEFAULT_MODEL_URL if cli_url is None else cli_url, "cli")
    saved = prefs.load()
    if saved.selection is not None and saved.selection.port != assistant_port:
        return ModelLaunch(saved.selection.name, saved.selection.url, "saved",
                           saved.selection.attachment_review_mode)
    source = "port_conflict" if saved.selection is not None else saved.status
    return ModelLaunch(None, DEFAULT_MODEL_URL, source)


def _unique_pairs(rows):
    result = {}
    for key, value in rows:
        if key in result:
            raise ValueError("duplicate model preference key")
        result[key] = value
    return result


def _decode(raw):
    value = json.loads(raw, object_pairs_hook=_unique_pairs)
    if type(value) is not dict or type(value.get("version")) is not int or value["version"] not in (1, 2):
        raise ValueError("unknown model preference format")
    v2 = value["version"] == 2
    if not v2 and set(value) == {"version", "mode"} and value["mode"] == "offline":
        return None
    keys = {"version", "mode", "model", "port"}
    if v2:
        keys.add("attachment_review_mode")
    if set(value) != keys or value["mode"] != "local" or type(value["port"]) is not int:
        raise ValueError("invalid model preference")
    return preview_model_setting(enabled=True, name=value["model"], port=str(value["port"]), assistant_port=0,
                                 attachment_review_mode=value.get("attachment_review_mode", "off"))


def _encode(selection):
    value = {"version": 1, "mode": "offline"}
    if selection is not None:
        if type(selection) is not ModelSetting or type(selection.port) is not int:
            raise ValueError("expected checked local model")
        value.update(mode="local", model=selection.name, port=selection.port)
        if selection.attachment_review_mode != "off":
            value.update(version=2, attachment_review_mode=selection.attachment_review_mode)
    raw = json.dumps(value, ensure_ascii=True, separators=(",", ":")).encode("ascii") + b"\n"
    if len(raw) > _MAX_BYTES or _decode(raw) != selection:
        raise ValueError("invalid local model preference")
    return raw


@contextmanager
def _windows_creation_acl(*, directory):
    """Descriptor used at creation only; never modify an existing object's ACL."""
    import ctypes as c
    from ctypes import wintypes as w
    from mobile_windows_private_acl import _Native, _SID, _bind

    sid = _Native().user_sid()
    if _SID.fullmatch(sid) is None:
        raise ValueError("unknown Windows owner identity")

    class SecurityAttributes(c.Structure):
        _fields_ = [("length", w.DWORD), ("descriptor", c.c_void_p), ("inherit_handle", w.BOOL)]

    kernel = c.WinDLL("kernel32", use_last_error=True)
    security = c.WinDLL("advapi32", use_last_error=True)
    convert = _bind(security, "ConvertStringSecurityDescriptorToSecurityDescriptorW", w.BOOL,
                    w.LPCWSTR, w.DWORD, c.POINTER(c.c_void_p), c.POINTER(w.DWORD))
    free = _bind(kernel, "LocalFree", c.c_void_p, c.c_void_p)
    inherit = "OICI" if directory else ""
    desc = c.c_void_p()
    # Directory inheritance supplies permissions, not the owner of a
    # separately created file. A Windows creation token can default to an
    # Administrators-group owner even when TokenUser is the actual owner.
    text = f"O:{sid}D:P(A;{inherit};FA;;;{sid})(A;{inherit};FA;;;SY)"
    if not convert(text, 1, c.byref(desc), None):
        raise c.WinError(c.get_last_error())
    try:
        attrs = SecurityAttributes(c.sizeof(SecurityAttributes), desc, False)
        yield c, w, kernel, _bind, attrs
    finally:
        free(desc)


def _new_private_folder(path):
    if os.name != "nt":
        os.mkdir(path, 0o700)
        return
    with _windows_creation_acl(directory=True) as (c, w, kernel, bind, attrs):
        create = bind(kernel, "CreateDirectoryW", w.BOOL, w.LPCWSTR, c.POINTER(type(attrs)))
        if not create(os.fspath(path), c.byref(attrs)):
            raise c.WinError(c.get_last_error())


def _windows_new_stage(path):
    """Only CREATE_NEW of our random, already-pinned private-directory child."""
    import msvcrt

    with _windows_creation_acl(directory=False) as (c, w, kernel, bind, attrs):
        create = bind(kernel, "CreateFileW", w.HANDLE, w.LPCWSTR, w.DWORD, w.DWORD,
                      c.POINTER(type(attrs)), w.DWORD, w.DWORD, w.HANDLE)
        close = bind(kernel, "CloseHandle", w.BOOL, w.HANDLE)
        # GENERIC_WRITE + FILE_READ_ATTRIBUTES, no share, CREATE_NEW, and
        # do not follow a reparse point. An existing leaf is never reopened.
        handle = create(os.fspath(path), 0x40000080, 0, c.byref(attrs), 1, 0x00200080, None)
        if handle is None or handle == c.c_void_p(-1).value:
            raise c.WinError(c.get_last_error())
        try:
            # Ownership transfers to the descriptor on success. It remains
            # open through the write+flush+fsync in the usual save flow.
            return msvcrt.open_osfhandle(handle, os.O_WRONLY | os.O_BINARY | os.O_NOINHERIT)
        except BaseException:
            close(handle)
            # No bytes written. Leave an unadopted empty file rather than
            # remove a path whose original descriptor identity is unproven.
            raise


def _new_stage(folder):
    if os.name == "nt":
        path = folder / (".startup-" + token_hex(12))
        return _windows_new_stage(path), path
    fd, path = tempfile.mkstemp(prefix=".startup-", dir=folder)
    return fd, Path(path)


def _stage_identity(info):
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or not info.st_ino or getattr(info, "st_file_attributes", 0) & 0x400):
        raise ValueError("unproven model preference staging file")
    return info.st_dev, info.st_ino


def _remove_original_stage(path, identity):
    if identity is None:
        return
    try:
        if _stage_identity(path.lstat()) == identity:
            path.unlink()
    except FileNotFoundError:
        pass  # A successful publication moved the same file to the final name.
    except ValueError:
        pass  # Never remove a changed, aliased or reparse-point path.


def _is_missing(error):
    # Only the fixed leaf may be missing; its parents were opened and checked.
    return isinstance(error, FileNotFoundError) and (os.name != "nt" or getattr(error, "winerror", None) == 2)


class _SettingsChanged(ValueError):
    pass


class LocalModelPreferences:
    """Native owner path only. No other config, OS or model state is changed."""
    def __init__(self, app_data):
        self._data = app_data

    @contextmanager
    def _folder(self, *, create=False):
        with ExitStack() as pins:
            paths = _LocalPaths(pins)
            parent, _ = paths.check(self._data, directory=True)
            folder = parent / _FOLDER
            try:
                checked, _ = paths.check(folder, directory=True, private=True)
            except OSError as exc:
                if not _is_missing(exc):
                    raise
                if not create:
                    yield None
                    return
                _new_private_folder(folder)
                checked, _ = paths.check(folder, directory=True, private=True)
            yield checked

    @staticmethod
    def _read(folder):
        if folder is None:
            return SavedModelSetting("missing")
        path = folder / _FILENAME
        with ExitStack() as pins:
            try:
                verified, info = _LocalPaths(pins).check(path, private=True)
            except OSError as exc:
                if not _is_missing(exc):
                    raise
                return SavedModelSetting("missing")
            if not stat.S_ISREG(info.st_mode) or not 1 <= info.st_size <= _MAX_BYTES:
                return SavedModelSetting("invalid")
            with verified.open("rb") as fh:
                raw = fh.read(_MAX_BYTES + 1)
        if len(raw) != info.st_size or len(raw) > _MAX_BYTES:
            return SavedModelSetting("invalid")
        try:
            setting = _decode(raw)
        except (UnicodeError, ValueError, RecursionError):
            return SavedModelSetting("invalid")
        return SavedModelSetting("configured" if setting else "offline", setting,
                                 hashlib.sha256(raw).hexdigest())

    def load(self):
        try:
            with self._folder() as folder:
                return self._read(folder)
        except (OSError, TypeError, ValueError, AttributeError):
            return SavedModelSetting("unavailable")

    def save(self, selection, *, checked, confirmed):
        if (confirmed is not True or type(checked) is not SavedModelSetting
                or checked.status not in {"missing", "configured", "offline"}):
            raise ValueError("未保存。只有明确确认、且原设置可核对，才会保存。")
        raw = _encode(selection)
        try:
            with self._folder(create=True) as folder:
                if self._read(folder) != checked:
                    raise _SettingsChanged("设置已变化。未覆盖，请关闭后重新打开设置。")
                fd, stage = _new_stage(folder)
                identity = None
                try:
                    identity = _stage_identity(os.fstat(fd))
                    with os.fdopen(fd, "wb") as output:
                        fd = None  # This file object now owns the open descriptor.
                        output.write(raw)
                        output.flush()
                        os.fsync(output.fileno())
                    with ExitStack() as pins:
                        _, staged = _LocalPaths(pins).check(stage, private=True)
                        if _stage_identity(staged) != identity:
                            raise ValueError("staging identity changed")
                        if self._read(folder) != checked:
                            raise _SettingsChanged("设置已变化。未覆盖，请关闭后重新打开设置。")
                    # Same-volume publication; parent is still pinned and
                    # private, and this process owns the app workspace lock.
                    # First creation on Windows refuses an unexpected target.
                    target = folder / _FILENAME
                    if os.name == "nt" and checked.status == "missing":
                        os.rename(stage, target)
                    else:
                        os.replace(stage, target)
                finally:
                    if fd is not None:
                        os.close(fd)
                    _remove_original_stage(stage, identity)
        except _SettingsChanged:
            raise
        except (OSError, ValueError, TypeError, AttributeError):
            raise ValueError("未保存。无法安全写入本机设置；当前服务不会变更。") from None


# Ordinary *one-message* text chooser. Nothing here configures startup, grants
# a turn, probes a port or reads the attachment/global settings above.
_TEXT_FOLDER = "native-text-endpoint"


@dataclass(frozen=True, slots=True, repr=False)
class NativeTextEndpoint:
    name: str
    port: int


@dataclass(frozen=True, slots=True, repr=False)
class NativeTextEndpointSnapshot:
    status: str
    selection: NativeTextEndpoint | None
    revision: str | None
    _adapter: object  # Compare only against a snapshot of this mounted owner.


def preview_native_text_endpoint(name, port, assistant_port):
    """Validate a plain text-model alias and numeric local port, without I/O."""
    if type(assistant_port) is not int or not 0 <= assistant_port <= 65535 or type(port) not in (str, int):
        raise ValueError("请输入有效的本机端口。")
    value = preview_model_setting(enabled=True, name=name, port=str(port), assistant_port=assistant_port)
    if any(_KEY_LIKE.match(part) or part.startswith(("AIza", "GOCSPX-", "ASIA"))
           for part in re.split("[/:]", value.name)):
        raise ValueError("请填写模型名称，不要填写访问密钥。")
    return NativeTextEndpoint(value.name, value.port)


def _text_private(info, folder):
    return (info.st_ino != 0 and info.st_uid == os.geteuid()
            and stat.S_IMODE(info.st_mode) == (0o700 if folder else 0o600)
            and (stat.S_ISDIR(info.st_mode) if folder else stat.S_ISREG(info.st_mode) and info.st_nlink == 1))


def _text_stamp(info):
    return (info.st_dev, info.st_ino, info.st_uid, info.st_mode, info.st_nlink, info.st_size,
            info.st_mtime_ns, info.st_ctime_ns)


class NativeTextEndpointProfile:
    """A preference, never a sending permission. Normal writers serialize on
    the private workspace directory and CAS the selected leaf. This is not a
    defense against a malicious program running as the same OS account.
    """
    def __init__(self, app_data, *, assistant_port, alive, workspace_db):
        import sys
        self._data, db = Path(app_data), Path(workspace_db)
        if (sys.platform not in ("linux", "darwin") or not self._data.is_absolute()
                or ".." in self._data.parts or self._data != db.parent or not db.name
                or type(assistant_port) is not int or not 1 <= assistant_port <= 65535 or not callable(alive)):
            raise ValueError("无法绑定本次私有工作区。")
        self._port, self._alive, self._key = assistant_port, alive, object()
        self._name = "selection-v1-" + hashlib.sha256(os.fsencode(db.name)).hexdigest() + ".json"

    def _snapshot(self, status, value=None, revision=None):
        return NativeTextEndpointSnapshot(status, value, revision, self._key)

    def _check(self, parent, folder=None):
        if (self._alive() is not True or self._data.resolve(strict=True) != self._data
                or not _text_private(p := os.fstat(parent), True) or not os.path.samestat(p, self._data.lstat())):
            raise ValueError("工作区已关闭或变化。")
        if folder is not None:
            info = os.fstat(folder)
            if not _text_private(info, True) or not os.path.samestat(
                    info, os.stat(_TEXT_FOLDER, dir_fd=parent, follow_symlinks=False)):
                raise ValueError("模型选择目录已变化。")

    @contextmanager
    def _access(self, *, write):
        import fcntl  # A Unix-only operation; importing this module on Windows still works.
        if self._alive() is not True or self._data.resolve(strict=True) != self._data:
            raise ValueError("无法核对工作区。")
        with ExitStack() as stack:
            parent = os.open(self._data, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            stack.callback(os.close, parent)
            self._check(parent)
            fcntl.flock(parent, (fcntl.LOCK_EX if write else fcntl.LOCK_SH) | fcntl.LOCK_NB)
            def open_folder():
                fd = os.open(_TEXT_FOLDER, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
                stack.callback(os.close, fd)
                self._check(parent, fd)
                return fd
            try:
                folder = open_folder()
            except FileNotFoundError:
                self._check(parent)
                # Only a genuinely absent fixed child counts as "missing".
                try:
                    os.stat(_TEXT_FOLDER, dir_fd=parent, follow_symlinks=False)
                except FileNotFoundError:
                    folder = None
                else:
                    raise ValueError("模型选择目录已变化。")
            yield parent, folder, open_folder

    def _read(self, parent, folder):
        self._check(parent, folder)
        if folder is None:
            return self._snapshot("missing", revision="no-directory")
        dir_info = os.fstat(folder)
        folder_id = (dir_info.st_dev, dir_info.st_ino)
        try:
            before = os.stat(self._name, dir_fd=folder, follow_symlinks=False)
        except FileNotFoundError:
            return self._snapshot("missing", revision=f"{folder_id}:absent")
        if not _text_private(before, False):
            raise ValueError("不是私有普通文件。")
        if not 1 <= before.st_size <= _MAX_BYTES:
            return self._snapshot("invalid")
        raw_fd = os.open(self._name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
        with os.fdopen(raw_fd, "rb") as stream:
            if _text_stamp(os.fstat(raw_fd)) != _text_stamp(before):
                raise ValueError("模型选择已变化。")
            raw = stream.read(_MAX_BYTES + 1)
            if (len(raw) != before.st_size or _text_stamp(os.fstat(raw_fd)) != _text_stamp(before)
                    or _text_stamp(os.stat(self._name, dir_fd=folder, follow_symlinks=False)) != _text_stamp(before)):
                raise ValueError("模型选择已变化。")
        self._check(parent, folder)
        revision = hashlib.sha256(repr((folder_id, _text_stamp(before))).encode("ascii") + raw).hexdigest()
        try:
            row = json.loads(raw.decode("ascii"), object_pairs_hook=_unique_pairs)
            if type(row) is not dict or type(row.get("version")) is not int or row["version"] != 1:
                raise ValueError()
            if set(row) == {"version"}:
                return self._snapshot("cleared", revision=revision)
            if set(row) != {"version", "model", "port"} or type(row["port"]) is not int:
                raise ValueError()
            # A different port chosen by today's app does not corrupt the
            # old selection. The real consent gate still checks today's port.
            val = preview_native_text_endpoint(row["model"], row["port"], 0)
            return self._snapshot("saved", val, revision)
        except (UnicodeError, ValueError, TypeError, RecursionError):
            return self._snapshot("invalid")

    def load(self):
        try:
            with self._access(write=False) as (parent, folder, _):
                return self._read(parent, folder)
        except (OSError, ValueError, RuntimeError):
            return self._snapshot("unavailable")

    def save(self, name, port, *, checked, confirmed):
        return self._change(preview_native_text_endpoint(name, port, self._port), checked, confirmed)

    def clear(self, *, checked, confirmed):
        return self._change(None, checked, confirmed)

    def _change(self, selected, checked, confirmed):
        if (confirmed is not True or type(checked) is not NativeTextEndpointSnapshot
                or checked._adapter is not self._key or checked.status not in ("saved", "missing", "cleared")):
            raise ValueError("请先核对原选择并明确确认。")
        record = {"version": 1}
        if selected is not None:
            record.update(model=selected.name, port=selected.port)
        data = (json.dumps(record, ensure_ascii=True, separators=(",", ":")) + "\n").encode("ascii")
        try:
            with self._access(write=True) as (parent, folder, open_folder):
                current = self._read(parent, folder)
                if current != checked:
                    raise _SettingsChanged("模型选择已变化，请重新核对。")
                if current.selection == selected:
                    return current  # No file/side effect to create for an empty clear.
                if folder is None:
                    os.mkdir(_TEXT_FOLDER, mode=0o700, dir_fd=parent)
                    folder = open_folder()
                    current = self._read(parent, folder)
                    if current.status != "missing":
                        raise _SettingsChanged("模型选择目录已变化，请重新核对。")
                stage = ".selection-" + token_hex(12)
                fd = os.open(stage, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                             mode=0o600, dir_fd=folder)
                held = os.fstat(fd)
                try:
                    if not _text_private(held, False) or os.write(fd, data) != len(data):
                        raise ValueError("暂存失败。")
                    os.fsync(fd)
                    if (self._read(parent, folder) != current or
                            not os.path.samestat(held, os.stat(stage, dir_fd=folder, follow_symlinks=False))):
                        raise _SettingsChanged("模型选择已变化，请重新核对。")
                    self._check(parent, folder)
                    if current.status == "missing":
                        # Initial creation must not replace an intervening leaf.
                        os.link(stage, self._name, src_dir_fd=folder, dst_dir_fd=folder, follow_symlinks=False)
                        os.unlink(stage, dir_fd=folder)
                    else:
                        os.replace(stage, self._name, src_dir_fd=folder, dst_dir_fd=folder)
                    os.fsync(folder)
                finally:
                    try:
                        if os.path.samestat(held, os.stat(stage, dir_fd=folder, follow_symlinks=False)):
                            os.unlink(stage, dir_fd=folder)
                    except FileNotFoundError:
                        pass
                    finally:
                        os.close(fd)
                after = self._read(parent, folder)
                if after.status != ("cleared" if selected is None else "saved") or after.selection != selected:
                    raise ValueError("无法确认保存结果。")
                return after
        except _SettingsChanged:
            raise
        except (OSError, ValueError, RuntimeError):
            raise ValueError("无法确认保存结果。请重新打开核对；未授予任何发送权限。") from None

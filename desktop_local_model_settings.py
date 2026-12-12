"""Optional next-launch model preference; never contacts the model or starts it."""
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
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


def preview_model_setting(*, enabled, name, port, assistant_port):
    if type(enabled) is not bool or type(assistant_port) is not int:
        raise ValueError("无法检查本机模型设置。")
    if not enabled:
        return None
    if (type(name) is not str or not 1 <= len(name) <= 96 or _NAME.fullmatch(name) is None
            or _KEY_LIKE.match(name)):
        raise ValueError("请输入模型服务显示的名称，不要输入访问密钥、网址或文件路径。")
    if type(port) is not str or _PORT.fullmatch(port) is None or not 1 <= int(port) <= 65535:
        raise ValueError("端口应为 1 到 65535 的整数，例如 11434。")
    if int(port) == assistant_port:
        raise ValueError("模型端口不能与当前助理端口相同。请核对模型服务显示的端口。")
    return ModelSetting(name, int(port))


def choose_model_launch(prefs, *, assistant_port, cli_model, cli_url):
    """An explicit flag takes precedence without changing previous CLI parsing."""
    if cli_model is not None or cli_url is not None:
        return ModelLaunch(cli_model, DEFAULT_MODEL_URL if cli_url is None else cli_url, "cli")
    saved = prefs.load()
    if saved.selection is not None and saved.selection.port != assistant_port:
        return ModelLaunch(saved.selection.name, saved.selection.url, "saved")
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
    if type(value) is not dict or type(value.get("version")) is not int or value["version"] != 1:
        raise ValueError("unknown model preference format")
    if set(value) == {"version", "mode"} and value["mode"] == "offline":
        return None
    if (set(value) != {"version", "mode", "model", "port"} or value["mode"] != "local"
            or type(value["port"]) is not int):
        raise ValueError("invalid model preference")
    return preview_model_setting(enabled=True, name=value["model"], port=str(value["port"]), assistant_port=0)


def _encode(selection):
    value = {"version": 1, "mode": "offline"}
    if selection is not None:
        if type(selection) is not ModelSetting or type(selection.port) is not int:
            raise ValueError("expected checked local model")
        value.update(mode="local", model=selection.name, port=selection.port)
    raw = json.dumps(value, ensure_ascii=True, separators=(",", ":")).encode("ascii") + b"\n"
    if len(raw) > _MAX_BYTES or _decode(raw) != selection:
        raise ValueError("invalid local model preference")
    return raw


def _new_private_folder(path):
    if os.name != "nt":
        os.mkdir(path, 0o700)
        return
    # Create, never retrofit, a protected DACL for our one new directory.
    # Its child files inherit access for the current user and SYSTEM only.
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
    create = _bind(kernel, "CreateDirectoryW", w.BOOL, w.LPCWSTR, c.POINTER(SecurityAttributes))
    free = _bind(kernel, "LocalFree", c.c_void_p, c.c_void_p)
    desc = c.c_void_p()
    if not convert(f"O:{sid}D:P(A;OICI;FA;;;{sid})(A;OICI;FA;;;SY)", 1, c.byref(desc), None):
        raise c.WinError(c.get_last_error())
    try:
        attrs = SecurityAttributes(c.sizeof(SecurityAttributes), desc, False)
        if not create(os.fspath(path), c.byref(attrs)):
            raise c.WinError(c.get_last_error())
    finally:
        free(desc)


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
                fd, stage = tempfile.mkstemp(prefix=".startup-", dir=folder)
                try:
                    with os.fdopen(fd, "wb") as output:
                        output.write(raw)
                        output.flush()
                        os.fsync(output.fileno())
                    with ExitStack() as pins:
                        _LocalPaths(pins).check(stage, private=True)
                    if self._read(folder) != checked:
                        raise _SettingsChanged("设置已变化。未覆盖，请关闭后重新打开设置。")
                    # Same-volume replace after staging complete bytes. Parent
                    # remains pinned; the running app already owns its one
                    # workspace lock. Foreign users cannot write this folder.
                    os.replace(stage, folder / _FILENAME)
                finally:
                    if os.path.exists(stage):
                        os.unlink(stage)
        except _SettingsChanged:
            raise
        except (OSError, ValueError, TypeError, AttributeError):
            raise ValueError("未保存。无法安全写入本机设置；当前服务不会变更。") from None

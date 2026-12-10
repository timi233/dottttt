"""Read-only NTFS privacy check for a trusted app's dedicated mobile directory.

This is a conservative ACL policy, not a general Windows effective-access
calculator. It never changes permissions, relies on a local trusted workspace
parent, and is a point-in-time check rather than a lifetime lease. It checks
the directory plus the four fixed SQLite entries, not another person's data.
"""
from contextlib import ExitStack
import ctypes as C
from ctypes import wintypes as W
import os
import re


_ENTRY_NAMES = ("sessions.sqlite", "sessions.sqlite-journal", "sessions.sqlite-wal",
                "sessions.sqlite-shm")
_SID = re.compile(r"S-1-[0-9]+(?:-[0-9]+){1,15}")
_ACL = re.compile(r"O:([^:;()]+)D:([A-Z]*)(\([^()]+\)(?:\([^()]+\))*)")
_TRUSTEES = {"SY": "S-1-5-18", "BA": "S-1-5-32-544"}
_DIRECTORY = 0x10
_REPARSE = 0x400
_INVALID_HANDLE = C.c_void_p(-1).value


def _sid(name):
    return _TRUSTEES.get(name, name)


def _private_sddl(text, user_sid, *, directory):
    if (type(text) is not str or len(text) > 4096 or type(user_sid) is not str
            or _SID.fullmatch(user_sid) is None):
        return False
    match = _ACL.fullmatch(text)
    if match is None or _sid(match[1]) != user_sid:
        return False
    controls = ("P", "PAI") if directory else ("", "AI", "P", "PAI")
    if match[2] not in controls:
        return False
    allowed = {user_sid, *_TRUSTEES.values()}
    seen = set()
    for ace in match[3][1:-1].split(")("):
        parts = ace.split(";")
        if len(parts) != 6:
            return False
        kind, flags, rights, object_id, inherited_object_id, trustee = parts
        who = _sid(trustee)
        valid_flags = ("OICI", "CIOI") if directory else ("", "ID")
        if (kind != "A" or flags not in valid_flags or rights not in ("FA", "0x1f01ff")
                or object_id or inherited_object_id or who not in allowed or who in seen):
            return False
        seen.add(who)
    # Owner must get explicit file/directory access, not merely own the DACL.
    return user_sid in seen


def _local_shape(path):
    raw = os.fspath(path)
    if type(raw) is not str or not 4 <= len(raw) <= 240 or re.match(r"^[A-Za-z]:\\", raw) is None:
        raise ValueError("expected a bounded absolute local Windows drive path")
    root, parts = raw[:3], raw[3:].split("\\")
    if (len(parts) > 32 or any(not part or part in (".", "..") or part.endswith((" ", "."))
            or re.search(r'[<>:"/|?*\x00-\x1f]', part) is not None
            or re.match(r"(?i)^(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\.|$)", part)
            for part in parts)):
        raise ValueError("invalid directory component")
    return root, parts


class _FileInfo(C.Structure):
    _fields_ = [("attributes", W.DWORD), ("creation", W.FILETIME), ("accessed", W.FILETIME),
                ("written", W.FILETIME), ("volume", W.DWORD), ("size_high", W.DWORD),
                ("size_low", W.DWORD), ("links", W.DWORD), ("index_high", W.DWORD),
                ("index_low", W.DWORD)]


def _bind(lib, name, returns, *args):
    fn = getattr(lib, name)
    fn.restype, fn.argtypes = returns, args
    return fn


class _Native:
    def __init__(self):
        k = C.WinDLL("kernel32", use_last_error=True)
        a = C.WinDLL("advapi32", use_last_error=True)
        dp, vp = C.POINTER(W.DWORD), C.POINTER(C.c_void_p)
        handle, dword, string = W.HANDLE, W.DWORD, W.LPCWSTR
        self._drive_type = _bind(k, "GetDriveTypeW", W.UINT, string)
        self._volume = _bind(k, "GetVolumeInformationW", W.BOOL, string, W.LPWSTR, dword,
                            dp, dp, dp, W.LPWSTR, dword)
        self._open = _bind(k, "CreateFileW", handle, string, dword, dword,
                          C.c_void_p, dword, dword, handle)
        self._info = _bind(k, "GetFileInformationByHandle", W.BOOL, handle, C.POINTER(_FileInfo))
        self.close = _bind(k, "CloseHandle", W.BOOL, handle)
        self._free = _bind(k, "LocalFree", handle, handle)
        self._process = _bind(k, "GetCurrentProcess", handle)
        self._token = _bind(a, "OpenProcessToken", W.BOOL, handle, dword, C.POINTER(handle))
        self._token_info = _bind(a, "GetTokenInformation", W.BOOL, handle, C.c_int,
                                C.c_void_p, dword, dp)
        self._sid_string = _bind(a, "ConvertSidToStringSidW", W.BOOL, C.c_void_p, vp)
        self._security = _bind(a, "GetSecurityInfo", dword, handle, C.c_int,
                               dword, vp, vp, vp, vp, vp)
        self._sddl = _bind(a, "ConvertSecurityDescriptorToStringSecurityDescriptorW", W.BOOL,
                           C.c_void_p, dword, dword, vp, dp)

    def fixed_ntfs(self, root):
        if self._drive_type(root) != 3:  # DRIVE_FIXED, never UNC/network/removable
            return False
        fs = C.create_unicode_buffer(40)
        flags = W.DWORD()
        return bool(self._volume(root, None, 0, None, None, C.byref(flags), fs, len(fs))
                    and flags.value & 8 and fs.value == "NTFS")  # FILE_PERSISTENT_ACLS

    def open(self, path, *, read_acl=False):
        # READ_CONTROL (optional) + READ_ATTRIBUTES; never ask for writes.
        # Share read/write, not deletion, and keep all path component handles
        # open through the check to prevent deletion/rename while inspecting.
        h = self._open(path, 0x80 | (0x20000 if read_acl else 0), 3, None, 3,
                       0x02000000 | 0x00200000, None)
        if h is None or h == _INVALID_HANDLE:
            raise C.WinError(C.get_last_error())
        return h

    def info(self, h):
        info = _FileInfo()
        if not self._info(h, C.byref(info)):
            raise C.WinError(C.get_last_error())
        return info.attributes, info.links

    def user_sid(self):
        token = W.HANDLE()
        if not self._token(self._process(), 8, C.byref(token)):  # TOKEN_QUERY
            raise C.WinError(C.get_last_error())
        try:
            needed = W.DWORD()
            self._token_info(token, 1, None, 0, C.byref(needed))  # TokenUser
            if not C.sizeof(C.c_void_p) <= needed.value <= 4096:
                raise ValueError("unexpected TOKEN_USER length")
            buf = C.create_string_buffer(needed.value)
            if not self._token_info(token, 1, buf, needed.value, C.byref(needed)):
                raise C.WinError(C.get_last_error())
            value = C.c_void_p()
            sid = C.cast(buf, C.POINTER(C.c_void_p))[0]  # TOKEN_USER starts with PSID
            if not sid or not self._sid_string(sid, C.byref(value)):
                raise C.WinError(C.get_last_error())
            try:
                return C.wstring_at(value)
            finally:
                self._free(value)
        finally:
            self.close(token)

    def sddl(self, h):
        info = 5  # OWNER_SECURITY_INFORMATION | DACL_SECURITY_INFORMATION
        sid, dacl, descriptor = C.c_void_p(), C.c_void_p(), C.c_void_p()
        result = self._security(h, 1, info, C.byref(sid), None, C.byref(dacl), None,
                                C.byref(descriptor))  # SE_FILE_OBJECT
        if result != 0:
            raise C.WinError(result)
        try:
            if not sid or not dacl or not descriptor:  # Null DACL is not private.
                return ""
            value, length = C.c_void_p(), W.DWORD()
            if not self._sddl(descriptor, 1, info, C.byref(value), C.byref(length)):
                raise C.WinError(C.get_last_error())
            try:
                if not value or not 1 <= length.value <= 4097:
                    return ""
                return C.wstring_at(value)
            finally:
                if value:
                    self._free(value)
        finally:
            if descriptor:
                self._free(descriptor)


def _verify_windows(path, api):
    root, parts = _local_shape(path)
    if not api.fixed_ntfs(root):
        return False
    user = api.user_sid()
    with ExitStack() as handles:
        directory = root
        for i in range(len(parts) + 1):
            final = i == len(parts)
            handle = api.open(directory, read_acl=final)
            handles.callback(api.close, handle)
            attrs, _ = api.info(handle)
            if attrs & _REPARSE or not attrs & _DIRECTORY:
                return False
            if not final:
                directory = directory + ("" if i == 0 else "\\") + parts[i]
        if not _private_sddl(api.sddl(handle), user, directory=True):
            return False
        for leaf in _ENTRY_NAMES:
            try:
                child = api.open(directory + "\\" + leaf, read_acl=True)
            except FileNotFoundError as exc:
                # ERROR_FILE_NOT_FOUND alone means a known file is absent.
                # A missing directory or other native error cannot pass.
                if getattr(exc, "winerror", None) != 2:
                    return False
                continue
            handles.callback(api.close, child)
            attrs, links = api.info(child)
            if (attrs & (_DIRECTORY | _REPARSE) or links != 1
                    or not _private_sddl(api.sddl(child), user, directory=False)):
                return False
    return True


def verify_private_mobile_directory(path):
    """Check only local Windows NTFS; fail closed on errors or unknown ACLs."""
    if os.name != "nt":
        return False
    try:
        return _verify_windows(path, _Native())
    except (OSError, TypeError, ValueError, AttributeError):
        return False

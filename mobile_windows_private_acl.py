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
_ACE_FLAGS = {0: "", 0x03: "OICI", 0x10: "ID"}
_FULL_FILE_ACCESS = 0x1F01FF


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


def _canonical_acl(owner, control, entries):
    """Emit only our existing strict policy's grammar, from binary identities."""
    if (_SID.fullmatch(owner) is None or not 1 <= len(entries) <= 3
            or not control & 0x0004 or control & 0x0100):  # DACL present; reject auto-inherit request
        return ""
    prefix = ("P" if control & 0x1000 else "") + ("AI" if control & 0x0400 else "")
    result = ["O:", owner, "D:", prefix]
    for flags, rights, trustee in entries:
        if (flags not in _ACE_FLAGS or rights != _FULL_FILE_ACCESS
                or _SID.fullmatch(trustee) is None):
            return ""
        result.append(f"(A;{_ACE_FLAGS[flags]};FA;;;{trustee})")
    return "".join(result)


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


class _AclSize(C.Structure):
    _fields_ = [("count", C.c_uint32), ("in_use", C.c_uint32), ("free", C.c_uint32)]


class _AceHeader(C.Structure):
    _fields_ = [("kind", W.BYTE), ("flags", W.BYTE), ("size", W.WORD)]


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
        self._is_sid = _bind(a, "IsValidSid", W.BOOL, C.c_void_p)
        self._sid_length = _bind(a, "GetLengthSid", dword, C.c_void_p)
        self._descriptor_control = _bind(a, "GetSecurityDescriptorControl", W.BOOL,
                                         C.c_void_p, C.POINTER(W.WORD), dp)
        self._acl_size = _bind(a, "GetAclInformation", W.BOOL, C.c_void_p,
                               C.POINTER(_AclSize), dword, C.c_int)
        self._get_ace = _bind(a, "GetAce", W.BOOL, C.c_void_p, dword, vp)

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
            sid = C.cast(buf, C.POINTER(C.c_void_p))[0]  # TOKEN_USER starts with PSID
            return self._canonical_sid(sid)
        finally:
            self.close(token)

    def _canonical_sid(self, sid):
        value = C.c_void_p()
        if not sid or not self._is_sid(sid) or not self._sid_string(sid, C.byref(value)):
            raise ValueError("unreadable binary SID")
        try:
            result = C.wstring_at(value)
            if _SID.fullmatch(result) is None:
                raise ValueError("not a canonical SID")
            return result
        finally:
            self._free(value)

    def _access_entries(self, dacl, *, maximum=3):
        size = _AclSize()
        if (not self._acl_size(dacl, C.byref(size), C.sizeof(size), 2)
                or not 1 <= size.count <= maximum or not 8 <= size.in_use <= 0xFFFF):
            return ()
        first, limit = dacl.value + 8, dacl.value + size.in_use  # ACL header is eight bytes
        entries = []
        for i in range(size.count):
            ace = C.c_void_p()
            if not self._get_ace(dacl, i, C.byref(ace)) or not ace:
                return ()
            start = ace.value
            if start % 4 or not first <= start or start + 16 > limit:
                return ()
            header = _AceHeader.from_address(start)
            if (header.kind != 0 or not 16 <= header.size
                    or header.size % 4 or start + header.size > limit):
                return ()  # Only a simple ACCESS_ALLOWED_ACE.
            rights = C.c_uint32.from_address(start + 4).value
            sid = start + 8  # ACCESS_ALLOWED_ACE.SidStart
            subauth = W.BYTE.from_address(sid + 1).value
            sid_len = 8 + 4 * subauth
            if (not 1 <= subauth <= 15 or 8 + sid_len != header.size
                    or not self._is_sid(sid) or self._sid_length(sid) != sid_len):
                return ()
            entries.append((header.flags, rights, self._canonical_sid(sid)))
        return entries

    def _security_parts(self, h, *, max_aces=3):
        info = 5  # OWNER_SECURITY_INFORMATION | DACL_SECURITY_INFORMATION
        sid, dacl, descriptor = C.c_void_p(), C.c_void_p(), C.c_void_p()
        result = self._security(h, 1, info, C.byref(sid), None, C.byref(dacl), None,
                                C.byref(descriptor))  # SE_FILE_OBJECT
        if result != 0:
            raise C.WinError(result)
        try:
            if not sid or not dacl or not descriptor:  # Null DACL is not private.
                return None
            control, revision = W.WORD(), W.DWORD()
            if not self._descriptor_control(descriptor, C.byref(control), C.byref(revision)) or revision.value != 1:
                return None
            return (self._canonical_sid(sid), control.value,
                    self._access_entries(dacl, maximum=max_aces))
        finally:
            if descriptor:
                self._free(descriptor)

    def sddl(self, h):
        # Convert the checked binary identities, not machine-relative aliases.
        parts = self._security_parts(h)
        return _canonical_acl(*parts) if parts is not None else ""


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

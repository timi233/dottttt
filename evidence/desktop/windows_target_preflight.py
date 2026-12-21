"""Read-only prerequisite and cleanup observations, not an installer or QA sign-off."""
import argparse
import ctypes
from ctypes import wintypes
import hashlib
import hmac
import ipaddress
import json
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import stat
import struct
import sys
import uuid

INSTALLER = "Dottttt-Setup-x64.exe"
UNINSTALL_KEY = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\Dottttt.LocalAssistant_is1"
LOCAL_APP_DATA_ID = "f1b32785-6fba-4fcf-9d55-7b8e7f157091"
PROGRAMS_ID = "a77f5d77-2e2b-44c3-a6a2-aba601054a51"
MIN_FREE = 1024**3
MAX_ARTIFACT = 256 * 1024**2
MAX_TABLE = 16 * 1024**2
UNSAFE_ATTRIBUTES = 0x400 | 0x1000 | 0x40000 | 0x400000  # reparse/offline/recall on open or read
HEX256 = re.compile(r"[0-9a-fA-F]{64}\Z")


def fixed_windows_path(text):
    """Only a drive-letter path; rule out UNC, device paths, streams and normalizing aliases."""
    s = str(text).replace("/", "\\")
    if not re.match(r"^[a-zA-Z]:\\", s) or s.startswith("\\\\"):
        raise ValueError("unsafe path type")
    tail = s[3:]
    if any(
        not part or part.endswith((" ", ".")) or re.search(r'[:*?"<>|\x00-\x1f]', part)
        or PureWindowsPath(part).is_reserved()
        for part in tail.split("\\") if tail
    ):
        raise ValueError("unsafe path component")
    return Path(s)


def safe_paths(path):
    """Obtain metadata along the exact local path without accepting substitute reparse targets."""
    for candidate in (*reversed(path.parents), path):
        info = candidate.lstat()  # access denied is not absence
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & UNSAFE_ATTRIBUTES:
            raise ValueError("indirect path")
        if candidate != path and not stat.S_ISDIR(info.st_mode):
            raise ValueError("parent is not a directory")
    return info


def is_present(path):
    try:
        safe_paths(path)
    except FileNotFoundError:
        return False
    return True


def installer_digest_status(path, wanted):
    if path.name.casefold() != INSTALLER.casefold():
        return "unexpected_filename", 0
    before = safe_paths(path)
    if not stat.S_ISREG(before.st_mode) or not 2 <= before.st_size <= MAX_ARTIFACT:
        return "invalid_file", 0

    def stamp(info):
        return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns

    digest = hashlib.sha256()
    with path.open("rb") as artifact:
        if stamp(os.fstat(artifact.fileno())) != stamp(before):
            return "file_changed", 0
        magic = artifact.read(2)
        if magic != b"MZ":
            return "not_pe_image", 0
        digest.update(magic)
        read = 2
        while True:
            chunk = artifact.read(1024 * 1024)
            if not chunk:
                break
            read += len(chunk)
            if read > before.st_size:
                return "file_changed", 0
            digest.update(chunk)
        if read != before.st_size or stamp(os.fstat(artifact.fileno())) != stamp(before):
            return "file_changed", 0
    if stamp(safe_paths(path)) != stamp(before):
        return "file_changed", 0
    status = "match" if hmac.compare_digest(digest.hexdigest(), wanted.lower()) else "mismatch"
    return status, before.st_size


def table_has_collision(blob, family, port):
    """Parse only local address/port fields; ignore remote endpoints and associated PIDs."""
    if family == 2:  # AF_INET, MIB_TCPROW_OWNER_PID
        row_size, addr_at, addr_size, port_at = 24, 4, 4, 8
    elif family == 23:  # AF_INET6 on Windows, MIB_TCP6ROW_OWNER_PID
        row_size, addr_at, addr_size, port_at = 56, 0, 16, 20
    else:
        raise ValueError("unknown family")
    if len(blob) < 4:
        raise ValueError("short TCP table")
    count = struct.unpack_from("<I", blob)[0]
    if 4 + row_size * count > len(blob):
        raise ValueError("incomplete TCP table")
    for offset in range(4, 4 + row_size * count, row_size):
        if struct.unpack_from("!H", blob, offset + port_at)[0] != port:
            continue
        address = ipaddress.ip_address(blob[offset + addr_at:offset + addr_at + addr_size])
        if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
            address = address.ipv4_mapped
        if address.is_unspecified or address == ipaddress.IPv4Address("127.0.0.1"):
            return True
    return False


def _api(library, name, returns, *args):
    proc = getattr(ctypes.WinDLL(library, use_last_error=True), name)
    proc.restype = returns
    proc.argtypes = args
    return proc


def windows_client_x64():
    ver = sys.getwindowsversion()
    if ver.product_type != 1 or ver.platform_version[:2] < (10, 0) or ver.platform_version[2] < 17763:
        return "unsupported_windows_client"
    process = _api("kernel32", "GetCurrentProcess", wintypes.HANDLE)()
    fn = _api("kernel32", "IsWow64Process2", wintypes.BOOL, wintypes.HANDLE,
              ctypes.POINTER(wintypes.USHORT), ctypes.POINTER(wintypes.USHORT))
    architecture, native = wintypes.USHORT(), wintypes.USHORT()
    if not fn(process, ctypes.byref(architecture), ctypes.byref(native)):
        raise OSError("architecture unavailable")
    return "supported" if native.value == 0x8664 else "not_native_x64"


def current_process_context():
    fn = _api("kernel32", "ProcessIdToSessionId", wintypes.BOOL, wintypes.DWORD,
              ctypes.POINTER(wintypes.DWORD))
    session = wintypes.DWORD()
    if not fn(os.getpid(), ctypes.byref(session)):
        raise OSError("session unavailable")
    if session.value == 0:
        return "not_interactive_session"
    process = _api("kernel32", "GetCurrentProcess", wintypes.HANDLE)()
    open_token = _api("advapi32", "OpenProcessToken", wintypes.BOOL, wintypes.HANDLE,
                      wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE))
    get_token = _api("advapi32", "GetTokenInformation", wintypes.BOOL, wintypes.HANDLE,
                     ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD))
    close_handle = _api("kernel32", "CloseHandle", wintypes.BOOL, wintypes.HANDLE)
    token = wintypes.HANDLE()
    if not open_token(process, 0x0008, ctypes.byref(token)):  # TOKEN_QUERY
        raise OSError("token unavailable")
    try:
        elevated, size = wintypes.DWORD(), wintypes.DWORD()
        if not get_token(token, 20, ctypes.byref(elevated), ctypes.sizeof(elevated), ctypes.byref(size)):
            raise OSError("elevation unavailable")
        return "elevated" if elevated.value else "interactive_non_elevated"
    finally:
        close_handle(token)


def known_folder_text(identifier):
    fn = _api("shell32", "SHGetKnownFolderPath", ctypes.c_long, ctypes.c_void_p,
              wintypes.DWORD, wintypes.HANDLE, ctypes.POINTER(ctypes.c_void_p))
    free = _api("ole32", "CoTaskMemFree", None, ctypes.c_void_p)
    pointer = ctypes.c_void_p()
    guid = ctypes.create_string_buffer(uuid.UUID(identifier).bytes_le)
    try:
        # KF_FLAG_DONT_VERIFY only. No KF_FLAG_CREATE, access token or profile changes.
        if fn(guid, 0x4000, None, ctypes.byref(pointer)) != 0 or not pointer:
            raise OSError("known folder unavailable")
        return ctypes.wstring_at(pointer)
    finally:
        if pointer:
            free(pointer)


def known_folder(identifier):
    return fixed_windows_path(known_folder_text(identifier))


def local_directory(path):
    drive_type = _api("kernel32", "GetDriveTypeW", wintypes.UINT, wintypes.LPCWSTR)
    if drive_type(path.anchor) != 3:  # DRIVE_FIXED; no network paths
        raise ValueError("directory is not on a fixed drive")
    return stat.S_ISDIR(safe_paths(path).st_mode)


def any_registration():
    import winreg
    for scope in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                with winreg.OpenKey(scope, UNINSTALL_KEY, access=winreg.KEY_READ | view):
                    return True
            except FileNotFoundError:
                pass
    return False


def port_collision(port):
    fn = _api("iphlpapi", "GetExtendedTcpTable", wintypes.DWORD, ctypes.c_void_p,
              ctypes.POINTER(wintypes.DWORD), wintypes.BOOL, wintypes.ULONG,
              ctypes.c_int, wintypes.ULONG)
    for family in (2, 23):
        needed = wintypes.DWORD()
        result = fn(None, ctypes.byref(needed), False, family, 5, 0)  # TCP_TABLE_OWNER_PID_ALL
        for _ in range(3):
            if result != 122 or not 4 <= needed.value <= MAX_TABLE:
                raise OSError("TCP table unavailable")
            block = ctypes.create_string_buffer(needed.value)
            result = fn(block, ctypes.byref(needed), False, family, 5, 0)
            if result == 0:
                if table_has_collision(block.raw, family, port):
                    return "overlap_observed"
                break
        else:
            raise OSError("TCP table did not stabilize")
    return "no_overlap_observed"


def run(args):
    mode = "after_isolated_uninstall" if args.expect_retained_fixture else "before_isolated_install"
    observed = {"mode": mode}
    if os.name != "nt":
        observed["platform"] = "unsupported_os"
        return observed, False

    def attempt(key, fn):
        try:
            observed[key] = fn()
        except (AttributeError, OSError, ValueError):
            observed[key] = "unavailable"
        return observed[key]

    if attempt("platform", windows_client_x64) != "supported":
        return observed, False
    if attempt("process_context", current_process_context) != "interactive_non_elevated":
        return observed, False

    size = 0

    def verify_installer():
        nonlocal size
        selected = fixed_windows_path(args.installer)
        if not local_directory(selected.parent):
            raise ValueError("invalid artifact directory")
        result, size = installer_digest_status(selected, args.sha256)
        return result

    attempt("installer_sha256", verify_installer)
    if observed["installer_sha256"] != "match":
        return observed, False

    def profile_paths():
        # The ordinary Windows launcher compares the raw KnownFolder spelling.
        # Windows Path equality folds case and normalizes separators; it is not
        # proof the inherited profile matches what the real launcher will use.
        native = known_folder_text(LOCAL_APP_DATA_ID)
        if native != os.environ.get("LOCALAPPDATA"):
            return "launcher_profile_override"
        profile = fixed_windows_path(native)
        programs = known_folder(PROGRAMS_ID)
        if not local_directory(profile) or not local_directory(programs):
            return "invalid_directory"
        return profile, programs

    profile = attempt("profile_directories", profile_paths)
    if not isinstance(profile, tuple):
        return observed, False
    local, programs = profile
    observed["profile_directories"] = "local_defaults"

    def headroom():
        # Path from the documented API, never tempfile.gettempdir() (it probes by creating a file).
        tmp = ctypes.create_unicode_buffer(32768)
        get_temp = _api("kernel32", "GetTempPathW", wintypes.DWORD, wintypes.DWORD, wintypes.LPWSTR)
        length = get_temp(len(tmp), tmp)
        if not 0 < length < len(tmp):
            raise OSError("temp location unavailable")
        temp_path = fixed_windows_path(tmp.value.rstrip("\\"))
        if not local_directory(temp_path):
            return "invalid_temp_directory"
        threshold = max(MIN_FREE, size * 4)
        return ("sufficient" if all(shutil.disk_usage(x).free >= threshold
                                   for x in (local, temp_path)) else "insufficient")

    attempt("free_space", headroom)
    attempt("installation_path", lambda: "present" if is_present(local / "Programs" / "Dottttt") else "absent")
    attempt("start_menu_group", lambda: "present" if is_present(programs / "Dottttt") else "absent")
    attempt("registration", lambda: "present" if any_registration() else "absent")
    attempt("loopback_tcp_snapshot", lambda: port_collision(args.port))

    def data():
        data_root = local / "Dottttt"
        if not is_present(data_root):
            return "absent"
        if not args.expect_retained_fixture:
            return "existing_data_do_not_touch"
        database = data_root / "data" / "assistant.sqlite"
        if not is_present(database):
            return "retained_database_missing"
        info = safe_paths(database)
        return "retained_database_present" if stat.S_ISREG(info.st_mode) and info.st_size > 0 else "invalid_database"

    attempt("data", data)
    acceptable = (
        observed["free_space"] == "sufficient"
        and all(observed[key] == "absent" for key in ("installation_path", "start_menu_group", "registration"))
        and observed["loopback_tcp_snapshot"] == "no_overlap_observed"
        and observed["data"] == ("retained_database_present" if args.expect_retained_fixture else "absent")
    )
    return observed, acceptable


class PrivateParser(argparse.ArgumentParser):
    def error(self, message):
        # Avoid echoing an accidental path, option value, or account name.
        self.exit(2, "Invalid preflight arguments. See --help.\n")


def main(argv=None):
    parser = PrivateParser(description=__doc__)
    parser.add_argument("--installer", required=True, metavar="LOCAL_ABSOLUTE_PATH")
    parser.add_argument("--sha256", required=True, metavar="EXPECTED_SHA256")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--expect-retained-fixture", action="store_true")
    args = parser.parse_args(argv)
    if not HEX256.fullmatch(args.sha256) or not 1 <= args.port <= 65535:
        parser.error("invalid digest or port")
    observed, ok = run(args)
    print(json.dumps({"result": "observations_clear" if ok else "stop", **observed}, sort_keys=True))
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(main())

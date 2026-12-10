"""Proposed Windows Server 2025 runner preflight. Not a watcher or product code.

No network, user accounts, third-party modules, or data reads from fixtures.
Only a disposable hosted GitHub Actions RUNNER_TEMP is accepted.
"""
from contextlib import ExitStack, contextmanager
import ctypes as c
from ctypes import wintypes as w
import hashlib
import os
import platform
from pathlib import Path, PureWindowsPath
import re
import secrets
import subprocess
import sys


DWORD, LONG, BOOL, WORD = c.c_uint32, c.c_int32, c.c_int32, c.c_uint16


class SidAndAttributes(c.Structure):
    _fields_ = [("sid", c.c_void_p), ("attributes", DWORD)]


class Luid(c.Structure):
    _fields_ = [("low", DWORD), ("high", LONG)]


class LuidAndAttributes(c.Structure):
    _fields_ = [("luid", Luid), ("attributes", DWORD)]


class PrivilegesOne(c.Structure):
    _fields_ = [("count", DWORD), ("entry", LuidAndAttributes * 1)]


class StartupInfo(c.Structure):
    _fields_ = ([("cb", DWORD)]
                + [(k, w.LPWSTR) for k in ("reserved", "desktop", "title")]
                + [(k, DWORD) for k in ("x", "y", "xs", "ys", "xc", "yc", "fill", "flags")]
                + [("show", WORD), ("reserved_size", WORD), ("reserved2", c.c_void_p)]
                + [(k, w.HANDLE) for k in ("stdin", "stdout", "stderr")])


class ProcessInfo(c.Structure):
    _fields_ = [("process", w.HANDLE), ("thread", w.HANDLE), ("pid", DWORD), ("tid", DWORD)]


POINTER = c.c_void_p
P_PTR, P_DWORD = c.POINTER(POINTER), c.POINTER(DWORD)
TOKEN_QUERY = 0x0008
TOKEN_USER, TOKEN_PRIVILEGES, TOKEN_ELEVATION, TOKEN_INTEGRITY = 1, 3, 20, 25
ADMIN_SID, MEDIUM_SID = "S-1-5-32-544", "S-1-16-8192"
FIXTURE_PREFIX = "dot-watch-token-fixture-"
INVALID_HANDLE = c.c_void_p(-1).value
DELETE = 0x00010000
READ_CONTROL = 0x00020000
FILE_READ_DATA, FILE_READ_ATTRIBUTES = 0x0001, 0x0080
FILE_NON_REPARSE_OPEN = 0x00200000
FILE_DIRECTORY_HANDLE = 0x02000000
FILE_ATTRIBUTE_DIRECTORY, FILE_ATTRIBUTE_REPARSE = 0x10, 0x400
OPEN_EXISTING, CREATE_NEW = 3, 1

EXPECTED_HOST = {
    "GITHUB_ACTIONS": "true",
    "GITHUB_EVENT_NAME": "push",
    "GITHUB_REPOSITORY": "timi233/dottttt",
    "GITHUB_REF": "refs/heads/feat/dot-benchmark",
    "GITHUB_WORKFLOW_REF": (
        "timi233/dottttt/.github/workflows/windows-watch-preflight.yml@refs/heads/feat/dot-benchmark"
    ),
    "RUNNER_ENVIRONMENT": "github-hosted",
    "RUNNER_OS": "Windows",
    "RUNNER_ARCH": "X64",
}
NATIVE_PATH = re.compile(r"[A-Z]:\\[A-Za-z0-9_-]+(?:\\[A-Za-z0-9_-]+)*\Z")
FIXTURE_NAME = re.compile(FIXTURE_PREFIX + r"[0-9a-f]{24}\Z")
STAMP = re.compile(r"[0-9a-f]{16}:[0-9a-f]{32}\Z")
OWNER_DIGEST = re.compile(r"[0-9a-f]{64}\Z")

# Private parent/child protocol: a normal process exit (even 0) is not evidence.
PYTHON_CONTROL_OK = 29
CHILD_OK = 20
CHILD_TOKEN = 21
CHILD_FIXTURE = 22
CHILD_OWNER_DENIED = 23
CHILD_ADMIN_ALLOWED = 24
CHILD_HOST = 25
CHILD_NATIVE = 26
CHILD_INPUT = 27
CHILD_INTERNAL = 28
CHILD_ERRORS = {
    CHILD_TOKEN: "Restricted child token checks failed",
    CHILD_FIXTURE: "Restricted child fixture checks failed",
    CHILD_OWNER_DENIED: "Owner-only positive fixture denied",
    CHILD_ADMIN_ALLOWED: "Administrator-only negative fixture was allowed",
    CHILD_HOST: "Restricted child hosted environment checks failed",
    CHILD_NATIVE: "Restricted child native API initialization failed",
    CHILD_INPUT: "Restricted child fixture metadata checks failed",
    CHILD_INTERNAL: "Restricted child encountered an unexpected diagnostic error",
}


class SecurityAttributes(c.Structure):
    _fields_ = [("length", DWORD), ("descriptor", POINTER), ("inherit", BOOL)]


class AttributeTag(c.Structure):
    _fields_ = [("attributes", DWORD), ("tag", DWORD)]


class FileStandard(c.Structure):
    _fields_ = [("allocation", c.c_int64), ("length", c.c_int64), ("links", DWORD),
                ("delete_pending", c.c_ubyte), ("directory", c.c_ubyte)]


class FileIdentity(c.Structure):
    _fields_ = [("volume", c.c_uint64), ("file_id", c.c_ubyte * 16)]


class NoGo(RuntimeError):
    pass


def hosted_temp(env):
    require(all(env.get(key) == value for key, value in EXPECTED_HOST.items()),
            "Expected the dedicated hosted GitHub workflow and Personal branch")
    temp, workspace = env.get("RUNNER_TEMP", ""), env.get("GITHUB_WORKSPACE", "")
    require(NATIVE_PATH.fullmatch(temp) and NATIVE_PATH.fullmatch(workspace),
            "Invalid canonical local runner path")
    folder, checkout = PureWindowsPath(temp), PureWindowsPath(workspace)
    require(len(folder.parts) >= 3 and folder.name == "_temp"
            and len(checkout.parts) >= 4 and checkout.parents[1] == folder.parent,
            "Runner temp and checkout do not match the expected hosted layout")
    return folder


def owner_stamp(owner):
    return hashlib.sha256(owner.encode("ascii")).hexdigest()



def require(value, message):
    if not value:
        raise NoGo(message)


class Native:
    def __init__(self):
        k, a = c.WinDLL("kernel32", use_last_error=True), c.WinDLL("advapi32", use_last_error=True)

        def bind(dll, name, result, *args):
            fn = getattr(dll, name)
            fn.argtypes, fn.restype = args, result
            setattr(self, name, fn)

        bind(k, "GetCurrentProcess", w.HANDLE)
        bind(k, "CloseHandle", BOOL, w.HANDLE)
        bind(k, "LocalFree", POINTER, POINTER)
        bind(k, "GetDriveTypeW", DWORD, w.LPCWSTR)
        bind(k, "QueryDosDeviceW", DWORD, w.LPCWSTR, w.LPWSTR, DWORD)
        bind(k, "GetVolumeInformationByHandleW", BOOL, w.HANDLE, w.LPWSTR, DWORD,
             P_DWORD, P_DWORD, P_DWORD, w.LPWSTR, DWORD)
        bind(k, "GetFinalPathNameByHandleW", DWORD, w.HANDLE, w.LPWSTR, DWORD, DWORD)
        bind(k, "GetFileInformationByHandleEx", BOOL, w.HANDLE, c.c_int, POINTER, DWORD)
        bind(k, "SetFileInformationByHandle", BOOL, w.HANDLE, c.c_int, POINTER, DWORD)
        bind(k, "CreateDirectoryW", BOOL, w.LPCWSTR, c.POINTER(SecurityAttributes))
        bind(k, "CreateFileW", w.HANDLE, w.LPCWSTR, DWORD, DWORD, POINTER,
             DWORD, DWORD, w.HANDLE)
        bind(k, "WaitForSingleObject", DWORD, w.HANDLE, DWORD)
        bind(k, "TerminateProcess", BOOL, w.HANDLE, DWORD)
        bind(k, "GetExitCodeProcess", BOOL, w.HANDLE, P_DWORD)
        bind(a, "OpenProcessToken", BOOL, w.HANDLE, DWORD, c.POINTER(w.HANDLE))
        bind(a, "GetTokenInformation", BOOL, w.HANDLE, c.c_int, POINTER, DWORD, P_DWORD)
        bind(a, "SetTokenInformation", BOOL, w.HANDLE, c.c_int, POINTER, DWORD)
        bind(a, "CreateRestrictedToken", BOOL, w.HANDLE, DWORD, DWORD,
             c.POINTER(SidAndAttributes), DWORD, POINTER, DWORD, POINTER, c.POINTER(w.HANDLE))
        bind(a, "CheckTokenMembership", BOOL, w.HANDLE, POINTER, c.POINTER(BOOL))
        bind(a, "EqualSid", BOOL, POINTER, POINTER)
        bind(a, "GetLengthSid", DWORD, POINTER)
        bind(a, "LookupPrivilegeValueW", BOOL, w.LPCWSTR, w.LPCWSTR, c.POINTER(Luid))
        bind(a, "ConvertStringSidToSidW", BOOL, w.LPCWSTR, P_PTR)
        bind(a, "ConvertSidToStringSidW", BOOL, POINTER, P_PTR)
        bind(a, "ConvertStringSecurityDescriptorToSecurityDescriptorW", BOOL,
             w.LPCWSTR, DWORD, P_PTR, P_DWORD)
        bind(a, "GetSecurityInfo", DWORD, w.HANDLE, c.c_int, DWORD,
             P_PTR, P_PTR, P_PTR, P_PTR, P_PTR)
        bind(a, "CreateProcessAsUserW", BOOL, w.HANDLE, w.LPCWSTR, w.LPWSTR,
             POINTER, POINTER, BOOL, DWORD, POINTER, w.LPCWSTR,
             c.POINTER(StartupInfo), c.POINTER(ProcessInfo))

    @staticmethod
    def check(result):
        if not result:
            raise c.WinError(c.get_last_error())

    @contextmanager
    def sid(self, text):
        value = POINTER()
        self.check(self.ConvertStringSidToSidW(text, c.byref(value)))
        try:
            yield value
        finally:
            self.LocalFree(value)

    @contextmanager
    def token(self, rights=TOKEN_QUERY):
        value = w.HANDLE()
        self.check(self.OpenProcessToken(self.GetCurrentProcess(), rights, c.byref(value)))
        try:
            yield value
        finally:
            self.CloseHandle(value)

    def token_value(self, token, kind):
        size = DWORD()
        if self.GetTokenInformation(token, kind, None, 0, c.byref(size)):
            raise RuntimeError("Token query returned an unexpected empty value")
        require(c.get_last_error() == 122 and 0 < size.value <= 65536, "Unexpected token buffer size")
        data = c.create_string_buffer(size.value)
        self.check(self.GetTokenInformation(token, kind, data, len(data), c.byref(size)))
        return data

    def owner_sid(self, tok):
        data = self.token_value(tok, TOKEN_USER)
        address = c.cast(data, c.POINTER(SidAndAttributes)).contents.sid
        text = POINTER()
        self.check(self.ConvertSidToStringSidW(address, c.byref(text)))
        try:
            value = c.wstring_at(text)
            require(re.fullmatch(r"S-1-(?:[0-9]+-)+[0-9]+", value), "Unexpected current-user SID")
            return value
        finally:
            self.LocalFree(text)

    def admin_membership(self):
        with self.sid(ADMIN_SID) as admin:
            answer = BOOL()
            self.check(self.CheckTokenMembership(None, admin, c.byref(answer)))
            return bool(answer.value)

    def check_child_token(self):
        require(not self.admin_membership(), "Child remains a member of Administrators")
        with self.token() as tok, self.sid(MEDIUM_SID) as medium:
            elevation = self.token_value(tok, TOKEN_ELEVATION)
            require(DWORD.from_buffer(elevation).value == 0, "Child token is elevated")
            integrity = self.token_value(tok, TOKEN_INTEGRITY)
            sid = c.cast(integrity, c.POINTER(SidAndAttributes)).contents.sid
            require(self.EqualSid(sid, medium), "Child token is not medium integrity")
            allowed = Luid()
            self.check(self.LookupPrivilegeValueW(None, "SeChangeNotifyPrivilege", c.byref(allowed)))
            rights = self.token_value(tok, TOKEN_PRIVILEGES)
            count = DWORD.from_buffer(rights).value
            start = PrivilegesOne.entry.offset
            require(start + count * c.sizeof(LuidAndAttributes) <= len(rights),
                    "Unexpected privilege buffer length")
            for i in range(count):
                entry = LuidAndAttributes.from_buffer(rights, start + i * c.sizeof(LuidAndAttributes))
                require((entry.luid.low, entry.luid.high) == (allowed.low, allowed.high),
                        "Child retained a privilege beyond SeChangeNotify")
            return self.owner_sid(tok)

    def _check_direct_volume(self, path):
        drive = path.drive
        require(self.GetDriveTypeW(drive + "\\") == 3, "Runner temp is not fixed local disk")
        device = c.create_unicode_buffer(512)
        self.check(self.QueryDosDeviceW(drive, device, len(device)))
        require(re.fullmatch(r"\\Device\\HarddiskVolume[0-9]+", device.value, re.I),
                "Mapped, substituted or unrecognized runner drive")

    def _ntfs_on_handle(self, root):
        name, flags = c.create_unicode_buffer(16), DWORD()
        self.check(self.GetVolumeInformationByHandleW(root, None, 0, None, None, c.byref(flags),
                                                     name, len(name)))
        require(name.value == "NTFS" and flags.value & 0x8, "Runner disk requires NTFS ACLs")

    def _inspect(self, handle, path, directory, volume=None):
        tag, identity = AttributeTag(), FileIdentity()
        self.check(self.GetFileInformationByHandleEx(handle, 9, c.byref(tag), c.sizeof(tag)))
        require(bool(tag.attributes & FILE_ATTRIBUTE_DIRECTORY) == directory
                and not tag.attributes & FILE_ATTRIBUTE_REPARSE and tag.tag == 0,
                "Unexpected object or reparse point in synthetic fixture")
        if not directory:
            info = FileStandard()
            self.check(self.GetFileInformationByHandleEx(handle, 1, c.byref(info), c.sizeof(info)))
            require(info.links == 1 and not info.delete_pending and not info.directory,
                    "Synthetic file is linked or no longer stable")
        self.check(self.GetFileInformationByHandleEx(handle, 18, c.byref(identity), c.sizeof(identity)))
        require(volume is None or identity.volume == volume, "Unexpected fixture volume")
        actual = c.create_unicode_buffer(1024)
        count = self.GetFinalPathNameByHandleW(handle, actual, len(actual), 0)
        require(0 < count < len(actual) and actual.value == "\\\\?\\" + str(path),
                "Noncanonical or redirected runner object")
        return identity.volume, f"{identity.volume:016x}:{bytes(identity.file_id).hex()}"

    @contextmanager
    def open_checked(self, path, *, directory, volume=None, access=FILE_READ_ATTRIBUTES,
                     share=3, new=False, security=None):
        flags = FILE_NON_REPARSE_OPEN | (FILE_DIRECTORY_HANDLE if directory else 0)
        handle = self.CreateFileW(str(path), access, share, security,
                                  CREATE_NEW if new else OPEN_EXISTING, flags, None)
        if handle in (None, INVALID_HANDLE):
            raise c.WinError(c.get_last_error())
        try:
            yield handle, self._inspect(handle, path, directory, volume)
        finally:
            self.CloseHandle(handle)

    @contextmanager
    def hold_runner_temp(self, path):
        self._check_direct_volume(path)
        # Hold each already-checked ancestor with no delete-sharing while
        # opening the next name; a diagnostic guard, not a product resolver.
        with ExitStack() as stack:
            current = Path(path.anchor)
            root, (volume, _) = stack.enter_context(self.open_checked(current, directory=True))
            self._ntfs_on_handle(root)
            for name in path.parts[1:]:
                current /= name
                stack.enter_context(self.open_checked(current, directory=True, volume=volume))
            yield volume

    @contextmanager
    def security(self, owner, allow):
        descriptor = POINTER()
        self.check(self.ConvertStringSecurityDescriptorToSecurityDescriptorW(
            f"O:{owner}D:P(A;;FA;;;{allow})", 1, c.byref(descriptor), None))
        try:
            yield c.byref(SecurityAttributes(c.sizeof(SecurityAttributes), descriptor, False))
        finally:
            self.LocalFree(descriptor)

    def verify_owner(self, handle, owner):
        actual, descriptor = POINTER(), POINTER()
        outcome = self.GetSecurityInfo(handle, 1, 1, c.byref(actual), None, None, None,
                                       c.byref(descriptor))
        if outcome:
            raise c.WinError(outcome)
        try:
            with self.sid(owner) as expected:
                require(actual.value and self.EqualSid(actual, expected), "Unexpected fixture owner")
        finally:
            self.LocalFree(descriptor)

    def _delete_exact_file(self, handle, path, expected):
        # This is only called with the handle returned by CREATE_NEW for a
        # regular file. Never delete the arena or retry a deletion by path.
        require(self._inspect(handle, path, False, expected[0]) == expected,
                "Fixture identity changed; not removing it")
        yes = c.c_ubyte(1)
        self.check(self.SetFileInformationByHandle(handle, 4, c.byref(yes), c.sizeof(yes)))

    @contextmanager
    def private_arena(self, path, volume, owner):
        with self.security(owner, owner) as attrs:
            self.check(self.CreateDirectoryW(str(path), attrs))
        # CreateDirectoryW doesn't return a creation handle. Hold the
        # checked directory only for metadata/anchoring, without DELETE
        # access or delete-sharing, and leave it to disposable VM teardown.
        with self.open_checked(path, directory=True, volume=volume, share=3,
                               access=FILE_READ_ATTRIBUTES | READ_CONTROL) as (hold, identity):
            self.verify_owner(hold, owner)
            yield identity

    @contextmanager
    def private_file(self, path, volume, owner, allow):
        with self.security(owner, allow) as attrs, self.open_checked(
                path, directory=False, volume=volume, access=FILE_READ_ATTRIBUTES | READ_CONTROL | DELETE,
                new=True, security=attrs) as (hold, identity):
            try:
                self.verify_owner(hold, owner)
                yield identity
            finally:
                self._delete_exact_file(hold, path, identity)

    def can_open_data_handle(self, path, expected):
        # FILE_READ_DATA access check only. There is deliberately no ReadFile.
        try:
            with self.open_checked(path, directory=False, volume=expected[0], share=7,
                                   access=FILE_READ_DATA | FILE_READ_ATTRIBUTES) as (_, identity):
                require(identity == expected, "Opened an unexpected synthetic file")
                return True
        except OSError as exc:
            if exc.winerror == 5:
                return False
            raise

    def start_child(self, parent, arena, runner_temp, owner, identities):
        with self.sid(ADMIN_SID) as admin, self.sid(MEDIUM_SID) as medium:
            deny_only = SidAndAttributes(admin, 0)
            tok = w.HANDLE()
            self.check(self.CreateRestrictedToken(parent, 1, 1, c.byref(deny_only),
                                                   0, None, 0, None, c.byref(tok)))
            try:
                label = SidAndAttributes(medium, 0x20)
                self.check(self.SetTokenInformation(tok, TOKEN_INTEGRITY, c.byref(label),
                           c.sizeof(label) + self.GetLengthSid(medium)))
                exe, program = sys.executable, str(Path(__file__).absolute())
                system = os.environ["SystemRoot"]
                values = {**EXPECTED_HOST,
                          "RUNNER_TEMP": str(runner_temp),
                          "GITHUB_WORKSPACE": os.environ["GITHUB_WORKSPACE"],
                          "SystemRoot": system, "WINDIR": system,
                          "TEMP": str(arena), "TMP": str(arena),
                          "PATH": str(Path(system) / "System32"),
                          "DOT_WATCH_FIXTURE_NAME": arena.name,
                          "DOT_WATCH_EXPECTED_OWNER": owner_stamp(owner),
                          "DOT_WATCH_FIXTURE_IDS": "|".join(identities)}
                env = "\0".join(f"{k}={v}" for k, v in
                                sorted(values.items(), key=lambda item: item[0].lower())) + "\0\0"
                # One fixed startup control; no code, data or arguments from the caller.
                try:
                    control = self._run_restricted_python(
                        tok, exe, ("-c", f"raise SystemExit({PYTHON_CONTROL_OK})"), env, runner_temp)
                except (OSError, RuntimeError):
                    raise NoGo("Restricted Python startup control failed") from None
                require(control == PYTHON_CONTROL_OK, "Restricted Python startup control failed")
                return self._run_restricted_python(tok, exe, (program, "--child"), env, runner_temp)
            finally:
                self.CloseHandle(tok)

    def _run_restricted_python(self, tok, exe, args, env, runner_temp):
        command = c.create_unicode_buffer(subprocess.list2cmdline([exe, "-I", "-B", *args]))
        # CreateProcessAsUserW gets fresh buffers for each launch, with identical env.
        environment = c.create_unicode_buffer(env)
        startup, proc = StartupInfo(), ProcessInfo()
        startup.cb = c.sizeof(startup)
        self.check(self.CreateProcessAsUserW(tok, exe, command, None, None, False,
                   0x00000400 | 0x08000000, environment, str(runner_temp), c.byref(startup), c.byref(proc)))
        try:
            state = self.WaitForSingleObject(proc.process, 30000)
            if state != 0:
                self.TerminateProcess(proc.process, 2)
                self.WaitForSingleObject(proc.process, 5000)
                raise RuntimeError("Restricted process did not finish within the fixture limit")
            code = DWORD()
            self.check(self.GetExitCodeProcess(proc.process, c.byref(code)))
            return code.value
        finally:
            self.CloseHandle(proc.thread)
            self.CloseHandle(proc.process)



def child(native, runner_temp):
    name = os.environ.get("DOT_WATCH_FIXTURE_NAME", "")
    expected_owner = os.environ.get("DOT_WATCH_EXPECTED_OWNER", "")
    identities = os.environ.get("DOT_WATCH_FIXTURE_IDS", "").split("|")
    if not (FIXTURE_NAME.fullmatch(name) and OWNER_DIGEST.fullmatch(expected_owner)
            and len(identities) == 3 and all(STAMP.fullmatch(value) for value in identities)):
        return CHILD_INPUT
    arena = runner_temp / name
    try:
        owner = native.check_child_token()
        require(secrets.compare_digest(owner_stamp(owner), expected_owner),
                "Restricted child changed user identity")
    except (NoGo, OSError):
        return CHILD_TOKEN
    try:
        with native.hold_runner_temp(runner_temp) as volume, native.open_checked(
                arena, directory=True, volume=volume, share=7) as (_, actual):
            require(actual == (volume, identities[0]), "Unexpected child arena identity")
            if not native.can_open_data_handle(arena / "owner.txt", (volume, identities[1])):
                return CHILD_OWNER_DENIED
            if native.can_open_data_handle(arena / "admins.txt", (volume, identities[2])):
                return CHILD_ADMIN_ALLOWED
    except (NoGo, OSError):
        return CHILD_FIXTURE
    return CHILD_OK



def hosted_runner_temp():
    require(sys.platform == "win32", "Only the disposable hosted Windows job is supported")
    version = sys.getwindowsversion()
    require(platform.machine().upper() in ("AMD64", "X86_64") and version.product_type == 3
            and version.build == 26100, "Expected the Windows Server 2025 x64 runner")
    return Path(hosted_temp(os.environ))


def child_main():
    # Report via exit status only. No inherited handles, raw exception text,
    # or extra files are needed to observe a restricted child.
    try:
        runner_temp = hosted_runner_temp()
    except Exception:
        return CHILD_HOST
    try:
        native = Native()
    except Exception:
        return CHILD_NATIVE
    try:
        return child(native, runner_temp)
    except Exception:
        return CHILD_INTERNAL


def require_child_evidence(code):
    require(code == CHILD_OK, CHILD_ERRORS.get(
        code, "Restricted Python startup control passed but script reported no diagnostic stage"))


def main(argv):
    if argv == ["--child"]:
        return child_main()
    runner_temp = hosted_runner_temp()
    version = sys.getwindowsversion()
    native = Native()
    require(not argv and not any(key.startswith("DOT_WATCH_") for key in os.environ),
            "The parent probe accepts no overrides")
    require(native.admin_membership(), "Hosted job lacks the parent control token")
    with native.hold_runner_temp(runner_temp) as volume, native.token(TOKEN_QUERY | 0x0083) as parent:
        owner = native.owner_sid(parent)
        arena = runner_temp / (FIXTURE_PREFIX + secrets.token_hex(12))
        with native.private_arena(arena, volume, owner) as directory, ExitStack() as stack:
            ids = [directory[1]]
            for filename, principal in (("owner.txt", owner), ("admins.txt", "BA")):
                path = arena / filename
                identity = stack.enter_context(native.private_file(path, volume, owner, principal))
                require(native.can_open_data_handle(path, identity),
                        "Parent positive fixture access failed")
                ids.append(identity[1])
            code = native.start_child(parent, arena, runner_temp, owner, ids)
            require_child_evidence(code)
    print(f"PASS: Windows Server build {version.build}, NTFS, non-admin medium token, "
          "same-user check, owner allow / admin-only deny, exact fixture files removed")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except NoGo as exc:
        # Only static NoGo reasons go to log. Never print OS path error text,
        # SIDs, hashes, filenames, subprocess args or a traceback.
        print(f"NO-GO: {exc}", file=sys.stderr)
        sys.exit(1)
    except OSError as exc:
        print(f"NO-GO: native diagnostic could not complete (winerror={getattr(exc, 'winerror', None)})",
              file=sys.stderr)
        sys.exit(1)
    except Exception:
        print("NO-GO: diagnostic could not verify its prerequisites", file=sys.stderr)
        sys.exit(1)

"""QA child: inspect only Dottttt's own default Start Menu shortcut, without launching it."""
from contextlib import ExitStack, contextmanager
import ctypes as C
import os
from pathlib import Path
import stat
import sys
from uuid import UUID


_HRESULT = C.c_int32
_ULONG = C.c_uint32
_POINTER = C.c_void_p
_OUT = C.POINTER(_POINTER)
_TEXT = C.POINTER(C.c_wchar)
_SHELL_LINK = UUID("00021401-0000-0000-c000-000000000046")
_ISHELL_LINK_W = UUID("000214f9-0000-0000-c000-000000000046")
_IPERSIST_FILE = UUID("0000010b-0000-0000-c000-000000000046")
_CLSCTX_INPROC_SERVER = 1
_COINIT_STA_NO_DDE = 2 | 4
_STGM_READ = 0
_SLGP_RAWPATH = 4


def _method(obj, index, result, *args):
    vtable = C.cast(obj, C.POINTER(C.POINTER(_POINTER)))[0]
    return C.WINFUNCTYPE(result, _POINTER, *args)(vtable[index])


def _guid(value):
    return (C.c_ubyte * 16).from_buffer_copy(value.bytes_le)


def _ok(hr):
    if hr != 0:
        raise OSError("native shortcut metadata unavailable")


@contextmanager
def _shell_link():
    # Official system shell implementation, in the current process only.
    ole = C.WinDLL("ole32.dll", winmode=0x800)  # LOAD_LIBRARY_SEARCH_SYSTEM32
    ole.CoInitializeEx.argtypes, ole.CoInitializeEx.restype = (_POINTER, _ULONG), _HRESULT
    ole.CoUninitialize.argtypes, ole.CoUninitialize.restype = (), None
    ole.CoCreateInstance.argtypes = (_POINTER, _POINTER, _ULONG, _POINTER, _OUT)
    ole.CoCreateInstance.restype = _HRESULT
    if ole.CoInitializeEx(None, _COINIT_STA_NO_DDE) not in (0, 1):  # S_OK or S_FALSE.
        raise OSError("native shortcut apartment unavailable")
    with ExitStack() as cleanup:
        cleanup.callback(ole.CoUninitialize)
        link = _POINTER()
        _ok(ole.CoCreateInstance(_guid(_SHELL_LINK), None, _CLSCTX_INPROC_SERVER,
                                 _guid(_ISHELL_LINK_W), C.byref(link)))
        if not link:
            raise OSError("native shortcut interface unavailable")
        cleanup.callback(_method(link, 2, _ULONG), link)  # IUnknown::Release.
        storage = _POINTER()
        query = _method(link, 0, _HRESULT, _POINTER, _OUT)
        _ok(query(link, _guid(_IPERSIST_FILE), C.byref(storage)))
        if not storage:
            raise OSError("native shortcut storage unavailable")
        cleanup.callback(_method(storage, 2, _ULONG), storage)
        yield link, storage


def _matches_description(shortcut, executable):
    with _shell_link() as (link, storage):
        # No Resolve, no ShellExecute, no Save. Read the stored target and
        # compare it literally without expanding or using it as a path.
        load = _method(storage, 5, _HRESULT, C.c_wchar_p, _ULONG)  # IPersistFile::Load.
        _ok(load(storage, str(shortcut), _STGM_READ))
        target = C.create_unicode_buffer(260)
        arguments = C.create_unicode_buffer(65536)
        get_path = _method(link, 3, _HRESULT, _TEXT, C.c_int, _POINTER, _ULONG)
        get_args = _method(link, 10, _HRESULT, _TEXT, C.c_int)
        if len(str(executable)) >= len(target):
            return False
        _ok(get_path(link, target, len(target), None, _SLGP_RAWPATH))
        _ok(get_args(link, arguments, len(arguments)))
        return target.value == str(executable) and arguments.value == ""


def _verify_default(profile, safe_paths):
    shortcut = profile.group / "Dottttt.lnk"
    executable = profile.installed / "Dottttt.exe"
    info = safe_paths(shortcut)
    if not stat.S_ISREG(info.st_mode) or not 76 <= info.st_size <= 65536:
        return False
    if not stat.S_ISREG(safe_paths(executable).st_mode):
        return False
    return _matches_description(shortcut, executable)


def main():
    # No caller-supplied path, argument, environment override or alternate
    # credentials. The parent retains the actual launch path independently.
    if (os.name != "nt" or len(sys.argv) != 1 or not sys.flags.isolated
            or not sys.flags.no_site or not sys.flags.dont_write_bytecode or sys.flags.optimize):
        return 2
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from windows import native_profile_installer_baseline as baseline

        profile = baseline._actual_profile(baseline._AppNative())
        return 0 if _verify_default(profile, baseline.preflight.safe_paths) else 2
    except Exception:
        return 2  # Parent emits only a fixed stage/error; never print profile data.


if __name__ == "__main__":
    raise SystemExit(main())

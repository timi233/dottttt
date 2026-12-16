"""Opt-in, source-only custody of one fixed CPython fixture child.

Never opens a listener, starts an app backend or grants authority. Import is
inert. This is evidence for the opted-in checkout and synchronous tiny frames,
not the transport for untrusted commands or arbitrary input.
"""
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
import os
from pathlib import Path
import subprocess
import sys
from threading import Lock, current_thread
from time import monotonic, sleep

from mobile_local_operation_ipc import _ARM, _CTL
from mobile_local_stage_ipc import _FRAME


_FIXTURE = Path(__file__).with_name("run_windows_inherited_control_acceptance.py").resolve()
_ROOT = _FIXTURE.parents[2]
_WAIT = 7
_MODES = frozenset(("exact", "wrong-scope", "wrong-receipt", "short-receipt",
                    "lost-receipt", "no-drain", "extra-terminal",
                    "handoff-reviewed", "handoff-wrong-receipt"))
_BOOT_MODES = ("joined-boot", "joined-boot-mismatch")
_EOF = -1
_CREATE_SUSPENDED = 0x00000004
_ERROR_BROKEN_PIPE = 109
_WINDOWS_CPYTHON = sys.platform == "win32" and sys.implementation.name == "cpython"
_LAUNCH = Lock()


def _check(condition, name):
    if not condition:
        raise AssertionError(name)


@dataclass(frozen=True)
class _ObservedRead:
    data: bytes
    end: str  # frame | eof | timeout | error

    @property
    def frame(self):
        return self.data if self.end == "frame" else None


@dataclass(frozen=True)
class _Image:
    path: str
    volume: int
    file_id: bytes


@contextmanager
def _one_resume(pin, observe, release):
    # This is fixture-local lifetime bookkeeping, not a product credential.
    # A process ID, a copied snapshot or a previous launch's otherwise equal
    # image cannot select this launch. Any attempt, including failure, spends it.
    fresh = True

    def resume(selected):
        nonlocal fresh
        _check(fresh, "retired fixture launch")
        fresh = False
        _check(type(pin) is _Image and selected is pin, "not this creation's image pin")
        current = observe()
        _check(type(current) is _Image and current == pin, "owned child image mismatch")
        release()

    try:
        yield resume
    finally:
        fresh = False  # Never touch a recycled numeric HANDLE after teardown.


class _Exchange:
    """One owner's tiny frame exchange. Transport state is not authorization."""

    def __init__(self, native, handles, pin, resume, check_pending, wait_exit, end, *, live=None, boot_scope=None):
        self._native = native
        self._handles = handles
        self._thread = current_thread()
        self.pin = pin
        self._resume = resume
        self._pending = check_pending
        self._wait = wait_exit
        self._live = live
        self._boot_scope = boot_scope  # source evidence only; not a transferable receipt
        self._end = end
        self._stage = "suspended"
        self._ran = False

    def _guard(self):
        _check(current_thread() is self._thread, "fixture exchange belongs to its creation thread")
        _check(self._stage != "closed", "closed fixture exchange")

    def _step(self, stage):
        self._guard()
        _check(self._stage == stage, "fixture exchange is spent or out of order")
        self._stage = "spent"
        if monotonic() >= self._end:
            raise TimeoutError("fixture exchange deadline")

    def resume(self, selection):
        self._step("suspended")
        self._resume(selection)
        if monotonic() >= self._end:
            raise TimeoutError("fixture resume returned after deadline")
        self._stage, self._ran = "generation", True

    def pending(self):
        # Test assertion only. A live child and empty pipe are not acceptance.
        self._guard()
        _check(not self._ran, "fixture child already resumed")
        return self._pending()

    def _read(self, index, length, advance=None):
        observed = self._native.read(self._handles[index], length, self._end)
        if observed.frame is not None and advance is not None:
            self._stage = advance
        return observed

    def _write(self, index, packet, length):
        _check(type(packet) is bytes and len(packet) == length, "wrong fixture frame size")
        self._native.write(self._handles[index], packet, self._end)

    def generation(self):
        self._step("generation")
        return self._read(0, _FRAME.size, "accept")

    def accept(self, packet):
        self._step("accept")
        self._write(1, packet, _FRAME.size)
        self._stage = "install"

    def install(self, packet):
        self._step("install")
        self._write(2, packet, _ARM.size)
        return self._read(3, _CTL.size, "withdraw")

    def withdraw(self, packet):
        self._step("withdraw")
        self._write(2, packet, _CTL.size)
        return self._read(3, _CTL.size, "terminal")

    def role_live(self):
        # Calling this does not open or duplicate a process and never samples
        # a handle from a different thread or a retired creation.
        return (current_thread() is self._thread and self._stage == "withdraw" and self._ran
                and monotonic() < self._end and self._live is not None and self._live()
                and monotonic() < self._end)

    def terminal(self):
        self._step("terminal")
        return self._native.terminal(self._handles[3], self._end)

    def wait_clean_exit(self):
        self._guard()
        _check(self._ran, "no pending fixture exit")
        self._ran, self._stage = False, "spent"
        self._wait(self._end)

    def _retire(self):
        self._stage, self._ran, self._handles = "closed", False, ()
        self._native = self._resume = self._pending = self._wait = self._live = self._boot_scope = None


class _ThreadScope:
    def __init__(self, context):
        self._owner = current_thread()
        self._context = context

    def _guard(self):
        _check(current_thread() is self._owner, "fixture scope belongs to its creation thread")

    def __enter__(self):
        self._guard()
        return self._context.__enter__()

    def __exit__(self, *exc):
        self._guard()
        return self._context.__exit__(*exc)


class _Win:
    def __init__(self, *, opt_in=False):
        if opt_in is not True:
            raise RuntimeError("Fixed Windows child needs explicit opt-in")
        if not _WINDOWS_CPYTHON:
            raise RuntimeError("Native fixture needs CPython Windows; no fallback")
        import _winapi
        import ctypes as c
        from ctypes import wintypes as w

        self.api = _winapi
        kernel = c.WinDLL("kernel32", use_last_error=True)

        def bind(name, result, *args):
            call = getattr(kernel, name)
            call.argtypes, call.restype = args, result
            return call

        self._resume = bind("ResumeThread", w.DWORD, w.HANDLE)
        self._image_name = bind("QueryFullProcessImageNameW", w.BOOL, w.HANDLE,
                                w.DWORD, w.LPWSTR, c.POINTER(w.DWORD))
        self._drive = bind("GetDriveTypeW", w.DWORD, w.LPCWSTR)
        self._open = bind("CreateFileW", w.HANDLE, w.LPCWSTR, w.DWORD, w.DWORD,
                          c.c_void_p, w.DWORD, w.DWORD, w.HANDLE)
        self._info = bind("GetFileInformationByHandleEx", w.BOOL, w.HANDLE,
                          c.c_int, c.c_void_p, w.DWORD)
        self._volume = bind("GetVolumeInformationByHandleW", w.BOOL, w.HANDLE,
                            w.LPWSTR, w.DWORD, w.LPDWORD, w.LPDWORD, w.LPDWORD, w.LPWSTR, w.DWORD)
        self._final = bind("GetFinalPathNameByHandleW", w.DWORD, w.HANDLE, w.LPWSTR, w.DWORD, w.DWORD)

    @contextmanager
    def _held_image(self, path):
        import ctypes as c
        from ctypes import wintypes as w

        class FileId(c.Structure):
            _fields_ = [("volume", c.c_uint64), ("identifier", c.c_ubyte * 16)]

        drive, tail = os.path.splitdrive(path)
        _check(len(drive) == 2 and drive[1] == ":" and tail.startswith("\\")
               and self._drive(drive + "\\") == 3, "expected local fixed drive")
        # GENERIC_READ (not just a metadata query); share only read;
        # OPEN_EXISTING, OPEN_REPARSE_POINT.
        handle = self._open(path, 0x80000000, 1, None, 3, 0x00200000, None)
        if handle in (None, c.c_void_p(-1).value):
            raise c.WinError(c.get_last_error())
        try:
            _check(not os.get_handle_inheritable(handle), "image pin is inheritable")
            fs, final = c.create_unicode_buffer(32), c.create_unicode_buffer(32768)
            _check(self._volume(handle, None, 0, None, None, None, fs, len(fs))
                   and fs.value == "NTFS", "expected NTFS image")
            attrs, key = (w.DWORD * 2)(), FileId()
            # FileAttributeTagInfo and FileIdInfo from the open file, not stat(path).
            _check(self._info(handle, 9, c.byref(attrs), c.sizeof(attrs))
                   and not (attrs[0] & (0x400 | 0x10)) and not attrs[1], "redirected image leaf")
            _check(self._info(handle, 18, c.byref(key), c.sizeof(key)) and any(key.identifier),
                   "missing image file identity")
            count = self._final(handle, final, len(final), 0)
            _check(0 < count < len(final) and final.value == "\\\\?\\" + path,
                   "noncanonical fixture image")
            yield _Image(path, key.volume, bytes(key.identifier))
        finally:
            self.api.CloseHandle(handle)

    def peek(self, handle):
        try:
            return self.api.PeekNamedPipe(handle)[0]
        except OSError as exc:
            if exc.winerror == _ERROR_BROKEN_PIPE:
                return _EOF
            raise

    def read(self, handle, length, end):
        _check(0 < length <= _ARM.size, "invalid fixture read bound")
        data = bytearray()
        while len(data) < length and monotonic() < end:
            pending = self.peek(handle)
            if monotonic() >= end:
                break
            if pending == _EOF:
                return _ObservedRead(bytes(data), "eof")
            if not pending:
                sleep(.005)
                continue
            # One reader per endpoint, consume no more than was just peeked.
            cap = min(pending, length - len(data), 7)
            part, err = self.api.ReadFile(handle, cap)
            if err or not 0 < len(part) <= cap:
                return _ObservedRead(bytes(data), "error")
            data.extend(part)
        return _ObservedRead(bytes(data), "frame" if len(data) == length and monotonic() < end else "timeout")

    def terminal(self, handle, end):
        while monotonic() < end:
            state = self.peek(handle)
            if monotonic() >= end:
                break
            if state == _EOF:
                return "eof"
            if state:
                return "extra"  # A matching frame followed by data is not terminal.
            sleep(.005)
        return "timeout"

    def write(self, handle, data, end):
        _check(type(data) is bytes and 0 < len(data) <= _ARM.size, "invalid fixture write bound")
        # Controlled fixture only: maximum aggregate outgoing bytes is far
        # below its 4096-byte pipe buffer, even if the other side never reads.
        # Never hold a work/store lock, or generalize synchronous this way.
        for start in range(0, len(data), 3):
            if monotonic() >= end:
                raise TimeoutError("fixture write deadline")
            chunk = data[start:start + 3]
            written, err = self.api.WriteFile(handle, chunk)
            _check(err == 0 and written == len(chunk), "fixture write incomplete")
            if monotonic() >= end:
                raise TimeoutError("fixture write deadline")

    def _stopped(self, hprocess, milliseconds):
        answer = self.api.WaitForSingleObject(hprocess, milliseconds)
        _check(answer in (self.api.WAIT_OBJECT_0, self.api.WAIT_TIMEOUT), "unexpected owned HANDLE wait")
        return answer == self.api.WAIT_OBJECT_0

    def _cleanup_child(self, hprocess):
        try:
            if not self._stopped(hprocess, 0):
                # Error cleanup only: this HANDLE came directly from our one
                # CreateProcess call. Never reopen or signal by PID.
                try:
                    self.api.TerminateProcess(hprocess, 73)
                except OSError:
                    if not self._stopped(hprocess, 0):
                        raise
                _check(self._stopped(hprocess, 2_000), "fixture child did not stop after bounded cleanup")
        finally:
            self.api.CloseHandle(hprocess)

    def suspended(self, mode):
        # Do not transfer scope enter/exit to a different thread. A caller
        # must use with on its creating thread, not retain or pool the scope.
        _check(type(mode) is str and mode in _MODES, "no arbitrary child launch")
        return _ThreadScope(self._suspended(mode))

    def suspended_boot(self, *, wrong_capsule=False):
        _check(type(wrong_capsule) is bool, "fixed capsule fixture case expected")
        return _ThreadScope(self._suspended(_BOOT_MODES[int(wrong_capsule)]))

    @contextmanager
    def _suspended(self, mode):
        import ctypes as c
        from ctypes import wintypes as w

        _check(type(mode) is str and (mode in _MODES or mode in _BOOT_MODES), "no arbitrary child launch")
        launcher = str(Path(sys.executable).resolve(strict=True))
        with ExitStack() as stack:
            _check(_LAUNCH.acquire(blocking=False), "fixed child fixture already active")
            stack.callback(_LAUNCH.release)
            pin = stack.enter_context(self._held_image(launcher))
            open_handles = set()

            def close(h):
                if h in open_handles:
                    open_handles.remove(h)
                    self.api.CloseHandle(h)

            def pipe():
                pair = self.api.CreatePipe(None, 4096)
                for h in pair:
                    open_handles.add(h)
                    stack.callback(close, h)
                _check(all(not os.get_handle_inheritable(h) for h in pair), "default pipe cannot be inheritable")
                return pair

            g_read, g_child_write = pipe()
            g_child_read, g_write = pipe()
            o_child_read, o_write = pipe()
            o_read, o_child_write = pipe()
            decoy_read, decoy_write = pipe()
            roles = g_child_write, g_child_read, o_child_read, o_child_write
            # Closing this scope drops the parent's BOOT handle *before*
            # anyone can release the suspended child or sample its controls.
            with ExitStack() as section:
                extra, boot_scope, exit_code = (), None, 0
                command = [launcher, "-I", "-S", "-B", str(_FIXTURE), "--fixed-win-child", mode]
                if mode in _BOOT_MODES:
                    from dataclasses import replace
                    from secrets import token_bytes
                    from evidence.mobile.run_windows_boot_section_acceptance import (
                        _JOINED, _REJECTED_CAPSULE, _fixture_scope, _pack, _publish, _sample,
                    )
                    expected = _sample(token_bytes(16))
                    outgoing = expected
                    if mode == "joined-boot-mismatch":
                        old = expected.launch
                        outgoing = replace(expected, launch=bytes([old[0] ^ 0x80]) + old[1:])
                        exit_code = _REJECTED_CAPSULE
                    boot_scope = _fixture_scope(_pack(expected), expected)
                    capsule = section.enter_context(_publish(outgoing, opt_in=True))
                    boot_handle = capsule._claim_child_handle()
                    extra = (boot_handle,)
                    command = [launcher, "-I", "-S", "-B",
                               str(_FIXTURE.with_name("run_windows_boot_section_acceptance.py")),
                               _JOINED, str(boot_handle), expected.launch.hex()]
                allow = roles + extra
                _check(len(set(allow + (decoy_write,))) == len(allow) + 1, "aliased anonymous fixture objects")
                for lease in allow + (decoy_write,):
                    os.set_handle_inheritable(lease, True)
                startup = subprocess.STARTUPINFO(lpAttributeList={"handle_list": list(allow)})
                command = subprocess.list2cmdline([*command, *map(str, roles)])
                # CPython Windows CreateProcess wrapper returns the raw owned
                # process and thread HANDLEs for explicit custody/closure.
                hprocess, hthread, _, _ = self.api.CreateProcess(launcher, command, None, None,
                    True, _CREATE_SUSPENDED | subprocess.CREATE_NO_WINDOW, None, str(_ROOT), startup)
                stack.callback(self._cleanup_child, hprocess)
                open_handles.add(hthread)
                stack.callback(close, hthread)
            for lease in roles + (decoy_write,):
                close(lease)
            # Child has never executed code. Excluded inheritable decoy
            # must already have EOF; intended child writers must not.
            _check(self.peek(decoy_read) == _EOF, "excluded ordinary inheritable pipe was leaked")
            _check(self.peek(g_read) == 0 and self.peek(o_read) == 0, "required child write role was not retained")
            _check(not self._stopped(hprocess, 0), "created child unexpectedly stopped")
            end = monotonic() + _WAIT

            def observe():
                _check(not self._stopped(hprocess, 0), "owned child exited before image check")
                image = c.create_unicode_buffer(32768)
                size = w.DWORD(len(image))
                if not self._image_name(hprocess, 0, image, c.byref(size)):
                    raise c.WinError(c.get_last_error())
                _check(0 < size.value < len(image) and image.value == launcher,
                       "unexpected owned image path")
                with self._held_image(image.value) as same:
                    return same

            def release():
                _check(not self._stopped(hprocess, 0) and monotonic() < end,
                       "owned child exited or expired before resume")
                _check(self._resume(hthread) == 1, "could not release exact suspended child")
                close(hthread)

            with _one_resume(pin, observe, release) as resume:
                def clean_exit(end):
                    milliseconds = int((end - monotonic()) * 1_000)
                    _check(milliseconds >= 0 and self._stopped(hprocess, milliseconds)
                           and monotonic() < end, "exact child exit was not observed before deadline")
                    _check(self.api.GetExitCodeProcess(hprocess) == exit_code and monotonic() < end,
                           "fixture child failed or exit code arrived after deadline")

                def pending():
                    return not self._stopped(hprocess, 0) and self.peek(g_read) == self.peek(o_read) == 0

                exchange = _Exchange(self, (g_read, g_write, o_write, o_read),
                                     pin, resume, pending, clean_exit, end,
                                     live=lambda: not self._stopped(hprocess, 0),
                                     boot_scope=boot_scope)
                try:
                    yield exchange
                finally:
                    exchange._retire()

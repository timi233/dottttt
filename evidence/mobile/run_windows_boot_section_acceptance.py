"""Disposable same-process and child evidence for a Windows read-only BOOT section.

The child receives a fixed synthetic record in an unnamed pagefile section.
The joined case also observes both ordered native control lanes of that same
owned fixture child. No App, database, listener, real client, credentials,
model, or authority. This entry is not imported by the shipped runtime.
Record equality and these dedicated fixture frames are not peer
identity, workspace ownership, production control receipts, or readiness.
"""
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, replace
from hashlib import sha256
import os
from pathlib import Path
from secrets import compare_digest, token_bytes
import struct
import subprocess
import sys
from threading import current_thread
from time import monotonic
import unittest


_WINDOWS = sys.platform == "win32" and sys.implementation.name == "cpython"
_FIXTURE = Path(__file__).resolve()
_RECORD = struct.Struct("!8s32s16s16s16s")
_MAGIC = b"DOTBOOT1"
_READ = 0x0004  # FILE_MAP_READ / SECTION_MAP_READ
_PAGE_READWRITE = 0x04
_CONTROL = "--fixed-boot-section-reader"
_JOINED = "--fixed-boot-and-controls"
_REJECTED_CAPSULE = 37
_STAGE, _ARM, _CONTROL_ACK = (struct.Struct("!4s16sQ32s"), struct.Struct("!4s32s16s16s32sQB"),
                             struct.Struct("!4s32s"))
_NS = 10**9
# These evidence-only markers/zero rights are not accepted as a production
# ACTIVATE, operation offer, installation, withdrawal or drain.
_GEN, _GEN_ACK, _OFFER, _INSTALLED, _WITHDRAW, _DRAIN = (
    b"BSG1", b"BSA1", b"BSO1", b"BSI1", b"BSR1", b"BSD1")


@dataclass(frozen=True)
class _Boot:
    scope: bytes
    launch: bytes
    generation_role: bytes
    operation_role: bytes


def _sample(launch):
    # Fixed synthetic labels. These are NOT actual endpoints or an authority.
    return _Boot(b"S" * 32, launch, b"G" * 16, b"O" * 16)


def _pack(boot):
    if type(boot) is not _Boot:
        raise ValueError("exact synthetic BOOT expected")
    fields = boot.scope, boot.launch, boot.generation_role, boot.operation_role
    if (any(type(value) is not bytes or len(value) != size or not any(value)
            for value, size in zip(fields, (32, 16, 16, 16)))
            or boot.generation_role == boot.operation_role):
        raise ValueError("invalid synthetic BOOT fields")
    return _RECORD.pack(_MAGIC, *fields)


def _matches(raw, expected):
    return type(raw) is bytes and len(raw) == _RECORD.size and compare_digest(raw, _pack(expected))


class _Native:
    def __init__(self):
        if not _WINDOWS:
            raise RuntimeError("native Windows CPython required; no fallback")
        import ctypes as c
        from ctypes import wintypes as w

        self.c = c
        kernel = c.WinDLL("kernel32", use_last_error=True)
        ntdll = c.WinDLL("ntdll")
        ptr = c.c_void_p

        def bind(dll, name, result, *args):
            f = getattr(dll, name)
            f.argtypes, f.restype = args, result
            return f

        self.create = bind(kernel, "CreateFileMappingW", w.HANDLE, w.HANDLE, ptr,
                           w.DWORD, w.DWORD, w.DWORD, w.LPCWSTR)
        self.map = bind(kernel, "MapViewOfFile", ptr, w.HANDLE, w.DWORD,
                        w.DWORD, w.DWORD, c.c_size_t)
        self.unmap = bind(kernel, "UnmapViewOfFile", w.BOOL, ptr)
        self.close = bind(kernel, "CloseHandle", w.BOOL, w.HANDLE)
        self.current = bind(kernel, "GetCurrentProcess", w.HANDLE)
        self.dup = bind(kernel, "DuplicateHandle", w.BOOL, w.HANDLE, w.HANDLE, w.HANDLE,
                        c.POINTER(w.HANDLE), w.DWORD, w.BOOL, w.DWORD)
        self.query = bind(ntdll, "NtQueryObject", w.LONG, w.HANDLE, c.c_int, ptr, w.ULONG,
                          c.POINTER(w.ULONG))
        self.result_handle = w.HANDLE
        self.info_size = w.ULONG
        # PUBLIC_OBJECT_BASIC_INFORMATION: Attributes, GrantedAccess,
        # HandleCount, PointerCount, and ten ULONG reserved entries.
        self.info = w.ULONG * 14

    def check(self, value):
        if not value:
            raise self.c.WinError(self.c.get_last_error())
        return value

    @contextmanager
    def view(self, handle, access):
        base = self.check(self.map(handle, access, 0, 0, _RECORD.size))
        try:
            yield base
        finally:
            self.check(self.unmap(base))

    def reduced(self, writable):
        here, result = self.current(), self.result_handle()
        # Only our pseudo-handle; do not open or duplicate into any other
        # process. Zero options explicitly does not request SAME_ACCESS.
        self.check(self.dup(here, writable, here, self.c.byref(result), _READ, False, 0))
        return result.value

    def read_only(self, handle, *, sole=False):
        info, returned = self.info(), self.info_size()
        status = self.query(handle, 0, self.c.byref(info), self.c.sizeof(info), self.c.byref(returned))
        if status != 0 or returned.value < 12 or info[1] != _READ or (sole and info[2] != 1):
            raise AssertionError("BOOT handle did not retain the exact read-only access mask")

    def read_packet(self, handle):
        self.read_only(handle)
        with self.view(handle, _READ) as base:
            return self.c.string_at(base, _RECORD.size)


class _LocalLease:
    # The caller never reopens by file name or process ID. This object is
    # temporary fixture custody, not a verified peer, route, or permission.
    def __init__(self, native, handle):
        self._native, self._handle, self._owner = native, handle, current_thread()
        self._started = False

    def _current(self):
        if self._handle is None or current_thread() is not self._owner:
            raise RuntimeError("BOOT section scope retired")
        return self._handle

    def read(self, expected):
        return _matches(self._native.read_packet(self._current()), expected)

    def _claim_child_handle(self):
        # Used only by the fixed evidence launchers. No writable view or
        # publisher handle survives to here.
        handle = self._current()
        if self._started:
            raise RuntimeError("BOOT fixture launch already attempted")
        self._started = True
        self._native.read_only(handle, sole=True)
        if os.get_handle_inheritable(handle):
            raise AssertionError("BOOT source was already inheritable")
        return handle

    def _start(self, expected):
        _pack(expected)
        handle = self._claim_child_handle()
        startup = subprocess.STARTUPINFO(lpAttributeList={"handle_list": [handle]})
        os.set_handle_inheritable(handle, True)
        try:
            return subprocess.Popen(
                [sys.executable, "-I", "-S", "-B", str(_FIXTURE), _CONTROL, str(handle), expected.launch.hex()],
                startupinfo=startup, close_fds=True, creationflags=subprocess.CREATE_NO_WINDOW,
                cwd=_FIXTURE.parent,
            )
        finally:
            os.set_handle_inheritable(handle, False)


@contextmanager
def _publish(expected, *, opt_in=False):
    if opt_in is not True:
        raise RuntimeError("BOOT section fixture must be explicitly opted in")
    data = _pack(expected)
    api = _Native()
    with ExitStack() as reduced:
        invalid = api.c.c_void_p(-1).value
        writable = api.check(api.create(invalid, None, _PAGE_READWRITE, 0, len(data), None))
        try:
            with api.view(writable, 0x0002) as base:  # FILE_MAP_WRITE
                api.c.memmove(base, data, len(data))
            reader = api.reduced(writable)
            reduced.callback(_close, api, reader)
        finally:
            _close(api, writable)
        api.read_only(reader, sole=True)
        if os.get_handle_inheritable(reader):
            raise AssertionError("BOOT section initially inheritable")
        lease = _LocalLease(api, reader)
        try:
            yield lease
        finally:
            lease._handle = None


def _close(api, handle):
    api.check(api.close(handle))


def _fixed_reader(locator, nonce):
    # Receive the current process's one explicitly inherited synthetic
    # section. Never open another process, named object, file or endpoint.
    api = _Native()
    h = int(locator)
    wanted = _sample(bytes.fromhex(nonce))
    if h <= 0 or not os.get_handle_inheritable(h):
        raise AssertionError("BOOT section not inherited")
    try:
        os.set_handle_inheritable(h, False)
        if not _matches(api.read_packet(h), wanted):
            raise AssertionError("BOOT does not match exact synthetic launch")
    finally:
        _close(api, h)


def _fixture_scope(raw, expected):
    if not _matches(raw, expected):
        return None
    return sha256(b"dot/windows-source-fixture/boot-and-controls/1\\0" + raw).digest()


def _boot_offer(scope, generation, stamp):
    return _ARM.pack(_OFFER, scope, generation, b"X" * 16, b"U" * 32, stamp, 0)


def _boot_ack(phase, offer):
    return _CONTROL_ACK.pack(phase, sha256(b"dot/windows-source-fixture/boot-offer/1\\0" + offer).digest())


def _fixture_win():
    # Isolated Python (-I) ignores cwd and PYTHONPATH. Only import the exact
    # fixed checkout, and only from the native joined proof.
    root = str(_FIXTURE.parents[2])
    if root not in sys.path:
        sys.path.insert(0, root)
    from evidence.mobile.windows_fixed_child_lifecycle import _Win
    return _Win(opt_in=True)


def _owned_channel_child(locator, nonce, roles):
    scope_api = _Native()
    pipe_api = _fixture_win()
    h = int(locator)
    expected = _sample(bytes.fromhex(nonce))
    if (len(roles) != 4 or len(set((h, *roles))) != 5
            or not all(v > 2 and os.get_handle_inheritable(v) for v in (h, *roles))
            or any(pipe_api.api.GetFileType(v) != 3 for v in roles)):
        raise AssertionError("fixed child did not retain five distinct inherited objects")
    gen_out, gen_in, op_in, op_out = roles
    with ExitStack() as pipes:
        for role in roles:
            pipes.callback(pipe_api.api.CloseHandle, role)
        try:
            for member in (h, *roles):
                os.set_handle_inheritable(member, False)
                if os.get_handle_inheritable(member):
                    raise AssertionError("fixed child did not retire inheritability")
            # The suspended child's parent has already closed its duplicate.
            scope_api.read_only(h, sole=True)
            scope = _fixture_scope(scope_api.read_packet(h), expected)
        finally:
            _close(scope_api, h)
        if scope is None:
            return _REJECTED_CAPSULE  # distinct negative, before writing any controls
        gen = token_bytes(16)
        end = monotonic() + 5
        stamp = int(end * _NS)
        pipe_api.write(gen_out, _STAGE.pack(_GEN, gen, stamp, scope), end)
        if pipe_api.read(gen_in, _STAGE.size, end).frame != _STAGE.pack(_GEN_ACK, gen, stamp, scope):
            raise AssertionError("wrong or missing joined fixture GEN echo")
        offer = _boot_offer(scope, gen, stamp)
        if pipe_api.read(op_in, _ARM.size, end).frame != offer:
            raise AssertionError("wrong or missing joined fixture OP offer")
        pipe_api.write(op_out, _boot_ack(_INSTALLED, offer), end)
        if pipe_api.read(op_in, _CONTROL_ACK.size, end).frame != _boot_ack(_WITHDRAW, offer):
            raise AssertionError("wrong or missing joined fixture OP retirement echo")
        pipe_api.write(op_out, _boot_ack(_DRAIN, offer), end)
    return 0


class PortableBoot(unittest.TestCase):
    def test_exact_shape_scope_launch_and_distinct_roles(self):
        expected = _sample(b"L" * 16)
        raw = _pack(expected)
        self.assertTrue(_matches(raw, expected))
        for other in (replace(expected, scope=b"U" * 32), replace(expected, launch=b"M" * 16),
                      replace(expected, generation_role=b"A" * 16),
                      replace(expected, operation_role=b"B" * 16)):
            self.assertFalse(_matches(raw, other))
        for invalid in (raw[:-1], raw + b"x", bytearray(raw), b"X" + raw[1:]):
            self.assertFalse(_matches(invalid, expected))
        with self.assertRaises(ValueError):
            _pack(replace(expected, operation_role=expected.generation_role))

    def test_joined_synthetic_receipts_are_exact_and_not_production_rights(self):
        boot = _sample(b"L" * 16)
        raw = _pack(boot)
        scope = _fixture_scope(raw, boot)
        self.assertEqual(len(scope), 32)
        self.assertIsNone(_fixture_scope(_pack(replace(boot, launch=b"Z" * 16)), boot))
        other = _sample(b"Y" * 16)
        different = _fixture_scope(_pack(other), other)
        self.assertNotEqual(scope, different)
        offer = _boot_offer(scope, b"G" * 16, 300)
        self.assertEqual(_ARM.unpack(offer)[-1], 0)
        self.assertNotEqual(offer[:4], b"OPA1")
        self.assertNotEqual(_boot_ack(_INSTALLED, offer),
                            _boot_ack(_INSTALLED, _boot_offer(different, b"G" * 16, 300)))
        self.assertNotEqual(_boot_ack(_INSTALLED, offer), _boot_ack(_DRAIN, offer))

    def test_default_off_before_opens_and_no_non_windows_fallback(self):
        with self.assertRaisesRegex(RuntimeError, "explicitly opted in"):
            with _publish(_sample(b"L" * 16), opt_in=1):
                self.fail("non-bool fixture opt-in opened an object")
        if not _WINDOWS:
            with self.assertRaisesRegex(RuntimeError, "no fallback"):
                with _publish(_sample(b"L" * 16), opt_in=True):
                    self.fail("non-Windows fixture created a fake substitute")


@unittest.skipUnless(_WINDOWS, "Windows section access and inheritance are not proved on this host")
class WindowsBootSection(unittest.TestCase):
    def test_readonly_reduced_lease_and_retirement(self):
        selected = _sample(token_bytes(16))
        with _publish(selected, opt_in=True) as lease:
            self.assertTrue(lease.read(selected))
            self.assertFalse(lease.read(replace(selected, launch=b"Z" * 16)))
        with self.assertRaisesRegex(RuntimeError, "retired"):
            lease.read(selected)

    def test_fixed_owned_child_reads_same_capsule_with_reduced_access(self):
        selected = _sample(token_bytes(16))
        proc = None
        try:
            with _publish(selected, opt_in=True) as lease:
                proc = lease._start(selected)
                with self.assertRaisesRegex(RuntimeError, "already attempted"):
                    lease._start(selected)
            self.assertEqual(proc.wait(timeout=6), 0)
        finally:
            if proc is not None and proc.poll() is None:
                proc.kill()  # Windows Popen acts on the retained owned handle.
                proc.wait(timeout=2)


    def test_joined_fixed_child_boot_precedes_both_control_receipts(self):
        with _fixture_win().suspended_boot() as owned:
            self.assertTrue(owned.pending())
            scope = owned._boot_scope
            owned.resume(owned.pin)
            seen = owned.generation().frame
            self.assertIsNotNone(seen)
            phase, gen, stamp, actual_scope = _STAGE.unpack(seen)
            now = monotonic()
            self.assertEqual((phase, actual_scope), (_GEN, scope))
            self.assertTrue(any(gen) and now < stamp / _NS <= now + 6)
            owned.accept(_STAGE.pack(_GEN_ACK, gen, stamp, scope))
            offer = _boot_offer(scope, gen, stamp)
            self.assertEqual(owned.install(offer).frame, _boot_ack(_INSTALLED, offer))
            self.assertEqual(owned.withdraw(_boot_ack(_WITHDRAW, offer)).frame, _boot_ack(_DRAIN, offer))
            self.assertEqual(owned.terminal(), "eof")
            owned.wait_clean_exit()
        self.assertIsNone(owned._boot_scope)

    def test_mismatched_boot_fixed_child_refuses_before_any_gen(self):
        with _fixture_win().suspended_boot(wrong_capsule=True) as owned:
            self.assertTrue(owned.pending())
            owned.resume(owned.pin)
            stopped = owned.generation()
            self.assertEqual((stopped.end, stopped.data), ("eof", b""))
            owned.wait_clean_exit()  # exact dedicated mismatch exit, not an arbitrary clean EOF


if __name__ == "__main__":
    if len(sys.argv) == 8 and sys.argv[1] == _JOINED:
        raise SystemExit(_owned_channel_child(sys.argv[2], sys.argv[3], tuple(map(int, sys.argv[4:]))))
    elif len(sys.argv) == 4 and sys.argv[1] == _CONTROL:
        _fixed_reader(*sys.argv[2:])
    else:
        require_native = "--require-native" in sys.argv[1:]
        if require_native:
            if not _WINDOWS:
                raise SystemExit("Windows CPython native BOOT gate was not executed")
            sys.argv.remove("--require-native")
            if any(flag not in ("-v", "-q", "--verbose", "--quiet") for flag in sys.argv[1:]):
                raise SystemExit("Native BOOT gate requires the complete default suite")
        result = unittest.main(exit=False).result
        if require_native and (result.testsRun != 7 or result.skipped):
            raise SystemExit("Windows native BOOT gate needs all seven cases, without skips")
        raise SystemExit(0 if result.wasSuccessful() else 1)

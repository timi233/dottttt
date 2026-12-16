"""Disposable ordinary-user Win32 native handle evidence, never a product entry.

Run from a CPython Windows source checkout. The fixed self-child never runs a
backend or accepts a program, process ID, user input, credentials, or command
from either pipe. It exchanges only synthetic copies of existing GEN/OP
frames. Linux runs only the independent pure protocol assertions.
"""
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from hmac import compare_digest
import os
from pathlib import Path
from secrets import token_bytes
import subprocess
import sys
from time import monotonic, sleep
import unittest
from uuid import UUID


_FIXTURE = Path(__file__).resolve()
_ROOT = _FIXTURE.parents[2]
# Isolated child deliberately ignores PYTHONPATH, cwd and user site entries.
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from mobile_desktop_operation_permit import NativeOperationProjection
from mobile_local_operation_ipc import (
    _ARM, _CTL, _DRAINED, _INSTALL, _REVOKE, _decode, _encode, _tag,
)
from mobile_local_stage_ipc import _ACCEPT, _ACTIVATE, _FRAME, _commitment


_NS, _WAIT = 10**9, 7
_SCOPE = _commitment(("fixture", "desktop", "device", "session", "workspace", "d" * 32),
                     "https://fixtures.example:24777")
_EXACT = "d7db1029-cec5-4eb8-94e0-009a7ea2f326"
_OTHER = "187907d0-b0f9-4fdc-9a44-76833255ef28"
_DIGEST = b"R" * 32
_MODES = frozenset(("exact", "wrong-scope", "wrong-receipt", "short-receipt",
                    "lost-receipt", "no-drain", "extra-terminal"))
_EOF = -1
_EXISTING_WIN32_PIPE_TYPE = 3
_CREATE_SUSPENDED = 0x00000004
_ERROR_BROKEN_PIPE = 109
_WINDOWS_CPYTHON = sys.platform == "win32" and sys.implementation.name == "cpython"


def _check(condition, name):
    if not condition:
        raise AssertionError(name)


def _generation(packet, *, now):
    if type(packet) is not bytes or len(packet) != _FRAME.size:
        return None
    phase, gen, stamp, scope = _FRAME.unpack(packet)
    return ((gen, stamp) if phase == _ACTIVATE and any(gen) and compare_digest(scope, _SCOPE)
            and now < stamp / _NS <= now + 35 else None)


def _projection(generation, deadline, *, operation=_EXACT):
    encoded = _encode(NativeOperationProjection(
        _SCOPE, generation.hex(), operation, _DIGEST, min(monotonic() + 18, deadline), True, True), deadline)
    _check(encoded is not None, "fixture could not project exact operation")
    return encoded


def _same_operation(frame, generation, deadline):
    item = _decode(frame)
    return (type(item) is NativeOperationProjection and item.scope_commitment == _SCOPE
            and item.generation == generation.hex() and item.operation_id == _EXACT
            and compare_digest(item.digest, _DIGEST) and monotonic() < item.expires <= deadline)


def _receipt(packet, kind, arm):
    return type(packet) is bytes and compare_digest(packet, _CTL.pack(kind, _tag(arm)))


@dataclass(frozen=True)
class _ObservedRead:
    data: bytes
    end: str  # frame | eof | timeout | error

    @property
    def frame(self):
        return self.data if self.end == "frame" else None


def _other_operation_arm(arm):
    # Change only the exact operation UUID, not a second expiry computed at
    # another instant. The receiver can assert the precise wrong receipt.
    phase, scope, gen, _, digest, stamp, rights = _ARM.unpack(arm)
    return _ARM.pack(phase, scope, gen, UUID(_OTHER).bytes, digest, stamp, rights)


def _install_failure(observed, arm):
    if _receipt(observed.frame, _INSTALL, _other_operation_arm(arm)):
        return "other-operation-ack"
    if observed.end == "eof":
        if not observed.data:
            return "empty-install-eof"
        if observed.data == _CTL.pack(_INSTALL, _tag(arm))[:11]:
            return "11-byte-install-eof"
    return "unexpected-install-" + observed.end


@dataclass(frozen=True)
class Observed:
    generation: bool
    installed: bool
    drained: bool
    boundary: str


class _Win:
    def __init__(self):
        if not _WINDOWS_CPYTHON:
            raise RuntimeError("Native fixture needs CPython Windows; no fallback")
        import _winapi
        from ctypes import WinDLL, wintypes

        self.api = _winapi
        self._resume = WinDLL("kernel32", use_last_error=True).ResumeThread
        self._resume.argtypes, self._resume.restype = (wintypes.HANDLE,), wintypes.DWORD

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
        return _ObservedRead(bytes(data), "frame" if len(data) == length else "timeout")

    def terminal(self, handle, end):
        while monotonic() < end:
            state = self.peek(handle)
            if state == _EOF:
                return "eof"
            if state:
                return "extra"  # A matching frame followed by data is not terminal.
            sleep(.005)
        return "timeout"

    def write(self, handle, data):
        _check(type(data) is bytes and 0 < len(data) <= _ARM.size, "invalid fixture write bound")
        # Controlled fixture only: maximum aggregate outgoing bytes is far
        # below its 4096-byte pipe buffer, even if the other side never reads.
        # Never hold a work/store lock, or generalize synchronous this way.
        for start in range(0, len(data), 3):
            chunk = data[start:start + 3]
            written, err = self.api.WriteFile(handle, chunk)
            _check(err == 0 and written == len(chunk), "fixture write incomplete")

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

    @contextmanager
    def launch(self, mode, *, resume=True):
        _check(mode in _MODES, "no arbitrary child launch")
        launcher = str(Path(sys.executable).resolve(strict=True))
        with ExitStack() as stack:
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
            _check(len(set(roles + (decoy_write,))) == 5, "aliased anonymous fixture pipes")
            for lease in roles + (decoy_write,):
                os.set_handle_inheritable(lease, True)
            startup = subprocess.STARTUPINFO(lpAttributeList={"handle_list": list(roles)})
            command = subprocess.list2cmdline([launcher, "-I", "-S", "-B", str(_FIXTURE),
                                               "--fixed-win-child", mode, *map(str, roles)])
            # CPython Windows CreateProcess wrapper accepts the same
            # STARTUPINFO allow-list as Popen but returns the raw owned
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
            if resume:
                _check(self._resume(hthread) == 1, "could not release exact suspended child")
                close(hthread)
            yield hprocess, (g_read, g_write, o_write, o_read)

    def wait_clean_exit(self, hprocess):
        _check(self._stopped(hprocess, int(_WAIT * 1000)), "exact child exit was not observed")
        _check(self.api.GetExitCodeProcess(hprocess) == 0, "fixture child returned failure")


def _fixed_child(mode, handles):
    if mode not in _MODES or len(handles) != 4 or len(set(handles)) != 4:
        raise ValueError("invalid fixture child role locators")
    native = _Win()
    # Locators themselves confer no authorization. This diagnostic child
    # never accepts arbitrary inherited files or additional control lanes.
    _check(all(type(h) is int and h > 2 and os.get_handle_inheritable(h)
               and native.api.GetFileType(h) == _EXISTING_WIN32_PIPE_TYPE for h in handles),
           "child did not receive the four expected inheritable pipe handles")
    g_write, g_read, o_read, o_write = handles
    with ExitStack() as stack:
        for h in handles:
            stack.callback(native.api.CloseHandle, h)
            os.set_handle_inheritable(h, False)
            _check(not os.get_handle_inheritable(h), "child descriptor remained inheritable")
        gen = token_bytes(16)
        stamp = int((monotonic() + 25) * _NS)
        end = monotonic() + _WAIT
        native.write(g_write, _FRAME.pack(_ACTIVATE, gen, stamp,
                                          bytes(32) if mode == "wrong-scope" else _SCOPE))
        if mode == "wrong-scope":
            return
        verified = native.read(g_read, _FRAME.size, end).frame
        _check(verified == _FRAME.pack(_ACCEPT, gen, stamp, _SCOPE), "child GEN receipt mismatch")
        arm = native.read(o_read, _ARM.size, end).frame
        _check(_same_operation(arm, gen, stamp / _NS), "child OP did not match its independent fixture")
        if mode == "lost-receipt":
            return  # Actual exit closes its only OPI writer, not an ACK.
        tag = _tag(arm)
        if mode == "wrong-receipt":
            native.write(o_write, _CTL.pack(_INSTALL, _tag(_other_operation_arm(arm))))
            return  # Same exact child and user, wrong receipt still refused.
        installed = _CTL.pack(_INSTALL, tag)
        if mode == "short-receipt":
            native.write(o_write, installed[:11])
            return
        native.write(o_write, installed)
        withdraw = native.read(o_read, _CTL.size, end).frame
        _check(_receipt(withdraw, _REVOKE, arm), "child retirement named the wrong operation")
        if mode == "no-drain":
            return
        native.write(o_write, _CTL.pack(_DRAINED, tag))
        if mode == "extra-terminal":
            native.write(o_write, b"x")


def _parent(native, handles):
    g_read, g_write, o_write, o_read = handles
    end = monotonic() + _WAIT
    incoming = native.read(g_read, _FRAME.size, end)
    sampled = monotonic()
    selected = _generation(incoming.frame, now=sampled)
    if selected is None:
        reason = "unexpected-generation-" + incoming.end
        if incoming.frame is not None:
            phase, gen, stamp, scope = _FRAME.unpack(incoming.frame)
            if scope == bytes(32) and _generation(_FRAME.pack(phase, gen, stamp, _SCOPE), now=sampled) is not None:
                reason = "wrong-scope-frame"
        return Observed(False, False, False, reason)
    gen, stamp = selected
    native.write(g_write, _FRAME.pack(_ACCEPT, gen, stamp, _SCOPE))
    arm = _projection(gen, stamp / _NS)
    native.write(o_write, arm)
    installed = native.read(o_read, _CTL.size, end)
    if not _receipt(installed.frame, _INSTALL, arm):
        return Observed(True, False, False, _install_failure(installed, arm))
    native.write(o_write, _CTL.pack(_REVOKE, _tag(arm)))
    drained = native.read(o_read, _CTL.size, end)
    if _receipt(drained.frame, _DRAINED, arm):
        terminal = native.terminal(o_read, end)
        return Observed(True, True, terminal == "eof", "drain-frame+" + terminal)
    reason = "empty-drain-eof" if drained.end == "eof" and not drained.data else "unexpected-drain-" + drained.end
    return Observed(True, True, False, reason)


class RecordSemantics(unittest.TestCase):
    def test_labels_expiry_and_exact_generation_are_separate_from_process(self):
        gen, now = b"L" * 16, monotonic()
        stamp = int((now + 20) * _NS)
        self.assertEqual(_generation(_FRAME.pack(_ACTIVATE, gen, stamp, _SCOPE), now=now), (gen, stamp))
        self.assertIsNone(_generation(_FRAME.pack(_ACTIVATE, gen, stamp, b"F" * 32), now=now))
        self.assertIsNone(_generation(_FRAME.pack(_ACTIVATE, gen, stamp, _SCOPE), now=now + 25))
        arm = _projection(gen, stamp / _NS)
        self.assertTrue(_same_operation(arm, gen, stamp / _NS))
        self.assertFalse(_same_operation(arm, b"M" * 16, stamp / _NS))

    def test_short_other_type_other_operation_and_eof_do_not_ack(self):
        gen, deadline = b"L" * 16, monotonic() + 20
        arm, other = _projection(gen, deadline), _projection(gen, deadline, operation=_OTHER)
        exact = _CTL.pack(_INSTALL, _tag(arm))
        self.assertTrue(_receipt(exact, _INSTALL, arm))
        self.assertFalse(_receipt(exact, _DRAINED, arm))
        self.assertFalse(_receipt(exact[:-1], _INSTALL, arm))
        self.assertFalse(_receipt(_CTL.pack(_INSTALL, _tag(other)), _INSTALL, arm))
        self.assertFalse(_receipt(None, _INSTALL, arm))


    def test_physical_install_evidence_cannot_be_replaced_by_a_timeout(self):
        arm = _projection(b"L" * 16, monotonic() + 20)
        wrong = _CTL.pack(_INSTALL, _tag(_other_operation_arm(arm)))
        correct = _CTL.pack(_INSTALL, _tag(arm))
        self.assertEqual(_install_failure(_ObservedRead(wrong, "frame"), arm), "other-operation-ack")
        self.assertEqual(_install_failure(_ObservedRead(correct[:11], "eof"), arm), "11-byte-install-eof")
        self.assertEqual(_install_failure(_ObservedRead(b"", "eof"), arm), "empty-install-eof")
        self.assertEqual(_install_failure(_ObservedRead(correct[:11], "timeout"), arm), "unexpected-install-timeout")
        self.assertEqual(_install_failure(_ObservedRead(b"", "timeout"), arm), "unexpected-install-timeout")


@unittest.skipUnless(_WINDOWS_CPYTHON, "Windows handle inheritance not exercised on this host")
class WindowsHandleCustody(unittest.TestCase):
    def test_exact_owned_process_with_private_generation_and_operation_receipts(self):
        native = _Win()
        for mode, expected in (
                ("exact", Observed(True, True, True, "drain-frame+eof")),
                ("wrong-scope", Observed(False, False, False, "wrong-scope-frame")),
                ("wrong-receipt", Observed(True, False, False, "other-operation-ack")),
                ("short-receipt", Observed(True, False, False, "11-byte-install-eof")),
                ("lost-receipt", Observed(True, False, False, "empty-install-eof")),
                ("no-drain", Observed(True, True, False, "empty-drain-eof")),
                ("extra-terminal", Observed(True, True, False, "drain-frame+extra"))):
            with self.subTest(mode=mode), native.launch(mode) as (hprocess, handles):
                self.assertEqual(_parent(native, handles), expected)
                native.wait_clean_exit(hprocess)

    def test_failure_cleanup_uses_own_suspended_child_handle(self):
        native = _Win()
        # The child never executes. On return the context has boundedly
        # terminated, waited for, and closed the exact created process.
        with native.launch("exact", resume=False) as (hprocess, _):
            self.assertFalse(native._stopped(hprocess, 0))


if __name__ == "__main__":
    if len(sys.argv) == 7 and sys.argv[1] == "--fixed-win-child":
        _fixed_child(sys.argv[2], tuple(map(int, sys.argv[3:])))
    else:
        require_native = "--require-native" in sys.argv[1:]
        if require_native:
            if not _WINDOWS_CPYTHON:
                raise SystemExit("This acceptance gate requires native Windows CPython; not run.")
            sys.argv.remove("--require-native")
        expected = unittest.defaultTestLoader.loadTestsFromModule(sys.modules[__name__]).countTestCases()
        result = unittest.main(exit=False).result
        if require_native and (result.skipped or result.testsRun != expected):
            raise SystemExit("Native Windows acceptance did not run every required test.")
        raise SystemExit(0 if result.wasSuccessful() else 1)

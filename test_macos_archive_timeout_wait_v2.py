"""Actual hosted-only signed marker lifetime experiment.

No directory capability, archive writer invocation, path selection, database,
model, user device, SCM_RIGHTS or archive body is an input. Timed-out waits
must retain the exact Process. A native termination receipt is not evidence
of archive publication or a production workspace lease.
"""
from contextlib import contextmanager
import ctypes
import os
from pathlib import Path
import socket
import stat
import subprocess
import tempfile
from threading import Barrier, Lock, Thread
import unittest

import test_macos_archive_candidate_e2e as prior
from test_macos_archive_export_handoff import _sign_and_pin, _fixture_diagnostic


# The reviewed disposable executable has no file operations or extra rights.
# EOF is deliberately nonzero. The normal and nonzero exit choices are
# rendezvous signals for this fixture, not commands to a production helper.
_MARKER = r'''
#include <unistd.h>
int main(void) {
    char event;
    if (write(0, "L", 1) != 1) return 44;
    if (read(0, &event, 1) != 1) return 45;
    if (event == 'E') return 0;
    if (event == 'F') return 37;
    return 46;
}
'''
_SENTINEL = 0x4a51


@unittest.skipUnless(prior.HOSTED, 'actual disposable hosted macOS only; no user Mac')
class HostedArchiveTimeoutWaitV2(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if os.getuid() == 0 or os.getuid() != os.geteuid():
            raise RuntimeError('non-root runner required')
        parent = Path(os.environ['RUNNER_TEMP']).resolve(strict=True)
        cls.scratch = Path(cls.enterClassContext(tempfile.TemporaryDirectory(
            dir=parent, prefix='pa-archive-timeout-v2-')))
        prior._fixture_acl_clear(cls.scratch)
        if stat.S_IMODE(cls.scratch.stat().st_mode) != 0o700:
            raise RuntimeError('private fixture directory required')
        cls.helper = cls.scratch / 'macos_archive_capability_writer'
        source = cls.helper.with_suffix('.c')
        source.write_text(_MARKER, encoding='ascii')
        prior._run('/usr/bin/xcrun', '--sdk', 'macosx', 'clang', '-std=c11',
                   '-Wall', '-Wextra', '-Werror', str(source), '-o', str(cls.helper))
        cls.pin = bytes.fromhex(_sign_and_pin(cls.helper))
        native = cls.scratch / 'macos_archive_timeout_wait_fixture.dylib'
        subprocess.run(['/usr/bin/xcrun', '--sdk', 'macosx', 'swiftc',
                        '-D', 'PA_FIXTURE_DIAGNOSTIC', '-D', 'PA_ARCHIVE_TIMEOUT_FIXTURE',
                        '-emit-library',
                        str(prior.SOURCE / 'macos_archive_verified_launch.swift'), '-o', str(native)],
                       check=True, capture_output=True, timeout=120)
        cls.native = ctypes.CDLL(str(native))
        cls.native.pa_archive_timeout_fixture_launch_v2.argtypes = (
            ctypes.c_char_p, ctypes.POINTER(ctypes.c_uint8), ctypes.c_int32)
        cls.native.pa_archive_timeout_fixture_launch_v2.restype = ctypes.c_uint64
        cls.native.pa_archive_timeout_fixture_attest_v2.argtypes = (ctypes.c_uint64,)
        cls.native.pa_archive_timeout_fixture_attest_v2.restype = ctypes.c_int32
        cls.native.pa_archive_timeout_fixture_wait_v2.argtypes = (
            ctypes.c_uint64, ctypes.c_int32, ctypes.POINTER(ctypes.c_int32))
        cls.native.pa_archive_timeout_fixture_wait_v2.restype = ctypes.c_int32

    def setUp(self):
        self.terminal = set()
        self.receipt_lock = Lock()

    def start(self, fd, expected):
        pin = (ctypes.c_uint8 * 20).from_buffer_copy(expected)
        ticket = self.native.pa_archive_timeout_fixture_launch_v2(os.fsencode(self.helper), pin, fd)
        _fixture_diagnostic(self.native)
        return ticket

    def attest(self, ticket):
        result = self.native.pa_archive_timeout_fixture_attest_v2(ticket)
        _fixture_diagnostic(self.native)
        return result

    def wait(self, ticket, milliseconds):
        status = ctypes.c_int32(_SENTINEL)
        result = self.native.pa_archive_timeout_fixture_wait_v2(
            ticket, milliseconds, ctypes.byref(status))
        if result in (0, 2):
            with self.receipt_lock:
                self.terminal.add(ticket)
        return result, status.value

    def clean(self, ticket):
        # The caller has closed its socket, so even an unexpected fixture
        # launch can terminate cooperatively. Never signal a PID, rerun or
        # assume timeout proved exit. All wait threads are joined first.
        if ticket and ticket not in self.terminal:
            result, _ = self.wait(ticket, 5000)
            self.assertIn(result, (0, 2), 'no verified exit in synthetic cleanup')

    @contextmanager
    def marker(self, expected, *, accepted):
        parent, child = socket.socketpair()
        ticket = 0
        with parent, child:
            try:
                ticket = self.start(child.fileno(), expected)
                child.close()
                parent.settimeout(5)
                if accepted:
                    self.assertTrue(ticket, 'valid signed marker did not start')
                    self.assertEqual(parent.recv(1), b'L')
                    self.assertEqual(self.attest(ticket), 0)
                else:
                    self.assertEqual(ticket, 0, 'refused launch obtained a new ticket')
                    self.assertEqual(parent.recv(1), b'', 'unexpected marker from refused launch')
                yield parent, ticket
            finally:
                parent.close()
                self.clean(ticket)

    def test_same_ticket_still_live_after_deadline_and_consumed_only_at_exit(self):
        with self.marker(self.pin, accepted=True) as (transport, ticket):
            self.assertEqual(self.wait(ticket, 0), (1, _SENTINEL))
            self.assertEqual(self.wait(ticket, 20), (1, _SENTINEL))
            self.assertEqual(self.native.pa_archive_timeout_fixture_wait_v2(ticket, 0, None), 3)
            self.assertEqual(self.attest(ticket), 0, 'deadline lost the actual live Process')
            # A second start is refused even with the same valid signature.
            with self.marker(self.pin, accepted=False):
                pass
            transport.sendall(b'E')
            transport.shutdown(socket.SHUT_WR)
            self.assertEqual(transport.recv(1), b'')
            # Socket EOF does not consume the original run or admit a new one.
            with self.marker(self.pin, accepted=False):
                pass
            self.assertEqual(self.wait(ticket, 5000), (0, 0))
            self.assertEqual(self.wait(ticket, 0), (3, _SENTINEL))
            self.assertNotEqual(self.attest(ticket), 0)

    def test_nonzero_exit_is_not_the_pending_state_and_stale_ticket_is_refused(self):
        with self.marker(self.pin, accepted=True) as (transport, old):
            self.assertEqual(self.wait(old, 0), (1, _SENTINEL))
            transport.sendall(b'F')
            self.assertEqual(self.wait(old, 5000), (0, 37))
        with self.marker(self.pin, accepted=True) as (transport, fresh):
            self.assertGreater(fresh, old)
            self.assertEqual(self.wait(old, 0), (3, _SENTINEL))
            self.assertEqual(self.wait(0, 0), (3, _SENTINEL))
            self.assertEqual(self.attest(fresh), 0)
            self.assertEqual(self.wait(fresh, 0), (1, _SENTINEL))
            # Cooperative socket closure intentionally returns 45 from C.
            transport.close()
            self.assertEqual(self.wait(fresh, 5000), (0, 45))

    def test_only_one_competing_waiter_can_consume_a_real_exit(self):
        with self.marker(self.pin, accepted=True) as (transport, ticket):
            rendezvous = Barrier(3, timeout=5)
            observed, errors = [], []
            lock = Lock()

            def contender():
                try:
                    rendezvous.wait()
                    receipt = self.wait(ticket, 5000)
                    with lock:
                        observed.append(receipt)
                except BaseException as error:
                    with lock:
                        errors.append(type(error).__name__)

            waiters = [Thread(target=contender) for _ in range(2)]
            for waiter in waiters:
                waiter.start()
            try:
                rendezvous.wait()
                transport.sendall(b'E')
            finally:
                transport.close()
                for waiter in waiters:
                    waiter.join(7)
            self.assertFalse(any(waiter.is_alive() for waiter in waiters),
                             'synthetic waiters failed to finish')
            self.assertEqual(errors, [])
            self.assertCountEqual(observed, [(0, 0), (3, _SENTINEL)])
            self.assertEqual(self.wait(ticket, 0), (3, _SENTINEL))

    def test_experiment_does_not_relax_the_signed_pin(self):
        wrong = bytes([self.pin[0] ^ 1]) + self.pin[1:]
        with self.marker(wrong, accepted=False):
            pass
        # Positive control must pass in the very same build after refusal.
        with self.marker(self.pin, accepted=True) as (transport, ticket):
            transport.sendall(b'E')
            self.assertEqual(self.wait(ticket, 5000), (0, 0))


if __name__ == '__main__':
    unittest.main()

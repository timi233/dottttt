"""Actual Linux inherited descriptors and subprocesses; no paths/keys or network peers."""
from contextlib import ExitStack
from dataclasses import replace
import os
from pathlib import Path
import socket
import subprocess
import sys
from time import monotonic
import unittest
from unittest.mock import patch

import mobile_native_child_bootstrap as boot


def _fixture(deadline):
    return boot.NativeChildBootstrap(
        "sandbox", "desktop", "device", "session", "workspace", "1" * 32,
        "https://example.invalid:8443", "a" * 64, "b" * 64, deadline,
    )


def _open(fd):
    try:
        os.fstat(fd)
        return True
    except OSError:
        return False


def _snapshot():
    return {int(fd) for fd in os.listdir("/proc/self/fd") if _open(int(fd))}


def _consume_fixture():
    # This test helper receives its independently agreed expectation via
    # fixture parameters, not by parsing BOOT. It is not a child entrypoint.
    action, stamp, b, g, o = sys.argv[2:7]
    expected = _fixture(float(stamp))
    b, g, o = int(b), int(g), int(o)
    if action == "expired":
        from time import sleep
        sleep(max(0, expected.expires + .05 - monotonic()))
    options = dict(enabled=True, confirmed=True, bootstrap_fd=b,
                   generation_fd=g, operation_fd=o, expected=expected)
    if action == "wrong-scope":
        options["expected"] = replace(expected, workspace="different")
    if action == "wrong-pin":
        options["expected"] = replace(expected, server_sha256="1" * 64)
    duplicate = os.dup(b) if action == "double" else None
    before = _snapshot()
    result = boot.consume_native_child_bootstrap(**options)
    # No pidfd or temporary socket duplicate may escape either path.
    assert (_snapshot() - set([b])) == (before - set([b]))
    print(("same" if result is expected else "denied"), int(_open(b)), int(_open(g)), int(_open(o)),
          flush=True)
    if duplicate is not None:
        os.set_inheritable(duplicate, True)
        try:
            assert boot.consume_native_child_bootstrap(**dict(options, bootstrap_fd=duplicate)) is None
            assert not _open(duplicate)
            print("second refused and closed")
        finally:
            if _open(duplicate):
                os.close(duplicate)


class DefaultTests(unittest.TestCase):
    def test_default_and_non_boolean_do_not_inspect_descriptors(self):
        with patch.object(boot, "_descriptor", side_effect=AssertionError("unexpected descriptor operation")):
            self.assertIsNone(boot.seal_native_child_bootstrap())
            self.assertIsNone(boot.consume_native_child_bootstrap())
            self.assertIsNone(boot.consume_native_child_bootstrap(enabled=True, confirmed=1, bootstrap_fd=5))


@unittest.skipUnless(boot._supported(), "requires Linux sealed memfd, pidfd and anonymous SEQPACKET")
class DescriptorTests(unittest.TestCase):
    def setUp(self):
        self.gen_parent, self.gen = self.socket_pair()
        self.op_parent, self.op = self.socket_pair()
        self.expected = _fixture(monotonic() + 20)
        self.G, self.O = self.gen.fileno(), self.op.fileno()

    def socket_pair(self):
        left, right = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.addCleanup(left.close)
        self.addCleanup(right.close)
        return left, right

    def seal(self, g=None, o=None, expected=None):
        fd = boot.seal_native_child_bootstrap(enabled=True, confirmed=True, expected=expected or self.expected,
                                             generation_fd=g if g is not None else self.G,
                                             operation_fd=o if o is not None else self.O)
        if fd is not None:
            self.addCleanup(os.close, fd)
        return fd

    def spawn(self, name, b, g=None, o=None, *, extra=(), omit=(), indirect=False):
        g, o = self.G if g is None else g, self.O if o is None else o
        script = str(Path(__file__).resolve())
        argv = [sys.executable, "-B", script, "--consume", name, str(self.expected.expires), str(b), str(g), str(o)]
        inherited = tuple(sorted({b, g, o, *extra} - set(omit)))
        if indirect:
            # Keep the descriptor creators alive but hand them to a non-direct
            # descendant. The grandparent pid in SO_PEERCRED must not match.
            runner = """import subprocess,sys
args = sys.argv[1:]
d = tuple(int(x) for x in args[:3])
result = subprocess.run(args[3:], pass_fds=d, check=True)
"""
            argv = [sys.executable, "-B", "-c", runner, str(b), str(g), str(o), *argv]
        proc = subprocess.run(argv, pass_fds=inherited, close_fds=True, stdin=subprocess.DEVNULL,
                              capture_output=True, check=True, timeout=10, text=True)
        self.assertEqual(proc.stderr, "")
        return proc.stdout.strip()

    def test_kernel_seals_private_roles_one_read_across_accidental_inheritance(self):
        b = self.seal()
        self.assertIsNotNone(b)
        self.assertFalse(os.get_inheritable(b))
        self.assertFalse(os.get_inheritable(self.G))
        self.assertFalse(os.get_inheritable(self.O))
        with self.assertRaises(PermissionError):
            os.write(b, b"not authorized")
        self.assertEqual(self.spawn("exact", b), "same 0 1 1")
        # Even a still-trusted parent must not pass that same open file
        # description again. We intentionally keep it open just for this test.
        self.assertEqual(os.lseek(b, 0, os.SEEK_CUR), os.fstat(b).st_size)
        self.assertEqual(self.spawn("exact", b), "denied 0 1 1")

    def test_same_shutdown_does_not_consume_foreign_or_missing_fd(self):
        unrelated = self.enterContext(open("/dev/null", "rb")).fileno()
        self.assertEqual(self.spawn("exact", unrelated), "denied 1 1 1")
        b = self.seal()
        self.assertEqual(self.spawn("exact", b, omit=(b,)), "denied 0 1 1")
        self.assertEqual(self.spawn("exact", b, omit=(self.O,)), "denied 0 1 0")
        self.assertEqual(os.lseek(b, 0, os.SEEK_CUR), 0)

    def test_substitutions_wrong_parent_unexpected_fd_and_swapped_roles_refuse(self):
        b = self.seal()
        substitute_pair = self.socket_pair()
        extra = self.enterContext(open("/dev/null", "rb")).fileno()
        cases = [
            ("wrong-scope", self.G, self.O, {}, "denied 0 1 1"),
            ("wrong-pin", self.G, self.O, {}, "denied 0 1 1"),
            ("exact", self.O, self.G, {}, "denied 0 1 1"),
            ("exact", self.G, substitute_pair[1].fileno(), {}, "denied 0 1 1"),
            ("exact", self.G, self.O, {"extra": (extra,)}, "denied 0 1 1"),
            ("exact", self.G, self.O, {"indirect": True}, "denied 0 1 1"),
        ]
        # Wrong metadata may legitimately consume a passed valid BOOT
        # description. Use a private new one for each independent scenario.
        for name, g, o, change, expected in cases:
            with self.subTest(name=name, g=g, o=o, change=change):
                descriptor = self.seal()
                self.assertEqual(self.spawn(name, descriptor, g, o, **change), expected)
        self.assertEqual(os.lseek(b, 0, os.SEEK_CUR), 0)

    def test_repeated_fd_same_child_is_refused_and_closed(self):
        b = self.seal()
        self.assertEqual(self.spawn("double", b), "same 0 1 1\nsecond refused and closed")

    def test_expiration_never_reads_or_refreshes_a_stale_record(self):
        self.expected = _fixture(monotonic() + .3)
        b = self.seal()
        self.assertIsNotNone(b)
        self.assertEqual(self.spawn("expired", b), "denied 0 1 1")
        self.assertEqual(os.lseek(b, 0, os.SEEK_CUR), 0)
        self.assertIsNone(self.seal())

    def test_aliases_and_forged_boot_shape_do_not_earn_trust(self):
        alias = os.dup(self.G)
        self.addCleanup(os.close, alias)
        self.assertIsNone(self.seal(o=alias))
        self.assertIsNone(self.seal(g=self.O, o=self.O))
        self.assertIsNone(self.seal(expected=replace(self.expected, coordinator="https://outside.invalid")))
        self.assertIsNone(self.seal(expected=replace(self.expected, desktop_sha256=self.expected.server_sha256)))
        forged = os.memfd_create(boot._ROLE, os.MFD_CLOEXEC | os.MFD_ALLOW_SEALING)
        self.addCleanup(os.close, forged)
        os.fchmod(forged, 0o400)
        os.write(forged, b"incorrect")
        os.lseek(forged, 0, os.SEEK_SET)
        self.assertEqual(self.spawn("exact", forged), "denied 0 1 1")
        boot.fcntl.fcntl(forged, boot.fcntl.F_ADD_SEALS, boot._seals())
        self.assertEqual(self.spawn("exact", forged), "denied 0 1 1")
        self.assertEqual(os.lseek(forged, 0, os.SEEK_CUR), 0)

    def test_malformed_equal_size_record_is_not_parsed_or_learned(self):
        first = self.seal()
        forged = os.memfd_create(boot._ROLE, os.MFD_CLOEXEC | os.MFD_ALLOW_SEALING)
        self.addCleanup(os.close, forged)
        os.fchmod(forged, 0o400)
        size = os.fstat(first).st_size
        value = os.pread(first, size, 0)
        self.assertNotIn(b"private", value)
        self.assertNotIn(b"prompt", value)
        os.write(forged, b"!" + value[1:])
        os.lseek(forged, 0, os.SEEK_SET)
        boot.fcntl.fcntl(forged, boot.fcntl.F_ADD_SEALS, boot._seals())
        self.assertEqual(self.spawn("exact", forged), "denied 0 1 1")
        self.assertEqual(os.lseek(forged, 0, os.SEEK_CUR), size)
        self.assertEqual(os.lseek(first, 0, os.SEEK_CUR), 0)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--consume":
        _consume_fixture()
    else:
        unittest.main()

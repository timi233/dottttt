"""Portable gate accounting only. No synthetic success is native evidence."""
import io
import plistlib
import subprocess
import sys
import unittest
from unittest.mock import patch
from pathlib import Path

from evidence.desktop import macos_archive_source_acceptance as gate


class ArchiveSourceGateControls(unittest.TestCase):
    def test_exact_existing_evidence_methods_only(self):
        # Discovery without invoking any OS-specific fixture.
        root = gate._suite()
        def ids(suite):
            for case in suite:
                if isinstance(case, unittest.TestSuite):
                    yield from ids(case)
                else:
                    yield case.id()
        self.assertEqual(tuple(ids(root)), gate.CASES)
        self.assertEqual(len(set(gate.CASES)), 4)

    def test_only_an_exact_local_device_and_verified_apfs_metadata_qualify(self):
        for device, info, accepted, expected_calls in (
            (b"/dev/disk3s1s1", {"FilesystemType": "apfs"}, True, 2),
            (b"/dev/disk3s1", {"FilesystemType": "hfs"}, False, 2),
            (b"/dev/disk3s1", {}, False, 2),
            (b"remote", {"FilesystemType": "apfs"}, False, 1),
            (b"/dev/disk-other", {"FilesystemType": "apfs"}, False, 1),
        ):
            with self.subTest(device=device, info=info):
                with patch.object(gate.subprocess, "check_output", side_effect=[
                    b"Filesystem 512-blocks Used Avail Capacity Mounted on\n" + device + b" ...\n",
                    plistlib.dumps(info),
                ]) as read:
                    self.assertIs(gate._local_apfs(Path("/fixture")), accepted)
                    self.assertEqual(read.call_count, expected_calls)
                    if expected_calls == 2:
                        self.assertEqual(read.call_args.args[0], ["/usr/sbin/diskutil", "info", "-plist", device.decode("ascii")])
        with patch.object(gate.subprocess, "check_output", side_effect=OSError("unavailable")):
            self.assertFalse(gate._local_apfs(Path("/fixture")))

    def test_skip_error_or_partial_is_not_a_native_witness(self):
        class Dummy(unittest.TestCase):
            def runTest(self):
                pass
        def run(verdict):
            class Control(Dummy):
                def runTest(self):
                    if verdict == "skip":
                        self.skipTest("unavailable")
                    if verdict == "fail":
                        self.fail("incorrect receipt")
                    if verdict == "error":
                        raise RuntimeError("missing prerequisite")
            if verdict == "expected":
                Control.runTest = unittest.expectedFailure(lambda self: self.fail("known gap"))
            return unittest.TextTestRunner(stream=io.StringIO()).run(Control())
        self.assertTrue(gate._complete(run("pass"), 1))
        self.assertFalse(gate._complete(run("pass"), 2))
        for verdict in ("skip", "fail", "error", "expected"):
            with self.subTest(verdict=verdict):
                self.assertFalse(gate._complete(run(verdict), 1))

    @unittest.skipUnless(sys.platform == "linux", "negative non-Apple CLI control")
    def test_linux_entry_stops_before_compiling_or_running_a_candidate(self):
        script = Path(gate.__file__).resolve()
        result = subprocess.run([sys.executable, "-IB", str(script)], timeout=5, capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, b"")
        self.assertEqual(result.stderr, b"NO-GO: a non-root hosted Apple silicon runner is required\n")

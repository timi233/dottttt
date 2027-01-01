"""Actual CLI on a detached copy of a staged synthetic (non-PE) package."""
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from windows import verify_received_installer as verifier
from windows.installer_identity import candidate, EXE, RECEIPT


SCRIPT = Path(__file__).resolve().with_name("verify_received_installer.py")
REV = "ab" * 20


class ReceivedInstallerTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        build = self.root / "build"
        (build / "windows").mkdir(parents=True)
        (build / "windows" / "Dottttt.iss").write_text("AppVersion=0.2.0-dev\n", encoding="ascii")
        out = build / "windows-output"
        out.mkdir()
        original = b"QA only; definitely not executable!\x00" * 37000
        (out / EXE).write_bytes(original)
        manifest = candidate(build, REV)
        self.binary_pin = sha256(original).hexdigest()
        self.manifest_pin = sha256(manifest).hexdigest()
        self.received = self.root / "independent operator" / ("qa-" + REV)
        shutil.copytree(out / self.received.name, self.received)
        shutil.rmtree(build)  # Only in this disposable fixture: sender no longer present.

    def cli(self, *, directory=None, binary_pin=None, manifest_pin=None, rev=REV):
        return subprocess.run([sys.executable, "-IB", str(SCRIPT), str(directory or self.received),
                               "--commit", rev, "--expected-installer-sha256",
                               self.binary_pin if binary_pin is None else binary_pin,
                               "--expected-manifest-sha256",
                               self.manifest_pin if manifest_pin is None else manifest_pin],
                              cwd=self.root, capture_output=True, text=True, timeout=10,
                              env={**os.environ, "HOME": str(self.root / "unused-home")})

    def state(self):
        paths = sorted(self.root.rglob("*"))
        return [(str(p.relative_to(self.root)), p.lstat().st_mtime_ns,
                 sha256(p.read_bytes()).digest() if p.is_file() else None) for p in paths]

    def test_original_unavailable_both_independent_pins_match_no_writes(self):
        before = self.state()
        proc = self.cli()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout), {
            "evidence": "received_copy_matches_supplied_pins", "commit": REV,
            "installer_sha256": self.binary_pin, "manifest_sha256": self.manifest_pin,
            "bytes": (self.received / EXE).stat().st_size})
        self.assertEqual(before, self.state())

    def reject(self, **kwargs):
        result = self.cli(**kwargs)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")

    def test_each_pin_required_actual_same_length_damage_to_either_object_rejected(self):
        self.reject(binary_pin="")
        self.reject(manifest_pin="")
        for filename in (EXE, RECEIPT):
            target = self.received / filename
            raw = target.read_bytes()
            target.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
            before = self.state()
            self.reject()
            self.assertEqual(self.state(), before)
            target.write_bytes(raw)

    def test_individually_pinned_files_from_different_builds_are_not_a_pair(self):
        other = b"other equally plausible development binary"
        (self.received / EXE).write_bytes(other)
        self.reject(binary_pin=sha256(other).hexdigest())
        other_rev = "3" * 40
        other_folder = self.received.rename(self.received.with_name("qa-" + other_rev))
        self.reject(directory=other_folder, rev=other_rev, binary_pin=sha256(other).hexdigest())

    def test_directory_with_extra_files_or_missing_manifest_refused(self):
        extra = self.received / "other.txt"
        extra.write_text("unrelated", encoding="ascii")
        self.reject()
        extra.unlink()
        (self.received / RECEIPT).unlink()
        self.reject()


    @unittest.skipUnless(os.name == "nt", "native Windows file handle evidence")
    def test_real_windows_independent_handles_agree_for_received_exe(self):
        path = self.received / EXE
        with verifier._windows_open(path) as (reader, observe):
            before = observe()
            with verifier._windows_open(path) as (_, other):
                self.assertEqual(before, other())
                # Requesting a conflicting writable handle must fail; no bytes
                # would be written even if an unexpected opening succeeded.
                with self.assertRaises(OSError):
                    with path.open("r+b"):
                        pass
                self.assertEqual(sha256(reader.read()).hexdigest(), self.binary_pin)
                self.assertEqual(before, observe())
                self.assertEqual(before, other())
        # Both handles have been closed; no continuing file lock.
        with path.open("r+b"):
            pass
        self.assertEqual(sha256(path.read_bytes()).hexdigest(), self.binary_pin)

    def test_handle_comparison_rejects_differing_observations_without_changing_pins(self):
        path = self.received / EXE
        # Exercise the comparison using real local file bytes and synthetic
        # metadata transitions. This is not a Win32 API emulator/evidence.
        for different_field in (None, 0, 1, 2, 3, 4, 5, 6, "held"):
            with self.subTest(different_field=different_field):
                count = 0

                @contextmanager
                def observations(selected):
                    nonlocal count
                    count += 1
                    index = count
                    with selected.open("rb") as reader:
                        st = os.fstat(reader.fileno())
                        data = [1, b"native-identity!", st.st_size, 0x80, 101, 102, 103]
                        checks = 0
                        def observe():
                            nonlocal checks
                            checks += 1
                            changed = data.copy()
                            if index == 2 and isinstance(different_field, int):
                                field = different_field
                                changed[field] = (b"other-id" if field == 1 else data[field] + 1)
                            if index == 1 and checks > 1 and different_field == "held":
                                changed[6] += 1
                            return tuple(changed)
                        yield reader, observe

                with patch.object(verifier, "_windows_open", observations):
                    if different_field is None:
                        self.assertEqual(verifier._read_windows(path, path.stat().st_size, False),
                                         (self.binary_pin, None))
                        self.assertEqual(count, 2)
                    else:
                        with self.assertRaisesRegex(ValueError, "native file changed"):
                            verifier._read_windows(path, path.stat().st_size, False)
                self.assertEqual(sha256(path.read_bytes()).hexdigest(), self.binary_pin)

    @unittest.skipUnless(os.name == "nt", "native Windows file handle evidence")
    def test_real_windows_native_hardlink_refusal(self):
        path = self.received / EXE
        alias = self.root / "fixture-alias.exe"
        os.link(path, alias)
        try:
            with self.assertRaisesRegex(ValueError, "single plain file"):
                verifier._read_windows(path, path.stat().st_size, False)
        finally:
            alias.unlink()
        self.assertEqual(sha256(path.read_bytes()).hexdigest(), self.binary_pin)

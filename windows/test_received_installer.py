"""Actual CLI on a detached copy of a staged synthetic (non-PE) package."""
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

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

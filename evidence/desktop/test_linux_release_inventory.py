"""Generate disposable packages, inventory their actual bytes; no installation."""
from contextlib import redirect_stdout
from hashlib import sha256
from io import StringIO
import json
import os
from pathlib import Path
import platform
from shutil import which
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from evidence.desktop import linux_package_acceptance as gate
from linux import build_arch, build_deb, stage_desktop
from linux.test_build_arch import ELF, ELF_SHARED


@unittest.skipUnless(sys.platform == "linux" and platform.machine() == "x86_64"
                     and which("dpkg-deb") and which("zstd"), "native Linux packaging tools required")
class ReleaseInventory(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        source = self.root / "bundle" / "Dottttt"
        internal = source / "_internal"
        internal.mkdir(parents=True)
        (source / "Dottttt").write_bytes(ELF)
        (source / "Dottttt").chmod(0o755)
        files = {"base_library.zip": b"synthetic placeholder", "assistant_web.html": b"test",
                 "web.html": b"test", "_tcl_data/init.tcl": b"synthetic",
                 "_tk_data/tk.tcl": b"synthetic", "libpython3.12.so.1.0": ELF_SHARED}
        for name, data in files.items():
            entry = internal / name
            entry.parent.mkdir(parents=True, exist_ok=True)
            entry.write_bytes(data)
        (internal / "libpython3.12.so").symlink_to("libpython3.12.so.1.0")
        self.source = source
        self.notice = internal / "third_party" / "NOTICE.txt"

    def emit(self, fmt):
        stage = self.root / "stage"
        stage_desktop.stage_desktop(self.source, stage)
        # No package or version cues from the basename.
        package = self.root / ("review.deb" if fmt == "deb" else "review.pkg.tar.zst")
        with redirect_stdout(StringIO()):
            if fmt == "deb":
                build_deb.build(stage, package)
            else:
                build_arch.build_arch(stage, package)
        return package

    def invoke(self, package, pin):
        return subprocess.run([sys.executable, "-IB", gate.__file__, str(package),
                               "--inventory-sha256", pin], capture_output=True, text=True,
                              timeout=30, env={**os.environ, "HOME": str(self.root / "unused-home")})

    def test_deb_reads_control_and_actual_files_without_guessing_rights_or_python_version(self):
        self.notice.parent.mkdir()
        self.notice.write_bytes(b"synthetic notice; not a grant")
        package = self.emit("deb")
        pin = sha256(package.read_bytes()).hexdigest()
        result = self.invoke(package, pin)
        self.assertEqual(result.returncode, 0, result.stderr)
        doc = json.loads(result.stdout)
        self.assertEqual((doc["evidence"], doc["package_sha256"], doc["version"]),
                         ("offline_package_inventory", pin, "0.1.0"))
        self.assertEqual(doc["declared_dependencies"]["Depends"], build_deb.DEPENDS)
        self.assertEqual(doc["redistribution_rights"], "unknown")
        self.assertEqual(doc["build"]["exact_pyinstaller_version"], "unknown")
        self.assertEqual(doc["build"]["recipe_sha256"], None)
        files = doc["file_sha256"]
        so = gate.RUNTIME + "/libpython3.12.so.1.0"
        self.assertEqual(files[so], sha256(ELF_SHARED).hexdigest())
        self.assertNotIn(gate.RUNTIME + "/libpython3.12.so", files)
        self.assertEqual(doc["links"][gate.RUNTIME + "/libpython3.12.so"], "libpython3.12.so.1.0")
        self.assertEqual(doc["notice_filename_matches"], [gate.RUNTIME + "/third_party/NOTICE.txt"])
        self.assertEqual(files[doc["notice_filename_matches"][0]], sha256(self.notice.read_bytes()).hexdigest())
        self.assertNotIn(str(self.root), result.stdout)
        self.assertFalse((self.root / "unused-home").exists())

    def test_arch_reads_archive_fields_recipe_digest_and_explicit_empty_notice_search(self):
        package = self.emit("arch")
        result = self.invoke(package, sha256(package.read_bytes()).hexdigest())
        self.assertEqual(result.returncode, 0, result.stderr)
        doc = json.loads(result.stdout)
        self.assertEqual((doc["format"], doc["architecture"], doc["version"]),
                         ("pkg.tar.zst", "x86_64", "0.1.0-1"))
        self.assertEqual(doc["declared_dependencies"]["depend"], list(build_arch._DEPENDS))
        self.assertEqual(doc["build"]["recipe_sha256"], sha256(Path(build_arch.__file__).read_bytes()).hexdigest())
        self.assertEqual(doc["notice_filename_matches"], [])
        self.assertEqual(doc["redistribution_rights"], "unknown")

    def test_different_well_formed_pin_returns_no_inventory(self):
        package = self.emit("deb")
        result = self.invoke(package, "0" * 64)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        self.assertIn("does not match", result.stderr)

    def test_invalid_pin_rejected_without_accepting_unreadable_candidate(self):
        package = self.root / "not-a-package.deb"
        package.write_bytes(b"not a generated package")
        result = self.invoke(package, "bad")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        self.assertIn("64 lowercase", result.stderr)

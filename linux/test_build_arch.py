"""Offline Arch package readback tests, with optional native pacman queries."""
from gzip import decompress
from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path
import platform
import runpy
from shutil import which
import stat
import struct
from subprocess import run
import sys
import tarfile
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from linux import build_arch


ROOT = Path(__file__).resolve().parents[1]
ELF = (struct.pack("<16sHHIQQQIHHHHHH", b"\x7fELF\x02\x01\x01", 2, 62, 1, 0x400080, 64, 0, 0,
                   64, 56, 1, 0, 0, 0)
       + struct.pack("<IIQQQQQQ", 1, 5, 0, 0x400000, 0x400000, 136, 136, 4096)
       + b"fixture-headers!")
# ET_DYN with one read-only load map; like ELF above, this is a header
# fixture only and is never executed, mapped, or installed.
ELF_SHARED = (struct.pack("<16sHHIQQQIHHHHHH", b"\x7fELF\x02\x01\x01", 3, 62, 1, 0, 64, 0, 0,
                          64, 56, 1, 0, 0, 0)
              + struct.pack("<IIQQQQQQ", 1, 4, 0, 0, 0, 136, 136, 4096)
              + b"shared-headers!!")
PACMAN = which("pacman")
ZSTD = which("zstd")


@unittest.skipUnless(sys.platform == "linux" and platform.machine() == "x86_64" and ZSTD,
                     "Linux x86_64 and installed zstd only")
class ArchPackageTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory(prefix="dot-arch-package-"))).resolve()
        self.stage, self.out = self.root / "stage", self.root / "dottttt-desktop-0.1.0-1-x86_64.pkg.tar.zst"
        self.stage.mkdir(mode=0o700)
        # Stage shape/modes and desktop assets are real; executable is a
        # header-only synthetic payload and is never launched/installed.
        self.runtime = self.stage / "opt/dottttt"
        self.internal = self.runtime / "_internal"
        self.internal.mkdir(parents=True)
        self.app = self.runtime / "Dottttt"
        self.app.write_bytes(ELF)
        self.app.chmod(0o755)
        assets = runpy.run_path(str(ROOT / "unix/install.py"))["ASSETS"]
        for name in assets:
            (self.internal / name).write_bytes((ROOT / name).read_bytes())
        (self.internal / "libfixture.so.1").write_bytes(ELF_SHARED)
        self.alias = self.internal / "libfixture.so"
        self.alias.symlink_to("libfixture.so.1")
        for name, prefix in (("dottttt.desktop", "usr/share/applications"),
                             ("dottttt.svg", "usr/share/icons/hicolor/scalable/apps")):
            parent = self.stage / prefix
            parent.mkdir(parents=True)
            (parent / name).write_bytes((ROOT / "linux" / name).read_bytes())
        for path in self.stage.rglob("*"):
            if path.is_symlink():
                continue
            path.chmod(0o755 if path.is_dir() or path == self.app else 0o644)

    def emit(self):
        with patch.dict(os.environ, {"SOURCE_DATE_EPOCH": "1700000001"}):
            return build_arch.build_arch(self.stage, self.out)

    def contents(self, path):
        plain = run([ZSTD, "-qdc", "--", str(path)], capture_output=True, check=True, timeout=15).stdout
        return tarfile.open(fileobj=BytesIO(plain), mode="r:")

    def test_complete_tar_root_modes_bytes_mtree_and_safe_link(self):
        self.assertEqual(self.emit(), self.out)
        with self.contents(self.out) as archive:
            members = {node.name: node for node in archive.getmembers()}
            expected = {path.relative_to(self.stage).as_posix(): path for path in self.stage.rglob("*")}
            self.assertEqual(set(members), set(expected) | {".PKGINFO", ".BUILDINFO", ".MTREE"})
            self.assertEqual(len(members), len(archive.getmembers()))
            self.assertTrue(all(m.uid == m.gid == 0 and m.uname == m.gname == "root" for m in members.values()))
            self.assertTrue(all(m.mtime == 1700000001 for m in members.values()))
            self.assertNotIn(".INSTALL", members)
            self.assertEqual(archive.extractfile("opt/dottttt/Dottttt").read(), ELF)
            self.assertEqual(archive.extractfile("opt/dottttt/_internal/libfixture.so.1").read(), ELF_SHARED)
            pkginfo = archive.extractfile(".PKGINFO").read().decode()
            self.assertIn("pkgname = dottttt-desktop\n", pkginfo)
            self.assertIn("pkgver = 0.1.0-1\n", pkginfo)
            self.assertIn("arch = x86_64\n", pkginfo)
            self.assertIn("xdata = pkgtype=pkg\n", pkginfo)
            self.assertNotIn("depend = python\n", pkginfo)
            gzip_mtree = archive.extractfile(".MTREE").read()
            # No filename, zero time, explicit level 9, OS unknown (255):
            # the package identity must not depend on the Python gzip header.
            self.assertEqual(gzip_mtree[:10], bytes.fromhex("1f8b08000000000002ff"))
            sums = decompress(gzip_mtree).decode("ascii")
            self.assertTrue(sums.startswith("#mtree\n"))
            self.assertIn("./opt/dottttt/_internal/libfixture.so type=link uid=0 gid=0 mode=777 ", sums)
            self.assertIn("link=libfixture.so.1", sums)
            for name, source in expected.items():
                member = members[name]
                self.assertEqual(stat.S_IMODE(source.lstat().st_mode), member.mode)
                if source.is_symlink():
                    self.assertTrue(member.issym())
                    self.assertEqual(member.linkname, os.readlink(source))
                elif source.is_file():
                    raw = source.read_bytes()
                    self.assertEqual(archive.extractfile(name).read(), raw)
                    self.assertIn(f"size={len(raw)} sha256digest={sha256(raw).hexdigest()}\n", sums)
                else:
                    self.assertTrue(member.isdir())
            buildinfo = archive.extractfile(".BUILDINFO").read().decode()
            self.assertIn("buildtool = dottttt-build-arch", buildinfo)
            self.assertNotIn(str(self.root), buildinfo)

    def test_reproducible_output_and_existing_entry_not_overwritten(self):
        self.emit()
        first = self.out
        expected = first.read_bytes()
        with self.assertRaisesRegex(ValueError, "fresh"):
            self.emit()
        self.assertEqual(first.read_bytes(), expected)
        self.out = first.with_name("second.pkg.tar.zst")
        self.emit()
        self.assertEqual(self.out.read_bytes(), expected)

    def test_unsafe_or_unrelated_stage_members_never_leave_output(self):
        foreign = self.root / "unrelated"
        foreign.write_bytes(b"not part of the staged package")
        for bogus in (str(foreign), "../../../unrelated", "missing.so.1"):
            self.alias.unlink()
            self.alias.symlink_to(bogus)
            with self.subTest(target=bogus), self.assertRaises(ValueError):
                self.emit()
            self.assertFalse(self.out.exists())
        self.alias.unlink()
        self.alias.symlink_to("libfixture.so.1")
        extra = self.stage / "etc/xdg/autostart/extra.desktop"
        extra.parent.mkdir(parents=True)
        extra.write_text("not an approved package path")
        with self.assertRaises(ValueError):
            self.emit()
        self.assertFalse(self.out.exists())

    def test_modified_bytes_while_writing_are_refused_without_partial_package(self):
        original = build_arch._compress

        def change_after_inventory(stage, inventory, epoch, artifact, compressor):
            candidate = self.internal / "libfixture.so.1"
            raw = candidate.read_bytes()
            candidate.write_bytes(b"x" * len(raw))
            return original(stage, inventory, epoch, artifact, compressor)

        with patch.object(build_arch, "_compress", side_effect=change_after_inventory), \
                self.assertRaisesRegex(ValueError, "staged bytes changed"):
            self.emit()
        self.assertFalse(self.out.exists())
        self.assertEqual(list(self.root.glob(".dottttt-arch-*")), [])

    def test_packer_cli_and_native_query_when_available(self):
        request = run([sys.executable, "-IB", str(build_arch.RECIPE), str(self.stage), str(self.out)],
                      capture_output=True, text=True, timeout=15)
        self.assertEqual(request.returncode, 0, request.stderr)
        self.assertTrue(self.out.is_file())
        if PACMAN:
            env = {"LC_ALL": "C", "PATH": os.defpath}
            info = run([PACMAN, "-Qip", str(self.out)], env=env, capture_output=True,
                       text=True, check=True, timeout=10).stdout
            self.assertRegex(info, r"(?m)^Name\s*:\s*dottttt-desktop$")
            self.assertRegex(info, r"(?m)^Version\s*:\s*0\.1\.0-1$")
            self.assertRegex(info, r"(?m)^Architecture\s*:\s*x86_64$")
            listed = run([PACMAN, "-Qlp", str(self.out)], env=env, capture_output=True,
                         text=True, check=True, timeout=10).stdout
            self.assertIn("opt/dottttt/Dottttt", listed)
            self.assertNotIn(".INSTALL", listed)

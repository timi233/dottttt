"""Repack and archive-level checks. No package is installed by these tests."""
from collections import namedtuple
from contextlib import redirect_stdout
from hashlib import sha256
import io
import os
from pathlib import Path
import platform
import stat
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from linux import build_deb


Member = namedtuple("Member", "path kind mode size sha256 target")
NATIVE = sys.platform == "linux" and platform.machine() == "x86_64" and os.path.isfile(build_deb.DPKG_DEB)


@unittest.skipUnless(NATIVE, "real dpkg-deb is needed on Linux x86_64")
class TestDebRepack(unittest.TestCase):
    def setUp(self):
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.stage = self.work / "stage"
        self.stage.mkdir(mode=0o700)
        self.make_file("opt/dottttt/Dottttt", b"repack fixture, not executable code", 0o755)
        self.make_file("opt/dottttt/_internal/libshim.so.1", b"fixture resource bytes")
        (self.stage / "opt/dottttt/_internal/libshim.so").symlink_to("libshim.so.1")
        self.make_file("usr/share/applications/dottttt.desktop", b"fixture desktop")
        self.make_file("usr/share/icons/hicolor/scalable/apps/dottttt.svg", b"fixture icon")
        inspected = self.read_stage(self.stage)
        # The separate stager tests own actual binary/layout recognition.
        # Here use the same contract to isolate the build/copy/dpkg phases.
        self.mock_inspector = self.enterContext(patch.object(
            build_deb.runpy, "run_path", return_value={"inspect_stage": self.read_stage}))
        self.assertGreater(len(inspected), 10)

    def make_file(self, name, content, mode=0o644):
        path = self.stage / name
        path.parent.mkdir(parents=True, exist_ok=True)
        for p in path.parents:
            if p == self.stage:
                break
            p.chmod(0o755)
        path.write_bytes(content)
        path.chmod(mode)

    @staticmethod
    def read_stage(root):
        members = []
        for path in sorted(root.rglob("*")):
            name = path.relative_to(root).as_posix()
            info = path.lstat()
            mode = stat.S_IMODE(info.st_mode)
            if stat.S_ISDIR(info.st_mode):
                members.append(Member(name, "dir", mode, 0, None, None))
            elif stat.S_ISLNK(info.st_mode):
                members.append(Member(name, "symlink", mode, 0, None, os.readlink(path)))
            else:
                members.append(Member(name, "file", mode, info.st_size, sha256(path.read_bytes()).hexdigest(), None))
        return tuple(members)

    def build(self, output):
        with redirect_stdout(io.StringIO()):
            return build_deb.build(self.stage, output)

    def dpkg(self, option, artifact):
        return subprocess.check_output([build_deb.DPKG_DEB, option, str(artifact)], env=build_deb.ENV, timeout=15)

    def test_dpkg_archive_has_only_root_owned_verified_metadata_and_payload(self):
        before = self.read_stage(self.stage)
        artifact = self.work / "dottttt.deb"
        digest = self.build(artifact)
        self.assertEqual(digest, sha256(artifact.read_bytes()).hexdigest())
        self.assertEqual(before, self.read_stage(self.stage))
        control = self.dpkg("--ctrl-tarfile", artifact)
        with tarfile.open(fileobj=io.BytesIO(control), mode="r:") as tar:
            self.assertEqual(len(tar.getmembers()), 2)
            text = tar.extractfile("./control").read().decode("ascii")
            self.assertIn("Package: dottttt-desktop\n", text)
            self.assertIn("Version: 0.1.0\n", text)
            self.assertIn("Architecture: amd64\n", text)
            self.assertIn("Depends: libc6 (>= 2.39), libfontconfig1", text)
            self.assertNotIn("python", text.lower())
            self.assertIn("@example.invalid", text)
            self.assertEqual({(m.uid, m.gid) for m in tar}, {(0, 0)})
        data = self.dpkg("--fsys-tarfile", artifact)
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as tar:
            self.assertEqual(len(tar.getmembers()), len(before) + 1)
            self.assertEqual({(m.uid, m.gid) for m in tar}, {(0, 0)})
            exe = tar.getmember("./opt/dottttt/Dottttt")
            self.assertEqual(exe.mode, 0o755)
            runtime_link = tar.getmember("./opt/dottttt/_internal/libshim.so")
            self.assertTrue(runtime_link.issym())
            self.assertEqual(runtime_link.linkname, "libshim.so.1")
            self.assertEqual(tar.extractfile(exe).read(), (self.stage / "opt/dottttt/Dottttt").read_bytes())
            dirs = {m.name for m in tar if m.isdir()}
            self.assertNotIn("./DEBIAN", dirs)
            self.assertFalse(any("autostart" in m.name or m.islnk() for m in tar))

    def test_repeated_package_is_byte_identical_despite_input_and_process_timestamps(self):
        one = self.work / "one.deb"
        two = self.work / "two.deb"
        self.assertTrue(self.build(one))
        os.utime(self.stage / "opt/dottttt/Dottttt", ns=(1000, 1000))
        os.utime(self.stage / "opt/dottttt/_internal/libshim.so", ns=(2000, 2000), follow_symlinks=False)
        previous = os.umask(0o077)
        try:
            self.assertTrue(self.build(two))
        finally:
            os.umask(previous)
        self.assertEqual(one.read_bytes(), two.read_bytes())

    def test_output_never_overwrites_and_cannot_write_inside_input_even_via_alias(self):
        existing = self.work / "nonempty.deb"
        existing.write_bytes(b"not a package")
        dangling = self.work / "dangling.deb"
        dangling.symlink_to("missing")
        alias = self.work / "alias"
        alias.symlink_to(self.stage, target_is_directory=True)
        for name, exc in ((existing, FileExistsError), (dangling, FileExistsError),
                          (alias / "new.deb", ValueError), (Path("relative.deb"), ValueError),
                          (self.work / "bad.tar", ValueError)):
            with self.subTest(name=name), self.assertRaises(exc):
                self.build(name)
        self.assertEqual(existing.read_bytes(), b"not a package")
        self.assertEqual(os.readlink(dangling), "missing")
        self.assertFalse((self.stage / "new.deb").exists())
        self.mock_inspector.assert_not_called()

    def test_mutated_manifest_file_stops_before_dpkg_or_output(self):
        original = self.read_stage(self.stage)
        self.mock_inspector.return_value["inspect_stage"] = lambda stage: original
        file = self.stage / "opt/dottttt/_internal/libshim.so.1"
        file.write_bytes(file.read_bytes().upper())
        output = self.work / "refuse.deb"
        with patch.object(build_deb, "run_dpkg") as command, self.assertRaisesRegex(ValueError, "bytes changed"):
            self.build(output)
        command.assert_not_called()
        self.assertFalse(output.exists())
        self.assertEqual(list(self.work.glob(".dottttt-deb-*")), [])

    def test_positive_check_precedes_atomic_no_clobber(self):
        native_link = os.link
        output = self.work / "raced.deb"

        def collision(src, dst):
            self.assertEqual(dst, output)
            self.assertTrue(src.read_bytes().startswith(b"!<arch>\n"))
            dst.write_bytes(b"created by another caller")
            return native_link(src, dst)

        with patch.object(build_deb.os, "link", side_effect=collision), self.assertRaises(FileExistsError):
            self.build(output)
        self.assertEqual(output.read_bytes(), b"created by another caller")
        self.assertEqual(list(self.work.glob(".dottttt-deb-*")), [])

    def test_rejects_unlisted_control_member_and_does_not_publish(self):
        output = self.work / "refuse.deb"
        native_dpkg = build_deb.run_dpkg

        def pack_with_unlisted_file(command, *, stdout=None):
            if "--build" in command:
                path = Path(command[-2]) / "DEBIAN" / "extra"
                path.write_bytes(b"unlisted package metadata")
            return native_dpkg(command, stdout=stdout)

        with patch.object(build_deb, "run_dpkg", side_effect=pack_with_unlisted_file):
            with self.assertRaisesRegex(ValueError, "unexpected.*extra"):
                self.build(output)
        self.assertFalse(output.exists())
        self.assertEqual(list(self.work.glob(".dottttt-deb-*")), [])


if __name__ == "__main__":
    unittest.main()

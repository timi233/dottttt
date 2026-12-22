"""Compare same-version candidates with the files actually unpacked. No system install."""
from contextlib import redirect_stdout
import io
from pathlib import Path
import platform
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from linux import build_deb, stage_desktop
from test_linux_stage_desktop import fixture_elf
from evidence.desktop import linux_package_acceptance as gate


@unittest.skipUnless(sys.platform == "linux" and platform.machine() == "x86_64"
                     and Path(build_deb.DPKG_DEB).is_file(), "requires x86_64 Linux dpkg-deb")
class InstalledPayload(unittest.TestCase):
    def setUp(self):
        self.work = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.root = self.work / "test-root"
        self.root.mkdir()
        self.bundle = self.work / "Dottttt"
        internal = self.bundle / "_internal"
        internal.mkdir(parents=True)
        entry = self.bundle / "Dottttt"
        entry.write_bytes(fixture_elf())
        entry.chmod(0o755)
        for name in ("base_library.zip", "assistant_web.html", "web.html",
                     "_tcl_data/init.tcl", "_tk_data/tk.tcl"):
            path = internal / name
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(b"synthetic resource A")
        (internal / "linked").symlink_to("web.html")
        self.one = self.package("one")
        self.unpack(self.one)

    def package(self, name):
        stage = self.work / ("stage-" + name)
        stage_desktop.stage_desktop(self.bundle, stage)
        out = self.work / (name + ".deb")
        with redirect_stdout(io.StringIO()):
            build_deb.build(stage, out)
        return out

    def unpack(self, package):
        subprocess.run(["dpkg-deb", "--extract", package, self.root], check=True)

    def check(self, package):
        scratch = Path(self.enterContext(TemporaryDirectory(dir=self.work)))
        return gate.inspect(package, scratch, installed_root=self.root)[0]

    def test_same_version_and_entry_cannot_hide_old_web_resource(self):
        self.check(self.one)
        (self.bundle / "_internal/web.html").write_bytes(b"synthetic resource B")
        two = self.package("two")
        # The previous install acceptance compared only executable digest and
        # presence of menu/icon: all still match, even though the UI is stale.
        self.assertEqual((self.root / gate.EXE).read_bytes(), (self.bundle / "Dottttt").read_bytes())
        self.assertTrue(all((self.root / n).is_file() for n in gate.STATIC))
        with self.assertRaisesRegex(RuntimeError, "content mismatch: opt/dottttt/_internal/web.html"):
            self.check(two)
        home = self.root / "home/not-part-of-package"
        home.mkdir(parents=True)
        canary = home / "user-file"
        canary.write_bytes(b"keep")
        self.unpack(two)
        self.assertEqual(self.check(two)["version"], "0.1.0")
        self.assertEqual(canary.read_bytes(), b"keep")

    def test_unexpected_private_entry_or_changed_link_refused_without_deleting_it(self):
        extra = self.root / gate.RUNTIME / "unowned"
        extra.write_text("preserve")
        with self.assertRaisesRegex(RuntimeError, "unexpected entry"):
            self.check(self.one)
        self.assertEqual(extra.read_text(), "preserve")
        extra.unlink()
        link = self.root / gate.RUNTIME / "linked"
        link.unlink()
        link.symlink_to("assistant_web.html")
        with self.assertRaisesRegex(RuntimeError, "link mismatch"):
            self.check(self.one)

    def test_shared_entries_not_enumerated_but_missing_menu_and_wrong_mode_refused(self):
        other = (self.root / gate.MENU).with_name("other.desktop")
        other.write_text("unrelated")
        self.check(self.one)
        (self.root / gate.EXE).chmod(0o644)
        with self.assertRaisesRegex(RuntimeError, "mode mismatch"):
            self.check(self.one)
        (self.root / gate.EXE).chmod(0o755)
        (self.root / gate.MENU).unlink()
        with self.assertRaises(FileNotFoundError):
            self.check(self.one)
        self.assertEqual(other.read_text(), "unrelated")

    def test_shared_parent_is_not_followed_if_replaced_with_a_link(self):
        shared = self.root / "usr/share"
        relocated = self.root / "other-share"
        shared.rename(relocated)
        shared.symlink_to(relocated, target_is_directory=True)
        with self.assertRaisesRegex(RuntimeError, "directory mismatch: usr/share"):
            self.check(self.one)

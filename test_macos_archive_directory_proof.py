"""Darwin/APFS *directory metadata* witness, not an archive reader/writer.

Only runs in an actual disposable GitHub-hosted macOS job from normal source
discovery. No runtime module imports the helper and its result opens no gate.
"""
import contextlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

HOSTED = (sys.platform == "darwin" and os.environ.get("GITHUB_ACTIONS") == "true"
          and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
          and os.environ.get("RUNNER_OS") == "macOS")


@unittest.skipUnless(HOSTED, "requires disposable hosted macOS and the native SDK")
class ArchiveDarwinMetadata(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if os.getuid() != os.geteuid() or os.geteuid() == 0:
            raise AssertionError("standard non-root identity required")
        temp = os.environ.get("RUNNER_TEMP", "")
        if not temp or not os.path.isabs(temp):
            raise AssertionError("a disposable runner temp directory is required")
        cls.root = Path(cls.enterClassContext(tempfile.TemporaryDirectory(dir=temp)))
        cls.binary = cls.root / "fixture-only-probe"
        source = Path(__file__).resolve().parent / "evidence/desktop/macos_archive_directory_probe.c"
        subprocess.run(["/usr/bin/xcrun", "--sdk", "macosx", "clang", "-std=c11",
                        "-D_DARWIN_C_SOURCE", "-Wall", "-Wextra", "-Werror",
                        str(source), "-o", str(cls.binary)], check=True, timeout=30)

    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory(dir=self.root))
        self.base = Path(tmp)
        self.mid = self.base / "middle"
        self.leaf = self.mid / "chosen"
        self.leaf.mkdir(parents=True)
        for path in (self.base, self.mid, self.leaf):
            # Clear inherited ACEs only on *our disposable named fixture*.
            subprocess.run(["/bin/chmod", "-N", str(path)], check=True, timeout=5)
            path.chmod(0o700)
        self.fds = self.enterContext(contextlib.ExitStack())
        self.anchor = self.hold(self.base)
        self.chosen = self.hold(self.leaf)

    def hold(self, path):
        fd = os.open(path, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
        self.fds.callback(os.close, fd)
        return fd

    def probe(self):
        return subprocess.run([str(self.binary), str(self.anchor), str(self.chosen)],
                              pass_fds=(self.anchor, self.chosen), check=False, timeout=5).returncode

    def test_private_local_directory_same_volume_and_identity(self):
        self.assertEqual(self.probe(), 0)
        self.assertEqual(list(self.leaf.iterdir()), [])

    def test_mode_alone_does_not_clear_an_acl_on_leaf_or_ancestors(self):
        self.assertEqual(self.probe(), 0)
        for path in (self.leaf, self.mid, self.base):
            with self.subTest(path=path.name):
                subprocess.run(["/bin/chmod", "+a", "everyone allow list", str(path)],
                               check=True, timeout=5)
                self.assertEqual(path.stat().st_mode & 0o777, 0o700)
                self.assertEqual(self.probe(), 6)
                subprocess.run(["/bin/chmod", "-N", str(path)], check=True, timeout=5)
                self.assertEqual(self.probe(), 0)

    def test_parent_mode_rejected_even_when_leaf_is_private(self):
        self.mid.chmod(0o750)
        self.assertEqual(self.probe(), 4)

    def test_selected_directory_replaced(self):
        self.leaf.rename(self.mid / "old")
        self.leaf.mkdir(mode=0o700)
        self.assertEqual(self.probe(), 3)

    def test_intermediate_or_leaf_link_to_same_object_rejected(self):
        oldmid = self.base / "old-middle"
        self.mid.rename(oldmid)
        self.mid.symlink_to(oldmid, target_is_directory=True)
        self.assertEqual(self.probe(), 3)
        self.mid.unlink()
        oldmid.rename(self.mid)
        oldleaf = self.mid / "old-leaf"
        self.leaf.rename(oldleaf)
        self.leaf.symlink_to(oldleaf, target_is_directory=True)
        self.assertEqual(self.probe(), 3)

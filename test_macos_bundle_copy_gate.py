"""Copy identity QA controls; Linux filesystem analog, not Apple signing proof."""
import os
from pathlib import Path
from shutil import copytree
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from evidence.desktop import macos_bundle_copy_gate as gate
from evidence.desktop.frozen_unix_acceptance import macos_archive_distribution_boundary


@unittest.skipUnless(os.name == "posix" and hasattr(os,"O_NOFOLLOW"),"POSIX disposable bundle QA")
class BundleCopyGateTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.bundle = self.root/"original.app"
        self.contents = self.bundle/"Contents"
        self.bin = self.contents/"MacOS"
        self.resources = self.contents/"Resources"
        self.framework = self.contents/"Frameworks"
        for d in (self.bin,self.resources,self.framework):
            d.mkdir(parents=True)
        exe = self.bin/"Dottttt"
        exe.write_bytes(b"same synthetic executable identity")
        exe.chmod(0o755)
        (self.resources/"ordinary.css").write_bytes(b"original-css")
        version = self.framework/"Python.framework"/"Versions"/"3.12"
        version.mkdir(parents=True)
        (version/"Python").write_bytes(b"synthetic library bytes")
        (version/"Python").chmod(0o755)
        (version.parent/"Current").symlink_to("3.12")
        (version.parent.parent/"Python").symlink_to("Versions/Current/Python")
        (self.framework/"ordinary.css").symlink_to("../Resources/ordinary.css")
        (self.resources/"framework").symlink_to("../Frameworks/Python.framework/Python")
        self.copied = self.root/"copied.app"
        copytree(self.bundle,self.copied,symlinks=True)

    def seal(self, root=None):
        return gate.bundle_seal(self.bundle if root is None else root)

    def test_identical_copy_independent_inode_no_program_execution(self):
        self.assertNotEqual(self.bundle.stat().st_ino,self.copied.stat().st_ino)
        self.assertEqual(self.seal(),self.seal(self.copied))
        self.assertRegex(self.seal(),r"^[0-9a-f]{64}$")
        regular = self.copied/"Contents/Resources/ordinary.css"
        os.utime(regular, (123456,123456))
        self.assertEqual(self.seal(),self.seal(self.copied))  # time is not copy identity

    def test_original_name_gate_cannot_supply_equal_member_bytes(self):
        scripts = {"unix_frozen_entry":None}
        modules = dict.fromkeys(("unix_launcher","ordinary_history_archive","ordinary_native_text_entry"))
        macos_archive_distribution_boundary(self.bundle,scripts,modules)
        macos_archive_distribution_boundary(self.copied,scripts,modules)
        prior = self.seal()
        touched = self.copied/"Contents/Resources/ordinary.css"
        touched.write_bytes(b"changed--css")  # same length but changed bytes
        self.assertEqual(touched.stat().st_size,(self.resources/"ordinary.css").stat().st_size)
        self.assertEqual((self.copied/"Contents/MacOS/Dottttt").read_bytes(),
                         (self.bin/"Dottttt").read_bytes())
        macos_archive_distribution_boundary(self.copied,scripts,modules)
        self.assertNotEqual(prior,self.seal(self.copied))
        # Only metadata-only evidence is being challenged here. This test
        # does not claim Apple's strict code-signing check would accept it.

    def test_changed_dependency_modes_or_member_set_fail_exact_seal(self):
        before = self.seal()
        library = self.copied/"Contents/Frameworks/Python.framework/Versions/3.12/Python"
        original = library.read_bytes()
        library.write_bytes(b"X"+original[1:])
        self.assertNotEqual(before,self.seal(self.copied))
        library.write_bytes(original)
        library.chmod(0o644)
        self.assertNotEqual(before,self.seal(self.copied))
        library.chmod(0o755)
        self.assertEqual(before,self.seal(self.copied))
        new = self.copied/"Contents/Frameworks/extra-runtime-member"
        new.write_bytes(b"extra")
        self.assertNotEqual(before,self.seal(self.copied))
        new.unlink()
        ordinary = self.copied/"Contents/Resources/ordinary.css"
        ordinary.unlink()
        (self.copied/"Contents/Frameworks/ordinary.css").unlink()
        self.assertNotEqual(before,self.seal(self.copied))

    def test_literal_link_retarget_with_same_final_target_changes_seal(self):
        alias = self.copied/"Contents/Resources/framework"
        self.assertEqual(self.seal(),self.seal(self.copied))
        destination = alias.resolve(strict=True)
        alias.unlink()
        alias.symlink_to("../Frameworks/Python.framework/Versions/3.12/Python")
        self.assertEqual(alias.resolve(strict=True),destination)
        self.assertNotEqual(self.seal(),self.seal(self.copied))

    def test_external_links_and_hardlinks_rejected_before_any_regular_read(self):
        sentinel = self.root/"outside"
        sentinel.write_bytes(b"never read external content")
        alias = self.resources/"outside-alias"
        for target in (str(sentinel),"../../../../outside","nonexistent","outside-alias"):
            alias.symlink_to(target)
            with patch.object(os,"read",side_effect=AssertionError("read before alias closure")):
                with self.assertRaisesRegex(ValueError,"bundle alias"):
                    self.seal()
            alias.unlink()
        os.link(sentinel,alias)
        with patch.object(os,"read",side_effect=AssertionError("read before hardlink closure")):
            with self.assertRaisesRegex(ValueError,"hardlink leaves"):
                self.seal()
        self.assertEqual(sentinel.read_bytes(),b"never read external content")

    def test_symlink_swap_at_real_regular_open_refused_without_following(self):
        prior = (self.resources/"ordinary.css").read_bytes()
        outside = self.root/"outside"
        outside.write_bytes(b"not bundle content")
        ordinary = self.resources/"ordinary.css"
        original_open = os.open
        swapped = []
        def replace_on_open(path, flags, *args, **kwargs):
            if path == "ordinary.css" and flags & os.O_DIRECTORY == 0 and not swapped:
                ordinary.unlink()
                ordinary.symlink_to(outside)
                swapped.append(True)
            return original_open(path,flags,*args,**kwargs)
        with patch.object(os,"open",replace_on_open):
            with self.assertRaises((ValueError,OSError)):
                self.seal()
        self.assertEqual(swapped,[True])
        ordinary.unlink()
        ordinary.write_bytes(prior)

    def test_same_length_change_mid_read_refused(self):
        original_read = os.read
        file = self.resources/"ordinary.css"
        old = file.read_bytes()
        matched = file.stat()
        changed = []
        def read_then_mutate(fd,size):
            data = original_read(fd,size)
            s = os.fstat(fd)
            if data and (s.st_dev,s.st_ino)==(matched.st_dev,matched.st_ino) and not changed:
                # Real fd, real inode change. A digest of a stale first read
                # cannot stand for a now different package member.
                file.write_bytes(b"X"+old[1:])
                os.utime(file,ns=(matched.st_atime_ns,matched.st_mtime_ns+1_000_000_000))
                changed.append(True)
            return data
        with patch.object(os,"read",read_then_mutate):
            with self.assertRaisesRegex(ValueError,"identity changed"):
                self.seal()
        self.assertEqual(changed,[True])

    def test_unsupported_types_privilege_bits_and_bounded_size_fail_closed(self):
        extra = self.resources/"special"
        os.mkfifo(extra)
        with patch.object(os,"read",side_effect=AssertionError("read before type closure")):
            with self.assertRaisesRegex(ValueError,"special bundle member"):
                self.seal()
        extra.unlink()
        extra.write_bytes(b"synthetic package member")
        extra.chmod(0o4755)
        with self.assertRaisesRegex(ValueError,"privilege mode"):
            self.seal()
        extra.chmod(0o644)
        with patch.object(gate,"MAX_FILE_BYTES",1), patch.object(os,"read",
                     side_effect=AssertionError("read before size closure")):
            with self.assertRaisesRegex(ValueError,"exceeds QA bound"):
                self.seal()

    def test_hosted_cli_has_no_arbitrary_path_or_local_machine_entry(self):
        with patch.object(gate.sys,"platform","linux"), patch.object(Path,"resolve",
                    side_effect=AssertionError("local path touched")):
            with self.assertRaisesRegex(ValueError,"hosted"):
                gate.hosted_bundle("installed")
        with patch.object(gate.sys,"platform","darwin"),patch.object(gate.platform,"machine",return_value="arm64"), \
             patch.dict(os.environ,{"GITHUB_ACTIONS":"true","DOT_RUNNER_KIND":"github-hosted"}), \
             patch.object(Path,"resolve",side_effect=AssertionError("arbitrary path touched")):
            with self.assertRaisesRegex(ValueError,"stage"):
                gate.hosted_bundle(str(self.bundle))


if __name__ == "__main__":
    unittest.main()

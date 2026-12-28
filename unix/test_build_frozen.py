"""Focused, local-only checks for the Unix frozen packaging contract."""
import os
from pathlib import Path
import plistlib
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import call, patch

from unix import build_frozen as builder


ASSETS = {"assistant_web.html": b"<html>fixture</html>", "mobile_first_party_pair.css": b"body{}"}


class FrozenBuildTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory())).resolve()

    def layout(self, target):
        top = self.home / ("Dottttt.app" if target == "darwin" else "Dottttt")
        if target == "darwin":
            work = top / "Contents"
            executable, runtime, resources = work / "MacOS", work / "Frameworks", work / "Resources"
        else:
            executable = top
            runtime = resources = top / "_internal"
        for folder in {executable, runtime, resources}:
            folder.mkdir(parents=True, exist_ok=True)
        for name, data in ASSETS.items():
            (resources / name).write_bytes(data)
            if target == "darwin":
                (runtime / name).symlink_to("../Resources/" + name)
        exe = executable / builder.APP
        exe.write_bytes(bytes.fromhex("cffaedfe0c000001"))
        exe.chmod(0o700)
        return top, exe, runtime, resources

    def test_fresh_output_does_not_adopt_or_follow_existing_entry(self):
        supplied = self.home / "build"
        self.assertEqual(builder.fresh_output(supplied), supplied)
        self.assertEqual(supplied.stat().st_mode & 0o777, 0o700)
        (supplied / "keep").write_bytes(b"other files")
        with self.assertRaises(FileExistsError):
            builder.fresh_output(supplied)
        self.assertEqual((supplied / "keep").read_bytes(), b"other files")
        link = self.home / "alias"
        target = self.home / "absent"
        link.symlink_to(target)
        with self.assertRaises(FileExistsError):
            builder.fresh_output(link)
        self.assertFalse(target.exists())

    def test_commands_never_look_for_dependencies_or_request_a_signing_identity(self):
        stage = self.home / "staged source"
        for target in ("linux", "darwin"):
            argv = builder.build_command("/private/python", stage, self.home / "out", tuple(ASSETS),
                                         ("server", "assistant_desktop"), target=target)
            self.assertEqual(argv[:4], ["/private/python", "-IB", "-m", "PyInstaller"])
            self.assertNotIn("--onefile", argv)
            self.assertNotIn("--codesign-identity", argv)
            self.assertNotIn("--noconfirm", argv)
            self.assertIn(str(stage / (builder.entry_name(target) + ".py")), argv)
            self.assertIn(f"{stage / 'assistant_web.html'}:.", argv)
            self.assertIn("server", argv)
            if target == "darwin":
                self.assertIn("--windowed", argv)
                self.assertEqual(argv[argv.index("--target-architecture") + 1], "arm64")
            else:
                self.assertNotIn("--windowed", argv)
                self.assertEqual(argv[argv.index("--contents-directory") + 1], "_internal")

    @unittest.skipUnless(sys.platform == "linux", "Linux build inputs")
    def test_only_linux_archives_recovery_and_only_once(self):
        files, _, modules, _ = builder.take_sources(builder.ROOT, target="linux")
        for name in ("linux_recover_chat", builder.ENTRY, "windows_ordinary_backup_chat_projection"):
            self.assertIn(name, modules)
            self.assertEqual(files[name + ".py"], (builder.ROOT / (name + ".py")).read_bytes())
        self.assertNotIn(builder.LINUX_ENTRY, modules)
        self.assertIn(builder.LINUX_ENTRY + ".py", files)
        mac, _, mac_modules, _ = builder.take_sources(builder.ROOT, target="darwin")
        self.assertNotIn("linux_recover_chat", mac_modules)
        self.assertNotIn(builder.LINUX_ENTRY + ".py", mac)

    def test_row_witness_is_exact_input_and_explicit_hidden_import(self):
        for target in ("darwin", "linux") if sys.platform == "linux" else ("darwin",):
            with self.subTest(target=target):
                files, assets, modules, _ = builder.take_sources(builder.ROOT, target=target)
                self.assertEqual(files["attachment_row_witness.py"],
                                 (builder.ROOT / "attachment_row_witness.py").read_bytes())
                self.assertEqual(modules.count("attachment_row_witness"), 1)
                command = builder.build_command("/private/python", self.home / "source",
                                                self.home / "out", assets, modules, target=target)
                [index] = [i for i, part in enumerate(command) if part == "attachment_row_witness"]
                self.assertEqual(command[index - 1], "--hidden-import")

    def test_macos_candidate_absent_in_real_staging_and_frozen_member_gate(self):
        from evidence.desktop.frozen_unix_acceptance import macos_archive_distribution_boundary as check

        files, _, hidden, _ = builder.take_sources(builder.ROOT, target="darwin")
        self.assertIn("ordinary_history_archive.py", files)
        self.assertIn("ordinary_native_text_entry", hidden)
        self.assertFalse(any("macos_archive_" in name for name in (*files, *hidden)))
        bundle, _, _, resources = self.layout("darwin")
        scripts, modules = {builder.ENTRY: ()}, dict.fromkeys(hidden)
        check(bundle, scripts, modules)
        # A missing shipped UI/codec is not a clean distribution either.
        with self.assertRaisesRegex(RuntimeError, "expected normal desktop"):
            check(bundle, scripts, {k: v for k, v in modules.items() if k != "ordinary_history_archive"})
        for bad_scripts, bad_modules in (
            (scripts, modules | {"evidence.desktop.macos_archive_writer": None}),
            (scripts | {r"_internal\evidence\desktop\macos_archive_writer_helper": None}, modules),
            (scripts | {"qa/test_macos_archive_custody_candidate.pyc": None}, modules),
        ):
            with self.assertRaisesRegex(RuntimeError, "experiment appeared"):
                check(bundle, bad_scripts, bad_modules)
        nested = resources / "subdirectory"
        nested.mkdir()
        for name in ("MACOS_ARCHIVE_WRITER_HELPER", "macos_archive_custody.h"):
            loose = nested / name
            loose.touch()
            try:
                with self.assertRaisesRegex(RuntimeError, "experiment appeared"):
                    check(bundle, scripts, modules)
            finally:
                loose.unlink()

    def archive_gate_fixture(self):
        from evidence.desktop.frozen_unix_acceptance import macos_archive_distribution_boundary as check
        _, _, hidden, _ = builder.take_sources(builder.ROOT, target="darwin")
        bundle, _, runtime, resources = self.layout("darwin")
        scripts, modules = {builder.ENTRY: ()}, dict.fromkeys(hidden)
        return bundle, runtime, resources, lambda: check(bundle, scripts, modules)

    def test_macos_archive_boundary_rejects_disguised_external_file_and_directory_aliases(self):
        bundle, runtime, resources, check = self.archive_gate_fixture()
        outside = self.home / "qa-candidate"
        outside.mkdir()
        helper = outside / "macos_archive_capability_writer"
        helper.write_bytes(b"synthetic dormant helper, not executable")
        for name, target, directory in (
                ("normal-dylib", helper, False),            # absolute file
                ("ordinary-data", os.path.relpath(outside, runtime), True),  # relative directory
                ("relative-binary", os.path.relpath(helper, resources), False),
        ):
            with self.subTest(alias=name):
                parent = resources if name == "relative-binary" else runtime
                link = parent / name
                link.symlink_to(target, target_is_directory=directory)
                try:
                    with self.assertRaisesRegex(RuntimeError, "bundle alias leaves"):
                        check()
                finally:
                    link.unlink()
        # Path spelling can look internal, while link/.. is relative to
        # the link's real directory. Check expansion, never lexical normpath.
        top_alias, escape = runtime / "package-root", runtime / "apparently-local"
        top_alias.symlink_to("../..", target_is_directory=True)
        escape.symlink_to("package-root/../qa-candidate/macos_archive_capability_writer")
        try:
            with self.assertRaisesRegex(RuntimeError, "bundle alias leaves"):
                check()
        finally:
            escape.unlink(); top_alias.unlink()
        self.assertEqual(helper.read_bytes(), b"synthetic dormant helper, not executable")

    def test_macos_archive_boundary_resolves_only_internal_alias_chains(self):
        bundle, runtime, resources, check = self.archive_gate_fixture()
        framework = runtime / "Python.framework"
        version = framework / "Versions" / "3.12"
        version.mkdir(parents=True)
        (version / "Python").write_bytes(b"ordinary synthetic framework")
        (version / "Resources").mkdir()
        (version / "Resources" / "Info.plist").write_bytes(b"ordinary metadata")
        (framework / "Versions" / "Current").symlink_to("3.12", target_is_directory=True)
        (framework / "Python").symlink_to("Versions/Current/Python")
        (framework / "Resources").symlink_to("Versions/Current/Resources", target_is_directory=True)
        (runtime / "Python").symlink_to("Python.framework/Python")
        (resources / "framework-info").symlink_to("../Frameworks/Python.framework/Resources/Info.plist")
        (runtime / "version-alias").symlink_to("Python.framework/Versions/Current/../3.12/Python")
        # Standard cross-links in the documented PyInstaller-style layout.
        # Observe actual opens: this gate visits directories only (all
        # descriptor-relative, O_NOFOLLOW after the owned bundle root), not
        # the original file, aliased data or any executable content.
        real_open, opened = os.open, []
        def observe_open(path, flags, *args, **kwargs):
            opened.append((path, flags, kwargs.get("dir_fd")))
            return real_open(path, flags, *args, **kwargs)
        with patch.object(os, "open", side_effect=observe_open), \
             patch.object(Path, "read_bytes", side_effect=AssertionError("no package file content")), \
             patch.object(Path, "resolve", side_effect=AssertionError("no alias target resolution")):
            check()
        self.assertEqual((opened[0][0], opened[0][2]), (bundle, None))
        mandatory = os.O_DIRECTORY | os.O_NOFOLLOW
        self.assertTrue(all(flags & mandatory == mandatory for _, flags, _ in opened))
        self.assertTrue(all(type(child) is str and "/" not in child and parent is not None
                            for child, _, parent in opened[1:]))
        for name, target in (("missing", "absent"), ("self-cycle", "self-cycle"),
                             ("invalid-traversal", "Python/.."),
                             ("absolute-internal", str(version / "Python"))):
            with self.subTest(alias=name):
                link = runtime / name
                link.symlink_to(target)
                try:
                    with self.assertRaisesRegex(RuntimeError, "bundle alias"):
                        check()
                finally:
                    link.unlink()
        left, right = runtime / "left", runtime / "right"
        left.symlink_to("right"); right.symlink_to("left")
        try:
            with self.assertRaisesRegex(RuntimeError, "bundle alias"):
                check()
        finally:
            left.unlink(); right.unlink()
        check()

    def test_macos_archive_boundary_rejects_external_hardlink_and_nonregular_entries(self):
        bundle, runtime, _, check = self.archive_gate_fixture()
        outside = self.home / "macos_archive_writer_helper"
        outside.write_bytes(b"synthetic dormant fixture")
        alias = runtime / "neutral-helper"
        os.link(outside, alias)
        with self.assertRaisesRegex(RuntimeError, "bundle hardlink leaves"):
            check()
        self.assertEqual(outside.read_bytes(), b"synthetic dormant fixture")
        alias.unlink()
        original = runtime / "ordinary-native-library"
        original.write_bytes(b"ordinary synthetic dependency")
        os.link(original, alias)
        check()  # Both paths of the same inode are accounted for in the bundle.
        alias.unlink()
        fifo = runtime / "not-a-package-file"
        os.mkfifo(fifo)
        try:
            with self.assertRaisesRegex(RuntimeError, "nonregular bundle entry"):
                check()
        finally:
            fifo.unlink()

    def test_linux_resources_require_exact_set_and_original_bytes(self):
        top, exe, runtime, resources = self.layout("linux")
        self.assertEqual(builder.verify_assets(top, ASSETS, target="linux"), (exe, runtime))
        (resources / "other.html").write_bytes(b"unexpected")
        with self.assertRaisesRegex(ValueError, "wrong static asset set"):
            builder.verify_assets(top, ASSETS, target="linux")
        (resources / "other.html").unlink()
        target = resources / "assistant_web.html"
        target.write_bytes(ASSETS[target.name].replace(b"fi", b"xx"))
        with self.assertRaisesRegex(ValueError, "resource SHA-256 differs"):
            builder.verify_assets(top, ASSETS, target="linux")

    def test_macos_cross_links_must_resolve_to_the_in_bundle_resources(self):
        top, exe, runtime, _ = self.layout("darwin")
        self.assertEqual(builder.verify_assets(top, ASSETS, target="darwin"), (exe, runtime))
        name, data = next(iter(ASSETS.items()))
        outside = self.home / "same-content.html"
        outside.write_bytes(data)
        alias = runtime / name
        alias.unlink()
        alias.symlink_to(outside)
        with self.assertRaisesRegex(ValueError, "invalid in-bundle runtime resource link"):
            builder.verify_assets(top, ASSETS, target="darwin")
        alias.unlink()
        alias.write_bytes(data)
        with self.assertRaisesRegex(ValueError, "invalid in-bundle runtime resource link"):
            builder.verify_assets(top, ASSETS, target="darwin")

    def test_plain_resource_cannot_be_replaced_with_identical_external_link(self):
        top, _, _, resources = self.layout("darwin")
        name, data = next(iter(ASSETS.items()))
        outside = self.home / "outside"
        outside.write_bytes(data)
        real = resources / name
        real.unlink()
        real.symlink_to(outside)
        with self.assertRaisesRegex(ValueError, "unexpected bundle entry"):
            builder.verify_assets(top, ASSETS, target="darwin")

    def test_macos_verify_requires_arm64_and_an_ad_hoc_seal(self):
        top, exe, _, _ = self.layout("darwin")
        plist = top / "Contents" / "Info.plist"
        plist.write_bytes(plistlib.dumps({"CFBundleExecutable": builder.APP, "CFBundlePackageType": "APPL",
                                          "CFBundleIdentifier": builder.BUNDLE_ID}))
        with patch.object(builder.subprocess, "run") as invoke:
            invoke.return_value = SimpleNamespace(stdout="", stderr="Signature=adhoc\n")
            builder.verify_macos(exe, top)
            self.assertEqual(invoke.call_args_list, [
                call(["/usr/bin/codesign", "--verify", "--deep", "--strict", str(top)], check=True, timeout=45),
                call(["/usr/bin/codesign", "--display", "--verbose=4", str(top)], check=True, timeout=20,
                     capture_output=True, text=True),
            ])
            exe.write_bytes(bytes.fromhex("cffaedfe07000001"))
            invoke.reset_mock()
            with self.assertRaisesRegex(ValueError, "Apple-silicon"):
                builder.verify_macos(exe, top)
            invoke.assert_not_called()
            exe.write_bytes(bytes.fromhex("cffaedfe0c000001"))
            invoke.return_value = SimpleNamespace(stdout="", stderr="Signature=signed\n")
            with self.assertRaisesRegex(ValueError, "expected the local ad-hoc seal"):
                builder.verify_macos(exe, top)

    def test_archive_requires_actual_pyz_names_and_compiled_tk(self):
        top, exe, runtime, _ = self.layout("linux")
        for directory, name in (("_tcl_data", "init.tcl"), ("_tk_data", "tk.tcl")):
            (runtime / directory).mkdir()
            (runtime / directory / name).write_text("fixture")
        modules = runtime / f"python{sys.version_info.major}.{sys.version_info.minor}" / "lib-dynload"
        modules.mkdir(parents=True)
        (modules / "_tkinter.fixture.so").write_bytes(b"fixture")
        pyz = SimpleNamespace(toc={"server": None, "tkinter": None, "tkinter.ttk": None})
        archive = SimpleNamespace(toc={builder.LINUX_ENTRY: (0, 8, 16, 1, "s")},
                                  open_embedded_archive=lambda _: pyz)
        mock = SimpleNamespace(PKG_ITEM_PYSOURCE="s", CArchiveReader=lambda _: archive)
        with patch.dict(sys.modules, {"PyInstaller.archive.readers": mock}):
            builder.verify_archive(exe, top, runtime, ("server",), target="linux")
            archive.toc["server"] = (0, 8, 16, 1, "s")
            del pyz.toc["server"]
            with self.assertRaisesRegex(ValueError, "missing from PYZ"):
                builder.verify_archive(exe, top, runtime, ("server",), target="linux")
            pyz.toc["server"] = None
            (runtime / "_tk_data" / "tk.tcl").unlink()
            with self.assertRaisesRegex(ValueError, "Tcl/Tk runtime incomplete"):
                builder.verify_archive(exe, top, runtime, ("server",), target="linux")


if __name__ == "__main__":
    unittest.main()

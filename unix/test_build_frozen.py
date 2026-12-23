"""Focused, local-only checks for the Unix frozen packaging contract."""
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

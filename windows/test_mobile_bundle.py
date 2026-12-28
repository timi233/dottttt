"""Focused read-only package checks; no installer or phone process is started."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from windows.mobile_bundle import (
    ATTACHMENT_MODULES, CONTENTS_DIRECTORY, LOCAL_MODEL_MODULES, PHONE_ASSETS, ROOT, TRUSTED_MODULES,
    verify_frozen_module_listing, verify_phone_package, verify_static_phone_assets,
)


NATIVE_MODULES = TRUSTED_MODULES + LOCAL_MODEL_MODULES + ATTACHMENT_MODULES


class TestMobileBundle(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="phone-package-")
        self.addCleanup(tmp.cleanup)
        self.application = Path(tmp.name) / "Program Files fixture"
        self.contents = self.application / CONTENTS_DIRECTORY
        self.contents.mkdir(parents=True)
        for name in PHONE_ASSETS:
            shutil.copyfile(ROOT / name, self.contents / name)

    def test_runtime_assets_identical_without_socket_or_service(self):
        no_io = AssertionError("no network during asset check")
        with patch("socket.socket.bind", side_effect=no_io), patch("socket.socket.connect", side_effect=no_io):
            verify_static_phone_assets(self.application)

    def test_missing_mobile_module_file(self):
        (self.contents / "mobile_first_party_phone.mjs").unlink()
        with self.assertRaisesRegex(RuntimeError, r"missing=mobile_first_party_phone[.]mjs"):
            verify_static_phone_assets(self.application)

    def test_rejects_misplaced_copy_even_if_internal_copy_exists(self):
        name = "mobile_first_party_pair.css"
        shutil.copyfile(self.contents / name, self.application / name)
        with self.assertRaisesRegex(RuntimeError, "next to executable"):
            verify_static_phone_assets(self.application)

    def test_rejects_extra_mobile_static_asset(self):
        (self.contents / "mobile_shell.html").write_text("not packaged", encoding="utf-8")
        with self.assertRaisesRegex(RuntimeError, r"extra=mobile_shell[.]html"):
            verify_static_phone_assets(self.application)

    def test_rejects_same_size_but_stale_or_wrong_html(self):
        target = self.contents / "mobile_first_party_pair.html"
        content = target.read_bytes()
        target.write_bytes(bytes([content[0] ^ 1]) + content[1:])
        with self.assertRaisesRegex(RuntimeError, "SHA-256"):
            verify_static_phone_assets(self.application)

    def test_install_payload_gate_opens_archive_but_does_not_launch_app(self):
        exe = self.application / "Dottttt.exe"
        exe.write_bytes(b"synthetic smoke fixture")
        stdout = "Contents of 'PYZ.pyz' (PYZ):\n" + "\n".join(" " + name for name in NATIVE_MODULES)
        result = subprocess.CompletedProcess(args=[], returncode=0, stdout=stdout)
        with patch("windows.mobile_bundle.subprocess.run", return_value=result) as inspect:
            verify_phone_package(exe)
        inspect.assert_called_once()
        argv = inspect.call_args.args[0]
        self.assertEqual(argv[0], sys.executable)
        self.assertEqual(argv[-1], str(exe))
        self.assertIn("PyInstaller.utils.cliutils.archive_viewer", argv)

    def test_enrolled_experiment_cannot_be_a_pyz_import_or_outer_archive_entry(self):
        clean = "Contents of 'PYZ.pyz' (PYZ):\n" + "\n".join(" " + name for name in NATIVE_MODULES)
        malformed_bundles = (
            clean + "\n mobile_enrolled_text",
            clean + "\n mobile_native_enrolled_send",
            "Contents of 'Dottttt.exe' (PKG/CArchive):\n _internal\\mobile_enrolled_pairing_listener.py\n" + clean,
        )
        for listing in malformed_bundles:
            with self.subTest(listing=listing.splitlines()[-1]), self.assertRaisesRegex(
                    RuntimeError, "Experimental enrolled mobile"):
                verify_frozen_module_listing(listing)

    def test_enrolled_experiment_python_or_static_file_cannot_be_loose_runtime_data(self):
        for file in (self.contents / "mobile_enrolled_text_turn.mjs",
                     self.contents / "mobile_enrolled_text_panel.mjs",
                     self.application / "mobile_native_enrolled_send.py"):
            file.touch()
            try:
                with self.assertRaisesRegex(RuntimeError, "Experimental enrolled mobile"):
                    verify_static_phone_assets(self.application)
            finally:
                file.unlink()

    def test_only_exact_native_modules_inside_pyz_count(self):
        def lines(names):
            return "\n".join(" " + name for name in names)

        correct = "Contents of 'PYZ.pyz' (PYZ):\n" + lines(NATIVE_MODULES)
        verify_frozen_module_listing(correct)
        missing = "mobile_windows_private_acl"
        wrong = ("Contents of 'Dottttt.exe' (PKG/CArchive):\n " + missing + "\n\n"
                 "Contents of 'PYZ.pyz' (PYZ):\n"
                 + lines([name for name in NATIVE_MODULES if name != missing] + [missing + "_old"]))
        with self.assertRaisesRegex(RuntimeError, "Missing frozen native phone modules: " + missing):
            verify_frozen_module_listing(wrong)

    def test_only_exact_desktop_model_and_attachment_modules_inside_pyz_count(self):
        self.assertIn("attachment_chronology", ATTACHMENT_MODULES)
        self.assertIn("attachment_numeric_comparison", ATTACHMENT_MODULES)
        self.assertIn("attachment_version_changes", ATTACHMENT_MODULES)
        self.assertIn("attachment_row_witness", ATTACHMENT_MODULES)
        self.assertTrue({"xlsx_intake", "xlsx_query"} <= set(ATTACHMENT_MODULES))
        self.assertTrue({"paired_docx", "record_word_pair"} <= set(ATTACHMENT_MODULES))
        for purpose, modules in (("model setting", LOCAL_MODEL_MODULES), ("attachment", ATTACHMENT_MODULES)):
            for missing in modules:
                wrong = (f"Contents of 'Dottttt.exe' (PKG/CArchive):\n {missing}\n"
                         + "Contents of 'PYZ.pyz' (PYZ):\n"
                         + "\n".join(" " + name for name in NATIVE_MODULES if name != missing)
                         + f"\n {missing}_stub")
                with self.subTest(missing=missing), self.assertRaisesRegex(
                        RuntimeError, "Missing frozen native " + purpose + " modules: " + missing):
                    verify_frozen_module_listing(wrong)


if __name__ == "__main__":
    unittest.main()

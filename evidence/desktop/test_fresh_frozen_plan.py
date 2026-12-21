"""Synthetic fixtures: no PE, PyInstaller, native profile or product launch."""
from dataclasses import replace
from hashlib import sha256
import unittest

from evidence.desktop import fresh_frozen_plan as qa


REVISION = "07f407b8074f30ab44384d85d8e0ef0932af14e9"
FILES = (
    (qa.EXE, b"inert placeholder, not a PE"),
    ("_internal/runtime.dat", b"fixture"),
    ("_internal/data/info.txt", b""),
)
STAMPS = tuple(
    qa.FileStamp(path, len(data), sha256(data).hexdigest()) for path, data in FILES
)
ARCHIVE = qa.ArchiveDescription(
    qa.EXE, STAMPS[0].sha256, (qa.BOOTSTRAP, "pyi_rth__tkinter", qa.ENTRY),
    qa.PYZ, (*qa.ADAPTERS, "another_reviewed_dependency"),
)
REFERENCE = qa.ReviewedDescription(REVISION, STAMPS, ARCHIVE)


class FreshFrozenPlanTest(unittest.TestCase):
    def check_description(self, reference=REFERENCE, plan=qa.PLAN, **kwargs):
        return qa.verify_description(plan, reference, **{
            "source_revision": REVISION, "files": FILES, "archive": ARCHIVE, **kwargs,
        })

    def test_inert_description_can_only_match_without_build_proof(self):
        self.assertEqual(self.check_description(), "description_matches_build_unverified")

    def test_plan_names_a_distinct_onedir_and_does_not_allow_stock_reuse(self):
        self.assertEqual(qa.PLAN.mode, "onedir")
        self.assertEqual(len({qa.PLAN.distribution, qa.PLAN.work, qa.PLAN.spec}), 3)
        for change in (
            {"name": "Dottttt"}, {"entry_source": "windows_launcher.py"},
            {"distribution": "windows-output/bundle"}, {"work": "windows-output/work"},
            {"spec": "windows-output"}, {"mode": "onefile"},
            {"adapters": (*qa.ADAPTERS, "unreviewed_adapter")},
        ):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "isolated_plan_required"):
                self.check_description(plan=replace(qa.PLAN, **change))

    def test_stock_install_payload_is_rejected_even_if_it_is_in_the_reference(self):
        for path in ("Dottttt.exe", "Dottttt-Setup.exe", "_internal/Dottttt.exe",
                     "_internal/Dottttt.lnk", "_internal/start-windows.cmd"):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "invalid_file_stamp"):
                stamp = replace(STAMPS[2], path=path)
                self.check_description(reference=replace(REFERENCE, files=(*STAMPS[:2], stamp)),
                                       files=(*FILES[:2], (path, b"")))

    def test_wrong_outer_or_embedded_archive_name(self):
        for change in ({"executable_name": "Dottttt.exe"}, {"executable_name": qa.EXE.lower()},
                       {"pyz_name": "stock-or-outside.pyz"}):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "incorrect_archive_name"):
                self.check_description(archive=replace(ARCHIVE, **change))

    def test_wrong_image_digest_or_source_commit(self):
        with self.assertRaisesRegex(ValueError, "archive_image_mismatch"):
            self.check_description(archive=replace(ARCHIVE, executable_sha256="1" * 64))
        for revision in ("0" * 40, REVISION[:7], REVISION.upper()):
            with self.subTest(revision=revision), self.assertRaisesRegex(ValueError, "source_identity_mismatch"):
                self.check_description(source_revision=revision)

    def test_reference_is_also_bound_to_the_recorded_pe_bytes(self):
        with self.assertRaisesRegex(ValueError, "archive_image_mismatch"):
            self.check_description(reference=replace(
                REFERENCE, archive=replace(ARCHIVE, executable_sha256=STAMPS[1].sha256),
            ))

    def test_wrong_bytes_with_same_size_fail(self):
        with self.assertRaisesRegex(ValueError, "file_content_mismatch"):
            self.check_description(files=(FILES[0], (FILES[1][0], b"changed"), FILES[2]))

    def test_changed_pe_cannot_be_rescued_by_its_own_archive_digest(self):
        pe = b"another fixture"
        with self.assertRaisesRegex(ValueError, "file_content_mismatch"):
            self.check_description(files=((qa.EXE, pe), *FILES[1:]),
                                   archive=replace(ARCHIVE, executable_sha256=sha256(pe).hexdigest()))

    def test_mismatched_file_membership_fails(self):
        for files in (FILES[:2], (*FILES, ("_internal/extra.dat", b""))):
            with self.subTest(files=files), self.assertRaisesRegex(ValueError, "inventory_mismatch"):
                self.check_description(files=files)

    def test_path_aliases_and_file_directory_collisions_fail(self):
        for path, error in (
            ("_internal/runtime.dat", "duplicate_file_path"),
            ("_internal/RUNTIME.DAT", "duplicate_file_path"),
            ("_internal/DATA/new.txt", "conflicting_directory_spelling"),
            ("_internal/data", "file_directory_collision"),
            ("_internal/../extra.txt", "invalid_file_stamp"),
            ("_internal/a.txt:extra", "invalid_file_stamp"),
            ("_internal/NUL.txt", "invalid_file_stamp"),
        ):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, error):
                self.check_description(files=(*FILES, (path, b"")))

    def test_mutable_or_incomplete_inputs_fail(self):
        for files, error in (
            (list(FILES), "invalid_file_inventory"),
            (FILES[:1], "incomplete_onedir_inventory"),
            (((qa.EXE, b""), *FILES[1:]), "incomplete_onedir_inventory"),
            (((qa.EXE, bytearray(FILES[0][1])), *FILES[1:]), "file_bytes_required"),
        ):
            with self.subTest(error=error), self.assertRaisesRegex(ValueError, error):
                self.check_description(files=files)

    def test_unreviewed_startup_is_rejected_even_if_both_listings_claim_it(self):
        for scripts in (
            (qa.BOOTSTRAP, "windows_launcher"),
            (qa.BOOTSTRAP, "windows_launcher", qa.ENTRY),
            (qa.BOOTSTRAP, "unreviewed", qa.ENTRY),
            (qa.BOOTSTRAP, qa.ENTRY, "pyi_rth__tkinter"),
            (qa.BOOTSTRAP, qa.ENTRY, qa.ENTRY),
            (qa.ENTRY,),
        ):
            with self.subTest(scripts=scripts), self.assertRaisesRegex(ValueError, "unreviewed_startup_script"):
                archive = replace(ARCHIVE, outer_scripts=scripts)
                self.check_description(reference=replace(REFERENCE, archive=archive), archive=archive)

    def test_all_adapters_must_be_inside_the_embedded_pyz(self):
        for modules in (ARCHIVE.pyz_modules[1:], (*ARCHIVE.pyz_modules, qa.ENTRY),
                        (*ARCHIVE.pyz_modules, qa.ADAPTERS[0].upper())):
            with self.subTest(modules=modules), self.assertRaisesRegex(ValueError, "incorrect_pyz_modules"):
                self.check_description(archive=replace(ARCHIVE, pyz_modules=modules))

    def test_entire_pyz_and_exact_outer_order_must_match_reviewed_baseline(self):
        for changes in ({"pyz_modules": (*ARCHIVE.pyz_modules, "unreviewed")},
                        {"pyz_modules": qa.ADAPTERS},
                        {"outer_scripts": (qa.BOOTSTRAP, qa.ENTRY)}):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, "archive_listing_mismatch"):
                self.check_description(archive=replace(ARCHIVE, **changes))

    def test_inventory_order_and_pyz_order_are_not_semantic(self):
        self.assertEqual(self.check_description(
            files=tuple(reversed(FILES)),
            archive=replace(ARCHIVE, pyz_modules=tuple(reversed(ARCHIVE.pyz_modules))),
        ), qa.DESCRIPTION_ONLY)


if __name__ == "__main__":
    unittest.main()

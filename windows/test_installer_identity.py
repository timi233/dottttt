"""Byte-level acceptance of development installer staging; no EXE is launched."""
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from windows.installer_identity import EXE, RECEIPT, candidate


SHA = "ad" * 20
BINARY = b"synthetic installer" * 60000
DIGEST = sha256(BINARY).hexdigest()


class InstallerIdentityTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory(prefix="staged installer ")))
        self.output = self.root / "windows-output"
        self.output.mkdir()
        self.original = self.output / EXE
        self.original.write_bytes(BINARY)
        self.config = self.root / "windows" / "Dottttt.iss"
        self.config.parent.mkdir()
        self.config.write_text("[Setup]\nAppVersion=0.2.0-dev\n", encoding="ascii")
        self.folder = self.output / ("qa-" + SHA)

    def verify(self):
        return candidate(self.root, SHA, expected=DIGEST)

    def test_stage_recheck_and_exclude_siblings(self):
        (self.output / "unused.log").write_text("synthetic")
        doc = candidate(self.root, SHA)
        self.assertEqual(set(p.name for p in self.folder.iterdir()), {EXE, RECEIPT})
        self.assertEqual((self.folder / EXE).read_bytes(), BINARY)
        self.assertEqual(json.loads(doc), {"schema": 1, "configuration_version": "0.2.0-dev",
                         "commit": SHA, "file": EXE, "bytes": len(BINARY), "sha256": DIGEST})
        self.assertEqual(self.verify(), doc)
        with self.assertRaises(FileExistsError):
            candidate(self.root, SHA)
        self.assertEqual(self.verify(), doc)

    def test_mutated_bytes_manifest_version_or_extra_file_fail(self):
        candidate(self.root, SHA)
        for target in (self.original, self.folder / EXE, self.folder / RECEIPT, self.config):
            with self.subTest(target=target.name):
                original = target.read_bytes()
                target.write_bytes(original.replace(b"0.2.", b"0.3.") if target == self.config
                                   else b"!" + original[1:])
                with self.assertRaises(ValueError):
                    self.verify()
                target.write_bytes(original)
        (self.folder / "other.txt").write_text("must not be included")
        with self.assertRaises(ValueError):
            self.verify()

    def test_pinned_hash_independent_of_the_local_manifest(self):
        self.original.write_bytes(b"alternate synthetic installer")
        candidate(self.root, SHA)
        for invalid in (DIGEST, "", "xyz"):
            with self.assertRaises(ValueError):
                candidate(self.root, SHA, expected=invalid)

    def test_refuses_unusable_source_or_checkout_token_before_staging(self):
        for token in ("", "a" * 39, "../other", "a" * 40 + "\n"):
            with self.assertRaises(ValueError):
                candidate(self.root, token)
        self.original.write_bytes(b"")
        with self.assertRaises(ValueError):
            candidate(self.root, SHA)
        self.original.write_bytes(BINARY)
        self.config.write_text("AppVersion=1\nAppVersion=2\n", encoding="ascii")
        with self.assertRaises(ValueError):
            candidate(self.root, SHA)
        self.assertFalse(self.folder.exists())

    def test_mislabelled_existing_pair_is_refused(self):
        candidate(self.root, SHA)
        other = "b" * 40
        self.folder.rename(self.output / ("qa-" + other))
        with self.assertRaises(ValueError):
            candidate(self.root, other, expected=DIGEST)

    def test_incomplete_stage_is_not_reused_or_removed(self):
        self.folder.mkdir()
        copy = self.folder / EXE
        copy.write_bytes(BINARY)
        with self.assertRaises(ValueError):
            self.verify()
        with self.assertRaises(FileExistsError):
            candidate(self.root, SHA)
        self.assertEqual(copy.read_bytes(), BINARY)

"""Validated Linux staging with synthetic files; never execute input binaries."""
from contextlib import contextmanager
from hashlib import sha256
import os
from pathlib import Path
import stat
import struct
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from linux import stage_desktop as stage


def fixture_elf(*, machine=62, cls=2, memsz=128):
    ident = b"\x7fELF" + bytes((cls, 1, 1, 0)) + b"\0" * 8
    header = struct.pack("<16sHHIQQQIHHHHHH", ident, 2, machine, 1,
                         0x400060, 64, 0, 0, 64, 56, 1, 0, 0, 0)
    program = struct.pack("<IIQQQQQQ", 1, 5, 0, 0x400000, 0, 128, memsz, 4096)
    return header + program + b"fixture!"


@skipUnless(sys.platform == "linux", "Linux staging uses POSIX mode and link rules")
class LinuxStageDesktopTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.source = self.root / "bundle" / "Dottttt"
        self.internal = self.source / "_internal"
        self.internal.mkdir(parents=True)
        self.exe = self.source / "Dottttt"
        self.exe.write_bytes(fixture_elf())
        self.exe.chmod(0o700)
        self.data = self.internal / "runtime.tcl"
        self.data.write_bytes(b"synthetic payload\n")
        self.data.chmod(0o600)
        self.dest = self.root / "stage"

    def test_complete_stage_exact_inventory_assets_modes_and_internal_link_closure(self):
        alias = self.internal / "linked"
        nested = self.internal / "nested"
        nested.mkdir()
        (nested / "relative").symlink_to("../runtime.tcl")
        alias.symlink_to("nested")
        (self.internal / "alias-file").symlink_to("linked/relative")
        result = stage.stage_desktop(self.source, self.dest)
        self.assertEqual(result, stage.inspect_stage(self.dest))
        self.assertEqual([m.path for m in result], sorted(m.path for m in result))
        app = self.dest / "opt/dottttt"
        self.assertEqual(stat.S_IMODE(self.dest.stat().st_mode), 0o700)
        self.assertEqual((app / "Dottttt").read_bytes(), self.exe.read_bytes())
        self.assertEqual((app / "_internal/alias-file").read_bytes(), self.data.read_bytes())
        self.assertEqual(os.readlink(app / "_internal/nested/relative"), "../runtime.tcl")
        by_path = {m.path: m for m in result}
        self.assertEqual(by_path["opt/dottttt/_internal/runtime.tcl"].mode, 0o644)
        self.assertEqual(by_path["opt/dottttt/Dottttt"].mode, 0o755)
        self.assertEqual(by_path["opt/dottttt/Dottttt"].sha256, sha256(self.exe.read_bytes()).hexdigest())
        self.assertEqual(by_path["opt/dottttt/_internal/linked"].target, "nested")
        self.assertEqual(set(p.name for p in self.dest.iterdir()), {"opt", "usr"})
        for path, source_name in stage.ASSETS.items():
            expected = Path(stage.__file__).with_name(source_name).read_bytes()
            self.assertEqual((self.dest / path).read_bytes(), expected)
            self.assertEqual(by_path[path].sha256, sha256(expected).hexdigest())
        self.assertEqual(self.exe.stat().st_mode & 0o777, 0o700)
        self.assertEqual(self.data.stat().st_mode & 0o777, 0o600)

    def test_absolute_outside_dangling_and_cyclic_links_never_stage(self):
        outside = self.root / "outside.txt"
        outside.write_bytes(b"unrelated marker")
        link = self.internal / "test-link"
        peer = self.internal / "peer"
        for target in (str(outside), "../../../outside.txt", "absent", "runtime.tcl/child", "test-link", "peer"):
            with self.subTest(target=target):
                if target == "peer":
                    peer.symlink_to("../../../outside.txt")
                link.symlink_to(target)
                with self.assertRaises(stage.StageError):
                    stage.stage_desktop(self.source, self.dest)
                self.assertFalse(self.dest.exists())
                self.assertEqual(outside.read_bytes(), b"unrelated marker")
                link.unlink()
                if peer.is_symlink():
                    peer.unlink()
        left, right = self.internal / "left", self.internal / "right"
        left.mkdir()
        right.mkdir()
        (left / "other").symlink_to("../right")
        (right / "other").symlink_to("../left")
        with self.assertRaisesRegex(stage.StageError, "cyclic"):
            stage.stage_desktop(self.source, self.dest)
        self.assertFalse(self.dest.exists())

    def test_rejects_non_x86_64_nonelf_truncated_or_out_of_bounds_elf(self):
        for raw in (fixture_elf(machine=183), fixture_elf(cls=1), fixture_elf()[:63],
                    fixture_elf(memsz=1), b"not ELF"):
            with self.subTest(raw_size=len(raw)):
                self.exe.write_bytes(raw)
                with self.assertRaises(stage.StageError):
                    stage.stage_desktop(self.source, self.dest)
                self.assertFalse(self.dest.exists())
        self.exe.write_bytes(fixture_elf())
        bad_lib = self.internal / "invalid.so"
        for raw in (b"not a shared object", fixture_elf(machine=183)):
            bad_lib.write_bytes(raw)
            with self.assertRaises(stage.StageError):
                stage.stage_desktop(self.source, self.dest)
            self.assertFalse(self.dest.exists())

    def test_rejects_special_modes_hard_links_workspaces_and_oversize_before_creating_stage(self):
        fifo = self.internal / "unexpected"
        os.mkfifo(fifo, 0o600)
        with self.assertRaisesRegex(stage.StageError, "special"):
            stage.stage_desktop(self.source, self.dest)
        fifo.unlink()
        self.exe.chmod(0o4700)
        with self.assertRaisesRegex(stage.StageError, "mode"):
            stage.stage_desktop(self.source, self.dest)
        self.exe.chmod(0o700)
        hard = self.internal / "other-name"
        os.link(self.data, hard)
        with self.assertRaisesRegex(stage.StageError, "link count"):
            stage.stage_desktop(self.source, self.dest)
        hard.unlink()
        user_data = self.internal / "assistant.sqlite-wal"
        user_data.write_bytes(b"synthetic workspace")
        with self.assertRaisesRegex(stage.StageError, "workspace"):
            stage.stage_desktop(self.source, self.dest)
        user_data.unlink()
        for name, bound in (("MAX_FILE", 100), ("MAX_TOTAL", 50), ("MAX_MEMBERS", 1), ("MAX_DEPTH", 0)):
            with self.subTest(bound=name), patch.object(stage, name, bound):
                with self.assertRaises(stage.StageError):
                    stage.stage_desktop(self.source, self.dest)
                self.assertFalse(self.dest.exists())

    def test_output_requires_new_physical_safe_directory_and_never_mutates_existing(self):
        self.dest.mkdir(mode=0o700)
        existing = self.dest / "keep"
        existing.write_bytes(b"existing bytes")
        with self.assertRaisesRegex(stage.StageError, "new"):
            stage.stage_desktop(self.source, self.dest)
        self.assertEqual(list(self.dest.iterdir()), [existing])
        self.assertEqual(existing.read_bytes(), b"existing bytes")
        alt = self.root / "alias"
        alt.symlink_to(self.dest, target_is_directory=True)
        for wanted in (Path("relative/stage"), alt / "new", self.source / "new", Path("/usr/new-stage")):
            with self.subTest(wanted=wanted), self.assertRaises(stage.StageError):
                stage.stage_desktop(self.source, wanted)
        self.assertEqual(list(self.dest.iterdir()), [existing])

    def test_detects_source_drift_and_removes_only_its_own_fresh_stage(self):
        deployed = stage._output

        @contextmanager
        def mutate_before_copy(path, mode):
            if path.name == self.data.name:
                self.data.write_bytes(b"new contents after inspection")
            with deployed(path, mode) as opened:
                yield opened

        keep = self.root / "preserved"
        keep.write_bytes(b"marker")
        with patch.object(stage, "_output", side_effect=mutate_before_copy), \
                self.assertRaisesRegex(stage.StageError, "after validation"):
            stage.stage_desktop(self.source, self.dest)
        self.assertFalse(self.dest.exists())
        self.assertEqual(keep.read_bytes(), b"marker")
        self.assertEqual(self.data.read_bytes(), b"new contents after inspection")

    def test_read_only_inspector_rejects_extra_payload_and_modified_exact_asset(self):
        stage.stage_desktop(self.source, self.dest)
        asset = self.dest / "usr/share/applications/dottttt.desktop"
        initial = asset.read_bytes()
        asset.write_bytes(initial + b"# not the checked asset\n")
        with self.assertRaisesRegex(stage.StageError, "staged desktop entry"):
            stage.inspect_stage(self.dest)
        self.assertEqual(asset.read_bytes(), initial + b"# not the checked asset\n")
        asset.write_bytes(initial)
        extra = self.dest / "usr/share/extra"
        extra.mkdir()
        extra.chmod(0o755)  # Exercise the unexpected path, not an inherited umask.
        with self.assertRaisesRegex(stage.StageError, "staged desktop entry"):
            stage.inspect_stage(self.dest)
        self.assertTrue(extra.is_dir())

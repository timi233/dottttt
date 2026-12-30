"""Archive-level QA version controls only; fake ELF is never executed."""
from pathlib import Path
from tempfile import TemporaryDirectory
import subprocess
import sys
import unittest

from evidence.desktop import linux_package_upgrade_witness as witness
from linux import stage_desktop
from test_linux_stage_desktop import fixture_elf


@unittest.skipUnless(sys.platform == "linux" and Path("/usr/bin/dpkg-deb").exists(),
                     "local Debian archive tools required")
class UpgradeArchiveControls(unittest.TestCase):
    def test_qa_versions_ordered_distinct_payloads_and_only_explicit_slot_accepted(self):
        with TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            receipts = {}
            for slot in witness.VERSIONS:
                bundle = root / slot / "Dottttt"
                internal = bundle / "_internal"
                internal.mkdir(parents=True)
                exe = bundle / "Dottttt"
                exe.write_bytes(fixture_elf() + slot.encode())
                exe.chmod(0o700)
                for name in ("base_library.zip", "assistant_web.html", "web.html", "_tcl_data/init.tcl", "_tk_data/tk.tcl"):
                    path = internal / name
                    path.parent.mkdir(exist_ok=True)
                    path.write_bytes(b"synthetic-only")
                staged = root / slot / "staged"
                stage_desktop.stage_desktop(bundle, staged)
                deb = root / (slot + ".deb")
                witness.build(Path(stage_desktop.__file__).with_name("build_deb.py"), staged, deb, slot)
                # The production verifier must still refuse test-only packages.
                with TemporaryDirectory(dir=root) as isolated:
                    with self.assertRaises(RuntimeError):
                        witness.package.inspect(deb, Path(isolated))
                receipts[slot] = witness.inspect(deb, slot, scratch=root)
                with self.assertRaises(RuntimeError):
                    witness.inspect(deb, "B" if slot == "A" else "A", scratch=root)
                self.assertEqual(witness.package.VERSION, "0.1.0")
                self.assertEqual(receipts[slot]["version"], witness.VERSIONS[slot])
                self.assertNotEqual(receipts[slot]["package_sha256"], "")
            subprocess.run(["dpkg", "--compare-versions", receipts["A"]["version"], "lt", receipts["B"]["version"]],
                           check=True, timeout=5)
            self.assertNotEqual(receipts["A"]["executable_sha256"], receipts["B"]["executable_sha256"])
            self.assertNotEqual(receipts["A"]["payload_sha256"], receipts["B"]["payload_sha256"])


@unittest.skipUnless(sys.platform == "linux" and Path("/usr/bin/zstd").exists(),
                     "local Arch archive compressor required")
class ArchUpgradeArchiveControls(unittest.TestCase):
    def test_arch_qa_versions_and_distinct_payloads_only_explicit_slot_accepted(self):
        with TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            receipts = {}
            for slot in witness.VERSIONS:
                bundle = root / slot / "Dottttt"
                internal = bundle / "_internal"
                internal.mkdir(parents=True)
                exe = bundle / "Dottttt"
                exe.write_bytes(fixture_elf() + slot.encode())
                exe.chmod(0o700)
                for name in ("base_library.zip", "assistant_web.html", "web.html", "_tcl_data/init.tcl", "_tk_data/tk.tcl"):
                    path = internal / name
                    path.parent.mkdir(exist_ok=True)
                    path.write_bytes(b"synthetic-only")
                staged = root / slot / "staged"
                stage_desktop.stage_desktop(bundle, staged)
                artifact = root / (slot + ".pkg.tar.zst")
                witness.build(Path(stage_desktop.__file__).with_name("build_arch.py"), staged, artifact, slot)
                with TemporaryDirectory(dir=root) as isolated:
                    with self.assertRaises(RuntimeError):
                        witness.package.inspect(artifact, Path(isolated))
                receipts[slot] = witness.inspect(artifact, slot, scratch=root)
                with self.assertRaises(RuntimeError):
                    witness.inspect(artifact, "B" if slot == "A" else "A", scratch=root)
                self.assertEqual(witness.package.VERSION, "0.1.0")
                self.assertEqual(receipts[slot]["version"], witness.VERSIONS[slot] + "-1")
                self.assertEqual(receipts[slot]["architecture"], "x86_64")
            for name in ("package_sha256", "executable_sha256", "payload_sha256"):
                self.assertNotEqual(receipts["A"][name], receipts["B"][name])
            # Full version-order and native install/downgrade gates run on Arch.
            if Path("/usr/bin/vercmp").exists():
                result = subprocess.check_output(["/usr/bin/vercmp", receipts["A"]["version"], receipts["B"]["version"]],
                                                 text=True, timeout=5)
                self.assertEqual(result.strip(), "-1")

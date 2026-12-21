"""Synthetic, non-Windows tests; never open a socket or invoke the installer."""
import argparse
import hashlib
import ipaddress
import json
from pathlib import Path, PureWindowsPath
import struct
import tempfile
import unittest
from unittest.mock import patch

import windows_target_preflight as probe


def native_tcp_row(family, address, port):
    row = bytearray(24 if family == 2 else 56)
    addr_offset, port_offset = (4, 8) if family == 2 else (0, 20)
    packed = ipaddress.ip_address(address).packed
    row[addr_offset:addr_offset + len(packed)] = packed
    struct.pack_into("!H", row, port_offset, port)
    return row


class TcpFixtures(unittest.TestCase):
    def test_exact_v4_overlap(self):
        for address, port, expected in [
            ("127.0.0.1", 8765, True), ("0.0.0.0", 8765, True),
            ("127.0.0.1", 8675, False), ("127.0.0.2", 8765, False),
            ("192.0.2.1", 8765, False),
        ]:
            with self.subTest(address=address, port=port):
                row = native_tcp_row(2, address, port)
                # Remote port and owning PID never affect local collision.
                struct.pack_into("!H", row, 16, 8765)
                struct.pack_into("<I", row, 20, 8765)
                self.assertEqual(probe.table_has_collision(struct.pack("<I", 1) + row, 2, 8765), expected)

    def test_dual_stack_overlap(self):
        for address, expected in [
            ("::", True), ("::ffff:127.0.0.1", True),
            ("::ffff:0.0.0.0", True), ("::1", False), ("2001:db8::4", False),
        ]:
            with self.subTest(address=address):
                row = native_tcp_row(23, address, 8765)
                self.assertEqual(probe.table_has_collision(struct.pack("<I", 1) + row, 23, 8765), expected)

    def test_truncation_is_not_a_clear_port(self):
        with self.assertRaises(ValueError):
            probe.table_has_collision(struct.pack("<I", 2) + native_tcp_row(2, "0.0.0.0", 8765), 2, 8765)
        self.assertFalse(probe.table_has_collision(b"\0" * 4, 23, 8765))


class OfflineArtifactFixtures(unittest.TestCase):
    def test_reject_unscoped_windows_paths(self):
        for path in (r"\\nas\share\x", r"\\?\C:\x", r"C:\x:secret",
                     r"C:\test\..\x", r"\temp\x", r"C:\NUL.txt", r"C:\tmp\x."):
            with self.subTest(path=path), self.assertRaises(ValueError):
                probe.fixed_windows_path(path)

    def test_digest_expected_and_mismatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / probe.INSTALLER
            data = b"MZsynthetic-do-not-execute"
            path.write_bytes(data)
            wanted = hashlib.sha256(data).hexdigest()
            self.assertEqual(probe.installer_digest_status(path, wanted.upper()), ("match", len(data)))
            self.assertEqual(probe.installer_digest_status(path, "0" * 64), ("mismatch", len(data)))
            path.write_bytes(b"synthetic-not-PE")
            self.assertEqual(probe.installer_digest_status(path, "0" * 64), ("not_pe_image", 0))

    def test_indirect_ancestor_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            source = p / "real"
            source.mkdir()
            (source / "file").write_bytes(b"fixture")
            try:
                (p / "indirect").symlink_to(source, target_is_directory=True)
            except (NotImplementedError, OSError):
                self.skipTest("symbolic link unavailable to test account")
            with self.assertRaises(ValueError):
                probe.safe_paths(p / "indirect" / "file")

    def test_unsupported_platform_probes_nothing(self):
        args = argparse.Namespace(expect_retained_fixture=False)
        with patch.object(probe.os, "name", "posix"), patch.object(probe, "_api") as api:
            self.assertEqual(probe.run(args), ({"mode": "before_isolated_install", "platform": "unsupported_os"}, False))
            api.assert_not_called()


class FlowFixtures(unittest.TestCase):
    def synthetic_run(self, *, retained=False, occupied=False, insufficient=False,
                      digest_conflict=False, elevated=False, install_leftover=False,
                      existing_data=False, native_profile=r"C:\QA\Local", inherited_profile=r"C:\QA\Local"):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            local, programs, placeholder = p / "only-synthetic", p / "Synthetic Start Menu", p / probe.INSTALLER
            db = local / "Dottttt" / "data" / "assistant.sqlite"
            if retained or existing_data:
                db.parent.mkdir(parents=True)
                db.write_bytes(b"synthetic")
            if install_leftover:
                (local / "Programs" / "Dottttt").mkdir(parents=True)

            def get_temp_path(size, target):
                target.value = str(p)
                return len(target.value)

            with (
                patch.object(probe.os, "name", "nt"),
                patch.object(probe, "windows_client_x64", return_value="supported"),
                patch.object(probe, "current_process_context",
                             return_value="elevated" if elevated else "interactive_non_elevated"),
                patch.dict(probe.os.environ, {"LOCALAPPDATA": inherited_profile}),
                patch.object(probe, "known_folder_text", return_value=native_profile) as raw,
                patch.object(probe, "known_folder", return_value=programs) as menu,
                patch.object(probe, "fixed_windows_path",
                             side_effect=lambda value: placeholder if value == "synthetic-artifact" else
                             local if value != str(p) else p),
                patch.object(probe, "local_directory", return_value=True),
                patch.object(probe, "installer_digest_status",
                             return_value=("mismatch" if digest_conflict else "match", 500)) as artifact,
                patch.object(probe, "_api", return_value=get_temp_path),
                patch.object(probe.shutil, "disk_usage") as usage,
                patch.object(probe, "any_registration", return_value=False),
                patch.object(probe, "port_collision",
                             return_value="overlap_observed" if occupied else "no_overlap_observed") as tcp,
            ):
                usage.return_value.free = 0 if insufficient else probe.MIN_FREE
                args = argparse.Namespace(sha256="0"*64, installer="synthetic-artifact", port=8765,
                                          expect_retained_fixture=retained)
                result, ok = probe.run(args)
                if elevated:
                    artifact.assert_not_called()
                if native_profile != inherited_profile:
                    raw.assert_called_once_with(probe.LOCAL_APP_DATA_ID)
                    menu.assert_not_called()
                    tcp.assert_not_called()
                if digest_conflict:
                    tcp.assert_not_called()
            self.assertNotIn("only-synthetic", json.dumps(result))
            self.assertNotIn(str(p), json.dumps(result))
            return result, ok

    def test_clear_before_and_after(self):
        self.assertTrue(self.synthetic_run()[1])
        result, ok = self.synthetic_run(retained=True)
        self.assertTrue(ok)
        self.assertEqual(result["data"], "retained_database_present")

    def test_same_windows_path_is_not_same_inherited_profile_spelling(self):
        native = r"C:\QA\Local"
        for alias in (r"c:\qa\LOCAL", "C:/QA/Local", native + "\\", r"C:\QA\.\Local"):
            with self.subTest(alias=alias):
                self.assertEqual(PureWindowsPath(native), PureWindowsPath(alias))
                result, ok = self.synthetic_run(native_profile=native, inherited_profile=alias)
                self.assertFalse(ok)
                self.assertEqual(result["profile_directories"], "launcher_profile_override")
                self.assertNotIn("loopback_tcp_snapshot", result)
                self.assertNotIn("QA", json.dumps(result))
                self.assertNotIn("Local", json.dumps(result))

    def test_stop_on_conflicts(self):
        for reason in ("occupied", "insufficient", "digest_conflict", "elevated", "install_leftover", "existing_data"):
            with self.subTest(reason=reason):
                self.assertFalse(self.synthetic_run(**{reason: True})[1])


if __name__ == "__main__":
    unittest.main()

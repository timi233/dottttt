"""Disposable synthetic shortcut fixtures. No installed path or shortcut is touched."""
from contextlib import contextmanager
import ctypes as C
import os
from pathlib import Path
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from windows import read_default_shortcut as reader


class PortableShortcut(unittest.TestCase):
    def test_checks_only_fresh_profile_default_names_after_regular_file_admission(self):
        profile = SimpleNamespace(group=Path("profile/Programs/Dottttt"),
                                  installed=Path("profile/Local/Programs/Dottttt"))
        metadata = Mock(return_value=SimpleNamespace(st_mode=stat.S_IFREG, st_size=150))
        target = profile.installed / "Dottttt.exe"
        link = profile.group / "Dottttt.lnk"
        with patch.object(reader, "_matches_description", return_value=True) as verify:
            self.assertTrue(reader._verify_default(profile, metadata))
            verify.assert_called_once_with(link, target)
            self.assertEqual([call.args for call in metadata.call_args_list], [(link,), (target,)])
        for st_mode, st_size in ((stat.S_IFREG, 0), (stat.S_IFREG, 65537), (stat.S_IFDIR, 100)):
            metadata.return_value = SimpleNamespace(st_mode=st_mode, st_size=st_size)
            with self.subTest(st_mode=st_mode, st_size=st_size), \
                 patch.object(reader, "_matches_description") as verify:
                self.assertFalse(reader._verify_default(profile, metadata))
                verify.assert_not_called()

    def test_read_only_hresult_exact_target_and_empty_arguments_contract(self):
        @contextmanager
        def shell_link():
            try:
                yield "link interface", "persistence interface"
            finally:
                release()

        methods = {}
        release = Mock()
        path = "C:/local/Dottttt.exe"

        def get_path(obj, buffer, size, find_data, flags):
            self.assertEqual((obj, size, find_data, flags), ("link interface", 260, None, 4))
            buffer.value = raw_path
            return path_status

        def get_arguments(obj, buffer, size):
            self.assertEqual((obj, size), ("link interface", 65536))
            buffer.value = raw_args
            return 0

        load = Mock(return_value=0)
        methods.update({("persistence interface", 5): load,
                        ("link interface", 3): get_path, ("link interface", 10): get_arguments})
        with patch.object(reader, "_shell_link", new=shell_link), \
             patch.object(reader, "_method", side_effect=lambda pointer, slot, *_: methods[(pointer, slot)]) as bind:
            for raw_path, raw_args, path_status, expected in (
                (path, "", 0, True), (path, " ", 0, False), (path, "--web", 0, False),
                (path.lower(), "", 0, False), ("C:/local/Different.exe", "", 0, False),
                ("", "", 1, None),
            ):
                with self.subTest(raw_path=raw_path, raw_args=raw_args, path_status=path_status):
                    if expected is None:
                        with self.assertRaises(OSError):
                            reader._matches_description("C:/local/Dottttt.lnk", path)
                    else:
                        self.assertIs(reader._matches_description("C:/local/Dottttt.lnk", path), expected)
            self.assertEqual({(c.args[0], c.args[1]) for c in bind.call_args_list}, set(methods))
            load.assert_called_with("persistence interface", "C:/local/Dottttt.lnk", 0)
            self.assertEqual(release.call_count, 6)

    def test_com_cleanup_only_releases_interfaces_it_actually_acquired(self):
        order = []

        def create(_class, outer, context, _interface, output):
            self.assertEqual((outer, context), (None, 1))
            C.cast(output, reader._OUT)[0] = 10
            return 0

        def query(_obj, _iid, output):
            if not rejected:
                C.cast(output, reader._OUT)[0] = 20
            return 1 if rejected else 0

        init = Mock(return_value=1)  # Already initialized successfully; still balance it.
        ole = SimpleNamespace(CoInitializeEx=init, CoCreateInstance=Mock(side_effect=create),
                              CoUninitialize=Mock(side_effect=lambda: order.append("uninitialize")))

        def method(pointer, slot, *_):
            if slot == 0:
                return query
            self.assertEqual(slot, 2)
            return lambda obj: order.append(obj.value)

        for rejected, expected in ((False, [20, 10, "uninitialize"]), (True, [10, "uninitialize"])):
            order.clear()
            with self.subTest(rejected=rejected), patch.object(reader.C, "WinDLL", create=True, return_value=ole) as dll, \
                 patch.object(reader, "_method", side_effect=method):
                with self.assertRaises(OSError):
                    with reader._shell_link():
                        if not rejected:
                            raise OSError("synthetic reader failure")
                dll.assert_called_once_with("ole32.dll", winmode=0x800)
            self.assertEqual(order, expected)
        init.assert_called_with(None, 6)

    def test_real_isolated_cli_refuses_arbitrary_path_without_output(self):
        started = subprocess.run([sys.executable, "-I", "-S", "-B", str(Path(reader.__file__).resolve()),
                                  "not-a-supported-input"], capture_output=True, timeout=20)
        self.assertEqual((started.returncode, started.stdout, started.stderr), (2, b"", b""))


@unittest.skipUnless(os.name == "nt", "native Windows shell link implementation required")
class NativeShortcut(unittest.TestCase):
    def _write_fixture(self, shortcut, target, arguments=None):
        # Test only: documented setters and save, used solely in our new scratch.
        with reader._shell_link() as (link, storage):
            set_path = reader._method(link, 20, reader._HRESULT, C.c_wchar_p)
            self.assertEqual(set_path(link, str(target)), 0)
            if arguments is not None:
                set_args = reader._method(link, 11, reader._HRESULT, C.c_wchar_p)
                self.assertEqual(set_args(link, arguments), 0)
            save = reader._method(storage, 6, reader._HRESULT, C.c_wchar_p, C.c_int32)
            self.assertEqual(save(storage, str(shortcut), 1), 0)

    def test_native_link_with_fixed_local_target_and_no_arguments_reopens_unchanged(self):
        with TemporaryDirectory() as scratch:
            profile = SimpleNamespace(group=Path(scratch) / "menu",
                                      installed=Path(scratch) / "installed")
            profile.group.mkdir()
            profile.installed.mkdir()
            link = profile.group / "Dottttt.lnk"
            target = profile.installed / "Dottttt.exe"
            target.write_bytes(b"synthetic; not an executable")
            self._write_fixture(link, target)
            original = link.read_bytes(), link.stat().st_mtime_ns, target.read_bytes()
            self.assertTrue(reader._verify_default(profile, Path.lstat))
            self.assertEqual((link.read_bytes(), link.stat().st_mtime_ns, target.read_bytes()), original)

    def test_native_link_with_arguments_or_other_local_target_is_refused(self):
        with TemporaryDirectory() as scratch:
            folder = Path(scratch)
            target = folder / "Dottttt.exe"
            other = folder / "Other.exe"
            for item in (target, other):
                item.write_bytes(b"synthetic; not an executable")
            for stem, linked, args in (("with_args", target, "--web"), ("other", other, None)):
                with self.subTest(stem=stem):
                    link = folder / (stem + ".lnk")
                    self._write_fixture(link, linked, args)
                    original = link.read_bytes()
                    self.assertFalse(reader._matches_description(link, target))
                    self.assertEqual(link.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()

"""Proofs for bounded ACL parsing and an isolated real NTFS fixture on Windows."""
import os
import re
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest

from mobile_windows_private_acl import (
    _ACL, _DIRECTORY, _ENTRY_NAMES, _REPARSE, _TRUSTEES, _Native, _local_shape,
    _private_sddl, _sid, _verify_windows,
    verify_private_mobile_directory,
)


USER = "S-1-5-21-111-222-333-1001"
OTHER = "S-1-5-21-111-222-333-1002"
SAFE_DIR = f"O:{USER}D:P(A;OICI;FA;;;{USER})(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)"
SAFE_FILE = f"O:{USER}D:AI(A;ID;FA;;;{USER})(A;ID;FA;;;SY)"



def _diagnostic_acl_shape(sddl, user):
    """Summarize policy-relevant structure only; omit names, SIDs and raw ACL."""
    match = _ACL.fullmatch(sddl)
    if match is None:
        after_d = sddl.partition("D:")[2] if type(sddl) is str else ""
        control = re.match(r"[A-Z]{1,12}(?=\()", after_d)
        return {"grammar": False, "has_owner": "O:" in sddl, "has_dacl": "D:" in sddl,
                "has_group": "G:" in sddl, "has_sacl": "S:" in sddl,
                "controls": control[0] if control else "unrecognized"}
    shapes = []
    for ace in match[3][1:-1].split(")("):
        parts = ace.split(";")
        if len(parts) != 6:
            shapes.append({"fields": len(parts)})
            continue
        kind, flags, rights, obj, inherited, principal = parts
        trustee = _sid(principal)
        category = ("owner" if trustee == user else "trusted" if trustee in _TRUSTEES.values()
                    else "other")
        shapes.append({"allow": kind == "A", "flags": flags if re.fullmatch(r"[A-Z]{0,16}", flags)
                       else "unrecognized", "full": rights in ("FA", "0x1f01ff"),
                       "object": bool(obj or inherited), "trustee": category})
    return {"grammar": True, "owner_matches": _sid(match[1]) == user,
            "controls": match[2][:16], "entries": shapes}


def _native_diagnostic(path):
    trace = []

    def observed(phase, run, summarize):
        try:
            value = run()
        except (OSError, ValueError, TypeError, AttributeError) as error:
            trace.append((phase, {"error": type(error).__name__,
                                  "winerror": getattr(error, "winerror", None)}))
            raise
        trace.append((phase, summarize(value)))
        return value

    class Diagnose(_Native):
        def __init__(self):
            self.subject = None
            super().__init__()

        def fixed_ntfs(self, root):
            return observed("fixed_ntfs", lambda: super(Diagnose, self).fixed_ntfs(root), bool)

        def user_sid(self):
            self.subject = observed("token_user", super().user_sid, bool)
            return self.subject

        def open(self, path, *, read_acl=False):
            phase = ("open-known-sidecar" if path.rpartition("\\")[2] in _ENTRY_NAMES
                     else "open-target" if read_acl else "open-ancestor")
            return observed(phase, lambda: super(Diagnose, self).open(path, read_acl=read_acl), bool)

        def info(self, handle):
            return observed("handle-info", lambda: super(Diagnose, self).info(handle),
                            lambda value: {"dir": bool(value[0] & _DIRECTORY),
                                           "reparse": bool(value[0] & _REPARSE),
                                           "single_link": value[1] == 1})

        def sddl(self, handle):
            return observed("descriptor", lambda: super(Diagnose, self).sddl(handle),
                            lambda value: _diagnostic_acl_shape(value, self.subject))

    try:
        trace.append(("path_shape", len(_local_shape(path)[1])))
        result = _verify_windows(path, Diagnose())
        trace.append(("result", result))
    except (OSError, ValueError, TypeError, AttributeError) as error:
        trace.append(("raised", {"error": type(error).__name__,
                                 "winerror": getattr(error, "winerror", None)}))
    return trace


class _Absent(FileNotFoundError):
    winerror = 2


class _FakeWindows:
    def __init__(self):
        self.opened, self.closed = [], []
        self.fs_ok = True
        self.dir_acl = SAFE_DIR
        self.file_acl = SAFE_FILE
        self.child = True
        self.junction = None
        self.links = 1

    def fixed_ntfs(self, root):
        return self.fs_ok and root == "C:\\"

    def user_sid(self):
        return USER

    def open(self, path, *, read_acl=False):
        if "sessions.sqlite" in path:
            if not self.child or not path.endswith("sessions.sqlite"):
                raise _Absent()
        self.opened.append((path, read_acl))
        return path

    def close(self, handle):
        self.closed.append(handle)

    def info(self, handle):
        attrs = 0 if "sessions.sqlite" in handle else _DIRECTORY
        return attrs | (_REPARSE if handle == self.junction else 0), self.links

    def sddl(self, handle):
        return self.file_acl if "sessions.sqlite" in handle else self.dir_acl


class ACLPolicyTests(unittest.TestCase):
    def test_valid_acl_demands_exact_owner_and_known_full_inheritable_permits(self):
        self.assertTrue(_private_sddl(SAFE_DIR, USER, directory=True))
        self.assertTrue(_private_sddl(SAFE_DIR.replace("D:P", "D:PAI"), USER, directory=True))
        self.assertTrue(_private_sddl(SAFE_FILE.replace("FA", "0x1f01ff"), USER, directory=False))
        self.assertFalse(_private_sddl(SAFE_DIR, OTHER, directory=True))
        self.assertFalse(_private_sddl(SAFE_DIR.replace(f"(A;OICI;FA;;;{USER})", ""), USER, directory=True))
        self.assertFalse(_private_sddl(SAFE_DIR.replace("OICI", "CI"), USER, directory=True))

    def test_fails_closed_for_empty_inherited_widened_object_or_unexpected_rules(self):
        for bad in ("", f"O:{USER}D:", f"O:{USER}D:NO_ACCESS_CONTROL",
                    SAFE_DIR.replace("D:P", "D:AI"), SAFE_DIR.replace("OICI", "OICIID"),
                    SAFE_DIR.replace("A;", "D;"), SAFE_DIR.replace("A;", "OA;"),
                    SAFE_DIR.replace("A;", "XA;"), SAFE_DIR + "(A;OICI;FR;;;WD)",
                    SAFE_DIR + "(A;OICI;FA;;;BU)", SAFE_DIR + "(A;OICI;FA;;;AU)",
                    SAFE_DIR + f"(A;OICI;FR;;;{OTHER})", SAFE_DIR + "S:(AU;SA;FA;;;WD)",
                    SAFE_DIR.replace("FA", "FA;condition"), SAFE_DIR + "(A;OICI;FA;;;BA)"):
            with self.subTest(bad=bad):
                self.assertFalse(_private_sddl(bad, USER, directory=True))

    def test_bounded_local_path_rejects_unc_namespace_ads_and_ambiguous_segments(self):
        self.assertEqual(_local_shape("C:\\safe\\workspace"), ("C:\\", ["safe", "workspace"]))
        for path in (r"\\host\share\private", r"\\?\C:\file", "C:relative", "C:\\",
                     "C:\\a\\", r"C:\a\..\b", r"C:\a\.\b", "C:\\a.\\b",
                     "C:\\space \\b", r"C:\a\b:stream", r"C:\NUL.txt\b",
                     "C:\\bad\x00", "D:/not-canonical", r"C:\a\\b"):
            with self.subTest(path=path):
                with self.assertRaises(ValueError):
                    _local_shape(path)

    def test_only_reads_fixed_entries_and_releases_all_handles(self):
        win = _FakeWindows()
        self.assertTrue(_verify_windows(r"C:\safe\state", win))
        self.assertEqual(win.opened, [("C:\\", False), (r"C:\safe", False),
                                     (r"C:\safe\state", True),
                                     (r"C:\safe\state\sessions.sqlite", True)])
        self.assertEqual(win.closed, [p for p, _ in reversed(win.opened)])
        win.child = False
        self.assertTrue(_verify_windows(r"C:\safe\state", win))

    def test_reparse_remote_or_widened_fixed_file_is_never_accepted(self):
        for name, val in (("junction", r"C:\safe"), ("junction", r"C:\safe\state"),
                          ("links", 2), ("fs_ok", False),
                          ("file_acl", SAFE_FILE + "(A;;FR;;;WD)")):
            win = _FakeWindows()
            setattr(win, name, val)
            with self.subTest(name=name, value=val):
                self.assertFalse(_verify_windows(r"C:\safe\state", win))
                self.assertEqual(win.closed, [p for p, _ in reversed(win.opened)])

    def test_diagnostic_output_does_not_render_identity_or_raw_acl(self):
        for acl in (SAFE_DIR, SAFE_DIR + f"(A;OICI;FR;;;{OTHER})",
                    f"O:{USER}G:{OTHER}D:P(A;OICI;FA;;;{USER})"):
            out = repr(_diagnostic_acl_shape(acl, USER))
            self.assertNotIn(USER, out)
            self.assertNotIn(OTHER, out)
            self.assertNotIn(acl, out)

    @unittest.skipIf(os.name == "nt", "non-Windows fallback only")
    def test_non_windows_never_succeeds(self):
        self.assertFalse(verify_private_mobile_directory(r"C:\synthetic\state"))


@unittest.skipUnless(os.name == "nt", "actual Windows NTFS ACL fixture only")
class NativeWindowsACLTests(unittest.TestCase):
    def setUp(self):
        self.temp = Path(self.enterContext(TemporaryDirectory(prefix="dot-acl-fixture-")))
        self.native = _Native()
        self.user = self.native.user_sid()
        self.icacls = Path(os.environ["SystemRoot"]) / "System32" / "icacls.exe"

    def command(self, path, *args):
        # Only modify permissions of fixture-owned, freshly created paths.
        self.assertTrue(path.is_relative_to(self.temp) and path != self.temp)
        result = subprocess.run([str(self.icacls), str(path), *args], capture_output=True,
                                check=False, timeout=10)
        self.assertEqual(result.returncode, 0, "icacls did not complete on the disposable fixture")

    def private(self, name):
        directory = self.temp / name
        directory.mkdir()
        self.command(directory, "/setowner", "*" + self.user)
        self.command(directory, "/grant:r", "*" + self.user + ":(OI)(CI)F")
        self.command(directory, "/inheritance:r")
        if not verify_private_mobile_directory(directory):
            self.fail(f"redacted native ACL preflight: {_native_diagnostic(directory)}")
        return directory

    def test_real_private_folder_then_world_read_denies(self):
        directory = self.private("folder")
        self.command(directory, "/grant:r", "*S-1-1-0:(OI)(CI)R")
        self.assertFalse(verify_private_mobile_directory(directory))

    def test_existing_inherited_sqlite_entry_then_widened_entry_denies(self):
        directory = self.private("state")
        database = directory / "sessions.sqlite"
        database.write_bytes(b"synthetic fixture, not an actual database or secret")
        # Ownership normally defaults to the process user. Set it explicitly
        # on our file so elevated CI token defaults cannot mask the test.
        self.command(database, "/setowner", "*" + self.user)
        if not verify_private_mobile_directory(directory):
            self.fail(f"redacted native ACL preflight: {_native_diagnostic(directory)}")
        self.command(database, "/grant:r", "*S-1-1-0:R")
        self.assertFalse(verify_private_mobile_directory(directory))

    def test_real_file_does_not_masquerade_as_directory(self):
        file = self.temp / "not-a-directory"
        file.write_bytes(b"synthetic")
        self.assertFalse(verify_private_mobile_directory(file))


if __name__ == "__main__":
    unittest.main()

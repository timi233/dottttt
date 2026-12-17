"""Control contract only; Windows ACL and ABI require native acceptance."""
from contextlib import contextmanager
import ctypes
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path, PureWindowsPath
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import mobile_windows_ordinary_data_candidate as candidate
from mobile_windows_private_workspace import _parent_acl


SID = "S-1-5-21-123-456-789-1001"
PARENT = PureWindowsPath(r"C:\Isolated\Dottttt")
CHILD = str(PARENT / "data")
VOLUME_PARENT = r"\\?\Volume{12222222-8333-4444-a555-666666666666}\Isolated\Dottttt"
VOLUME_CHILD = VOLUME_PARENT + r"\data"
PRIVATE = f"O:{SID}D:P(A;OICI;FA;;;{SID})"


class _FakeNative:
    def __init__(self):
        self.calls = []
        self.create_error = None
        self.check_number = 0
        self.fail_recheck = None
        self.identities = {
            1: (4, b"v" * 16), 2: (4, b"d" * 16), 3: (4, b"d" * 16),
        }
        self.volumes = {1: VOLUME_PARENT, 2: VOLUME_CHILD, 3: VOLUME_CHILD}
        self.attributes = {2: 0x10, 3: 0x10}
        self.fail_close = None
        self.acls = {2: PRIVATE, 3: PRIVATE}

    def recheck(self):
        self.check_number += 1
        self.calls.append(("recheck", self.check_number))
        if self.fail_recheck == self.check_number:
            raise ValueError("stale parent")

    def create_ordinary_data(self, path, sid):
        self.calls.append(("create", path, sid))
        if self.create_error:
            raise self.create_error
        return 2

    def open_directory(self, path, *, read_acl):
        self.calls.append(("reopen", path, read_acl))
        return 3

    def identity(self, handle):
        return self.identities[handle]

    def volume_path(self, handle):
        return self.volumes[handle]

    def sddl(self, handle):
        return self.acls[handle]

    def info(self, handle):
        return self.attributes[handle], 1

    def final(self, handle):
        return "\\\\?\\" + CHILD

    def close(self, handle):
        self.calls.append(("close", handle))
        if self.fail_close == handle:
            raise OSError("close failed")
        return True


class OrdinaryDataTests(unittest.TestCase):
    def setUp(self):
        self.native = _FakeNative()

    def create(self, *, confirmed=True, vendor=PARENT, sid=SID, volume=4):
        return candidate._create_under_held_vendor(
            self.native, vendor, sid, volume, self.native.recheck, 1, confirmed=confirmed,
        )

    def operations(self):
        return [call for call in self.native.calls if call[0] != "recheck"]

    def test_only_literal_confirmation_allows_any_work(self):
        for choice in (None, False, 1, "true", object()):
            with self.subTest(choice=choice):
                self.assertEqual(self.create(confirmed=choice), "confirmation_required")
                self.assertEqual(self.native.calls, [])

    def test_single_fixed_child_then_reopen_and_close_under_guard(self):
        self.assertEqual(self.create(), "created_private_candidate")
        self.assertEqual(self.native.calls, [
            ("recheck", 1), ("recheck", 2), ("create", VOLUME_CHILD, SID),
            ("recheck", 3), ("recheck", 4), ("reopen", CHILD, True),
            ("recheck", 5), ("close", 3), ("close", 2),
        ])

    def test_unsafe_or_misnamed_parent_and_acls_never_enter_native(self):
        for vendor, sid in ((PureWindowsPath(r"C:\Isolated\Another"), SID),
                            (PureWindowsPath(r"\\remote\share\Dottttt"), SID),
                            (PARENT, "S-1-5-21;D:")):
            with self.subTest(vendor=vendor, sid=sid):
                self.assertEqual(self.create(vendor=vendor, sid=sid), "workspace_unavailable")
                self.assertEqual(self.native.calls, [])

    def test_stale_parent_before_creation(self):
        self.native.fail_recheck = 2
        self.assertEqual(self.create(), "workspace_unavailable")
        self.assertEqual(self.operations(), [])

    def test_volume_namespace_with_wrong_ancestry(self):
        self.native.volumes[1] = VOLUME_PARENT.replace(r"\Isolated", r"\Other")
        self.assertEqual(self.create(), "workspace_unavailable")
        self.assertEqual(self.operations(), [])

    def test_occupied_and_ambiguous_names_are_never_opened_or_deleted(self):
        for winerror, outcome in ((80, "data_exists"), (183, "data_exists"),
                                  (5, "workspace_unavailable"), (3, "workspace_unavailable")):
            with self.subTest(winerror=winerror):
                self.native.calls.clear()
                self.native.create_error = OSError("native create refused")
                self.native.create_error.winerror = winerror
                self.assertEqual(self.create(), outcome)
                self.assertEqual(self.operations(), [("create", VOLUME_CHILD, SID)])

    def test_creation_handle_must_match_before_any_reopen(self):
        for field, value in (("identities", (8, b"d" * 16)), ("attributes", 0x410),
                             ("volumes", VOLUME_CHILD + "x"), ("acls", f"O:{SID}D:(A;OICI;FA;;;{SID})")):
            with self.subTest(field=field):
                self.native = _FakeNative()
                getattr(self.native, field)[2] = value
                self.assertEqual(self.create(), "creation_incomplete")
                self.assertEqual(self.operations(), [("create", VOLUME_CHILD, SID), ("close", 2)])

    def test_successful_create_then_stale_parent_is_incomplete_without_cleanup(self):
        self.native.fail_recheck = 3
        self.assertEqual(self.create(), "creation_incomplete")
        self.assertEqual(self.operations(), [("create", VOLUME_CHILD, SID), ("close", 2)])

    def test_reopen_different_object_does_not_make_a_claim(self):
        self.native.identities[3] = (4, b"r" * 16)
        self.assertEqual(self.create(), "creation_incomplete")
        self.assertEqual(self.operations(), [("create", VOLUME_CHILD, SID), ("reopen", CHILD, True),
                                             ("close", 3), ("close", 2)])

    def test_close_failure_cannot_report_success(self):
        self.native.fail_close = 3
        self.assertEqual(self.create(), "creation_incomplete")
        self.assertEqual(self.operations()[-2:], [("close", 3), ("close", 2)])

    def test_unavailable_export_does_not_open_parent_or_try_legacy_api(self):
        with patch.object(candidate, "os", SimpleNamespace(name="nt")), \
             patch.object(candidate._NativeCreation, "__init__", return_value=None), \
             patch.object(ctypes, "WinDLL", create=True, return_value=SimpleNamespace()), \
             patch.object(candidate, "_held_vendor") as held:
            self.assertEqual(candidate._create_windows_ordinary_data_candidate(PARENT, confirmed=True),
                             "native_create_unsupported")
            held.assert_not_called()

    def test_native_abi_and_binding(self):
        def create(*args):
            pass

        with patch.object(candidate._NativeCreation, "__init__", return_value=None), \
             patch.object(ctypes, "WinDLL", create=True,
                          return_value=SimpleNamespace(CreateDirectory2W=create)) as dll:
            api = candidate._OrdinaryDataNative()
        self.assertIs(api._create_pinned, create)
        dll.assert_called_once_with("kernel32", use_last_error=True)
        self.assertIs(create.restype, candidate.W.HANDLE)
        self.assertEqual(create.argtypes, (candidate.W.LPCWSTR, candidate.W.DWORD, candidate.W.DWORD,
                                           candidate.W.DWORD, ctypes.POINTER(candidate._SecurityAttributes)))

    def test_public_helper_no_platform_or_vendor_touch_without_consent(self):
        with patch.object(candidate, "_OrdinaryDataNative") as ctor, \
             patch.object(candidate, "os", SimpleNamespace(name="posix")):
            self.assertEqual(candidate._create_windows_ordinary_data_candidate(PARENT, confirmed=1),
                             "confirmation_required")
            self.assertEqual(candidate._create_windows_ordinary_data_candidate(PARENT, confirmed=True),
                             "unsupported_platform")
            ctor.assert_not_called()

    def test_native_call_shares_no_delete_and_uses_protected_inheritable_sid(self):
        api = candidate._OrdinaryDataNative.__new__(candidate._OrdinaryDataNative)
        seen = []

        def decode(sddl, revision, descriptor, ignored):
            seen.append((sddl, revision))
            descriptor._obj.value = 1234
            return 1

        def create(path, access, share, flags, attributes):
            seen.append((path, access, share, flags, attributes._obj.lpSecurityDescriptor,
                         bool(attributes._obj.bInheritHandle)))
            return 42

        api._decode, api._create_pinned = decode, create
        api._free = lambda pointer: seen.append(("free", pointer.value))
        self.assertEqual(api.create_ordinary_data(VOLUME_CHILD, SID), 42)
        self.assertEqual(seen, [(PRIVATE, 1), (VOLUME_CHILD, 0x20081, 3, 1, 1234, False),
                                ("free", 1234)])

    def test_failure_sentinels_are_both_rejected(self):
        api = candidate._OrdinaryDataNative.__new__(candidate._OrdinaryDataNative)

        @contextmanager
        def attrs(sid, *, directory):
            yield candidate._SecurityAttributes()

        api.attributes = attrs
        for failure in (None, candidate._INVALID_HANDLE):
            with self.subTest(failure=failure), \
                 patch.object(ctypes, "get_last_error", create=True, return_value=183), \
                 patch.object(ctypes, "WinError", create=True, side_effect=OSError("collision")):
                api._create_pinned = lambda *_: failure
                with self.assertRaisesRegex(OSError, "collision"):
                    api.create_ordinary_data(VOLUME_CHILD, SID)


class OrdinaryDataGuardTests(unittest.TestCase):
    def test_parent_right_to_add_a_file_is_not_a_right_to_add_a_directory(self):
        for right in (0x2, 0x4):
            parts = SID, 0x404, [(0, right, SID)]
            self.assertEqual(_parent_acl(parts, SID), right == 0x2)
            self.assertEqual(_parent_acl(parts, SID, create_right=0x4), right == 0x4)
        foreign = "S-1-5-32-545"
        self.assertFalse(_parent_acl((SID, 0x404, [(0, 0x4, SID), (0, 0x4, foreign)]),
                                     SID, create_right=0x4))

    def test_parent_close_failure_cannot_masquerade_as_an_ordinary_collision(self):
        @contextmanager
        def held(api, parent, **options):
            self.assertEqual(options, dict(checked_close=True, include_parent_handle=True, create_right=0x4))
            yield SID, 4, None, 1
            raise OSError("synthetic close failure")

        for result, expected in (("data_exists", "guard_cleanup_unproved"),
                                 ("created_private_candidate", "creation_incomplete"),
                                 ("creation_incomplete", "creation_incomplete")):
            with self.subTest(result=result), \
                 patch.object(candidate, "os", SimpleNamespace(name="nt")), \
                 patch.object(candidate, "_OrdinaryDataNative"), \
                 patch.object(candidate, "_held_vendor", new=held), \
                 patch.object(candidate, "_create_under_held_vendor", return_value=result):
                self.assertEqual(candidate._create_windows_ordinary_data_candidate(PARENT, confirmed=True), expected)


@unittest.skipUnless(os.name == "nt" and os.environ.get("DOT_TEST_NATIVE_ORDINARY_DATA") == "1",
                     "explicit hosted synthetic Windows NTFS probe only")
class NativeOrdinaryDataFixture(unittest.TestCase):
    def setUp(self):
        # An owned temporary tree, never the runner's real or redirected data directory.
        root = Path(self.enterContext(TemporaryDirectory(prefix="dot-ordinary-data-fixture-"))).resolve(strict=True)
        self.assertTrue(root.name.startswith("dot-ordinary-data-fixture-"))
        self.api = candidate._OrdinaryDataNative()  # No unsupported-export skip in the native probe.
        self.sid = self.api.user_sid()
        profile = root / "fixture-profile"
        self.api.create_directory(str(profile), self.sid)
        self.vendor = profile / "Dottttt"
        self.vendor.mkdir()
        self.data = self.vendor / "data"

    def create(self, confirmed=True):
        return candidate._create_windows_ordinary_data_candidate(self.vendor, confirmed=confirmed)

    def facts(self, path, directory=True):
        handle = (self.api.open_directory(str(path), read_acl=True) if directory
                  else self.api.open_app(str(path)))
        try:
            candidate._reviewed_path(self.api, handle, str(path), directory=directory)
            return self.api.identity(handle), self.api.sddl(handle)
        finally:
            self.assertTrue(self.api.close(handle))

    def test_native_same_slot_collision_and_inheriting_private_file(self):
        self.assertEqual(self.create(False), "confirmation_required")
        self.assertEqual(list(self.vendor.iterdir()), [])
        self.assertEqual(self.create(), "created_private_candidate")
        self.assertEqual(list(self.vendor.iterdir()), [self.data])
        self.assertEqual(list(self.data.iterdir()), [])
        identity, sddl = self.facts(self.data)
        self.assertEqual(identity[0], self.facts(self.vendor)[0][0])
        self.assertTrue(candidate._private_sddl(sddl, self.sid, directory=True))
        child = self.data / "synthetic-sidecar.bin"
        with child.open("xb") as stream:
            stream.write(b"synthetic only")
        child_facts = self.facts(child, directory=False)
        self.assertTrue(candidate._private_sddl(child_facts[1], self.sid, directory=False))
        self.assertEqual(self.create(), "data_exists")
        self.assertEqual(self.facts(self.data), (identity, sddl))
        self.assertEqual(self.facts(child, directory=False), child_facts)
        self.assertEqual(child.read_bytes(), b"synthetic only")
        # Renaming the owned fixture after return checks no retained no-delete-share handle.
        renamed = self.vendor / "verified-after-close"
        self.data.rename(renamed)
        self.assertFalse(self.data.exists())
        self.assertEqual(self.facts(renamed)[0], identity)

    def test_native_only_one_concurrent_creator(self):
        with ThreadPoolExecutor(max_workers=2) as workers:
            results = list(workers.map(lambda _: self.create(), range(2)))
        self.assertCountEqual(results, ["created_private_candidate", "data_exists"])
        self.assertEqual(list(self.vendor.iterdir()), [self.data])
        self.assertEqual(list(self.data.iterdir()), [])

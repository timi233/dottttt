"""Byte-accurate synthetic IP Helper API; never calls a native NIC or sockets."""
from contextlib import contextmanager
import ctypes as c
from dataclasses import asdict
from ipaddress import IPv4Address
import struct
import unittest
from unittest.mock import patch
from uuid import UUID

import mobile_windows_private_preflight as windows
from mobile_private_phone_preflight import PrivatePhonePreflightError


ADDRESS = "192.168.24.6"
CIDR = ADDRESS + "/24"
GUID = "9dd9b06b-3bdb-45f1-8b73-6c570e217958"
FOREIGN_GUID = "f50ab069-ec81-4bbc-9d4d-7e564e88d00d"
NETWORK_GUID = "75ea9df1-d5ab-487b-84e9-8bb273852d5d"
DNS = "agent.home.arpa"
ORIGIN = f"https://{ADDRESS}:8443"
LUID = 0x123456789ABCDEF
INDEX = 41


def assigned(address=ADDRESS, *, family=2, luid=LUID, index=INDEX, prefix=24, prefix_origin=3,
             suffix_origin=3, valid_for=1800, preferred_for=1800, skip=0, dad=4, created=1_234_567_890):
    # Binary fixture offsets written without borrowing the ctypes fields.
    raw = bytearray(80)
    struct.pack_into("<H", raw, 0, family)
    raw[4:8] = IPv4Address(address).packed
    struct.pack_into("<QIIIIIBB", raw, 32, luid, index, prefix_origin, suffix_origin, valid_for,
                     preferred_for, prefix, skip)
    struct.pack_into("<iIq", raw, 64, dad, 0, created)
    return raw


def adapter(*, guid=GUID, network=NETWORK_GUID, index=INDEX, luid=LUID, if_type=6, medium=0,
            physical=14, flags=5, oper=1, admin=1, media=1, tunnel=0, access=2,
            direction=0, connection=1, address_length=6):
    raw = bytearray(1352)
    struct.pack_into("<QI", raw, 0, luid, index)
    raw[12:28] = UUID(guid).bytes_le
    raw[28:52] = "fake aliasxx".encode("utf-16le")
    struct.pack_into("<I", raw, 1056, address_length)
    raw[1060:1066] = b"\x00\x01\x02\x03\x04\x05"
    struct.pack_into("<IiiiiiiB", raw, 1124, 1500, if_type, tunnel, medium, physical,
                     access, direction, flags)
    struct.pack_into("<iii", raw, 1156, oper, admin, media)
    raw[1168:1184] = UUID(network).bytes_le
    struct.pack_into("<i", raw, 1184, connection)
    return raw


class NativeCall:
    def __init__(self, invoke):
        self.invoke = invoke
        self.calls = []

    def __call__(self, *args):
        self.calls.append(args)
        return self.invoke(*args)


class SyntheticSystemLibrary:
    def __init__(self, *, tables=None, links=None, count_override=None, status=0):
        self.tables = iter(tables) if tables is not None else None
        self.links = iter(links) if links is not None else None
        self.count_override = count_override
        self.status = status
        self.outstanding = {}
        self.freed = 0
        self.GetUnicastIpAddressTable = NativeCall(self._get_table)
        self.GetIfEntry2Ex = NativeCall(self._get_link)
        self.FreeMibTable = NativeCall(self._free)

    def _get_table(self, family, output):
        assert family == 2
        assert c.cast(output, c.POINTER(c.c_void_p)).contents.value is None
        if self.status:
            return self.status
        rows = next(self.tables) if self.tables is not None else [assigned(), assigned("192.168.24.91")]
        if rows is None:
            return 0  # malformed success with no table
        count = len(rows) if self.count_override is None else self.count_override
        raw = struct.pack("<I4s", count, b"pad!") + b"".join(rows)
        memory = c.create_string_buffer(raw)
        address = c.addressof(memory)
        self.outstanding[address] = memory
        c.cast(output, c.POINTER(c.c_void_p)).contents.value = address
        return 0

    def _get_link(self, level, output):
        assert level == 2  # MibIfEntryNormalWithoutStatistics
        luid, index = struct.unpack("<QI", c.string_at(output, 12))
        assert (luid, index) == (LUID, 0), (luid, index)
        row = next(self.links) if self.links is not None else adapter()
        if row is None:
            return 1168
        c.memmove(output, bytes(row), len(row))
        return 0

    def _free(self, pointer):
        memory = self.outstanding.pop(pointer.value)
        c.memset(pointer.value, 0, c.sizeof(memory))
        self.freed += 1


class WindowsPrivateInterfaceTests(unittest.TestCase):
    @contextmanager
    def system_api(self, library=None):
        lib = library if library is not None else SyntheticSystemLibrary()
        with patch.object(windows, "_system_ip_helper", return_value=lib), \
             patch("socket.socket", side_effect=AssertionError("no sockets allowed")), \
             patch("socket.getaddrinfo", side_effect=AssertionError("no DNS allowed")), \
             patch("pathlib.Path.open", side_effect=AssertionError("no path opens allowed")):
            yield lib
            self.assertEqual(lib.outstanding, {})

    def inspect(self, **changes):
        return windows.inspect_windows_private_interface(**(dict(enabled=True, adapter_guid=GUID,
                                                                interface_cidr=CIDR) | changes))

    def preflight(self, **changes):
        return windows.preflight_windows_private_phone_transport(**(dict(enabled=True, adapter_guid=GUID,
            interface_cidr=CIDR, client_cidr="192.168.24.8/29", origin=ORIGIN) | changes))

    def test_native_abi_and_approved_ethernet_minimal_evidence_no_ingress(self):
        self.assertTrue(windows._layout_supported())
        self.assertEqual((c.sizeof(windows._UnicastRow), windows._UnicastTable.first.offset,
                          c.sizeof(windows._InterfaceRow), windows._InterfaceRow.flags.offset), (80, 8, 1352, 1152))
        with self.system_api() as lib:
            result = self.preflight()
            self.assertEqual(asdict(result.interface), {"adapter_guid":GUID, "interface_cidr":CIDR,
                             "observed_interface_index":INDEX, "link_kind":"ethernet"})
            self.assertEqual((result.client_cidr, result.origin, result.tls_hostname, result.port),
                             ("192.168.24.8/29", ORIGIN, ADDRESS, 8443))
            self.assertFalse(result.tls_identity_verified)
            self.assertFalse(result.inbound_interface_pin_verified)
            self.assertFalse(result.private_listener_allowed)
            self.assertEqual(lib.freed, 2)
            self.assertEqual(len(lib.GetIfEntry2Ex.calls), 2)
            self.assertEqual(lib.GetUnicastIpAddressTable.argtypes, (c.c_uint16, c.POINTER(c.c_void_p)))
            self.assertEqual(lib.GetIfEntry2Ex.argtypes, (c.c_int32, c.POINTER(windows._InterfaceRow)))
            self.assertEqual(lib.FreeMibTable.argtypes, (c.c_void_p,))
            self.assertNotIn(GUID, repr(result))

    def test_native_wifi_and_owner_pinned_dns_are_proposal_only(self):
        wifi = adapter(if_type=71, medium=16, physical=9, flags=1)
        with self.system_api(SyntheticSystemLibrary(links=[wifi, wifi])) as lib:
            result = self.preflight(origin=f"https://{DNS}", trusted_name_binding=(DNS, (ADDRESS,)))
            self.assertEqual((result.interface.link_kind, result.tls_hostname, result.port), ("wifi", DNS, 443))
            self.assertEqual(lib.freed, 2)
            self.assertFalse(result.inbound_interface_pin_verified)
            self.assertFalse(result.private_listener_allowed)

    def test_disabled_or_unsupported_do_not_load_windows_library(self):
        with patch.object(windows, "_system_ip_helper", side_effect=AssertionError("must stay off")):
            self.assertIsNone(self.inspect(enabled=False, adapter_guid=object()))
            self.assertIsNone(self.inspect(enabled=1))
            self.assertIsNone(self.preflight(enabled=False, origin=object()))
        with patch("mobile_windows_private_preflight.sys.platform", "linux"):
            with self.assertRaisesRegex(PrivatePhonePreflightError, "supported_win64_ip_helper_required"):
                self.inspect()
        with patch("mobile_windows_private_preflight.sys.platform", "win32"), \
             patch("mobile_windows_private_preflight._layout_supported", return_value=False):
            with self.assertRaisesRegex(PrivatePhonePreflightError, "supported_win64_ip_helper_required"):
                self.inspect()

    def test_invalid_caller_selection_and_authority_are_rejected_before_native_inventory(self):
        with patch.object(windows, "_system_ip_helper", side_effect=AssertionError("invalid proposal must be offline")):
            for raw in ("0.0.0.0/24", "8.8.8.8/24", "100.64.0.1/24", "127.0.0.1/24", "169.254.2.5/24",
                        "192.168.024.6/24", "192.168.24.0/24", "192.168.24.255/24", "192.168.24.6/31",
                        "192.168.24.6/32", "192.168.24.6/8", "::ffff:192.168.24.6/24"):
                with self.subTest(raw=raw), self.assertRaises(PrivatePhonePreflightError):
                    self.inspect(interface_cidr=raw)
            for guid in ("Ethernet", "{" + GUID + "}", GUID.upper(), "00000000-0000-0000-0000-000000000000"):
                with self.subTest(guid=guid), self.assertRaises(PrivatePhonePreflightError):
                    self.inspect(adapter_guid=guid)
            for proposal in ({"origin":"https://0.0.0.0"}, {"origin":"https://192.168.24.7:8443"},
                             {"origin":"http://" + ADDRESS}, {"origin":f"https://{DNS}"},
                             {"origin":f"https://{DNS}", "trusted_name_binding":(DNS, ("192.168.24.7",))},
                             {"client_cidr":"192.168.0.0/16"}, {"client_cidr":"192.168.25.0/29"},
                             {"client_cidr":"192.168.24.6/32"}, {"client_cidr":"192.168.24.11/29"}):
                with self.subTest(proposal=proposal), self.assertRaises(PrivatePhonePreflightError):
                    self.preflight(**proposal)

    def test_duplicate_prefix_dad_expiry_and_cluster_alias_fail_closed(self):
        for rows, reason in (
                ([], "assignment_missing_or_ambiguous"),
                ([assigned(), assigned(luid=8, index=72, skip=1)], "assignment_missing_or_ambiguous"),
                ([assigned(prefix=23)], "assignment_not_ready"), ([assigned(dad=2)], "assignment_not_ready"),
                ([assigned(dad=1)], "assignment_not_ready"), ([assigned(skip=1)], "assignment_not_ready"),
                ([assigned(preferred_for=0)], "assignment_not_ready"), ([assigned(created=0)], "assignment_not_ready"),
                ([assigned(prefix_origin=0)], "assignment_not_ready"), ([assigned(luid=0)], "assignment_not_ready"),
                ([assigned(index=0)], "assignment_not_ready"), ([assigned(family=23)], "family_unexpected")):
            with self.subTest(reason=reason), self.system_api(SyntheticSystemLibrary(tables=[rows])) as lib:
                with self.assertRaisesRegex(PrivatePhonePreflightError, reason):
                    self.inspect()
                self.assertEqual(lib.freed, 1)
                self.assertEqual(lib.GetIfEntry2Ex.calls, [])

    def test_mapped_virtual_tunnel_down_or_conflicting_identity_fail_closed(self):
        rejected = ({"flags":4}, {"flags":7}, {"flags":133}, {"flags":13}, {"flags":21}, {"flags":37},
                    {"flags":69}, {"if_type":131, "tunnel":1}, {"if_type":24}, {"oper":2}, {"admin":2},
                    {"media":0}, {"medium":17}, {"physical":0}, {"physical":19}, {"access":1},
                    {"address_length":0}, {"direction":1}, {"connection":2})
        for case in rejected:
            with self.subTest(case=case), self.system_api(SyntheticSystemLibrary(links=[adapter(**case)])):
                with self.assertRaisesRegex(PrivatePhonePreflightError, "windows_physical_lan_adapter_not_verified"):
                    self.inspect()
        for case in ({"guid":FOREIGN_GUID}, {"luid":LUID + 1}, {"index":INDEX + 1}):
            with self.subTest(case=case), self.system_api(SyntheticSystemLibrary(links=[adapter(**case)])):
                with self.assertRaisesRegex(PrivatePhonePreflightError, "windows_assigned_adapter_identity_mismatch"):
                    self.inspect()

    def test_resampling_invalidates_adapter_and_address_churn(self):
        with self.system_api(SyntheticSystemLibrary(tables=[[assigned()], [assigned(created=4)]])) as lib:
            with self.assertRaisesRegex(PrivatePhonePreflightError, "changed_during_check"):
                self.inspect()
            self.assertEqual(lib.freed, 2)
        with self.system_api(SyntheticSystemLibrary(links=[adapter(), adapter(network=FOREIGN_GUID)])):
            with self.assertRaisesRegex(PrivatePhonePreflightError, "changed_during_check"):
                self.inspect()

    def test_unavailable_or_unbounded_native_tables_and_missing_link_fail_closed(self):
        for lib, reason, released in ((SyntheticSystemLibrary(status=5), "inventory_unavailable", 0),
                                      (SyntheticSystemLibrary(tables=[None]), "inventory_unavailable", 0),
                                      (SyntheticSystemLibrary(count_override=4097), "inventory_unbounded", 1),
                                      (SyntheticSystemLibrary(links=[None]), "adapter_state_unavailable", 1)):
            with self.subTest(reason=reason), self.system_api(lib):
                with self.assertRaisesRegex(PrivatePhonePreflightError, reason):
                    self.inspect()
                self.assertEqual(lib.freed, released)
        with patch.object(windows, "_system_ip_helper", side_effect=OSError("synthetic DLL failure")):
            with self.assertRaisesRegex(PrivatePhonePreflightError, "^windows_ip_helper_unavailable$"):
                self.inspect()


if __name__ == "__main__":
    unittest.main()

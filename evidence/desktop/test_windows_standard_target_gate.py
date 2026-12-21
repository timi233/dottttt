"""Synthetic admission predicates only; no native VM, account, profile or installer."""
from contextlib import contextmanager
import struct
from io import StringIO
import unittest
from unittest.mock import patch

from evidence.desktop import windows_standard_target_gate as gate


BASE = 0x10000


def sid(authority, *rids):
    return bytes([1, len(rids)]) + authority.to_bytes(6, "big") + struct.pack("<" + "I" * len(rids), *rids)


def groups(rows):
    header = struct.pack("<I4x", len(rows))
    payload = bytearray()
    for item, flags in rows:
        header += struct.pack("<QI4x", BASE + 8 + 16 * len(rows) + len(payload), flags)
        payload.extend(item)
    return header + payload, BASE


class Fixture:
    def __init__(self):
        self.target = (1, (10, 0, 26100), 8)
        self.arch = (0, 0x8664)
        self.session_id = 7
        self.plain = [True, True]
        self.words = {8: 1, 12: 7, 18: 1, 20: 0, 21: 0, 26: 0, 29: 0}
        self.il = sid(16, 8192)
        self.members = [(sid(5, 113), 7), (sid(5, 4), 7), (sid(5, 32, 545), 7)]
        self.calls = []
        self.bad = {}

    def platform(self):
        return self.target

    def machines(self):
        self.calls.append("arch")
        return self.arch

    def session(self):
        self.calls.append("session")
        return self.session_id

    def no_thread_token(self):
        self.calls.append("thread")
        return self.plain.pop(0)

    @contextmanager
    def process_token_reader(self):
        self.calls.append("open")
        try:
            def read(kind):
                self.calls.append(kind)
                if kind in self.bad:
                    return self.bad[kind]
                if kind == 25:
                    return struct.pack("<QI4x", BASE + 16, 0x60) + self.il, BASE
                if kind == 2:
                    return groups(self.members)
                return struct.pack("<I", self.words[kind]), BASE
            yield read
        finally:
            self.calls.append("closed")


class StandardTarget(unittest.TestCase):
    def test_candidate_matches_fixed_current_process_only(self):
        f = Fixture()
        self.assertEqual(gate._screen(f), "candidate_process_context_only")
        self.assertEqual(f.calls, ["arch", "session", "thread", "open", 8, 12, 18, 20, 21, 26, 29, 25, 2, "closed", "thread"])

    def test_server_old_unknown_guest_or_wrong_process_rejected_before_token(self):
        for product, version, width, arch in [
                (3, (10, 0, 26100), 8, (0, 0x8664)), (1, (10, 0, 19045), 8, (0, 0x8664)),
                (1, (10, 0, 65000), 8, (0, 0x8664)), (1, (11, 0, 26100), 8, (0, 0x8664)),
                (1, (10, 0, 26100), 4, (0, 0x8664)), (1, (10, 0, 26100), 8, (0x14c, 0x8664)),
                (1, (10, 0, 26100), 8, (0x8664, 0xaa64))]:
            with self.subTest(product=product, version=version, width=width, arch=arch):
                f = Fixture()
                f.target, f.arch = (product, version, width), arch
                self.assertEqual(gate._screen(f), gate.TARGET)
                self.assertNotIn("session", f.calls)

    def test_no_session_or_impersonation_not_accepted(self):
        for session, plain in ((0, [True]), (0xffffffff, [True]), (7, [False]), (7, [True, False])):
            f = Fixture()
            f.session_id, f.plain = session, plain
            self.assertEqual(gate._screen(f), gate.TOKEN)
            self.assertEqual(f.calls.count("open"), f.calls.count("closed"))

    def test_filtered_full_restricted_app_or_mismatched_session_denied(self):
        for kind, value in ((8, 2), (12, 8), (18, 3), (18, 2), (20, 1), (21, 1), (26, 1), (29, 1)):
            with self.subTest(kind=kind, value=value):
                f = Fixture()
                f.words[kind] = value
                self.assertEqual(gate._screen(f), gate.TOKEN)
                self.assertNotIn(2, f.calls)
                self.assertIn("closed", f.calls)

    def test_admin_or_local_admin_any_attributes_never_match(self):
        for item in (sid(5, 32, 544), sid(5, 114)):
            for flags in (0, 4, 0x10):
                f = Fixture()
                f.members.append((item, flags))
                self.assertEqual(gate._screen(f), gate.TOKEN)

    def test_local_and_interactive_require_enabled_and_not_deny_only(self):
        for i in (0, 1):
            for flags in (None, 0, 0x10, 0x14):
                f = Fixture()
                item, _ = f.members.pop(i)
                if flags is not None:
                    f.members.append((item, flags))
                self.assertEqual(gate._screen(f), gate.TOKEN)

    def test_medium_integrity_authority_and_rid_exact(self):
        for value in (sid(5, 8192), sid(16, 12288), sid(16, 8448), sid(16, 1, 8192)):
            f = Fixture()
            f.il = value
            self.assertEqual(gate._screen(f), gate.TOKEN)

    def test_uncertain_or_malformed_returns_only_unavailable_and_closes(self):
        for kind, value in ((20, (b"", BASE)), (25, (bytes(26), BASE)),
                            (2, (struct.pack("<I4x", 999), BASE)), (2, (bytes(8), BASE)),
                            (2, (struct.pack("<I4xQI4x", 1, BASE + 8, 7), BASE)),
                            (2, groups([(sid(5, 113), 7), (sid(5, 113), 7)]))):
            f = Fixture()
            f.bad[kind] = value
            with patch.object(gate.os, "name", "nt"), patch.object(gate, "_Windows", return_value=f):
                self.assertEqual(gate.observe(), "observation_unavailable")
                self.assertIn("closed", f.calls)

    def test_query_fault_is_not_absence_or_leaked_diagnostic(self):
        f = Fixture()
        with patch.object(gate.os, "name", "nt"), patch.object(gate, "_Windows", return_value=f), \
                patch.object(f, "no_thread_token", side_effect=OSError("fixture-private")):
            self.assertEqual(gate.observe(), gate.UNKNOWN)
            self.assertNotIn("open", f.calls)

    def test_failed_close_never_returns_a_match(self):
        f = Fixture()
        original = f.process_token_reader

        @contextmanager
        def close_fault():
            with original() as reader:
                yield reader
            raise OSError("private-close-error")

        with patch.object(gate.os, "name", "nt"), patch.object(gate, "_Windows", return_value=f), \
                patch.object(f, "process_token_reader", side_effect=close_fault):
            self.assertEqual(gate.observe(), gate.UNKNOWN)
            self.assertIn("closed", f.calls)

    def test_cli_rejects_unexpected_input_without_reading_it(self):
        with patch.object(gate, "observe") as probe, patch("sys.stdout", new_callable=StringIO) as out:
            self.assertEqual(gate.main(["fixture-private"]), 2)
            self.assertEqual(out.getvalue(), "observation_unavailable\n")
            probe.assert_not_called()

    def test_non_windows_no_native_or_artifact_probe(self):
        with patch.object(gate.os, "name", "posix"), patch.object(gate, "_Windows") as native:
            self.assertEqual(gate.observe(), gate.TARGET)
            native.assert_not_called()


if __name__ == "__main__":
    unittest.main()

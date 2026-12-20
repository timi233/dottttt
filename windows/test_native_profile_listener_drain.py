"""Only disposable loopback fixtures and byte-array evidence; no product launch."""
from contextlib import contextmanager
import ctypes
from ctypes import wintypes
import ipaddress
import os
import socket
import struct
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from evidence.desktop import windows_target_preflight as preflight
from windows import native_profile_listener_drain as drain


_PORT = 8765
_PID = 4312


def _row(state, pid, *, family=2, addr="127.0.0.1", port=_PORT,
         remote="127.0.0.1", remote_port=52100):
    row = bytearray(24 if family == 2 else 56)
    local = ipaddress.ip_address(addr).packed
    peer = ipaddress.ip_address(remote).packed
    assert len(local) == len(peer) == (4 if family == 2 else 16)
    offsets = (4, 8, 12, 16, 0, 20) if family == 2 else (0, 20, 24, 44, 48, 52)
    addr_at, port_at, peer_at, remote_port_at, state_at, pid_at = offsets
    row[addr_at:addr_at + len(local)] = local
    row[peer_at:peer_at + len(peer)] = peer
    struct.pack_into("!H", row, port_at, port)
    struct.pack_into("!H", row, remote_port_at, remote_port)
    struct.pack_into("<I", row, state_at, state)
    struct.pack_into("<I", row, pid_at, pid)
    return row


def _table(*rows):
    return struct.pack("<I", len(rows)) + b"".join(rows)


class PortableDrain(unittest.TestCase):
    def test_only_reviewed_ipv4_local_time_wait_can_reach_bind_after_exit(self):
        for pid in (0, _PID):
            with self.subTest(pid=pid):
                raw = _table(_row(11, pid))
                self.assertTrue(preflight.table_has_collision(raw, 2, _PORT))
                self.assertIs(drain._classify(raw, 2, _PORT, _PID), drain._Rows.TIME_WAIT)
        cases = ((2, _PID, drain.Result.LISTENER), (2, 0, drain.Result.LISTENER),
                 (5, _PID, drain.Result.OWNED_ACTIVE), (8, 0, drain.Result.OTHER_ACTIVE),
                 (10, _PID, drain.Result.OWNED_ACTIVE), (11, _PID+1, drain.Result.FOREIGN_TIME_WAIT),
                 (1, _PID, drain.Result.UNREVIEWED_ROW), (12, _PID, drain.Result.UNREVIEWED_ROW),
                 (13, _PID, drain.Result.UNREVIEWED_ROW), (99, 0, drain.Result.UNREVIEWED_ROW))
        for state, pid, result in cases:
            with self.subTest(state=state, pid=pid):
                self.assertIs(drain._classify(_table(_row(state, pid)), 2, _PORT, _PID), result)

    def test_listener_unsafe_time_wait_and_address_overlap_rules(self):
        v6 = dict(family=23, remote="::ffff:127.0.0.1")
        for family, row, expected in (
            (23, _row(2, 8, addr="::", **v6), drain.Result.LISTENER),
            (23, _row(2, 8, addr="::ffff:0.0.0.0", **v6), drain.Result.LISTENER),
            (23, _row(11, 0, addr="::ffff:127.0.0.1", **v6), drain.Result.UNREVIEWED_ROW),
            (23, _row(9, _PID, addr="::1", **v6), drain._Rows.CLEAR),
            (2, _row(2, _PID, addr="0.0.0.0"), drain.Result.LISTENER),
            (2, _row(11, 0, addr="0.0.0.0"), drain.Result.UNREVIEWED_ROW),
            (2, _row(11, 0, remote="192.0.2.4"), drain.Result.UNREVIEWED_ROW),
            (2, _row(11, _PID, remote_port=0), drain.Result.UNREVIEWED_ROW),
            (2, _row(11, _PID, remote_port=_PORT), drain.Result.UNREVIEWED_ROW),
            (2, _row(0, 0, port=_PORT - 1), drain._Rows.CLEAR),
        ):
            with self.subTest(family=family, row=row):
                self.assertIs(drain._classify(_table(row), family, _PORT, _PID), expected)

    def test_alive_abnormal_or_unknown_process_never_checks_tcp_or_tries_bind(self):
        for pid, returned in ((_PID, None), (_PID, 1), (0, 0)):
            with self.subTest(returned=returned), patch.object(drain, "_tables") as tables, \
                 patch.object(drain, "_exclusive_bind") as bind:
                self.assertIs(drain.after_exit(SimpleNamespace(pid=pid, poll=lambda: returned), _PORT),
                              drain.Result.NOT_EXITED)
                tables.assert_not_called()
                bind.assert_not_called()

    def test_missing_truncated_duplicate_or_conflicting_snapshot_never_tries_bind(self):
        empty = _table()
        cases = (
            ([(2, empty)], drain.Result.TABLE_UNAVAILABLE),
            ([(2, empty), (23, empty), (2, empty)], drain.Result.TABLE_UNAVAILABLE),
            ([(2, empty), (23, _table(_row(2, 4, family=23, addr="::", remote="::"))[:-1])],
             drain.Result.TABLE_UNAVAILABLE),
            ([(2, _table(_row(11, 0))), (23, _table(_row(2, 8, family=23, addr="::", remote="::")))],
             drain.Result.LISTENER),
            ([(2, _table(_row(11, 0), _row(5, _PID))), (23, empty)], drain.Result.OWNED_ACTIVE),
        )
        for tables, expected in cases:
            with self.subTest(expected=expected), patch.object(drain, "_tables", return_value=iter(tables)), \
                 patch.object(drain, "_exclusive_bind") as bind:
                actual = drain.after_exit(SimpleNamespace(pid=_PID, poll=lambda: 0), _PORT)
                self.assertIs(actual, expected)
                bind.assert_not_called()

    def test_clear_snapshot_and_terminal_rows_both_require_one_exclusive_bind(self):
        proc = SimpleNamespace(pid=_PID, poll=lambda: 0)
        for rows, allowed in (((), drain.Result.CLEAR), ((_row(11, 0),), drain.Result.TIME_WAIT)):
            for bound, expected in ((None, allowed), (drain.Result.BIND_REFUSED, drain.Result.BIND_REFUSED),
                                    (drain.Result.BIND_UNAVAILABLE, drain.Result.BIND_UNAVAILABLE)):
                with self.subTest(bound=bound, allowed=allowed), \
                     patch.object(drain, "_tables", return_value=iter(((2, _table(*rows)), (23, _table())))), \
                     patch.object(drain, "_exclusive_bind", return_value=bound) as bind:
                    self.assertIs(drain.after_exit(proc, _PORT), expected)
                    bind.assert_called_once_with(_PORT)

    def test_native_query_scope_and_reported_size_contract(self):
        calls = []

        def kernel(out, size, sort, family, table_class, reserved):
            needed = ctypes.cast(size, ctypes.POINTER(wintypes.DWORD))
            calls.append((out is None, family, sort, table_class, reserved))
            if out is None:
                needed[0] = 32
                return 122  # ERROR_INSUFFICIENT_BUFFER
            self.assertEqual(needed[0], 32)
            ctypes.memmove(out, _table(), 4)
            needed[0] = 4
            return 0

        with patch.object(drain.preflight, "_api", return_value=kernel) as api:
            self.assertEqual(list(drain._tables()), [(2, _table()), (23, _table())])
        self.assertEqual(api.call_args.args[:2], ("iphlpapi", "GetExtendedTcpTable"))
        self.assertEqual(calls, [(True, 2, False, 5, 0), (False, 2, False, 5, 0),
                                 (True, 23, False, 5, 0), (False, 23, False, 5, 0)])

    def test_bind_only_on_numeric_loopback_never_listens_or_connects(self):
        sock = Mock()

        @contextmanager
        def new(*args):
            self.assertEqual(args, (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP))
            yield sock

        with patch.object(drain.socket, "SO_EXCLUSIVEADDRUSE", 8001, create=True), \
             patch.object(drain.socket, "socket", side_effect=new):
            self.assertIsNone(drain._exclusive_bind(_PORT))
        sock.setsockopt.assert_called_once_with(socket.SOL_SOCKET, 8001, 1)
        sock.bind.assert_called_once_with(("127.0.0.1", _PORT))
        sock.listen.assert_not_called()
        sock.connect.assert_not_called()


@unittest.skipUnless(os.name == "nt", "needs native Windows TCP table and Winsock exclusive bind")
class NativeDrain(unittest.TestCase):
    def test_native_snapshot_and_exclusive_rebind_with_owned_exit(self):
        # Disposable numeric-loopback endpoint only. No default product port.
        with subprocess.Popen([sys.executable, "-I", "-S", "-B", "-c", "pass"],
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL) as finished:
            try:
                self.assertEqual(finished.wait(timeout=10), 0)
            except subprocess.TimeoutExpired:
                finished.kill()
                finished.wait(timeout=3)
                raise
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP) as other:
                other.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                other.bind(("127.0.0.1", 0))
                port = other.getsockname()[1]
                other.listen(1)
                self.assertIs(drain.after_exit(finished, port), drain.Result.LISTENER)
                self.assertIs(drain._exclusive_bind(port), drain.Result.BIND_REFUSED)
            self.assertIs(drain.after_exit(finished, port), drain.Result.CLEAR)


if __name__ == "__main__":
    unittest.main()

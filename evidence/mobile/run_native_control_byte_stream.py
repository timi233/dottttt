"""Test-only split process replay of the existing GEN/OP record shapes.

This is not the Linux SEQPACKET transport or a Windows trust backend. Uses
four anonymous byte streams and a fixed, disposable direct subprocess. No
network, user context, real authority token, app store, or model. A framing
or sequencing success here never authenticates another peer or launches work.
"""
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from hmac import compare_digest
import os
from pathlib import Path
from select import select
from subprocess import Popen
import sys
from time import monotonic
import unittest

from mobile_desktop_operation_permit import NativeOperationProjection
from mobile_local_operation_ipc import (
    _ARM, _CTL, _DRAINED, _INSTALL, _REVOKE, _decode, _encode, _tag,
)
from mobile_local_stage_ipc import _ACCEPT, _ACTIVATE, _FRAME, _commitment


_SCOPE = _commitment(("fixed-deployment", "fixed-desktop", "fixed-device", "fixed-session",
                      "fixed-workspace", "f" * 32), "https://synthetic.example:24680")
_GENERATION = b"\x78" * 16
_OPERATION = "12345678-1234-4234-8234-123456789abc"
_DIGEST = b"\x34" * 32  # Test metadata only, never entry authority.
_NS = 10 ** 9


def _read(fd, size, end):
    """Independent byte-stream accounting, NOT a reusable authority take."""
    result = bytearray()
    while len(result) < size:
        remaining = end - monotonic()
        if remaining <= 0 or not select((fd,), (), (), remaining)[0]:
            return None
        data = os.read(fd, min(5, size - len(result)))
        if not data:
            return None
        result.extend(data)
    return bytes(result)


def _fragment(fd, message):
    # Deterministically force a byte stream, not OS message boundaries.
    for start in range(0, len(message), 3):
        for byte in message[start:start + 3]:
            if os.write(fd, bytes([byte])) != 1:
                raise AssertionError("incomplete synthetic byte handoff")


def _ack(fd, wanted, end):
    actual = _read(fd, len(wanted), end)
    return actual is not None and compare_digest(actual, wanted)


def _require(check):
    if not check:
        raise AssertionError("invalid synthetic control replay")


@dataclass(frozen=True)
class Observed:
    gen: bool
    installed: bool
    drained: bool


def _fixed_child(mode, generation_out, generation_in, operation_in, operation_out):
    end = monotonic() + 5
    stamp = int((monotonic() + 20) * _NS)
    gen = b"\x19" * 16 if mode == "wrong_gen" else _GENERATION
    _fragment(generation_out, _FRAME.pack(_ACTIVATE, gen, stamp, _SCOPE))
    if mode == "wrong_gen":
        return
    _require(_ack(generation_in, _FRAME.pack(_ACCEPT, _GENERATION, stamp, _SCOPE), end))
    arm = _read(operation_in, _ARM.size, end)
    projection = _decode(arm)
    _require(type(projection) is NativeOperationProjection and projection.scope_commitment == _SCOPE
             and projection.generation == _GENERATION.hex() and projection.operation_id == _OPERATION
             and projection.digest == _DIGEST and projection.send_allowed and projection.original_reply_allowed
             and monotonic() < projection.expires <= stamp / _NS)
    tag = _tag(arm)
    if mode == "ack_closed":
        return
    install = _CTL.pack(_INSTALL, b"\x00" * 32 if mode == "wrong_ack" else tag)
    _fragment(operation_out, install[:11] if mode == "short_ack" else install)
    if mode in {"short_ack", "wrong_ack"}:
        return
    _require(_ack(operation_in, _CTL.pack(_REVOKE, tag), end))
    if mode == "drain_closed":
        return
    _fragment(operation_out, _CTL.pack(_DRAINED, tag))
    if mode == "unexpected_terminal":
        _fragment(operation_out, b"x")


@contextmanager
def _streams():
    # Four anonymous unidirectional POSIX pipes (like a byte-stream boundary,
    # not a native Windows HANDLE test). Only these exact child ends pass.
    with ExitStack() as stack:
        owned = set()

        def close_owned(endpoint):
            if endpoint in owned:
                owned.remove(endpoint)
                os.close(endpoint)

        pipes = []
        for _ in range(4):
            pair = os.pipe()
            pipes.append(pair)
            owned.update(pair)
            for endpoint in pair:
                stack.callback(close_owned, endpoint)
        yield pipes, close_owned


def _round(mode):
    with _streams() as (pipes, close_owned):
        g_from, g_to, o_to, o_from = pipes
        child_ends = g_from[1], g_to[0], o_to[0], o_from[1]
        # No need for a network socket or profile/credentials. Child records
        # only these fixture values. Each duplicate child end below must close
        # for EOF to actually reflect the fixed subprocess exit.
        with Popen([sys.executable, "-BS", str(Path(__file__).resolve()), "--fixed-byte-child", mode,
                    *(str(value) for value in child_ends)], pass_fds=child_ends, close_fds=True) as child:
            for endpoint in child_ends:
                close_owned(endpoint)
            try:
                observed = _parent_round(g_from, g_to, o_to, o_from)
                _require(child.wait(timeout=6) == 0)
                return observed
            finally:
                if child.poll() is None:
                    child.terminate()


def _parent_round(g_from, g_to, o_to, o_from):
    end = monotonic() + 3
    packet = _read(g_from[0], _FRAME.size, end)
    if packet is None:
        return Observed(False, False, False)
    phase, gen, stamp, commitment = _FRAME.unpack(packet)
    if (phase != _ACTIVATE or gen != _GENERATION or commitment != _SCOPE
            or not monotonic() < stamp / _NS <= monotonic() + 30):
        return Observed(False, False, False)
    _fragment(g_to[1], _FRAME.pack(_ACCEPT, gen, stamp, commitment))
    projection = NativeOperationProjection(_SCOPE, gen.hex(), _OPERATION, _DIGEST,
                                           min(monotonic() + 10, stamp / _NS), True, True)
    arm = _encode(projection, stamp / _NS)
    _require(arm is not None)
    _fragment(o_to[1], arm)
    tag = _tag(arm)
    if not _ack(o_from[0], _CTL.pack(_INSTALL, tag), end):
        return Observed(True, False, False)
    _fragment(o_to[1], _CTL.pack(_REVOKE, tag))
    matched = _ack(o_from[0], _CTL.pack(_DRAINED, tag), end)
    remaining = max(0, end - monotonic())
    terminal = matched and bool(select((o_from[0],), (), (), remaining)[0]) and os.read(o_from[0], 1) == b""
    return Observed(True, True, terminal)


@unittest.skipUnless(os.name == "posix", "POSIX anonymous byte-stream test, not Windows peer evidence")
class ByteStreamContract(unittest.TestCase):
    def test_exact_fragmented_real_process_records(self):
        self.assertEqual(_round("exact"), Observed(True, True, True))

    def test_wrong_generation_cannot_reach_the_operation_lane(self):
        self.assertEqual(_round("wrong_gen"), Observed(False, False, False))

    def test_lost_wrong_or_incomplete_install_ack_is_never_installed(self):
        for mode in ("ack_closed", "wrong_ack", "short_ack"):
            with self.subTest(mode=mode):
                self.assertEqual(_round(mode), Observed(True, False, False))

    def test_installed_operation_and_process_exit_are_not_drain(self):
        self.assertEqual(_round("drain_closed"), Observed(True, True, False))
        self.assertEqual(_round("unexpected_terminal"), Observed(True, True, False))


if __name__ == "__main__":
    if len(sys.argv) == 7 and sys.argv[1] == "--fixed-byte-child":
        _fixed_child(sys.argv[2], *map(int, sys.argv[3:]))
    else:
        unittest.main()

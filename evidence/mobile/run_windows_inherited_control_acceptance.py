"""Disposable ordinary-user Win32 native handle evidence, never a product entry.

Run from a CPython Windows source checkout. The fixed self-child never runs a
backend or accepts a program, process ID, user input, credentials, or command
from either pipe. It exchanges only synthetic copies of existing GEN/OP
frames. Linux runs only the independent portable assertions.
"""
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, replace
from hmac import compare_digest
import os
from pathlib import Path
from secrets import token_bytes
import sys
from threading import Thread, current_thread
from time import monotonic
import unittest
from uuid import UUID


_FIXTURE = Path(__file__).resolve()
_ROOT = _FIXTURE.parents[2]
# Isolated child deliberately ignores PYTHONPATH, cwd and user site entries.
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from mobile_desktop_operation_permit import NativeOperationProjection, _exact_digest
from mobile_native_operation_authority import open_native_operation_authority
from mobile_local_operation_ipc import (
    _ARM, _CTL, _DRAINED, _INSTALL, _REVOKE, _decode, _encode, _tag,
)
from mobile_local_stage_ipc import _ACCEPT, _ACTIVATE, _FRAME, _commitment
from evidence.mobile.windows_fixed_child_lifecycle import (
    _Exchange, _Image, _MODES, _ObservedRead, _ThreadScope, _WAIT, _WINDOWS_CPYTHON, _Win, _check, _one_resume,
)


_EXISTING_WIN32_PIPE_TYPE = 3


_NS = 10**9
_LABELS = ("fixture", "desktop", "device", "session", "workspace", "d" * 32)
_ORIGIN = "https://fixtures.example:24777"
_SCOPE = _commitment(_LABELS, _ORIGIN)
_HANDOFF_TEXT = "合成预模型交接：只允许本次明确确认的原文"
_EXACT = "d7db1029-cec5-4eb8-94e0-009a7ea2f326"
_OTHER = "187907d0-b0f9-4fdc-9a44-76833255ef28"
_DIGEST = b"R" * 32


def _generation(packet, *, now):
    if type(packet) is not bytes or len(packet) != _FRAME.size:
        return None
    phase, gen, stamp, scope = _FRAME.unpack(packet)
    return ((gen, stamp) if phase == _ACTIVATE and any(gen) and compare_digest(scope, _SCOPE)
            and now < stamp / _NS <= now + 35 else None)


def _projection(generation, deadline, *, operation=_EXACT):
    encoded = _encode(NativeOperationProjection(
        _SCOPE, generation.hex(), operation, _DIGEST, min(monotonic() + 18, deadline), True, True), deadline)
    _check(encoded is not None, "fixture could not project exact operation")
    return encoded


def _same_operation(frame, generation, deadline, *, digest=_DIGEST):
    item = _decode(frame)
    return (type(item) is NativeOperationProjection and item.scope_commitment == _SCOPE
            and item.generation == generation.hex() and item.operation_id == _EXACT
            and compare_digest(item.digest, digest) and monotonic() < item.expires <= deadline)


def _receipt(packet, kind, arm):
    return type(packet) is bytes and compare_digest(packet, _CTL.pack(kind, _tag(arm)))


def _other_operation_arm(arm):
    # Change only the exact operation UUID, not a second expiry computed at
    # another instant. The receiver can assert the precise wrong receipt.
    phase, scope, gen, _, digest, stamp, rights = _ARM.unpack(arm)
    return _ARM.pack(phase, scope, gen, UUID(_OTHER).bytes, digest, stamp, rights)


def _install_failure(observed, arm):
    if _receipt(observed.frame, _INSTALL, _other_operation_arm(arm)):
        return "other-operation-ack"
    if observed.end == "eof":
        if not observed.data:
            return "empty-install-eof"
        if observed.data == _CTL.pack(_INSTALL, _tag(arm))[:11]:
            return "11-byte-install-eof"
    return "unexpected-install-" + observed.end


@dataclass(frozen=True)
class Observed:
    generation: bool
    installed: bool
    drained: bool
    boundary: str


def _fixed_child(mode, handles):
    if mode not in _MODES or len(handles) != 4 or len(set(handles)) != 4:
        raise ValueError("invalid fixture child role locators")
    native = _Win(opt_in=True)
    # Locators themselves confer no authorization. This diagnostic child
    # never accepts arbitrary inherited files or additional control lanes.
    _check(all(type(h) is int and h > 2 and os.get_handle_inheritable(h)
               and native.api.GetFileType(h) == _EXISTING_WIN32_PIPE_TYPE for h in handles),
           "child did not receive the four expected inheritable pipe handles")
    g_write, g_read, o_read, o_write = handles
    with ExitStack() as stack:
        for h in handles:
            stack.callback(native.api.CloseHandle, h)
            os.set_handle_inheritable(h, False)
            _check(not os.get_handle_inheritable(h), "child descriptor remained inheritable")
        gen = token_bytes(16)
        stamp = int((monotonic() + 25) * _NS)
        end = monotonic() + _WAIT
        native.write(g_write, _FRAME.pack(_ACTIVATE, gen, stamp,
                                          bytes(32) if mode == "wrong-scope" else _SCOPE), end)
        if mode == "wrong-scope":
            return
        verified = native.read(g_read, _FRAME.size, end).frame
        _check(verified == _FRAME.pack(_ACCEPT, gen, stamp, _SCOPE), "child GEN receipt mismatch")
        arm = native.read(o_read, _ARM.size, end).frame
        digest = (_exact_digest(_SCOPE, gen.hex(), _EXACT, _HANDOFF_TEXT)
                  if mode in ("handoff-reviewed", "handoff-wrong-receipt") else _DIGEST)
        _check(_same_operation(arm, gen, stamp / _NS, digest=digest),
               "child OP did not match its independent fixture")
        if mode == "lost-receipt":
            return  # Actual exit closes its only OPI writer, not an ACK.
        tag = _tag(arm)
        if mode in ("wrong-receipt", "handoff-wrong-receipt"):
            native.write(o_write, _CTL.pack(_INSTALL, _tag(_other_operation_arm(arm))), end)
            return  # Same exact child and user, wrong receipt still refused.
        installed = _CTL.pack(_INSTALL, tag)
        if mode == "short-receipt":
            native.write(o_write, installed[:11], end)
            return
        native.write(o_write, installed, end)
        withdraw = native.read(o_read, _CTL.size, end).frame
        _check(_receipt(withdraw, _REVOKE, arm), "child retirement named the wrong operation")
        if mode == "no-drain":
            return
        native.write(o_write, _CTL.pack(_DRAINED, tag), end)
        if mode == "extra-terminal":
            native.write(o_write, b"x", end)


def _prepare(owned, *, project=_projection):
    incoming = owned.generation()
    sampled = monotonic()
    selected = _generation(incoming.frame, now=sampled)
    if selected is None:
        reason = "unexpected-generation-" + incoming.end
        if incoming.frame is not None:
            phase, gen, stamp, scope = _FRAME.unpack(incoming.frame)
            if scope == bytes(32) and _generation(_FRAME.pack(phase, gen, stamp, _SCOPE), now=sampled) is not None:
                reason = "wrong-scope-frame"
        return None, Observed(False, False, False, reason)
    gen, stamp = selected
    owned.accept(_FRAME.pack(_ACCEPT, gen, stamp, _SCOPE))
    arm = project(gen, stamp / _NS)
    if arm is None:
        return None, Observed(True, False, False, "local-review-not-confirmed")
    installed = owned.install(arm)
    if not _receipt(installed.frame, _INSTALL, arm):
        return None, Observed(True, False, False, _install_failure(installed, arm))
    return arm, None


def _drain(owned, arm):
    drained = owned.withdraw(_CTL.pack(_REVOKE, _tag(arm)))
    if _receipt(drained.frame, _DRAINED, arm):
        terminal = owned.terminal()
        return Observed(True, True, terminal == "eof", "drain-frame+" + terminal)
    reason = "empty-drain-eof" if drained.end == "eof" and not drained.data else "unexpected-drain-" + drained.end
    return Observed(True, True, False, reason)


def _parent(owned):
    arm, failure = _prepare(owned)
    return failure if arm is None else _drain(owned, arm)


@dataclass(frozen=True)
class _Cancellation:
    local_cutoff: bool
    drained: bool
    boundary: str


class _RoleLease:
    """Fixture-only observation, not a permission, process identity API or grant."""

    def __init__(self, exchange, arm):
        self._exchange = exchange
        self._arm = arm
        self._expires = _decode(arm).expires
        self._thread = current_thread()
        self._cancelled = False

    def _matches(self, exchange, arm):
        return (current_thread() is self._thread and not self._cancelled
                and exchange is self._exchange and type(arm) is bytes and compare_digest(arm, self._arm))

    def active_for(self, exchange, arm):
        return self._matches(exchange, arm) and self._available(exchange)

    def _available(self, exchange):
        return monotonic() < self._expires and exchange.role_live() and monotonic() < self._expires

    def cancel(self, exchange, arm):
        if not self._matches(exchange, arm):
            return _Cancellation(False, False, "not-current-role")
        # Spend before observing or touching either lane. A late/missing
        # acknowledgment or a normal exit must not revive this observation.
        self._cancelled = True
        try:
            if not self._available(exchange):
                return _Cancellation(True, False, "owned-role-no-longer-live")
            result = _drain(exchange, self._arm)
        except OSError:
            return _Cancellation(True, False, "withdrawal-not-confirmed")
        return _Cancellation(True, result.drained, result.boundary)


def _open_role(exchange, *, project=_projection):
    _check(type(exchange) is _Exchange, "exact fixture exchange required")
    arm, failure = _prepare(exchange, project=project)
    if failure is not None or not exchange.role_live():
        return None
    return _RoleLease(exchange, arm)


class _HandoffTrial:
    """Point-in-time source-test verdict only. Not an egress permit or a dispatch."""

    def __init__(self, exchange):
        _check(type(exchange) is _Exchange, "exact fixture exchange required")
        self._exchange = exchange
        self._thread = current_thread()
        self._owner = open_native_operation_authority(enabled=True)
        self._grant = self.projection = self.lease = None
        self._opened = self._taken = False

    def install(self, *, confirmed=False, allow_send=False, allow_original_reply=False):
        _check(current_thread() is self._thread and not self._opened, "one local handoff review")
        self._opened = True

        def project(generation, deadline):
            keys = ("deployment", "desktop", "device", "session", "workspace", "thread_id")
            scope = {**dict(zip(keys, _LABELS)), "generation": generation.hex()}
            review = self._owner.propose(scope=scope, operation_id=_EXACT, prompt=_HANDOFF_TEXT)
            self._grant = self._owner.confirm(review, confirmed=confirmed, allow_send=allow_send,
                                              allow_original_reply=allow_original_reply)
            if self._grant is None:
                return None
            self.projection = self._grant.export_exact_operation(
                review, scope, origin=_ORIGIN, expires=min(monotonic() + 18, deadline))
            return _encode(self.projection, deadline)

        self.lease = _open_role(self._exchange, project=project)
        return self.lease is not None

    def take(self, exchange, projection, operation, prompt):
        if (current_thread() is not self._thread or self._taken or exchange is not self._exchange
                or projection is not self.projection or self.lease is None):
            return False
        with self._grant.activity() as active:
            # Only a point observation. The retained Windows process HANDLE
            # is sampled by the existing role and never leaves the exchange.
            if (not active or not self._grant.projection_current(projection)
                    or not self._grant.authorize(operation, prompt)
                    or not self.lease.active_for(exchange, self.lease._arm)):
                return False
            self._taken = True
            return True

    def revoke(self):
        self._owner.revoke()


class RecordSemantics(unittest.TestCase):
    def test_handoff_point_requires_local_review_exact_receipt_live_role_and_original_text(self):
        gen, stamp = b"P" * 16, int((monotonic() + 12) * _NS)

        def make(*, stale=False, unacknowledged=False):
            writes, pins = [], object()
            live = [True]

            class Wire:
                def read(self, role, length, end):
                    if role == "gen-in":
                        frame = _FRAME.pack(_ACTIVATE, gen, stamp, _SCOPE)
                    else:
                        if unacknowledged and len(writes) == 3:
                            # The child lane ended without the DRAINED receipt.
                            return _ObservedRead(b"", "eof")
                        arm = writes[-1]
                        if stale:
                            arm = _other_operation_arm(arm)
                        frame = _CTL.pack(_INSTALL, _tag(arm))
                    return _ObservedRead(frame, "frame")

                def write(self, role, packet, end):
                    writes.append(packet)

            pipe = _Exchange(Wire(), ("gen-in", "gen-out", "op-out", "op-in"),
                             pins, lambda _: None, lambda: False, lambda _: None,
                             monotonic() + 7, live=lambda: live[0])
            pipe.resume(pins)
            return pipe, live, writes

        for scenario in ("good", "wrong-receipt", "no-reply-right", "owner-revoke", "owner-exit"):
            with self.subTest(scenario=scenario):
                pipe, live, writes = make(stale=scenario == "wrong-receipt")
                trial = _HandoffTrial(pipe)
                installed = trial.install(confirmed=True, allow_send=True,
                                          allow_original_reply=scenario != "no-reply-right")
                self.assertIs(installed, scenario not in ("wrong-receipt", "no-reply-right"))
                if scenario == "owner-revoke":
                    trial.revoke()
                if scenario == "owner-exit":
                    live[0] = False
                self.assertFalse(trial.take(pipe, trial.projection, _OTHER, _HANDOFF_TEXT))
                self.assertFalse(trial.take(pipe, trial.projection, _EXACT, _HANDOFF_TEXT + " "))
                self.assertFalse(trial.take(object(), trial.projection, _EXACT, _HANDOFF_TEXT))
                if installed:
                    self.assertFalse(trial.take(pipe, replace(trial.projection), _EXACT, _HANDOFF_TEXT))
                self.assertIs(trial.take(pipe, trial.projection, _EXACT, _HANDOFF_TEXT), scenario == "good")
                self.assertFalse(trial.take(pipe, trial.projection, _EXACT, _HANDOFF_TEXT))
                self.assertEqual(len(writes), 1 if scenario == "no-reply-right" else 2)
                trial.revoke()
                pipe._retire()

        from unittest.mock import patch

        # A separate live native grant, matching install and EOF without
        # DRAINED must not turn cancellation into a model handoff.
        pipe, _, writes = make(unacknowledged=True)
        trial = _HandoffTrial(pipe)
        try:
            self.assertTrue(trial.install(confirmed=True, allow_send=True, allow_original_reply=True))
            self.assertEqual(trial.lease.cancel(pipe, trial.lease._arm),
                             _Cancellation(True, False, "empty-drain-eof"))
            self.assertTrue(trial._grant.projection_current(trial.projection))
            with patch("http.client.HTTPConnection", side_effect=AssertionError("model connection attempted")), \
                    patch("socket.socket", side_effect=AssertionError("socket constructed")):
                self.assertFalse(trial.take(pipe, trial.projection, _EXACT, _HANDOFF_TEXT))
            self.assertEqual(len(writes), 3)
            self.assertTrue(_receipt(writes[2], _REVOKE, trial.lease._arm))
        finally:
            trial.revoke()
            pipe._retire()

    def test_role_cancel_is_spent_before_transport_and_cannot_claim_drain(self):
        calls = []
        pin = object()
        tag = b"L" * 16
        stamp = int((monotonic() + 12) * _NS)
        lease = None

        class DifferentExchange:
            def role_live(self):
                return True

        class Wire:
            def read(self, role, length, end):
                if role == "gen-in":
                    return _ObservedRead(_FRAME.pack(_ACTIVATE, tag, stamp, _SCOPE), "frame")
                return _ObservedRead(_CTL.pack(_INSTALL, _tag(calls[1])), "frame")

            def write(self, role, packet, end):
                calls.append(packet)
                if len(calls) == 3:
                    self_test.assertFalse(lease.active_for(exchange, lease._arm))
                    self_test.assertEqual(lease.cancel(exchange, lease._arm),
                                          _Cancellation(False, False, "not-current-role"))
                    raise TimeoutError("simulated cutoff after withdrawal")

        self_test = self
        exchange = _Exchange(Wire(), ("gen-in", "gen-out", "op-out", "op-in"),
                             pin, lambda _: None, lambda: False, lambda _: None,
                             monotonic() + 10, live=lambda: True)
        exchange.resume(pin)
        lease = _open_role(exchange)
        self.assertIsNotNone(lease)
        self.assertTrue(lease.active_for(exchange, lease._arm))
        self.assertFalse(lease.active_for(DifferentExchange(), lease._arm))
        self.assertFalse(lease.active_for(exchange, _other_operation_arm(lease._arm)))
        self.assertEqual(lease.cancel(exchange, _other_operation_arm(lease._arm)),
                         _Cancellation(False, False, "not-current-role"))
        self.assertEqual(len(calls), 2)
        other_thread = []
        worker = Thread(target=lambda: other_thread.append(lease.cancel(exchange, lease._arm)), daemon=True)
        worker.start()
        worker.join(timeout=2)
        self.assertEqual(other_thread, [_Cancellation(False, False, "not-current-role")])
        self.assertTrue(lease.active_for(exchange, lease._arm))
        self.assertEqual(lease.cancel(exchange, lease._arm),
                         _Cancellation(True, False, "withdrawal-not-confirmed"))
        self.assertFalse(lease.active_for(exchange, lease._arm))
        self.assertEqual(len(calls), 3)
        self.assertTrue(_receipt(calls[2], _REVOKE, lease._arm))
        exchange._retire()

    def test_live_role_loss_cuts_off_without_attempting_transport(self):
        stamp = int((monotonic() + 12) * _NS)
        gen = b"X" * 16
        sent = []
        live = True

        class Wire:
            def read(self, role, length, end):
                frame = (_FRAME.pack(_ACTIVATE, gen, stamp, _SCOPE) if role == "gen-in"
                         else _CTL.pack(_INSTALL, _tag(sent[1])))
                return _ObservedRead(frame, "frame")

            def write(self, role, packet, end):
                sent.append(packet)

        pin = object()
        exchange = _Exchange(Wire(), ("gen-in", "gen-out", "op-out", "op-in"),
                             pin, lambda _: None, lambda: False, lambda _: None,
                             monotonic() + 10, live=lambda: live)
        exchange.resume(pin)
        lease = _open_role(exchange)
        self.assertIsNotNone(lease)
        self.assertTrue(lease.active_for(exchange, lease._arm))
        live = False
        self.assertFalse(lease.active_for(exchange, lease._arm))
        self.assertEqual(lease.cancel(exchange, lease._arm),
                         _Cancellation(True, False, "owned-role-no-longer-live"))
        self.assertEqual(len(sent), 2, "lost liveness must not send withdrawal")
        exchange._retire()

    def test_opt_in_is_exact_and_no_other_platform_fallback(self):
        for val in (False, None, 1, "yes"):
            with self.assertRaisesRegex(RuntimeError, "explicit opt-in"):
                _Win(opt_in=val)
        if not _WINDOWS_CPYTHON:
            with self.assertRaisesRegex(RuntimeError, "no fallback"):
                _Win(opt_in=True)

    def test_exchange_has_one_aggregate_budget_and_exact_role_order(self):
        calls = []
        end = monotonic() + 10

        class Log:
            def read(self, role, length, deadline):
                calls.append(("read", role, length, deadline))
                return _ObservedRead(bytes(length), "frame")

            def write(self, role, packet, deadline):
                calls.append(("write", role, len(packet), deadline))

            def terminal(self, role, deadline):
                calls.append(("terminal", role, 0, deadline))
                return "eof"

        lease = _Exchange(Log(), ("gen-in", "gen-out", "op-out", "op-in"), object(),
                          lambda pin: calls.append(("resume", pin)), lambda: True,
                          lambda deadline: calls.append(("wait", deadline)), end)
        with self.assertRaisesRegex(AssertionError, "out of order"):
            lease.install(bytes(_ARM.size))
        self.assertEqual(calls, [])
        lease.resume(lease.pin)
        lease.generation()
        lease.accept(bytes(_FRAME.size))
        lease.install(bytes(_ARM.size))
        lease.withdraw(bytes(_CTL.size))
        self.assertEqual(lease.terminal(), "eof")
        lease.wait_clean_exit()
        lease._retire()
        self.assertEqual(calls, [("resume", lease.pin), ("read", "gen-in", _FRAME.size, end),
                                 ("write", "gen-out", _FRAME.size, end), ("write", "op-out", _ARM.size, end),
                                 ("read", "op-in", _CTL.size, end), ("write", "op-out", _CTL.size, end),
                                 ("read", "op-in", _CTL.size, end), ("terminal", "op-in", 0, end), ("wait", end)])
        with self.assertRaisesRegex(AssertionError, "closed"):
            lease.wait_clean_exit()

    def test_exchange_denies_foreign_thread_expiry_and_short_read_without_follow_on(self):
        calls, errors = [], []

        class Log:
            def read(self, role, length, end):
                calls.append("read")
                return _ObservedRead(b"x", "eof")

        def lease(end):
            return _Exchange(Log(), (1, 2, 3, 4), object(), lambda pin: calls.append("resume"),
                             lambda: True, lambda end: self.fail("unexpected wait"), end)

        active = lease(monotonic() + 10)

        def cross_thread():
            try:
                active.resume(active.pin)
            except AssertionError as exc:
                errors.append(str(exc))

        worker = Thread(target=cross_thread, daemon=True)
        worker.start()
        worker.join(timeout=2)
        self.assertEqual(errors, ["fixture exchange belongs to its creation thread"])
        expired = lease(monotonic() - 1)
        with self.assertRaises(TimeoutError):
            expired.resume(expired.pin)
        self.assertEqual(calls, [])
        active.resume(active.pin)
        self.assertEqual(active.generation(), _ObservedRead(b"x", "eof"))
        with self.assertRaisesRegex(AssertionError, "spent"):
            active.accept(bytes(_FRAME.size))
        self.assertEqual(calls, ["resume", "read"])

    def test_scope_cannot_run_foreign_thread_enter_or_cleanup(self):
        calls, errors = [], []

        @contextmanager
        def native():
            calls.append("enter")
            try:
                yield
            finally:
                calls.append("cleanup")

        scope = _ThreadScope(native())
        with scope:
            def foreign():
                attempt = scope.__enter__, lambda: scope.__exit__(None, None, None)
                for invoke in attempt:
                    try:
                        invoke()
                    except AssertionError as exc:
                        errors.append(str(exc))
            worker = Thread(target=foreign, daemon=True)
            worker.start()
            worker.join(timeout=2)
            self.assertEqual(errors, ["fixture scope belongs to its creation thread"] * 2)
            self.assertEqual(calls, ["enter"])
        self.assertEqual(calls, ["enter", "cleanup"])

    def test_image_observation_is_exact_single_use_and_scoped_to_creation(self):
        pin = _Image("fixed", 7, b"A" * 16)
        calls = []
        for wrong in (_Image("different", 7, pin.file_id), _Image(pin.path, 8, pin.file_id),
                      _Image(pin.path, 7, b"B" * 16), None):
            with _one_resume(pin, lambda: wrong, lambda: calls.append("released")) as resume:
                with self.assertRaisesRegex(AssertionError, "image mismatch"):
                    resume(pin)
                with self.assertRaisesRegex(AssertionError, "retired"):
                    resume(pin)
        for invalid in (1234, _Image(pin.path, pin.volume, pin.file_id)):
            with _one_resume(pin, lambda: calls.append("observed"), lambda: None) as resume:
                with self.assertRaisesRegex(AssertionError, "not this creation"):
                    resume(invalid)
        with _one_resume(pin, lambda: pin, lambda: calls.append("released")) as expired:
            pass
        with self.assertRaisesRegex(AssertionError, "retired"):
            expired(pin)
        self.assertEqual(calls, [])
        with _one_resume(pin, lambda: pin, lambda: calls.append("released")) as resume:
            resume(pin)
            with self.assertRaisesRegex(AssertionError, "retired"):
                resume(pin)
        self.assertEqual(calls, ["released"])

    def test_labels_expiry_and_exact_generation_are_separate_from_process(self):
        gen, now = b"L" * 16, monotonic()
        stamp = int((now + 20) * _NS)
        self.assertEqual(_generation(_FRAME.pack(_ACTIVATE, gen, stamp, _SCOPE), now=now), (gen, stamp))
        self.assertIsNone(_generation(_FRAME.pack(_ACTIVATE, gen, stamp, b"F" * 32), now=now))
        self.assertIsNone(_generation(_FRAME.pack(_ACTIVATE, gen, stamp, _SCOPE), now=now + 25))
        arm = _projection(gen, stamp / _NS)
        self.assertTrue(_same_operation(arm, gen, stamp / _NS))
        self.assertFalse(_same_operation(arm, b"M" * 16, stamp / _NS))

    def test_short_other_type_other_operation_and_eof_do_not_ack(self):
        gen, deadline = b"L" * 16, monotonic() + 20
        arm, other = _projection(gen, deadline), _projection(gen, deadline, operation=_OTHER)
        exact = _CTL.pack(_INSTALL, _tag(arm))
        self.assertTrue(_receipt(exact, _INSTALL, arm))
        self.assertFalse(_receipt(exact, _DRAINED, arm))
        self.assertFalse(_receipt(exact[:-1], _INSTALL, arm))
        self.assertFalse(_receipt(_CTL.pack(_INSTALL, _tag(other)), _INSTALL, arm))
        self.assertFalse(_receipt(None, _INSTALL, arm))


    def test_physical_install_evidence_cannot_be_replaced_by_a_timeout(self):
        arm = _projection(b"L" * 16, monotonic() + 20)
        wrong = _CTL.pack(_INSTALL, _tag(_other_operation_arm(arm)))
        correct = _CTL.pack(_INSTALL, _tag(arm))
        self.assertEqual(_install_failure(_ObservedRead(wrong, "frame"), arm), "other-operation-ack")
        self.assertEqual(_install_failure(_ObservedRead(correct[:11], "eof"), arm), "11-byte-install-eof")
        self.assertEqual(_install_failure(_ObservedRead(b"", "eof"), arm), "empty-install-eof")
        self.assertEqual(_install_failure(_ObservedRead(correct[:11], "timeout"), arm), "unexpected-install-timeout")
        self.assertEqual(_install_failure(_ObservedRead(b"", "timeout"), arm), "unexpected-install-timeout")


class OfflineControlCorrelation(unittest.TestCase):
    """Run the actual parent driver and role exchange without a kernel transport."""

    def _transcript(self, gen, stamp, *, install=None, drain=None, terminal="eof"):
        reads, writes, terminals, frames = [], [], [], []
        deadline = monotonic() + 10
        self_test = self

        class Wire:
            def read(self, role, size, end):
                self_test.assertEqual(end, deadline)
                index = len(reads)
                self_test.assertLess(index, 3, "unexpected extra read")
                reads.append((role, size))
                if index == 0:
                    self_test.assertEqual((role, size, writes), ("gen-in", _FRAME.size, []))
                    frame = _FRAME.pack(_ACTIVATE, gen, stamp, _SCOPE)
                else:
                    self_test.assertEqual((role, size, len(writes)), ("op-in", _CTL.size, index + 1))
                    arm = writes[1][1]
                    check = install if index == 1 else drain
                    phase = _INSTALL if index == 1 else _DRAINED
                    frame = _CTL.pack(phase, _tag(arm)) if check is None else check(arm)
                result = frame if type(frame) is _ObservedRead else _ObservedRead(frame, "frame")
                frames.append(result)
                return result

            def write(self, role, packet, end):
                self_test.assertEqual(end, deadline)
                index = len(writes)
                self_test.assertLess(index, 3, "unexpected extra write")
                if index == 0:
                    self_test.assertEqual((role, packet), ("gen-out", _FRAME.pack(_ACCEPT, gen, stamp, _SCOPE)))
                elif index == 1:
                    self_test.assertEqual(role, "op-out")
                    self_test.assertTrue(_same_operation(packet, gen, stamp / _NS))
                else:
                    self_test.assertEqual(role, "op-out")
                    self_test.assertTrue(_receipt(packet, _REVOKE, writes[1][1]))
                writes.append((role, packet))

            def terminal(self, role, end):
                self_test.assertEqual((role, end), ("op-in", deadline))
                terminals.append(role)
                return terminal

        pin = object()
        lease = _Exchange(Wire(), ("gen-in", "gen-out", "op-out", "op-in"),
                          pin, lambda selected: self.assertIs(selected, pin),
                          lambda: self.fail("synthetic pending queried"),
                          lambda end: self.fail("synthetic exit queried"), deadline)
        try:
            lease.resume(pin)
            observed = _parent(lease)
        finally:
            lease._retire()
        return observed, writes, frames, terminals, lease

    def test_prior_completion_same_operation_different_generation_cannot_drain(self):
        # Same expiry prevents incidental timing differences from disguising
        # the single changed generation field.
        stamp = int((monotonic() + 12) * _NS)
        before, old_writes, old_frames, _, old = self._transcript(b"A" * 16, stamp)
        self.assertEqual(before, Observed(True, True, True, "drain-frame+eof"))
        previous_drained = old_frames[2].frame
        after, new_writes, _, terminals, _ = self._transcript(
            b"B" * 16, stamp, drain=lambda _: previous_drained)
        self.assertEqual(after, Observed(True, True, False, "unexpected-drain-frame"))
        older, newer = _ARM.unpack(old_writes[1][1]), _ARM.unpack(new_writes[1][1])
        self.assertEqual(older[:2] + older[3:], newer[:2] + newer[3:])
        self.assertNotEqual(older[2], newer[2])
        self.assertEqual(terminals, [])
        with self.assertRaisesRegex(AssertionError, "closed"):
            old.withdraw(old_writes[2][1])

    def test_current_generation_drain_must_name_exact_operation_digest_and_expiry(self):
        def wrong(arm, change):
            phase, scope, gen, operation, digest, stamp, rights = _ARM.unpack(arm)
            if change == "operation":
                operation = UUID(_OTHER).bytes
            elif change == "digest":
                digest = bytes(32)
            else:
                stamp -= 1
            return _CTL.pack(_DRAINED, _tag(_ARM.pack(phase, scope, gen, operation, digest, stamp, rights)))

        stamp = int((monotonic() + 12) * _NS)
        for change in ("operation", "digest", "expiry"):
            with self.subTest(change=change):
                seen, writes, _, terminals, _ = self._transcript(
                    b"C" * 16, stamp, drain=lambda arm: wrong(arm, change))
                self.assertEqual(seen, Observed(True, True, False, "unexpected-drain-frame"))
                self.assertEqual(len(writes), 3)
                self.assertEqual(terminals, [])

    def test_missing_exact_install_cannot_withdraw_or_accept_completion(self):
        stamp = int((monotonic() + 12) * _NS)
        for substitute in (lambda arm: _ObservedRead(b"", "eof"),
                           lambda arm: _ObservedRead(b"", "timeout"),
                           lambda arm: _ObservedRead(_CTL.pack(_INSTALL, _tag(arm))[:11], "eof"),
                           lambda arm: _CTL.pack(_DRAINED, _tag(arm))):
            with self.subTest(substitute=substitute):
                seen, writes, frames, terminals, _ = self._transcript(
                    b"D" * 16, stamp, install=substitute,
                    drain=lambda arm: self.fail("drain was read without an exact INSTALL"))
                self.assertEqual((seen.generation, seen.installed, seen.drained), (True, False, False))
                self.assertEqual((len(writes), len(frames), terminals), (2, 2, []))

    def test_exact_drain_still_needs_eof_not_timeout_trailing_bytes_or_install_replay(self):
        stamp = int((monotonic() + 12) * _NS)
        for terminal in ("eof", "timeout", "extra"):
            with self.subTest(terminal=terminal):
                seen, _, _, terminals, _ = self._transcript(b"E" * 16, stamp, terminal=terminal)
                self.assertEqual(seen, Observed(True, True, terminal == "eof", "drain-frame+" + terminal))
                self.assertEqual(terminals, ["op-in"])
        seen, _, _, terminals, _ = self._transcript(
            b"F" * 16, stamp, drain=lambda arm: _CTL.pack(_INSTALL, _tag(arm)))
        self.assertEqual(seen, Observed(True, True, False, "unexpected-drain-frame"))
        self.assertEqual(terminals, [])


@unittest.skipUnless(_WINDOWS_CPYTHON, "Windows handle inheritance not exercised on this host")
class WindowsHandleCustody(unittest.TestCase):
    def test_reviewed_handoff_point_denies_wrong_install_and_either_cutoff(self):
        native = _Win(opt_in=True)
        for case in ("exact", "wrong-install", "owner-revoke", "role-revoke"):
            mode = "handoff-wrong-receipt" if case == "wrong-install" else "handoff-reviewed"
            with self.subTest(case=case), native.suspended(mode) as exchange:
                exchange.resume(exchange.pin)
                trial = _HandoffTrial(exchange)
                try:
                    self.assertIs(trial.install(confirmed=True, allow_send=True, allow_original_reply=True),
                                  case != "wrong-install")
                    if case == "owner-revoke":
                        trial.revoke()
                    if case == "role-revoke":
                        self.assertTrue(trial.lease.cancel(exchange, trial.lease._arm).drained)
                    self.assertFalse(trial.take(exchange, trial.projection, _EXACT, _HANDOFF_TEXT + "!"))
                    self.assertIs(trial.take(exchange, trial.projection, _EXACT, _HANDOFF_TEXT), case == "exact")
                    self.assertFalse(trial.take(exchange, trial.projection, _EXACT, _HANDOFF_TEXT))
                    if case in ("exact", "owner-revoke"):
                        self.assertTrue(trial.lease.cancel(exchange, trial.lease._arm).drained)
                    exchange.wait_clean_exit()
                finally:
                    trial.revoke()

    def test_exiting_old_owned_process_cannot_handoff_on_replacement(self):
        native = _Win(opt_in=True)
        with native.suspended("handoff-reviewed") as prior:
            prior.resume(prior.pin)
            retired = _HandoffTrial(prior)
            self.assertTrue(retired.install(confirmed=True, allow_send=True, allow_original_reply=True))
            # The scope cleans up its exact child while it awaits withdrawal.
        try:
            self.assertFalse(retired.take(prior, retired.projection, _EXACT, _HANDOFF_TEXT))
            with native.suspended("handoff-reviewed") as current:
                current.resume(current.pin)
                trial = _HandoffTrial(current)
                try:
                    self.assertTrue(trial.install(confirmed=True, allow_send=True, allow_original_reply=True))
                    self.assertFalse(retired.take(current, retired.projection, _EXACT, _HANDOFF_TEXT))
                    self.assertFalse(trial.take(current, retired.projection, _EXACT, _HANDOFF_TEXT))
                    self.assertTrue(trial.take(current, trial.projection, _EXACT, _HANDOFF_TEXT))
                    self.assertTrue(trial.lease.cancel(current, trial.lease._arm).drained)
                    current.wait_clean_exit()
                finally:
                    trial.revoke()
        finally:
            retired.revoke()

    def test_role_can_be_cut_off_without_proving_drained_despite_clean_exit(self):
        native = _Win(opt_in=True)
        for mode, drained, boundary in (
                ("exact", True, "drain-frame+eof"),
                ("no-drain", False, "empty-drain-eof"),
                ("extra-terminal", False, "drain-frame+extra")):
            with self.subTest(mode=mode), native.suspended(mode) as exchange:
                exchange.resume(exchange.pin)
                lease = _open_role(exchange)
                self.assertIsNotNone(lease)
                arm = lease._arm
                self.assertTrue(lease.active_for(exchange, arm))
                self.assertEqual(lease.cancel(exchange, _other_operation_arm(arm)),
                                 _Cancellation(False, False, "not-current-role"))
                self.assertEqual(lease.cancel(exchange, arm), _Cancellation(True, drained, boundary))
                exchange.wait_clean_exit()
                self.assertFalse(lease.active_for(exchange, arm))
                self.assertEqual(lease.cancel(exchange, arm), _Cancellation(False, False, "not-current-role"))
        with native.suspended("wrong-receipt") as exchange:
            exchange.resume(exchange.pin)
            self.assertIsNone(_open_role(exchange))
            exchange.wait_clean_exit()

    def test_unwithdrawn_role_cannot_cross_owned_process_restart(self):
        native = _Win(opt_in=True)
        with native.suspended("exact") as prior:
            prior.resume(prior.pin)
            retired = _open_role(prior)
            self.assertIsNotNone(retired)
            self.assertTrue(retired.active_for(prior, retired._arm))
            # Leave the child waiting for OP withdrawal. Only the original
            # CreateProcess handle is used by the existing scoped cleanup.
        self.assertFalse(retired.active_for(prior, retired._arm))
        with native.suspended("exact") as current:
            current.resume(current.pin)
            lease = _open_role(current)
            self.assertIsNotNone(lease)
            old_gen, new_gen = _decode(retired._arm).generation, _decode(lease._arm).generation
            self.assertNotEqual(old_gen, new_gen)
            self.assertEqual(retired.cancel(current, retired._arm),
                             _Cancellation(False, False, "not-current-role"))
            self.assertEqual(retired.cancel(prior, retired._arm),
                             _Cancellation(True, False, "owned-role-no-longer-live"))
            self.assertEqual(lease.cancel(current, retired._arm),
                             _Cancellation(False, False, "not-current-role"))
            self.assertEqual(lease.cancel(current, lease._arm), _Cancellation(True, True, "drain-frame+eof"))
            current.wait_clean_exit()

    def test_exact_owned_process_with_private_generation_and_operation_receipts(self):
        native = _Win(opt_in=True)
        for mode, expected in (
                ("exact", Observed(True, True, True, "drain-frame+eof")),
                ("wrong-scope", Observed(False, False, False, "wrong-scope-frame")),
                ("wrong-receipt", Observed(True, False, False, "other-operation-ack")),
                ("short-receipt", Observed(True, False, False, "11-byte-install-eof")),
                ("lost-receipt", Observed(True, False, False, "empty-install-eof")),
                ("no-drain", Observed(True, True, False, "empty-drain-eof")),
                ("extra-terminal", Observed(True, True, False, "drain-frame+extra"))):
            with self.subTest(mode=mode), native.suspended(mode) as owned:
                owned.resume(owned.pin)
                self.assertEqual(_parent(owned), expected)
                owned.wait_clean_exit()

    def test_restart_cannot_reuse_an_old_image_pin_or_numeric_process_claim(self):
        native = _Win(opt_in=True)
        with native.suspended("exact") as first:
            first.resume(first.pin)
            self.assertEqual(_parent(first), Observed(True, True, True, "drain-frame+eof"))
            first.wait_clean_exit()
        denied = _Win(opt_in=True)
        denied._resume = lambda _: self.fail("unexpected resume on stale or numeric claim")
        for stale in (first.pin, 1234):
            with denied.suspended("exact") as owned:
                self.assertEqual(first.pin, owned.pin)
                self.assertIsNot(first.pin, owned.pin)
                with self.assertRaisesRegex(AssertionError, "closed"):
                    first.resume(first.pin)
                with self.assertRaisesRegex(AssertionError, "not this creation"):
                    owned.resume(stale)
                with self.assertRaisesRegex(AssertionError, "spent"):
                    owned.resume(owned.pin)
                self.assertTrue(owned.pending())
        with native.suspended("exact") as restart:
            restart.resume(restart.pin)
            with self.assertRaisesRegex(AssertionError, "out of order"):
                restart.resume(restart.pin)
            self.assertEqual(_parent(restart), Observed(True, True, True, "drain-frame+eof"))
            restart.wait_clean_exit()

    def test_same_path_changed_observation_fails_before_resume(self):
        class ChangedObservation(_Win):
            reads = 0

            @contextmanager
            def _held_image(self, path):
                with super()._held_image(path) as actual:
                    self.reads += 1
                    # Fault injection only after the genuine second file query.
                    # Neither replace nor run any other executable.
                    if self.reads == 2:
                        actual = _Image(actual.path, actual.volume ^ 1, actual.file_id)
                    yield actual

        native = ChangedObservation(opt_in=True)
        native._resume = lambda _: self.fail("unexpected resume on changed image")
        with native.suspended("exact") as owned:
            with self.assertRaisesRegex(AssertionError, "image mismatch"):
                owned.resume(owned.pin)
            self.assertEqual(native.reads, 2)
            with self.assertRaisesRegex(AssertionError, "spent"):
                owned.resume(owned.pin)
            self.assertTrue(owned.pending())

    def test_failure_cleanup_uses_own_suspended_child_handle(self):
        native = _Win(opt_in=True)
        # The child never executes. On return the context has boundedly
        # terminated, waited for, and closed the exact created process.
        with native.suspended("exact") as owned:
            self.assertTrue(owned.pending())
            with self.assertRaisesRegex(AssertionError, "already active"):
                with _Win(opt_in=True).suspended("exact"):
                    self.fail("nested child unexpectedly started")
        with self.assertRaisesRegex(AssertionError, "closed"):
            owned.resume(owned.pin)


if __name__ == "__main__":
    if len(sys.argv) == 7 and sys.argv[1] == "--fixed-win-child":
        _fixed_child(sys.argv[2], tuple(map(int, sys.argv[3:])))
    else:
        require_native = "--require-native" in sys.argv[1:]
        if require_native:
            if not _WINDOWS_CPYTHON:
                raise SystemExit("This acceptance gate requires native Windows CPython; not run.")
            sys.argv.remove("--require-native")
            if any(flag not in ("-v", "--verbose", "-q", "--quiet") for flag in sys.argv[1:]):
                raise SystemExit("Native Windows gate requires the complete default suite; no test selectors.")
        expected = unittest.defaultTestLoader.loadTestsFromModule(sys.modules[__name__]).countTestCases()
        result = unittest.main(exit=False).result
        if require_native and (result.skipped or result.testsRun != expected):
            raise SystemExit("Native Windows acceptance did not run every required test.")
        raise SystemExit(0 if result.wasSuccessful() else 1)

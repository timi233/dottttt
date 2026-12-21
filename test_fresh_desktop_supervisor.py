"""Synthetic contracts only: no Windows, UI, sockets, storage or service."""
import threading
import unittest
from unittest.mock import patch

import windows_fresh_desktop_supervisor as subject
from windows_fresh_desktop_supervisor import FreshDesktopReceipt, FreshDesktopStage as Stage


class Clock:
    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def monotonic(self):
        return self.now

    def sleep(self, delay):
        self.sleeps.append(delay)
        self.now += delay


class Signal:
    def __init__(self, calls, port):
        self.calls, self.port = calls, port

    def _matches_loopback_port(self, port):
        self.calls.append(("match", port))
        return self.port == port


class Runtime:
    def __init__(self, clock, calls):
        self.clock, self.calls = clock, calls
        self.port = 47811
        self.owned = Signal(calls, self.port)
        self.start_error = False
        self.close_error = False
        self.probe_error = False
        self.stopped_at = 0.0
        self.receipt = True

    def start(self):
        self.calls.append("start")
        if self.start_error:
            raise OSError("synthetic startup detail not for display")
        return self.port

    @property
    def signal(self):
        self.calls.append("signal")
        return self.owned

    def request_close(self):
        self.calls.append("close")
        if self.close_error:
            raise RuntimeError("synthetic failure signalling service")
        return False  # The normal dialog may have already requested it.

    def closed_and_stopped(self):
        self.calls.append(("observe", self.clock.now))
        if self.probe_error:
            raise RuntimeError("synthetic observation failure")
        return self.receipt if self.clock.now >= self.stopped_at else False


class FreshDesktopSupervisorTests(unittest.TestCase):
    def setUp(self):
        self.calls, self.clock = [], Clock()
        self.runtime = Runtime(self.clock, self.calls)
        self.supervisor = subject.FreshDesktopSupervisor(
            self.runtime, self.dialog, shutdown_timeout=.05)
        self.enterContext(patch.object(subject, "monotonic", self.clock.monotonic))
        self.enterContext(patch.object(subject, "sleep", self.clock.sleep))

    def dialog(self, port, *, _ordinary_shutdown):
        self.calls.append(("dialog", port, _ordinary_shutdown))

    def test_no_action_before_literal_confirmation(self):
        for unconfirmed in (False, None, 1, "yes", object()):
            self.assertEqual(self.supervisor.run(confirmed=unconfirmed),
                             FreshDesktopReceipt(Stage.NOT_CONFIRMED))
        self.assertEqual((self.calls, self.clock.sleeps), ([], []))

    def test_one_start_passes_its_bound_port_and_exact_signal_then_observes(self):
        p = self.runtime.port
        self.runtime.stopped_at = .03
        self.assertEqual(self.supervisor.run(confirmed=True),
                         FreshDesktopReceipt(Stage.DIALOG_RETURNED, True))
        self.assertEqual(self.calls, ["start", "signal", ("match", p),
                                     ("dialog", p, self.runtime.owned), "close",
                                     ("observe", 0.0), ("observe", .02), ("observe", .04)])
        self.assertEqual(self.clock.sleeps, [.02, .02])
        prior = list(self.calls)
        self.assertEqual(self.supervisor.run(confirmed=True), FreshDesktopReceipt(Stage.ALREADY_ATTEMPTED))
        self.assertEqual(self.calls, prior)

    def test_reentrant_request_from_dialog_never_restarts_or_waits(self):
        seen = []

        def dialog(port, *, _ordinary_shutdown):
            seen.append(self.supervisor.run(confirmed=True))
            self.assertEqual(self.clock.sleeps, [])
            self.assertNotIn("close", self.calls)

        self.supervisor = subject.FreshDesktopSupervisor(self.runtime, dialog)
        self.assertEqual(self.supervisor.run(confirmed=True),
                         FreshDesktopReceipt(Stage.DIALOG_RETURNED, True))
        self.assertEqual(seen, [FreshDesktopReceipt(Stage.ALREADY_ATTEMPTED)])
        self.assertEqual(self.calls.count("start"), 1)

    def test_startup_failure_still_requests_close_but_never_opens_dialog_or_retries(self):
        self.runtime.start_error = True
        self.runtime.stopped_at = 5
        result = self.supervisor.run(confirmed=True)
        self.assertEqual(result, FreshDesktopReceipt(Stage.START_NOT_READY))
        self.assertEqual(self.calls[:3], ["start", "close", ("observe", 0.0)])
        self.assertEqual(self.clock.now, .05)
        self.assertEqual(self.supervisor.run(confirmed=True), FreshDesktopReceipt(Stage.ALREADY_ATTEMPTED))
        self.assertEqual((self.calls.count("start"), self.calls.count("close")), (1, 1))

    def test_invalid_ports_or_missing_mismatched_signal_never_open_dialog(self):
        for port, binding in ((True, True), (0, 0), (65536, 65536),
                              ("47811", "47811"), (47811, None), (47811, 47812)):
            with self.subTest(port=port, binding=binding):
                self.calls.clear()
                runtime = Runtime(self.clock, self.calls)
                runtime.port = port
                runtime.owned = None if binding is None else Signal(self.calls, binding)
                result = subject.FreshDesktopSupervisor(runtime, self.dialog).run(confirmed=True)
                self.assertEqual(result.stage, Stage.START_NOT_READY)
                self.assertTrue(all(not isinstance(call, tuple) or call[0] != "dialog"
                                    for call in self.calls))
                self.assertEqual(self.calls.count("close"), 1)

    def test_dialog_exception_reports_failed_even_if_natural_close_is_proved(self):
        def fail(port, *, _ordinary_shutdown):
            self.dialog(port, _ordinary_shutdown=_ordinary_shutdown)
            raise RuntimeError("synthetic dialog failure")

        self.supervisor = subject.FreshDesktopSupervisor(self.runtime, fail)
        self.assertEqual(self.supervisor.run(confirmed=True), FreshDesktopReceipt(Stage.DIALOG_FAILED, True))
        p = self.runtime.port
        self.assertEqual(self.calls, ["start", "signal", ("match", p), ("dialog", p, self.runtime.owned),
                                     "close", ("observe", 0.0)])

    def test_process_interrupt_propagates_after_natural_close_attempt(self):
        def interrupt(*args, **kwargs):
            raise KeyboardInterrupt

        self.supervisor = subject.FreshDesktopSupervisor(self.runtime, interrupt)
        with self.assertRaises(KeyboardInterrupt):
            self.supervisor.run(confirmed=True)
        self.assertEqual(self.calls[-2:], ["close", ("observe", 0.0)])
        self.assertEqual(self.supervisor.run(confirmed=True), FreshDesktopReceipt(Stage.ALREADY_ATTEMPTED))

    def test_close_and_observation_exceptions_do_not_manufacture_success(self):
        for attribute, observed in (("close_error", False), ("probe_error", True)):
            with self.subTest(attribute=attribute):
                self.calls.clear()
                runtime = Runtime(self.clock, self.calls)
                setattr(runtime, attribute, True)
                result = subject.FreshDesktopSupervisor(runtime, self.dialog).run(confirmed=True)
                self.assertEqual(result, FreshDesktopReceipt(Stage.DIALOG_RETURNED))
                self.assertEqual(("observe", 0.0) in self.calls, observed)
                self.assertEqual(self.calls.count("close"), 1)
        self.assertEqual(self.clock.sleeps, [])

    def test_nonliteral_receipt_cannot_confirm_and_no_observation_after_deadline(self):
        self.runtime.receipt = 1
        self.assertEqual(self.supervisor.run(confirmed=True), FreshDesktopReceipt(Stage.DIALOG_RETURNED))
        self.assertEqual(self.clock.now, .05)
        self.assertEqual(self.calls[-1], ("observe", .05))
        self.assertEqual(self.calls.count("close"), 1)

    def test_receipt_observed_after_deadline_is_not_counted(self):
        def late():
            self.clock.now = .06
            return True

        self.runtime.closed_and_stopped = late
        self.assertEqual(self.supervisor.run(confirmed=True), FreshDesktopReceipt(Stage.DIALOG_RETURNED))
        self.assertEqual(self.clock.sleeps, [])

    def test_wrong_controller_thread_cannot_start_a_service(self):
        errors = []

        def worker():
            try:
                self.supervisor.run(confirmed=True)
            except RuntimeError as error:
                errors.append(str(error))

        t = threading.Thread(target=worker)
        t.start()
        t.join(2)
        self.assertFalse(t.is_alive())
        self.assertEqual(len(errors), 1)
        self.assertEqual(self.calls, [])

    def test_budget_is_finite_positive_and_bounded_before_adapter_access(self):
        for value in (False, 0, -1, 10.01, float("nan"), float("inf"), "2"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                subject.FreshDesktopSupervisor(self.runtime, self.dialog, shutdown_timeout=value)
        self.assertEqual(self.calls, [])

"""Native enrolled abandon: actual synthetic mTLS, SQLite and optional X11."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from dataclasses import replace
import gc
import os
import sqlite3
from threading import Event
import tkinter as tk
import unittest
from unittest.mock import patch

from evidence.mobile.run_enrolled_pairing_provisional_wire import decode_complete
from evidence.mobile.run_native_enrolled_launcher_rehearsal import _click_widget, _pump
from mobile_enrolled_pairing import CONFIRM_ROUTE
from mobile_enrolled_phone_request import PhoneRequestAction as Action, PhoneRequestPhase as Phase
from mobile_native_enrolled_pairing import open_native_enrolled_pairing_dialog
from mobile_readonly_protocol import CLAIM_ROUTE, REDEEM_ROUTE
import test_mobile_enrolled_conversation_scope as fixture


class AbortRecovery(fixture.EnrolledConversationKernel):
    def test_expired_and_stale_only_exact_pending_abandons(self):
        cookie, attempt = self.provisional()
        original = self.pairer._candidate
        pending, _ = self.candidate()
        self.wall[0] = pending[2] + 1
        self.assertIsNone(self.pairer.new_invitation(confirmed=True))
        self.assertFalse(self.pairer.abandon_provisional(original))
        self.assertFalse(self.pairer.abandon_provisional(replace(original), confirmed=True))
        self.assertEqual(self.candidate(), (pending, 0))
        self.assertTrue(self.pairer.abandon_provisional(original, confirmed=True))
        self.assertEqual(self.candidate(), ((None, None, None), 0))
        self.assertIsNone(self.pairer._invite)
        self.assertEqual(self.wire(CONFIRM_ROUTE, attempt, Cookie=cookie), b"")
        fresh, fresh_attempt = self.provisional()
        self.assertNotEqual(fresh_attempt, attempt)
        self.assertFalse(self.pairer.abandon_provisional(original, confirmed=True))
        self.assert_confirmed(self.wire(CONFIRM_ROUTE, fresh_attempt, Cookie=fresh), fresh_attempt)

    def test_real_sqlite_busy_leaves_original_candidate_confirmable(self):
        cookie, attempt = self.provisional()
        original = self.pairer._candidate
        rows = self.candidate()
        errors, perform = [], self.pairer._tx

        @contextmanager
        def watched(*args, **kwargs):
            try:
                with perform(*args, **kwargs) as value:
                    yield value
            except sqlite3.OperationalError as failed:
                errors.append(failed.sqlite_errorcode)
                raise

        with closing(sqlite3.connect(self.sessions._path.as_uri() + "?mode=ro", uri=True,
                                      timeout=0, isolation_level=None)) as reading:
            self.assertEqual(reading.execute("PRAGMA journal_mode").fetchone(), ("delete",))
            reading.execute("BEGIN")
            reading.execute("SELECT pending_until FROM mobile_enrolled_binding").fetchone()
            with patch.object(self.pairer, "_tx", watched):
                self.assertFalse(self.pairer.abandon_provisional(original, confirmed=True))
            self.assertEqual(errors, [sqlite3.SQLITE_BUSY])
            self.assertIs(self.pairer._candidate, original)
            self.assertEqual(self.candidate(), rows)
            self.assertIsNone(self.pairer.new_invitation(confirmed=True))
            reading.rollback()
        self.assert_confirmed(self.wire(CONFIRM_ROUTE, attempt, Cookie=cookie), attempt)
        self.assertFalse(self.pairer.abandon_provisional(original, confirmed=True))
        self.status(cookie, self.select())

    def test_real_enrolled_confirm_loses_to_earlier_abandon(self):
        cookie, attempt = self.provisional()
        original = self.pairer._candidate
        captured, release = Event(), Event()
        actual = self.pairer._gate.capture_request

        def observe(connection, **kwargs):
            verified = actual(connection, **kwargs)
            if verified is not None and verified.action is Action.PAIR_CONFIRM:
                captured.set()
                self.assertTrue(release.wait(2))
            return verified

        with patch.object(self.pairer._gate, "capture_request", observe), ThreadPoolExecutor(1) as pool:
            confirmation = pool.submit(self.wire, CONFIRM_ROUTE, attempt, Cookie=cookie)
            try:
                self.assertTrue(captured.wait(2))
                self.assertTrue(self.pairer.abandon_provisional(original, confirmed=True))
            finally:
                release.set()
            self.assertEqual(confirmation.result(timeout=3), b"")
        self.assertEqual(self.candidate(), ((None, None, None), 0))

    def test_real_committed_confirmation_wins_against_late_abandon(self):
        cookie, attempt = self.provisional()
        original = self.pairer._candidate
        committed, released, entered = Event(), Event(), Event()
        actual = self.pairer._take

        @contextmanager
        def observe(connection, proof, phase):
            if proof.action is Action.PAIR_CONFIRM and phase is Phase.FINALIZATION:
                self.assertIsNotNone(self.pairer._activation)
                committed.set()
                self.assertTrue(released.wait(2))
            with actual(connection, proof, phase) as value:
                yield value

        def abandon():
            entered.set()
            return self.pairer.abandon_provisional(original, confirmed=True)

        with patch.object(self.pairer, "_take", observe), ThreadPoolExecutor(2) as workers:
            confirms = workers.submit(self.wire, CONFIRM_ROUTE, attempt, Cookie=cookie)
            try:
                self.assertTrue(committed.wait(2))
                cancelled = workers.submit(abandon)
                self.assertTrue(entered.wait(1))
            finally:
                released.set()
            self.assert_confirmed(confirms.result(timeout=3), attempt)
            self.assertFalse(cancelled.result(timeout=3))
        self.assertEqual(len(self.active_rows()), 1)


@unittest.skipUnless(os.environ.get("DISPLAY"), "independent synthetic X11 display required")
class NativeRecovery(fixture.EnrolledConversationKernel):
    def test_abandon_expired_provisional_in_panel_and_pair_again_on_same_listener(self):
        automatic_gc = gc.isenabled()
        gc.disable()
        if automatic_gc:
            self.addCleanup(gc.enable)
        self.addCleanup(gc.collect)
        root = tk.Tk()
        root.geometry("470x330+32+30")
        root.update()
        self.addCleanup(root.destroy)

        def panel():
            view = open_native_enrolled_pairing_dialog(enabled=True, parent=root, owner=self.owner,
                                                        listener=self.listener_handle)
            _pump(root, view.winfo_viewable)
            self.addCleanup(view.destroy)
            return view

        original, attempt = self.provisional()
        first = panel()
        self.assertIn("尚未完成", first._state.get())
        _click_widget(root, first._leave)
        reopened = panel()
        self.assertEqual(self.active_rows(), [])
        self.wall[0] = self.candidate()[0][2] + 1
        _pump(root, lambda: "本次配对已失效" in reopened._state.get())
        self.assertTrue(reopened._make_invite.instate(["disabled"]))
        self.assertTrue(reopened._abandon.winfo_viewable())
        _click_widget(root, reopened._abandon)
        self.assertEqual(self.candidate(), ((None, None, None), 0))
        self.assertIn("已放弃这次未完成配对", reopened._notice.get())
        self.assertEqual(reopened._invite.get(), "")
        self.assertEqual(self.wire(CONFIRM_ROUTE, attempt, Cookie=original), b"")
        _click_widget(root, reopened._make_invite)
        new = decode_complete(self.wire(CLAIM_ROUTE, reopened._invite.get()))[1]
        _pump(root, lambda: reopened._desktop_code.get().endswith(new["code"]))
        reopened._phone_code.set(new["code"])
        _click_widget(root, reopened._approve)
        provisional = decode_complete(self.wire(REDEEM_ROUTE, new["claim"]))
        self.assertEqual(provisional[1], {"state":"provisional", "attempt":new["attempt"]})
        fresh = provisional[2][b"set-cookie"].split(b";", 1)[0].decode("ascii")
        self.assert_confirmed(self.wire(CONFIRM_ROUTE, new["attempt"], Cookie=fresh), new["attempt"])
        _pump(root, lambda: "设备已配对" in reopened._state.get())
        self.assertFalse(reopened._abandon.winfo_viewable())
        selected = self.select()
        _click_widget(root, reopened._leave)
        last = panel()
        self.assertIn("设备已配对", last._state.get())
        self.assertFalse(last._abandon.winfo_viewable())
        self.status(fresh, selected)


def load_tests(loader, _, __):
    return unittest.TestSuite([
        AbortRecovery("test_expired_and_stale_only_exact_pending_abandons"),
        AbortRecovery("test_real_sqlite_busy_leaves_original_candidate_confirmable"),
        AbortRecovery("test_real_enrolled_confirm_loses_to_earlier_abandon"),
        AbortRecovery("test_real_committed_confirmation_wins_against_late_abandon"),
        NativeRecovery("test_abandon_expired_provisional_in_panel_and_pair_again_on_same_listener"),
    ])

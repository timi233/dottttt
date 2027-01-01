"""Real loopback TLS with synthetic owners; never call a model or connect a phone."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.client import RemoteDisconnected
from threading import Event
from time import time_ns
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch
from uuid import uuid4

from mobile_first_party_host import (
    HISTORY_BOOTSTRAP_HEADER, HISTORY_BOOTSTRAP_ROUTE, HISTORY_READ_HEADER, HISTORY_READ_ROUTE,
    open_first_party_mobile_host,
)
from mobile_loopback_text_provider import LoopbackMobileTextProvider
import test_mobile_first_party_history_host as wire


def _assert_initial_history_grant(case, controls, phone):
    shown = controls.snapshot(phone)
    before = time_ns() // 1_000_000_000
    permitted = controls.grant(phone, confirmed=True, _shown=shown)
    detail = None
    if not permitted:
        # Outer wall-clock samples are context, not the authority clock or
        # a cause. Never re-read the snapshot or retry the decision to diagnose it.
        after = time_ns() // 1_000_000_000
        span = "same" if before == after else ("advanced" if before < after else "backward")
        state = getattr(shown, "state", None)
        label = state if type(state) is str and state in ("ready", "empty", "shared") else (
            "missing" if shown is None else "unclassified")
        detail = f"initial history grant refused before bootstrap; preview={label}; outer wall-second={span}"
    case.assertTrue(permitted, detail)


class _ReadHandoff:
    """Test-only observations: no payload, identifiers, clock reads or extra requests."""
    def __init__(self, ready, release, original):
        self.ready, self.release, self.original = ready, release, original
        self.phase = "before-gate"

    def __call__(self, sock, target, reply, body):
        if target != HISTORY_READ_ROUTE or reply.status != 200:
            return self.original(sock, target, reply, body)
        self.phase = "waiting-for-release"
        self.ready.set()
        if not self.release.wait(3):
            self.phase = "release-wait-expired"
            raise AssertionError("test egress handoff timed out")
        self.phase = "original-emit-entered"
        try:
            result = self.original(sock, target, reply, body)
        except Exception:
            self.phase = "original-emit-raised"
            raise
        self.phase = "original-emit-returned"
        return result

    @contextmanager
    def observe_disconnect(self):
        try:
            yield
        except RemoteDisconnected as exc:
            # Last observed phase only: a return does not establish delivery.
            exc.add_note("synthetic history handoff at client disconnect: " + self.phase)
            raise


@skipUnless(wire.OPENSSL, "synthetic first-party TLS requires OpenSSL")
class HistoryViewEgress(TestCase):
    setUp = wire.NativeHistoryHostTest.setUp
    post = wire.NativeHistoryHostTest.post
    pair = wire.NativeHistoryHostTest.pair

    def prepare(self):
        self.app.begin_turn(self.thread, str(uuid4()), "桌面上亲自确认的合成记录", _fixed_offline=True)
        host = self.enterContext(open_first_party_mobile_host(
            enabled=True, assistant=self.app, workbench=self.workbench, thread_id=self.thread,
            cert_file=self.cert, key_file=self.key, verify_private_directory=lambda _: True,
            local_model=LoopbackMobileTextProvider("unused", 1, enabled=True), enable_history_view=True))
        phone, cookie = self.pair(host)
        controls = host.history_controls
        _assert_initial_history_grant(self, controls, phone)
        status, info, _ = self.post(host, HISTORY_BOOTSTRAP_ROUTE, {}, cookie=cookie,
                                   extra={HISTORY_BOOTSTRAP_HEADER: "v1"})
        self.assertEqual(status, 200)
        return host, phone, cookie, info["history_proof"]

    def test_revocation_after_materialization_before_actual_tls_egress(self):
        host, phone, cookie, proof = self.prepare()
        ready, release = Event(), Event()
        gated = _ReadHandoff(ready, release, host._server._emit)
        with patch.object(host._server, "_emit", gated), ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(self.post, host, HISTORY_READ_ROUTE, {}, cookie=cookie, extra={HISTORY_READ_HEADER:proof})
            try:
                self.assertTrue(ready.wait(2))
                port = host.history_controls
                self.assertTrue(port.revoke(phone, confirmed=True, _shown=port.snapshot(phone)))
                self.assertTrue(port.grant(phone, confirmed=True, _shown=port.snapshot(phone)))
            finally:
                release.set()
            with gated.observe_disconnect():
                self.assertEqual(future.result(timeout=4), (403, {"status":"denied"}, None))

    def test_source_change_withdraws_bootstrap_and_content_then_owner_can_revoke(self):
        host, phone, cookie, proof = self.prepare()
        with self.app._tx(True):
            self.app._db.execute("UPDATE assistant_messages SET text=? WHERE thread_id=? AND role='user'",
                                 ("修改后的合成记录未获确认", self.thread))
        for path, header, value in [(HISTORY_READ_ROUTE,HISTORY_READ_HEADER,proof),
                                    (HISTORY_BOOTSTRAP_ROUTE,HISTORY_BOOTSTRAP_HEADER,"v1")]:
            self.assertEqual(self.post(host,path,{},cookie=cookie,extra={header:value}),
                             (403, {"status":"denied"}, None))
        view = host.history_controls.snapshot(phone)
        self.assertEqual((view.state, view.messages), ("shared", ()))
        self.assertTrue(host.history_controls.revoke(phone, confirmed=True, _shown=view))

    def test_extra_proof_incorrect_origin_and_unexpected_body_do_not_read(self):
        host, _, cookie, proof = self.prepare()
        for data, extra in [({}, {HISTORY_READ_HEADER:proof,HISTORY_BOOTSTRAP_HEADER:"v1"}),
                            ({"thread_id":self.thread}, {HISTORY_READ_HEADER:proof}),
                            ({}, {HISTORY_READ_HEADER:proof, "Origin":"https://invalid.example"})]:
            self.assertEqual(self.post(host,HISTORY_READ_ROUTE,data,cookie=cookie,extra=extra),
                             (403, {"status":"denied"}, None))


class PreparationDiagnostic(TestCase):
    def test_denial_still_fails_once_without_disclosing_snapshot(self):
        # No host, key, database, or socket: only verify the test diagnostic.
        class Preview:
            state = "not-a-label/private-sentinel"
            def __repr__(self):
                raise AssertionError("must not render a reviewed preview")

        class Ready(Preview):
            state = "ready"

        for shown, times, expected in [
                (Preview(), [1_000_000_000, 2_000_000_000], "unclassified; outer wall-second=advanced"),
                (None, [2_000_000_000, 2_001_000_000], "missing; outer wall-second=same"),
                (Ready(), [2_000_000_000, 1_000_000_000], "ready; outer wall-second=backward")]:
            calls, phone = [], object()
            class Controls:
                def snapshot(self, target):
                    calls.append(("snapshot", target))
                    return shown
                def grant(self, target, *, confirmed, _shown):
                    calls.append(("grant", target, confirmed, _shown))
                    return False
            with patch(__name__ + ".time_ns", side_effect=times), self.assertRaises(AssertionError) as raised:
                _assert_initial_history_grant(self, Controls(), phone)
            self.assertTrue(str(raised.exception).endswith("before bootstrap; preview=" + expected))
            self.assertNotIn("private-sentinel", str(raised.exception))
            self.assertEqual(calls, [("snapshot", phone), ("grant", phone, True, shown)])

class HandoffDiagnostic(TestCase):
    def test_disconnect_preserves_type_and_distinguishes_failure_from_return(self):
        # No socket, auth or response contents. Worker and client failures stay failures.
        for expired, raises, expected in ((True, False, "release-wait-expired"),
                                          (False, True, "original-emit-raised"),
                                          (False, False, "original-emit-returned")):
            with self.subTest(expected=expected):
                ready, release, emit = Mock(), Mock(), Mock()
                release.wait.return_value = not expired
                if raises:
                    emit.side_effect = OSError("synthetic server exception")
                gate = _ReadHandoff(ready, release, emit)
                args = (object(), HISTORY_READ_ROUTE, Mock(status=200), object())
                if expired or raises:
                    with self.assertRaises(AssertionError if expired else OSError) as worker:
                        gate(*args)
                    if raises:
                        self.assertIs(worker.exception, emit.side_effect)
                else:
                    self.assertIs(gate(*args), emit.return_value)
                ready.set.assert_called_once_with()
                release.wait.assert_called_once_with(3)
                if expired:
                    emit.assert_not_called()
                else:
                    emit.assert_called_once_with(*args)
                disconnect = RemoteDisconnected("synthetic client exception")
                with self.assertRaises(RemoteDisconnected) as client, gate.observe_disconnect():
                    raise disconnect
                self.assertIs(client.exception, disconnect)
                self.assertEqual(disconnect.__notes__, ["synthetic history handoff at client disconnect: " + expected])

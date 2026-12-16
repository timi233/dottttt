"""Independent v2 native Withdraw/ordinary view proof on normal loopback traffic."""
from contextlib import closing, contextmanager
import http.client
import json
import sqlite3
from threading import Event
from time import monotonic
import unittest
from unittest.mock import patch

from evidence.mobile.enrolled_relay_independent_fixture import (
    assert_no_relay_plaintext, assert_prepared_no_app_write, assert_ticket, observe_connection_actors,
)
from evidence.mobile.enrolled_text_evidence_fixture import (
    CURRENT_MOBILE_OPERATION, CURRENT_TEXT, snapshot, unchanged, verify_exact_admission,
)
from evidence.mobile.test_enrolled_relay_independent import IndependentRelay
from mobile_desktop_operation_permit import DesktopOperationPermit
from mobile_enrolled_text import REPLY_ROUTE, SEND_ROUTE
from mobile_outbound_client import _ApprovedRoute


class IndependentRelayV2(IndependentRelay):
    def _prepared(self):
        permission = self.relay.allow_send(self.scope, confirmed=True)
        self.assertIsNotNone(permission)
        route = self.wait(self.desktop._selection[1].confirmed_route, "confirmed actual native route")
        self.assertIs(type(route), _ApprovedRoute)
        ready = self.wait(lambda: self._normal(REPLY_ROUTE, {}), "live native SEND ready")
        self.assertEqual(ready[1]["state"], "send_ready")
        self.assertEqual(ready[1]["expires_at"], permission.expires)
        response = self._normal(SEND_ROUTE, {
            "operation_id": CURRENT_MOBILE_OPERATION, "text": CURRENT_TEXT, "grant": ready[1]["grant"]})
        # One ordinary SEND only. Further normal requests are exact READs.
        self.assertIsNotNone(response)
        self.assertEqual(response[:2], (200, {"state": "pending", "operation_id": CURRENT_MOBILE_OPERATION}))
        assert_prepared_no_app_write(self.stores, generation=route.generation)
        return route.generation

    def _queue_native(self):
        own = self.control.prepare_review(operation_id=CURRENT_MOBILE_OPERATION, prompt=CURRENT_TEXT)
        self.assertIsNotNone(own)
        self.assertIsNotNone(self.control.confirm(own, confirmed=True,
                                                 allow_send=True, allow_original_reply=True))
        entry = self.relay.pending_review()
        self.assertEqual((entry.operation_id, entry.prompt), (CURRENT_MOBILE_OPERATION, CURRENT_TEXT))
        self.assertTrue(self.relay.queue(entry, confirmed=True, allow_send=True, allow_original_reply=True))

    def test_withdraw_original_saved_user_before_first_model_http_byte(self):
        actual_gate = DesktopOperationPermit.model_egress
        actual_connect = http.client.HTTPConnection.connect
        reached, advance, checked = Event(), Event(), Event()
        decisions, local_connections = [], []
        probe_port = self.desktop._model._port

        @contextmanager
        def checked_handoff(permit, prompt):
            # This parks immediately *outside* the real native release fence.
            # Product already persisted the user on the original app, and the
            # loopback provider socket is connected, but no HTTP bytes yet.
            self.assertEqual(prompt, CURRENT_TEXT)
            reached.set()
            self.assertTrue(advance.wait(3), "independent ordinary desktop action did not release")
            try:
                with actual_gate(permit, prompt) as can_send:
                    decisions.append(can_send)
                    yield can_send
            finally:
                checked.set()

        def observe_connect(conn):
            answer = actual_connect(conn)
            if conn.host == "127.0.0.1" and conn.port == probe_port:
                local_connections.append(conn.sock.getpeername())
            return answer

        with observe_connection_actors(self.phone.pairing, self.app) as actors, self._observe_distinct_actual_wire() as wires:
            generation = self._prepared()
            provider_packets, _, answered = self.receiver
            with patch.object(DesktopOperationPermit, "model_egress", checked_handoff), \
                 patch.object(http.client.HTTPConnection, "connect", observe_connect):
                try:
                    self._queue_native()
                    self.assertTrue(reached.wait(4), "real model provider did not reach its existing guarded take")
                    self.assertEqual(local_connections, [("127.0.0.1", probe_port)])
                    self.assertTrue(provider_packets.empty())
                    self.assertFalse(answered.is_set())
                    assert_ticket(self.stores, phase="queued", generation=generation)
                    stored = verify_exact_admission(self.stores.app)
                    self.assertEqual((stored["attempts"], stored["state"], stored["assistant_message_id"]),
                                     (1, "running", None))
                    durable_before = snapshot(self.stores.desktop)
                    self.assertTrue(self.owner.revoke(self.scope, confirmed=True))  # Normal local Withdraw.
                    self.assertFalse(self.stage.live())
                    self.assertIsNone(self.relay.pending_review())
                finally:
                    advance.set()
                self.assertTrue(checked.wait(3), "withdrawn worker did not recheck typed permit")
                self.assertEqual(decisions, [False])
                self.assertTrue(self.desktop._stopped.wait(4))
            # After rechecking and returning from real transport, the original
            # user remains durable, but no assistant message or phone result.
            self.assertEqual(snapshot(self.stores.desktop), durable_before)
            self.assertIsNone(self._normal(REPLY_ROUTE, {"operation_id": CURRENT_MOBILE_OPERATION}))
            self.assertTrue(provider_packets.empty())
            self.assertFalse(answered.is_set())
            self.assertEqual(len(local_connections), 1)
            assert_no_relay_plaintext(self.stores)
            self.assertEqual(actors.snapshot()[0], ())
            handset, desktop = wires()
            self.assertEqual(sum(x[0] == SEND_ROUTE and x[1] == CURRENT_MOBILE_OPERATION for x in handset), 1)
            # READY is an original-reply publication preflight, not a
            # model-admission protocol step. This revoked turn had no reply.
            self.assertEqual(desktop, (("poll", CURRENT_MOBILE_OPERATION, "delivery", True),))

        print(json.dumps({"case": "ordinary_native_withdraw_before_model_http",
            "original_user_and_prior_app_rows_preserved": True, "original_assistant_reply_written": False,
            "fresh_phone_original_reply_available": False, "actual_mobile_send_requests": 1,
            "actual_desktop_tls_delivery_ready_publish": [1, 0, 0], "actual_local_tcp_connections": 1,
            "actual_model_http_requests": 0, "actual_model_inference": False}), flush=True)

    def test_ordinary_readonly_desktop_view_during_prepared_status_and_idle_poll(self):
        generation = self._prepared()
        provider_packets, _, answered = self.receiver
        started = monotonic()
        with closing(sqlite3.connect(self.stores.desktop.as_uri() + "?mode=ro", uri=True,
                                      isolation_level=None, timeout=0)) as desktop_view:
            self.assertEqual(desktop_view.execute("PRAGMA journal_mode").fetchone(), ("delete",))
            cursor = desktop_view.execute("SELECT id,title FROM assistant_threads ORDER BY rowid")
            self.assertIsNotNone(cursor.fetchone())  # ordinary list cursor remains unexhausted, shared read only.
            self.assertFalse(desktop_view.in_transaction)
            try:
                observed_before = self.coordinator._seen
                due = monotonic() + .7
                while monotonic() < due and self.coordinator._seen <= observed_before:
                    Event().wait(.012)
                self.assertGreater(self.coordinator._seen, observed_before, "real idle mTLS desktop poll did not finish")
                status = self._normal(REPLY_ROUTE, {"operation_id": CURRENT_MOBILE_OPERATION})
                self.assertIsNotNone(status)
                self.assertEqual(status[:2], (200, {"state": "pending", "operation_id": CURRENT_MOBILE_OPERATION}))
            finally:
                cursor.close()
        self.assertLess(monotonic() - started, 1.2)
        self.assertTrue(self.stage.live())
        assert_prepared_no_app_write(self.stores, generation=generation)
        self.assertTrue(provider_packets.empty())
        self.assertFalse(answered.is_set())
        self.assertTrue(self.owner.revoke(self.scope, confirmed=True))
        self.assertTrue(unchanged(self.stores.app))
        print(json.dumps({"case": "ordinary_readonly_view_while_prepared",
            "normal_existing_list_cursor_overlapped_idle_desktop_poll_and_phone_status": True,
            "app_unchanged": True, "actual_model_http_requests": 0,
            "concurrent_app_writer_or_completion_not_tested": True}), flush=True)


def load_tests(loader, _, __):
    return unittest.TestSuite([
        IndependentRelayV2("test_withdraw_original_saved_user_before_first_model_http_byte"),
        IndependentRelayV2("test_ordinary_readonly_desktop_view_during_prepared_status_and_idle_poll"),
    ])


if __name__ == "__main__":
    unittest.main()

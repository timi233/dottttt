"""Independent actual mTLS-to-mTLS enrolled relay and dual SQLite observation.

Same-host cloud pilot only. The coordinator sees one transient exact prompt
and result. It never becomes a second writer for the desktop app. No actual
model, device, inherited unrelated service, or package is exercised.
"""
from contextlib import contextmanager
from hashlib import sha256
import json
import sqlite3
import ssl
from threading import Lock
import unittest
from unittest.mock import patch

from evidence.mobile.enrolled_relay_independent_fixture import (
    _SOURCE_ONLY_REPLY, assert_actual_input_and_phone_answer, assert_desktop_completed_only_original,
    assert_prepared_no_app_write, assert_ticket, observe_connection_actors, read_only_distinct_stores,
)
from evidence.mobile.enrolled_text_evidence_fixture import (
    CURRENT_MOBILE_OPERATION, CURRENT_TEXT, DESKTOP_TASK, GLOBAL_MEMORY, OTHER_USER, PRIOR_ASSISTANT,
    PRIOR_DESKTOP_OPERATION, PRIOR_USER, Witness, snapshot, unchanged,
)
from evidence.mobile.run_enrolled_pairing_confirm_wire import decode_complete
from evidence.mobile.run_enrolled_text_independent import _FIXED_SYNTHETIC_ANSWER, controlled_http_intake
from evidence.mobile.run_enrolled_text_pre_send_control import fresh_request
from evidence.mobile.test_outbound_transport_acceptance import _der
from mobile_enrolled_pairing import ENROLLED_COOKIE
from mobile_enrolled_pairing_listener import _PairingRelease
from mobile_enrolled_text import REPLY_ROUTE, SEND_ROUTE, TEXT_HEADER
from mobile_outbound_client import _ApprovedRoute
import test_mobile_enrolled_mailbox as bridge


class IndependentRelay(bridge.EnrolledMailbox):
    def setUp(self):
        # Replace only the test fixture's provider bootstrap with another
        # real 127.0.0.1 HTTP server. Product calls, TLS and authority stay real.
        @contextmanager
        def fixed_receiver(_decision):
            with controlled_http_intake(success=True) as (port, real, release, sent):
                self.receiver = (real, release, sent)
                yield port, lambda: None  # This test observes completed socket bytes, not a mock result.
        actual_workbench = bridge.Workbench

        def start_seeded_workbench(path):
            # Freeze genuinely old desktop data BEFORE the independent
            # active TLS polling/approval, not concurrently in test setup.
            work = actual_workbench(path)
            try:
                historical = self.app.begin_turn(self.thread, PRIOR_DESKTOP_OPERATION, PRIOR_USER)
                self.assertTrue(historical["created"])
                claim = self.app.claim_turn(self.thread, PRIOR_DESKTOP_OPERATION)
                self.app.complete_turn(self.thread, PRIOR_DESKTOP_OPERATION, claim["attempt_id"], PRIOR_ASSISTANT)
                self.app.append(self.other, "user", OTHER_USER)
                self.app.save_memory(GLOBAL_MEMORY)
                task = work.new({"expected": 1, "instruction": DESKTOP_TASK})["batch_id"]
                self.independent_snapshot = Witness(self.path, self.thread, self.other, task, snapshot(self.path))
                return work
            except BaseException:
                work.close()
                raise

        with patch.object(bridge, "_synthetic_provider", fixed_receiver),              patch.object(bridge, "Workbench", start_seeded_workbench):
            super().setUp()
        self.assertEqual(_FIXED_SYNTHETIC_ANSWER, _SOURCE_ONLY_REPLY)
        app = self.independent_snapshot
        self.stores = read_only_distinct_stores(app, self.phone.path)
        self.assertTrue(unchanged(app))
        name, found, self.session_secret = self.cookie.partition("=")
        self.assertTrue(found and name == ENROLLED_COOKIE)

    def _normal(self, route, payload):
        return decode_complete(fresh_request(self.phone, route, payload, header=(TEXT_HEADER, "v1"),
                                             cookie=self.session_secret))

    @contextmanager
    def _observe_distinct_actual_wire(self):
        lock, phone_wire, desktop_wire = Lock(), [], []
        original_phone = _PairingRelease.write_once
        original_desk = self.coordinator._desktop
        true_mobile = sha256(_der(self.assets / "phone-client.pem")).digest()
        true_desk = sha256(_der(self.assets / "desktop.pem")).digest()

        def phone(release, response, witness, **fields):
            sent = original_phone(release, response, witness, **fields)
            if sent and release.target in (SEND_ROUTE, REPLY_ROUTE):
                sock = release.connection
                with lock:
                    phone_wire.append((release.target, json.loads(response.body).get("operation_id"),
                        type(sock) is ssl.SSLSocket and sock.server_side and sock.version() == "TLSv1.3"
                        and sock.session_reused is False and sha256(sock.getpeercert(binary_form=True)).digest() == true_mobile))
            return sent

        def desk(sock, action, packet, **fields):
            parsed = original_desk(sock, action, packet, **fields)
            if parsed is not None and parsed.get("operation_id") is not None:
                with lock:
                    desktop_wire.append((action, parsed.get("operation_id"), parsed.get("state"),
                        type(sock) is ssl.SSLSocket and sock.server_side and sock.version() == "TLSv1.3"
                        and sock.session_reused is False and sha256(sock.getpeercert(binary_form=True)).digest() == true_desk))
            return parsed

        def samples():
            with lock:
                return tuple(phone_wire), tuple(desktop_wire)

        with patch.object(_PairingRelease, "write_once", phone), patch.object(self.coordinator, "_desktop", desk):
            yield samples

    def test_two_real_tls_legs_one_original_durable_task_and_ticket(self):
        ready = self.relay.allow_send(self.scope, confirmed=True)
        self.assertIsNotNone(ready)
        route = self.wait(self.desktop._selection[1].confirmed_route, "independent native route observation")
        self.assertIs(type(route), _ApprovedRoute)
        self.assertEqual(route.thread_id, self.thread)
        gen = route.generation  # The separately minted authenticated desktop route, not GUI review nonce.
        observed_http, release_reply, provider_answered = self.receiver
        with observe_connection_actors(self.phone.pairing, self.app) as actors, self._observe_distinct_actual_wire() as wires:
            prompted = self.wait(lambda: self._normal(REPLY_ROUTE, {}), "separate native SEND readiness")
            self.assertEqual(prompted[1]["state"], "send_ready")
            self.assertEqual(prompted[1]["expires_at"], ready.expires)
            self.assertTrue(unchanged(self.stores.app))

            sent = self._normal(SEND_ROUTE, {"operation_id": CURRENT_MOBILE_OPERATION,
                                "text": CURRENT_TEXT, "grant": prompted[1]["grant"]})
            self.assertEqual(sent[:2], (200, {"state": "pending", "operation_id": CURRENT_MOBILE_OPERATION}))
            prepared = assert_prepared_no_app_write(self.stores, generation=gen)
            self.assertTrue(observed_http.empty())
            for actions in wires()[1]:
                self.assertNotEqual(actions[2], "delivery")
            independent = self.control.prepare_review(operation_id=CURRENT_MOBILE_OPERATION, prompt=CURRENT_TEXT)
            self.assertIsNotNone(independent)
            self.assertIsNotNone(self.control.confirm(independent, confirmed=True, allow_send=True,
                                                       allow_original_reply=True))
            draft = self.relay.pending_review()
            self.assertEqual((draft.operation_id, draft.prompt), (CURRENT_MOBILE_OPERATION, CURRENT_TEXT))
            self.assertTrue(self.relay.queue(draft, confirmed=True, allow_send=True, allow_original_reply=True))

            provider_path, payload = observed_http.get(timeout=5)
            self.assertEqual(provider_path, "/v1/chat/completions")
            named = {"operation_id": CURRENT_MOBILE_OPERATION}
            pending = self.wait(lambda: self._normal(REPLY_ROUTE, named), "normal phone read after outbound check")
            self.assertEqual(pending[1], {"state": "pending", **named})
            queued = assert_ticket(self.stores, phase="queued", generation=gen)
            self.assertEqual(queued, prepared | {"phase": "queued"})
            release_reply.set()
            self.assertTrue(provider_answered.wait(3))

            def complete():
                result = self._normal(REPLY_ROUTE, named)
                return result[1] if result and result[1].get("state") == "complete" else None

            body = self.wait(complete, "one actual desktop-published original reply")
            assert_actual_input_and_phone_answer(payload, body)
            self.assertEqual(self._normal(REPLY_ROUTE, named)[1], body)
            self.assertEqual(self._normal(REPLY_ROUTE, {})[1], {"state": "complete", **named})
            assert_ticket(self.stores, phase="queued", generation=gen)
            operation = assert_desktop_completed_only_original(self.stores)

            relay_writes, desktop_writes = actors.snapshot()
            self.assertEqual(relay_writes, ())
            self.assertTrue(any(x[:2] == (sqlite3.SQLITE_INSERT, "assistant_messages") for x in desktop_writes))
            self.assertTrue(any(x[:2] == (sqlite3.SQLITE_INSERT, "assistant_mobile_turn_origins") for x in desktop_writes))
            self.assertEqual(operation["attempts"], 1)
            self.assertTrue(observed_http.empty())
            mobile, desktop = wires()
            self.assertEqual(sum(row[0] == SEND_ROUTE and row[1] == CURRENT_MOBILE_OPERATION for row in mobile), 1)
            self.assertEqual(desktop, (
                ("poll", CURRENT_MOBILE_OPERATION, "delivery", True),
                ("ready", CURRENT_MOBILE_OPERATION, "ready", True),
                ("publish", CURRENT_MOBILE_OPERATION, "accepted", True),
            ))
            self.assertTrue(all(row[2] for row in mobile))
        print(json.dumps({"actual_handset_send_count": 1, "actual_desktop_delivery_ready_publish_count": [1, 1, 1],
                          "distinct_real_mutual_tls_peers": True, "desktop_committed_original_turn_count": 1,
                          "coordinator_ticket_count": 1, "coordinator_attached_app_sql_mutations": 0,
                          "coordinator_plaintext_durable": False, "no_old_messages_in_model_input": True,
                          "same_exact_reply_on_fresh_phone_connections": True,
                          "actual_downstream_synthetic_http_requests": 1,
                          "physical_devices_or_model_or_cross_host": False}), flush=True)


def load_tests(loader, _, __):
    return unittest.TestSuite([IndependentRelay("test_two_real_tls_legs_one_original_durable_task_and_ticket")])


if __name__ == "__main__":
    unittest.main()

"""Independent normal handset TLS -> sealed Linux child TLS acceptance.

Uses existing sealed fixture BOOT/GEN/OP owner flow verbatim. Parent test
observations never provide grants, operation text or answers to the child via
a side channel. The only remote-like provider is a fixed local HTTP fixture.
"""
from contextlib import closing, contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
from threading import Lock
import unittest
from unittest.mock import patch

from assistant_store import AssistantStore
from evidence.mobile.enrolled_relay_independent_fixture import (
    _CHANGES, _SOURCE_ONLY_REPLY, assert_actual_input_and_phone_answer,
    assert_desktop_completed_only_original, assert_no_relay_plaintext,
    assert_prepared_no_app_write, assert_ticket, read_only_distinct_stores,
)
from evidence.mobile.enrolled_text_evidence_fixture import (
    CURRENT_MOBILE_OPERATION, CURRENT_TEXT, DESKTOP_TASK, GLOBAL_MEMORY, OTHER_USER,
    PRIOR_ASSISTANT, PRIOR_DESKTOP_OPERATION, PRIOR_USER, Witness, snapshot, unchanged,
)
from evidence.mobile.run_enrolled_text_independent import _FIXED_SYNTHETIC_ANSWER, controlled_http_intake
from evidence.mobile.test_enrolled_relay_independent import IndependentRelay
from mobile_enrolled_pairing import ENROLLED_COOKIE
from mobile_enrolled_text import REPLY_ROUTE, SEND_ROUTE
from mobile_local_operation_ipc import LocalOperationSupervisor
from server import Workbench
import mobile_local_operation_ipc as op_wire
import test_mobile_enrolled_mailbox_split as fixture


def _owned_app_fd_access(pid, path):
    """Read only the owned process's descriptor flags for the exact synthetic inode."""
    target = path.stat()
    fd_root = Path("/proc") / str(pid) / "fd"
    access = []
    for fd in fd_root.iterdir():
        try:
            actual = fd.stat()
            if (actual.st_dev, actual.st_ino) != (target.st_dev, target.st_ino):
                continue
            # Never read any unrelated FD contents or fdinfo.
            info = (fd_root.parent / "fdinfo" / fd.name).read_text(encoding="ascii")
        except FileNotFoundError:
            continue  # own process closes an irrelevant descriptor while observing.
        flags = next(line for line in info.splitlines() if line.startswith("flags:"))
        access.append(int(flags.split()[1], 8) & os.O_ACCMODE)
    return tuple(access)


class IndependentSplit(fixture.EnrolledMailboxSplit):
    _normal = IndependentRelay._normal
    _observe_distinct_actual_wire = IndependentRelay._observe_distinct_actual_wire

    def _start_exact(self, *, lost_install=False):
        native_open = fixture.open_split_enrolled_conversation_owner
        native_launch = fixture.Popen
        created = []

        @contextmanager
        def selected_fixed_provider(_decision):
            with controlled_http_intake(success=True) as (port, observed, release, answered):
                self.observed_http, self.release_http, self.http_answered = observed, release, answered
                yield port, lambda: None  # Real HTTP observed independently; no mocked handler.

        def open_after_old_data(**options):
            # Populate genuinely historical data before secure child launch.
            # This is the ONLY desktop fixture seeding in the parent.
            path = options["workspace_db"]
            with closing(AssistantStore(path)) as assistant, closing(Workbench(path)) as work:
                old = assistant.begin_turn(self.thread, PRIOR_DESKTOP_OPERATION, PRIOR_USER)
                self.assertTrue(old["created"])
                claim = assistant.claim_turn(self.thread, PRIOR_DESKTOP_OPERATION)
                assistant.complete_turn(self.thread, PRIOR_DESKTOP_OPERATION, claim["attempt_id"], PRIOR_ASSISTANT)
                assistant.append(self.other, "user", OTHER_USER)
                assistant.save_memory(GLOBAL_MEMORY)
                task = work.new({"expected": 1, "instruction": DESKTOP_TASK})["batch_id"]
                self.independent = Witness(path, self.thread, self.other, task, snapshot(path))
            return native_open(**options)

        def track_child(*args, **kwargs):
            process = native_launch(*args, **kwargs)
            created.append(process)
            return process

        with patch.object(fixture, "_synthetic_provider", selected_fixed_provider), \
             patch.object(fixture, "open_split_enrolled_conversation_owner", open_after_old_data), \
             patch.object(fixture, "Popen", track_child):
            self.start(drop_ack=lost_install)
        self.assertEqual(len(created), 1)
        self.desktop_child = created[0]
        self.assertNotEqual(self.desktop_child.pid, os.getpid())
        self.assertIsNone(self.desktop_child.poll())
        self.assertIsNone(self.owner._app)
        self.assertIsNone(self.owner._work)
        self.stores = read_only_distinct_stores(self.independent, self.phone.path)
        self.assertTrue(unchanged(self.independent))
        name, found, self.session_secret = self.cookie.partition("=")
        self.assertTrue(found and name == ENROLLED_COOKIE)
        self.assertEqual(_SOURCE_ONLY_REPLY, _FIXED_SYNTHETIC_ANSWER)
        self.control = self.relay._operation_control
        self.assertIs(type(self.control), LocalOperationSupervisor)
        self.generation = self.relay._stage_handle._service._scope["generation"]
        self._assert_os_writer_split()

    def _assert_os_writer_split(self):
        parent = _owned_app_fd_access(os.getpid(), self.stores.desktop)
        child = _owned_app_fd_access(self.desktop_child.pid, self.stores.desktop)
        self.assertTrue(all(access == os.O_RDONLY for access in parent))
        self.assertIn(os.O_RDWR, child)

    def _admit_prepared_once(self):
        local = self.relay.allow_send(self.scope, confirmed=True)
        self.assertIsNotNone(local)
        ready = self.wait(lambda: self._normal(REPLY_ROUTE, {}), "ordinary available SEND selection")
        self.assertEqual(ready[1]["state"], "send_ready")
        accepted = self._normal(SEND_ROUTE, {
            "operation_id": CURRENT_MOBILE_OPERATION, "text": CURRENT_TEXT, "grant": ready[1]["grant"]})
        self.assertIsNotNone(accepted)
        self.assertEqual(accepted[:2], (200, {"state": "pending", "operation_id": CURRENT_MOBILE_OPERATION}))
        prepared = assert_prepared_no_app_write(self.stores, generation=self.generation)
        self.assertTrue(self.observed_http.empty())
        wanted = self.relay.pending_review()
        self.assertEqual((wanted.operation_id, wanted.prompt), (CURRENT_MOBILE_OPERATION, CURRENT_TEXT))
        return prepared, wanted

    @contextmanager
    def _guard_parent_app_read_only(self):
        actual = self.phone.pairing._tx
        lock = Lock()
        writes, watched_fds = [], []

        @contextmanager
        def wrapped(*args, **kwargs):
            with actual(*args, **kwargs) as context:
                db, _ = context
                if kwargs.get("app") is self.owner:
                    # One snapshot while the real parent SQLite attachment
                    # is held. It must have no writable handle of this inode.
                    if not watched_fds:
                        fds = _owned_app_fd_access(os.getpid(), self.stores.desktop)
                        self.assertTrue(fds and all(x == os.O_RDONLY for x in fds))
                        watched_fds.append(fds)
                    def see(code, name, column, schema, _origin):
                        if schema == "app" and code in _CHANGES:
                            with lock:
                                writes.append((code, name, column))
                        return sqlite3.SQLITE_OK
                    db.set_authorizer(see)
                yield context

        with patch.object(self.phone.pairing, "_tx", wrapped):
            yield writes, watched_fds

    @contextmanager
    def _observe_parent_op(self):
        # Install before the parent OP receive thread begins. The actual
        # separate child process is not patched and owns its typed gate.
        original_send, original_read = op_wire._send, op_wire._packet
        sent, received, lock = [], [], Lock()

        def send(sock, frame):
            done = original_send(sock, frame)
            if done:
                with lock:
                    sent.append((sock, frame))
            return done

        def receive(sock, deadline, running, *, limit):
            record = original_read(sock, deadline, running, limit=limit)
            if record is not None:
                with lock:
                    received.append((sock, record))
            return record

        def snapshot_wire(control):
            with lock:
                offered = tuple(record for sock, record in sent if sock is control._sock)
                answers = tuple(record for sock, record in received if sock is control._sock)
            return offered, answers

        with patch.object(op_wire, "_send", send), patch.object(op_wire, "_packet", receive):
            yield snapshot_wire

    def _queue(self, review):
        return self.relay.queue(review, confirmed=True, allow_send=True, allow_original_reply=True)

    def test_live_real_child_one_parent_ack_one_original_reply_on_reconnect_then_drain(self):
        with self._observe_parent_op() as marker:
            self._start_exact()
            with self._guard_parent_app_read_only() as owner_audit, self._observe_distinct_actual_wire() as wires:
                prepared, wanted = self._admit_prepared_once()
                self.assertTrue(self._queue(wanted))
                outgoing, response = marker(self.control)
                self.assertEqual(len(outgoing), 1)
                exact = op_wire._decode(outgoing[0])
                self.assertEqual(exact.operation_id, CURRENT_MOBILE_OPERATION)
                self.assertEqual(exact.generation, self.generation)
                finger = op_wire._tag(outgoing[0])
                self.assertEqual(response, (op_wire._CTL.pack(op_wire._INSTALL, finger),))
                name, payload = self.observed_http.get(timeout=5)
                self.assertEqual(name, "/v1/chat/completions")
                self.assertIsNotNone(self._normal(REPLY_ROUTE, {"operation_id": CURRENT_MOBILE_OPERATION}))
                queued = assert_ticket(self.stores, phase="queued", generation=self.generation)
                self.assertEqual(queued, prepared | {"phase": "queued"})
                self._assert_os_writer_split()
                self.release_http.set()
                self.assertTrue(self.http_answered.wait(3))

                def full():
                    doc = self._normal(REPLY_ROUTE, {"operation_id": CURRENT_MOBILE_OPERATION})
                    return doc[1] if doc and doc[1].get("state") == "complete" else None

                answer = self.wait(full, "one child-owned exact original reply after phone reconnect")
                assert_actual_input_and_phone_answer(payload, answer)
                self.assertEqual(full(), answer)
                self.assertEqual(self._normal(REPLY_ROUTE, {})[1],
                                 {"state": "complete", "operation_id": CURRENT_MOBILE_OPERATION})
                assert_desktop_completed_only_original(self.stores)
                self.assertTrue(self.observed_http.empty())
                self.assertEqual(owner_audit[0], [])
                self.assertTrue(owner_audit[1])
                phone, desk = wires()
                self.assertEqual(sum(x[0] == SEND_ROUTE for x in phone), 1)
                self.assertTrue(all(x[2] for x in phone))
                self.assertEqual(desk, (("poll", CURRENT_MOBILE_OPERATION, "delivery", True),
                                        ("ready", CURRENT_MOBILE_OPERATION, "ready", True),
                                        ("publish", CURRENT_MOBILE_OPERATION, "accepted", True)))
            self.assertTrue(self.relay.retire_inherited(confirmed=True))
            sent, recv = marker(self.control)
            self.assertEqual(sent, (outgoing[0], op_wire._CTL.pack(op_wire._REVOKE, finger)))
            self.assertEqual(recv, (op_wire._CTL.pack(op_wire._INSTALL, finger),
                                    op_wire._CTL.pack(op_wire._DRAINED, finger)))
            self.assertIsNone(full())
            self.send(b"exit")
            self.assertEqual(self.desktop_child.wait(timeout=5), 0)
            assert_desktop_completed_only_original(self.stores)
        print(json.dumps({"separate_actual_child_pid": True, "only_child_app_inode_readwrite": True,
                          "parent_sqlite_app_mutations": 0, "one_exact_real_operation_ack_and_drain": True,
                          "actual_handset_send": 1, "desktop_delivery_ready_publish": [1, 1, 1],
                          "actual_fixed_http_inputs": 1, "original_task_committed_once": True,
                          "exact_original_reply_fresh_tls_read": True,
                          "real_model_or_physical_device_or_cross_host": False}), flush=True)

    def _verify_clean_control_cut(self, *, installed_then_closed):
        with self._observe_parent_op() as marker:
            self._start_exact(lost_install=installed_then_closed)
            with self._guard_parent_app_read_only() as owner_audit, self._observe_distinct_actual_wire() as wires:
                before, review = self._admit_prepared_once()
                if not installed_then_closed:
                    self.control.close()   # Parent normally closes the existing one-use local operation channel.
                self.assertFalse(self._queue(review))
                if installed_then_closed:
                    # Only a child-side test timing marker, NOT an operator
                    # grant or a substitute for receiving a real kernel ACK.
                    self.receive(b"receipt-cut")
                self.assertFalse(self.stage.live())
                self.assertFalse(self.relay.retire_inherited(confirmed=True))
                self.assertEqual(marker(self.control)[1], ())
                sent = marker(self.control)[0]
                if installed_then_closed:
                    self.assertEqual(len(sent), 1)
                    self.assertEqual(op_wire._decode(sent[0]).operation_id, CURRENT_MOBILE_OPERATION)
                else:
                    self.assertEqual(sent, ())
                self.assertIsNone(self._normal(REPLY_ROUTE, {"operation_id": CURRENT_MOBILE_OPERATION}))
                self.assertEqual(assert_ticket(self.stores, phase="prepared", generation=self.generation), before)
                self.assertTrue(unchanged(self.stores.app))
                self.assertTrue(self.observed_http.empty())
                self.assertFalse(self.http_answered.is_set())
                self.assertEqual(owner_audit[0], [])
                phone, desk = wires()
                self.assertEqual(sum(x[0] == SEND_ROUTE for x in phone), 1)
                self.assertEqual(desk, ())
            self.send(b"exit")
            self.assertEqual(self.desktop_child.wait(timeout=5), 0)
            self.assertTrue(unchanged(self.stores.app))
            self.assertTrue(self.observed_http.empty())
            assert_no_relay_plaintext(self.stores)
        print(json.dumps({"normal_control_close": "after_child_install_before_receipt" if installed_then_closed
                          else "before_initial_offer", "genuine_operation_ack": False, "drained_ack": False,
                          "actual_handset_send": 1, "relay_metadata_only_prepared_ticket": True,
                          "desktop_delivery": 0, "app_rows_changed": False, "actual_fixed_http_inputs": 0,
                          "automatic_local_fallback_or_reexecution": False}), flush=True)

    def test_normal_close_of_existing_control_before_offer_no_fallback(self):
        self._verify_clean_control_cut(installed_then_closed=False)

    def test_normal_child_close_between_exact_install_and_ack_no_fallback(self):
        self._verify_clean_control_cut(installed_then_closed=True)


def load_tests(loader, _, __):
    return unittest.TestSuite([
        IndependentSplit("test_live_real_child_one_parent_ack_one_original_reply_on_reconnect_then_drain"),
        IndependentSplit("test_normal_close_of_existing_control_before_offer_no_fallback"),
        IndependentSplit("test_normal_child_close_between_exact_install_and_ack_no_fallback"),
    ])


if __name__ == "__main__":
    unittest.main()

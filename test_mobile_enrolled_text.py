"""Real mutually authenticated handset wire and synthetic local HTTP model only."""
from contextlib import contextmanager, closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import socket
import sqlite3
import ssl
from threading import Event, Thread
from time import monotonic, sleep
import unittest
from unittest.mock import patch
from uuid import uuid4

from assistant_store import AssistantStore
from mobile_enrolled_pairing_listener import _PairingRelease
from mobile_enrolled_phone_request import PhoneRequestPhase as Phase
from mobile_enrolled_text import (
    _EnrolledEgress, open_enrolled_text_channel, REPLY_ROUTE, SEND_ROUTE, TEXT_HEADER,
)
from mobile_loopback_text_provider import LoopbackMobileTextProvider
import test_mobile_enrolled_conversation_scope as fixture


_ANSWER = "Synthetic local provider: 原任务已处理，未调用任何工具。"
_PROMPT = "仅发送当前一条：下午三点提醒内容请只给一句建议。"


class _Synthetic(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), _ModelHandler)
        self.begin, self.finish = Event(), Event()
        self.requests = []
        self.thread = Thread(target=self.serve_forever, kwargs={"poll_interval": .02}, daemon=True)
        self.thread.start()

    def close(self):
        self.finish.set()
        self.shutdown()
        self.server_close()
        self.thread.join(2)


class _ModelHandler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        size = int(self.headers["Content-Length"])
        self.server.requests.append((self.path, json.loads(self.rfile.read(size))))
        self.server.begin.set()
        if not self.server.finish.wait(3):
            return
        doc = {"choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": _ANSWER}}]}
        wire = json.dumps(doc, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(wire)))
        self.end_headers()
        try:
            self.wfile.write(wire)
        except OSError:
            pass


class EnrolledTextKernel(fixture.EnrolledConversationKernel):
    def setUp(self):
        super().setUp()
        self.assistant.append(self.selected["id"], "assistant", "Prior response must not reach the model.")
        self.assistant.append(self.other["id"], "user", "Other conversation must not reach the model.")
        self.assistant.save_memory("Stored memory must not reach the model.")
        self.synthetic = _Synthetic()
        self.addCleanup(self.synthetic.close)
        self.provider = LoopbackMobileTextProvider("fixture-only", self.synthetic.server_port,
                                                  enabled=True, timeout_seconds=4)
        self.editor_grant = None
        self.channel = open_enrolled_text_channel(enabled=True, confirmed=True, owner=self.owner,
                                                  local_model=self.provider)
        self.assertIsNotNone(self.channel)
        self.addCleanup(self.channel.close)
        self.cookie = self.confirm()
        self.conversation = self.select()

    def activate(self):
        permit = self.channel.allow_send(self.conversation, confirmed=True)
        self.assertIsNotNone(permit)
        ready = self.state(self.text_wire(REPLY_ROUTE, {}))
        self.assertEqual(ready, {"state": "send_ready", "expires_at": permit.expires, "grant": permit.selector})
        self.editor_grant = ready["grant"]
        return permit

    def text_wire(self, route, payload, *, cert=None, **headers):
        if route == SEND_ROUTE and self.editor_grant is not None and "grant" not in payload:
            payload = payload | {"grant": self.editor_grant}
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        return self.boot(self.cookie, body=body, cert=cert, path=route,
                         **({fixture.ENROLLED_BOOTSTRAP_HEADER: None, TEXT_HEADER: "v1"} | headers))

    def boot(self, cookie, *, body=b"{}", cert=None, path=fixture.ENROLLED_BOOTSTRAP_ROUTE, **overrides):
        headers = ({"Host": self.endpoint.authority, "Origin": self.endpoint.origin,
                    "Content-Type": "application/json", "Content-Length": str(len(body)),
                    "Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "same-origin",
                    "Sec-Fetch-Dest": "empty", "Connection": "close", "Cookie": cookie,
                    fixture.ENROLLED_BOOTSTRAP_HEADER: "v1"} | overrides)
        request = (f"POST {path} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in headers.items()
                    if v is not None) + "\r\n").encode("ascii") + body
        response = bytearray()
        with closing(self.connection(cert or self.client, self.host)) as conn:
            conn.sendall(request)
            while len(response) < 12_000:
                try:
                    got = conn.recv(12_000 - len(response))
                except (ConnectionResetError, ssl.SSLEOFError):
                    break
                if not got:
                    break
                response += got
        return bytes(response)

    def state(self, wire):
        head, sep, body = wire.partition(b"\r\n\r\n")
        self.assertTrue(head.startswith(b"HTTP/1.1 200 OK\r\n"), wire)
        self.assertTrue(sep)
        self.assertNotIn(b"Set-Cookie", head)
        return json.loads(body)

    def tasks(self):
        with closing(sqlite3.connect(self.app_path)) as db:
            return db.execute("""SELECT t.id,t.thread_id,t.state,t.attempts,m.text
                FROM assistant_turn_operations t JOIN assistant_messages m ON t.user_message_id=m.id
                JOIN assistant_mobile_turn_origins b ON b.operation_id=t.id ORDER BY t.rowid""").fetchall()

    def wait_result(self, op):
        end = monotonic() + 5
        while monotonic() < end:
            got = self.text_wire(REPLY_ROUTE, {"operation_id": op})
            if got:
                data = self.state(got)
                if data["state"] == "complete":
                    return data
            sleep(.02)
        self.fail("no real complete original reply from opted-in loopback provider")

    def test_text_positive_reconnect_same_original_turn_no_history_or_duplicate(self):
        op = str(uuid4())
        body = {"operation_id": op, "text": _PROMPT}
        self.assertEqual(self.text_wire(SEND_ROUTE, body), b"")
        self.assertEqual(self.text_wire(REPLY_ROUTE, {}), b"")
        self.assertEqual(self.tasks(), [])
        self.assertIsNone(self.channel.allow_send(self.conversation))
        self.assertEqual(self.channel.snapshot(self.conversation), "off")
        self.activate()
        self.assertEqual(self.channel.snapshot(self.conversation), "available")
        self.assertEqual(self.text_wire(SEND_ROUTE, body, cert=self.probe), b"")
        self.assertEqual(self.text_wire(SEND_ROUTE, body | {"thread_id": self.other["id"]}), b"")
        self.assertEqual(self.text_wire(SEND_ROUTE, body | {"prior": ["forbidden"]}), b"")
        self.assertEqual(self.text_wire(SEND_ROUTE, body, Cookie="other=bad"), b"")
        sent = self.state(self.text_wire(SEND_ROUTE, body))
        self.assertEqual(sent, {"state": "pending", "operation_id": op})
        self.assertTrue(self.synthetic.begin.wait(2))
        self.assertEqual(self.channel.snapshot(self.conversation), "used")
        self.assertEqual(self.text_wire(SEND_ROUTE, body), b"")
        self.assertEqual(self.text_wire(SEND_ROUTE, body | {"operation_id": str(uuid4())}), b"")
        self.assertEqual(self.text_wire(REPLY_ROUTE, {"operation_id": str(uuid4())}), b"")
        self.assertEqual(self.state(self.text_wire(REPLY_ROUTE, {}))["operation_id"], op)
        self.synthetic.finish.set()
        expected = {"state": "complete", "operation_id": op, "text": _ANSWER}
        self.assertEqual(self.wait_result(op), expected)
        self.assertEqual(self.state(self.text_wire(REPLY_ROUTE, {})), {"state": "complete", "operation_id": op})
        self.assertEqual(self.tasks(), [(op, self.selected["id"], "complete", 1, _PROMPT)])
        self.assertEqual(len(self.synthetic.requests), 1)
        path, doc = self.synthetic.requests[0]
        self.assertEqual(path, "/v1/chat/completions")
        self.assertEqual([m["role"] for m in doc["messages"]], ["system", "user"])
        self.assertEqual(doc["messages"][1], {"role": "user", "content": _PROMPT})
        self.assertNotIn("tools", doc)
        self.assertEqual(self.assistant.history(self.selected["id"])[-1]["text"], _ANSWER)
        self.assertEqual(len(self.assistant.history(self.other["id"])), 1)

    def test_text_lost_send_receipt_durable_same_operation_recovers(self):
        self.activate()
        op = str(uuid4())
        body = {"operation_id": op, "text": _PROMPT}
        original = _PairingRelease.write_once
        sent = []

        def lose(release, reply, witness, **kwargs):
            if release.target == SEND_ROUTE:
                sent.extend(self.tasks())
                release.connection.shutdown(socket.SHUT_RDWR)
            return original(release, reply, witness, **kwargs)

        with patch.object(_PairingRelease, "write_once", lose):
            self.assertEqual(self.text_wire(SEND_ROUTE, body), b"")
        self.assertEqual(sent, [(op, self.selected["id"], "pending", 0, _PROMPT)])
        self.assertTrue(self.synthetic.begin.wait(2))
        self.synthetic.finish.set()
        self.assertEqual(self.wait_result(op)["text"], _ANSWER)
        self.assertEqual(len(self.tasks()), 1)
        self.assertEqual(len(self.synthetic.requests), 1)

    def test_text_revoke_before_real_provider_offer_means_no_payload(self):
        permit = self.activate()
        arrived, resume = Event(), Event()
        original = _EnrolledEgress.model_egress

        @contextmanager
        def paused(egress, prompt):
            arrived.set()
            if not resume.wait(3):
                self.fail("test did not release checked offer")
            with original(egress, prompt) as live:
                yield live

        op = str(uuid4())
        with patch.object(_EnrolledEgress, "model_egress", paused):
            self.state(self.text_wire(SEND_ROUTE, {"operation_id": op, "text": _PROMPT}))
            self.assertTrue(arrived.wait(2))
            self.assertTrue(self.channel.revoke_send(permit, confirmed=True))
            resume.set()
            self.channel._worker.join(2)
        self.assertFalse(self.channel._worker.is_alive())
        self.assertEqual(self.synthetic.requests, [])
        self.assertEqual(self.text_wire(REPLY_ROUTE, {}), b"")
        self.assertEqual(self.tasks(), [(op, self.selected["id"], "running", 1, _PROMPT)])
        self.assertEqual(self.assistant.history(self.selected["id"])[-1]["text"], _PROMPT)

    def test_text_revoke_after_provider_receives_drops_late_reply(self):
        permit = self.activate()
        op = str(uuid4())
        self.state(self.text_wire(SEND_ROUTE, {"operation_id": op, "text": _PROMPT}))
        self.assertTrue(self.synthetic.begin.wait(2))
        self.assertTrue(self.channel.revoke_send(permit, confirmed=True))
        self.synthetic.finish.set()
        self.channel._worker.join(2)
        self.assertFalse(self.channel._worker.is_alive())
        self.assertEqual(len(self.synthetic.requests), 1)
        self.assertEqual(self.text_wire(REPLY_ROUTE, {"operation_id": op}), b"")
        self.assertEqual(self.assistant.history(self.selected["id"])[-1]["text"], _PROMPT)
        self.assertEqual(self.tasks(), [(op, self.selected["id"], "running", 1, _PROMPT)])

    def test_text_reply_revocation_between_takes_withholds_already_saved_result(self):
        self.activate()
        op = str(uuid4())
        self.state(self.text_wire(SEND_ROUTE, {"operation_id": op, "text": _PROMPT}))
        self.assertTrue(self.synthetic.begin.wait(2))
        self.synthetic.finish.set()
        self.assertEqual(self.wait_result(op)["text"], _ANSWER)
        current = self.pairer._take
        results = []

        @contextmanager
        def after_check(connection, proof, phase):
            if phase is Phase.FINALIZATION:
                with closing(sqlite3.connect(self.sessions._path, isolation_level=None)) as writer:
                    results.append(writer.execute("DELETE FROM mobile_enrolled_text_permission").rowcount)
            with current(connection, proof, phase) as live:
                yield live

        with patch.object(self.pairer, "_take", after_check):
            self.assertEqual(self.text_wire(REPLY_ROUTE, {"operation_id": op}), b"")
        self.assertEqual(results, [1])
        self.assertEqual(self.text_wire(REPLY_ROUTE, {}), b"")
        self.assertEqual(self.tasks(), [(op, self.selected["id"], "complete", 1, _PROMPT)])

    def test_text_replacement_scope_needs_explicit_permission_and_cannot_read_old_result(self):
        self.activate()
        op = str(uuid4())
        self.state(self.text_wire(SEND_ROUTE, {"operation_id": op, "text": _PROMPT}))
        self.assertTrue(self.synthetic.begin.wait(2))
        self.synthetic.finish.set()
        self.assertEqual(self.wait_result(op)["text"], _ANSWER)
        self.channel._worker.join(2)
        replacement = self.select(self.other["id"])
        self.assertEqual(self.text_wire(REPLY_ROUTE, {}), b"")
        permit = self.channel.allow_send(replacement, confirmed=True)
        self.assertIsNotNone(permit)
        self.assertEqual(self.text_wire(REPLY_ROUTE, {"operation_id": op}), b"")
        # Real stale editor: target changed; even a fresh new UUID may not
        # forward the old draft to the replacement permission's conversation.
        fresh = self.state(self.text_wire(REPLY_ROUTE, {}))
        self.assertEqual(fresh["grant"], permit.selector)
        self.assertNotEqual(fresh["grant"], self.editor_grant)
        self.assertEqual(self.text_wire(SEND_ROUTE, {"operation_id": str(uuid4()), "text": _PROMPT}), b"")
        self.editor_grant = fresh["grant"]
        self.assertEqual(self.text_wire(SEND_ROUTE, {"operation_id": op, "text": _PROMPT}), b"")
        self.assertEqual(self.tasks(), [(op, self.selected["id"], "complete", 1, _PROMPT)])
        second, chosen = str(uuid4()), "新授权下手动在另一会话单独发送。"
        self.state(self.text_wire(SEND_ROUTE, {"operation_id": second, "text": chosen}))
        self.assertEqual(self.wait_result(second)["text"], _ANSWER)
        self.assertEqual(self.tasks(), [(op, self.selected["id"], "complete", 1, _PROMPT),
                                        (second, self.other["id"], "complete", 1, chosen)])

    def test_text_app_shared_reader_after_actual_offer_does_not_discard_model_socket(self):
        self.activate()
        with closing(sqlite3.connect(self.app_path)) as inspect:
            self.assertEqual(inspect.execute("PRAGMA journal_mode").fetchone(), ("delete",))
        readers = []
        escaped = Event()
        write, egress = socket.socket.send, _EnrolledEgress.model_egress

        def reserve_after_offer(sock, data, *flags):
            actual = write(sock, data, *flags)
            if data.startswith(b"POST /v1/chat/completions HTTP/1.1"):
                self.assertEqual(actual, len(data))
                reader = sqlite3.connect(self.app_path, isolation_level=None, timeout=0, check_same_thread=False)
                reader.execute("BEGIN")
                self.assertEqual(reader.execute("SELECT count(*) FROM assistant_mobile_turn_origins").fetchone(), (1,))
                readers.append(reader)
            return actual

        @contextmanager
        def mark_released(permit, text):
            with egress(permit, text) as live:
                yield live
            escaped.set()

        op = str(uuid4())
        try:
            with patch.object(socket.socket, "send", reserve_after_offer), \
                 patch.object(_EnrolledEgress, "model_egress", mark_released):
                self.state(self.text_wire(SEND_ROUTE, {"operation_id": op, "text": _PROMPT}))
                self.assertTrue(self.synthetic.begin.wait(2))
                self.assertTrue(escaped.wait(2), "read-only egress incorrectly required a post-send COMMIT")
                self.assertEqual(len(readers), 1)
        finally:
            for reader in readers:
                reader.close()
        self.synthetic.finish.set()
        self.assertEqual(self.wait_result(op)["text"], _ANSWER)
        self.assertEqual(len(self.synthetic.requests), 1)

    def _busy_completion(self, *, revoke):
        permission = self.activate()
        op = str(uuid4())
        self.state(self.text_wire(SEND_ROUTE, {"operation_id": op, "text": _PROMPT}))
        self.assertTrue(self.synthetic.begin.wait(2))
        original = AssistantStore.complete_mobile_model_turn
        lock_held = Event()
        attempted, succeeded = [], []

        def observed(store, thread, operation, attempt_id, reply, **kwargs):
            try:
                result = original(store, thread, operation, attempt_id, reply, **kwargs)
            except sqlite3.OperationalError as exc:
                attempted.append((attempt_id, reply, exc.sqlite_errorcode))
                lock_held.set()
                raise
            succeeded.append(attempt_id)
            return result

        with closing(sqlite3.connect(self.app_path, isolation_level=None)) as ordinary:
            cursor = ordinary.execute("SELECT rowid,text FROM assistant_messages ORDER BY rowid")
            self.assertIsNotNone(cursor.fetchone())
            # The ordinary cursor is not exhausted and keeps an actual
            # SQLite rollback-journal SHARED lock (no explicit BEGIN).
            with patch.object(AssistantStore, "complete_mobile_model_turn", observed):
                self.synthetic.finish.set()
                self.assertTrue(lock_held.wait(2), "real model result write did not encounter actual SQLite BUSY")
                if revoke:
                    self.assertTrue(self.channel.revoke_send(permission, confirmed=True))
                else:
                    sleep(.08)  # At least one result-only retry sees the same ordinary reader.
                cursor.close()
                ordinary.close()
                self.channel._worker.join(3)
        self.assertFalse(self.channel._worker.is_alive())
        self.assertTrue(attempted)
        self.assertTrue(all(reply == _ANSWER and code == sqlite3.SQLITE_BUSY for _, reply, code in attempted))
        self.assertEqual(len({attempt for attempt, *_ in attempted} | set(succeeded)), 1)
        self.assertEqual(len(self.synthetic.requests), 1)
        if revoke:
            self.assertEqual(succeeded, [])
            self.assertEqual(self.text_wire(REPLY_ROUTE, {"operation_id": op}), b"")
            self.assertEqual(self.assistant.history(self.selected["id"])[-1]["text"], _PROMPT)
            self.assertEqual(self.tasks(), [(op, self.selected["id"], "running", 1, _PROMPT)])
        else:
            self.assertEqual(len(succeeded), 1)
            self.assertEqual(self.wait_result(op)["text"], _ANSWER)
            self.assertEqual(self.tasks(), [(op, self.selected["id"], "complete", 1, _PROMPT)])

    def test_text_busy_writeback_reuses_same_model_reply_and_attempt(self):
        self._busy_completion(revoke=False)

    def test_text_busy_writeback_retry_cannot_write_after_withdrawal(self):
        self._busy_completion(revoke=True)


def load_tests(loader, _, __):
    return unittest.TestSuite(EnrolledTextKernel(name) for name in loader.getTestCaseNames(EnrolledTextKernel)
                              if name.startswith("test_text_"))

"""Actual isolated SEND/READ with no inference; real HTTP fixed response fixtures."""
from contextlib import ExitStack, contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
from queue import Queue
import re
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic, sleep

from evidence.mobile.run_enrolled_pairing_confirm_wire import ConfirmFixture, check, decode_complete, fixture_certs
from evidence.mobile.test_outbound_owner_process_ipc import _isolated
from mobile_enrolled_conversation_scope import open_enrolled_conversation_owner
from mobile_enrolled_pairing import ENROLLED_BOOTSTRAP_HEADER, ENROLLED_BOOTSTRAP_ROUTE
from mobile_enrolled_text import open_enrolled_text_channel
from mobile_loopback_text_provider import LoopbackMobileTextProvider

from evidence.mobile.enrolled_text_evidence_fixture import (
    CURRENT_MOBILE_OPERATION, CURRENT_TEXT, seeded_desktop, snapshot, unchanged,
    verify_current_only_execution_input, verify_exact_admission,
)
from evidence.mobile.run_enrolled_text_pre_send_control import fresh_request


_SEND = "/api/mobile/enrolled/chat/send"
_REPLY = "/api/mobile/enrolled/chat/reply"
_HEADER = ("x-dot-mobile-enrolled-text", "v1")
_FIXED_SYNTHETIC_ANSWER = "合成验收固定回执 · one turn only"


@contextmanager
def controlled_http_intake(*, success):
    """Record actual worker bytes; send fixed test JSON or 503, no model/inference."""
    observed = Queue(maxsize=8)
    may_finish = Event()
    sent_fixture = Event()

    class Intake(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            self.connection.settimeout(3)
            length = self.headers.get("Content-Length")
            if length is None or not length.isdecimal() or not 1 <= int(length) <= 65_536:
                self.send_error(400)
                return
            packet = self.rfile.read(int(length))
            observed.put_nowait((self.path, json.loads(packet)))
            may_finish.wait(6)
            if success:
                result = json.dumps({"choices": [{"finish_reason": "stop", "message": {
                    "role": "assistant", "content": _FIXED_SYNTHETIC_ANSWER,
                }}]}, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(result)))
                self.end_headers()
                self.wfile.write(result)
                self.wfile.flush()
            else:
                self.send_response(503)
                self.send_header("Content-Length", "0")
                self.end_headers()
            sent_fixture.set()

    with HTTPServer(("127.0.0.1", 0), Intake, bind_and_activate=True) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": .03}, daemon=True)
        thread.start()
        try:
            yield server.server_port, observed, may_finish, sent_fixture
        finally:
            may_finish.set()
            server.shutdown()
            thread.join(2)
            check(not thread.is_alive(), "synthetic intake did not close")


def _exact_state(raw, *, allow_complete=False):
    decoded = decode_complete(raw)
    check(decoded is not None and decoded[0] == 200 and b"set-cookie" not in decoded[2],
          "no complete state receipt from real mounted enrolled text receiver")
    body = decoded[1]
    check(type(body) is dict and body.get("operation_id") == CURRENT_MOBILE_OPERATION
          and type(body.get("state")) is str, "receipt did not represent only our exact operation")
    if body["state"] == "complete":
        check(allow_complete and set(body) == {"state", "operation_id", "text"}
              and body["text"] == _FIXED_SYNTHETIC_ANSWER,
              "completion did not preserve exact controlled response or claimed false completion")
    else:
        check(set(body) == {"state", "operation_id"}, "state unexpectedly returned text or history")
    return body["state"]


def _scenario(*, success, revoke_after_busy=None):
    with TemporaryDirectory(prefix="dot-enrolled-text-local-wire-") as temp, ExitStack() as stack:
        root = Path(temp)
        assets = root / "certs"
        assets.mkdir(mode=0o700)
        fixture_certs(assets)
        f = ConfirmFixture(stack, assets, root, "enrolled_text_input_only")
        assistant, work, witnesses = stack.enter_context(seeded_desktop(root / "native.sqlite"))
        owner = open_enrolled_conversation_owner(enabled=True, confirmed=True, listener=f.handle,
                                                 assistant=assistant, workbench=work)
        check(owner is not None, "native conversation owner unavailable")
        stack.callback(owner.close)
        port, observed, may_finish, sent_fixture = stack.enter_context(controlled_http_intake(success=success))
        receiver = LoopbackMobileTextProvider("synthetic-passive-input", port=port, enabled=True, timeout_seconds=8)
        channel = open_enrolled_text_channel(enabled=True, confirmed=True, owner=owner, local_model=receiver)
        check(channel is not None, "explicit default-off text channel did not bind")
        stack.callback(channel.close)

        f.prepare_confirm()
        check(owner.phone() is None and unchanged(witnesses) and observed.empty(),
              "provisional pairing changed app or exposed native selection")
        f.paired(f.confirm())
        phone = owner.phone()
        check(phone is not None and unchanged(witnesses) and observed.empty(),
              "pairing changed application data")
        display = owner.review(phone, witnesses.selected)
        scope = owner.grant(display, confirmed=True, duration=80)
        check(scope is not None, "did not obtain native conversation selection")
        boot = decode_complete(fresh_request(f, ENROLLED_BOOTSTRAP_ROUTE, {},
                               header=(ENROLLED_BOOTSTRAP_HEADER, "v1"), cookie=f.secret))
        check(boot is not None and boot[:2] == (200, {"state": "scope_ready",
              "thread_id": witnesses.selected, "expires_at": scope.expires})
              and unchanged(witnesses) and observed.empty(), "share changed app before optional SEND")
        send = channel.allow_send(scope, confirmed=True)
        check(send is not None and unchanged(witnesses), "separate native SEND permission not established")

        allowed = decode_complete(fresh_request(f, _REPLY, {}, header=_HEADER, cookie=f.secret))
        check(allowed is not None and allowed[0] == 200 and set(allowed[1]) == {"state", "expires_at", "grant"}
              and allowed[1]["state"] == "send_ready" and type(allowed[1]["expires_at"]) is int
              and allowed[1]["expires_at"] == send.expires and type(allowed[1]["grant"]) is str
              and re.fullmatch(r"[a-f0-9]{32}", allowed[1]["grant"]) and unchanged(witnesses)
              and observed.empty(), "native SEND readiness did not independently supply a current selector")
        same_send = {"operation_id": CURRENT_MOBILE_OPERATION, "text": CURRENT_TEXT, "grant": allowed[1]["grant"]}
        sent = _exact_state(fresh_request(f, _SEND, same_send, header=_HEADER, cookie=f.secret))
        path, input_body = observed.get(timeout=5)
        check(path == "/v1/chat/completions", "unexpected downstream route")
        verify_current_only_execution_input(input_body)
        # Ordinary recovery after the original submission connection closes:
        # discover the one active operation, then repeatedly read its exact UUID.
        # Never resend SEND or wake a second attempt while the phone reconnects.
        gathered = _exact_state(fresh_request(f, _REPLY, {}, header=_HEADER, cookie=f.secret))
        exact = _exact_state(fresh_request(f, _REPLY, {"operation_id": CURRENT_MOBILE_OPERATION},
                                          header=_HEADER, cookie=f.secret))
        persisted = verify_exact_admission(witnesses)
        check(persisted["assistant_message_id"] is None and persisted["attempts"] == 1 and observed.empty(),
              "real provider input did not belong to one bounded original attempt")
        may_finish.set()
        check(sent_fixture.wait(3), "controlled endpoint did not finish real provider response")
        read_args = (f, _REPLY, {"operation_id": CURRENT_MOBILE_OPERATION})
        until = monotonic() + 4
        if revoke_after_busy is not None:
            check(success, "native revocation fixture requires a real fixed HTTP 200 response")
            revoke_after_busy(channel, send)
            check(fresh_request(*read_args, header=_HEADER, cookie=f.secret) == b"",
                  "fresh phone could read previous result after normal owner withdrawal")
            ended = verify_exact_admission(witnesses)
            check(ended["assistant_message_id"] is None and observed.empty()
                  and len(snapshot(witnesses.source)["assistant_messages"]) == 4,
                  "result was written despite withdrawal before read lock release")
            later = "scope_withdrawn"
        elif success:
            # Normal fresh signed READ is serialized with the worker. Delay
            # the independent raw DB read until after first observed success,
            # so the test does not contend with the worker's write transaction.
            while monotonic() < until:
                packet = fresh_request(*read_args, header=_HEADER, cookie=f.secret)
                if not packet:  # A busy status read may fail closed; keep the same request ID.
                    sleep(.04)
                    continue
                later = _exact_state(packet, allow_complete=True)
                if later == "complete":
                    break
                sleep(.04)
            else:
                raise AssertionError("controlled success never completed original SQLite operation")
            again = _exact_state(fresh_request(*read_args, header=_HEADER, cookie=f.secret), allow_complete=True)
            ended = verify_exact_admission(witnesses)
            stored_replies = [row for row in snapshot(witnesses.source)["assistant_messages"]
                              if row["id"] == ended["assistant_message_id"]]
            check(later == again == "complete" and len(stored_replies) == 1
                  and stored_replies[0]["role"] == "assistant"
                  and stored_replies[0]["thread_id"] == witnesses.selected
                  and stored_replies[0]["text"] == _FIXED_SYNTHETIC_ANSWER
                  and len(snapshot(witnesses.source)["assistant_messages"]) == 5,
                  "controlled real response did not persist and return only the original reply")
        else:
            # Do not invent completion after 503. An uncompleted durable
            # attempt may hold its lease for normal status/reconnect reads.
            later = _exact_state(fresh_request(*read_args, header=_HEADER, cookie=f.secret))
            ended = verify_exact_admission(witnesses)
            check(ended["assistant_message_id"] is None
                  and len(snapshot(witnesses.source)["assistant_messages"]) == 4,
                  "downstream 503 produced a fabricated completion")
        check(ended["attempts"] == 1 and observed.empty(), "READ twice started duplicate backend work")
        if revoke_after_busy is None:
            check(channel.revoke_send(send, confirmed=True), "native SEND permission not cleanly revoked")
        check(f.handle.close() and verify_exact_admission(witnesses) == ended,
              "native retirement changed persisted original operation")
    case = ("withdraw_after_real_busy" if revoke_after_busy is not None else
            "fixed_synthetic_success" if success else "explicit_unavailable_503")
    print(json.dumps({"case": case, "actual_mobile_send_requests": 1, "actual_local_http_requests": 1,
                      "input_real_loopback_http": True, "mobile_text_one_native_thread": True,
                      "fresh_operation_reads_no_duplicate": True, "only_current_text_on_wire": True,
                      "fresh_TLS_reconnect_exact_operation": True,
                      "states": [sent, gathered, exact, later],
                      "synthetic_reply_persisted_and_fresh_read": success and revoke_after_busy is None,
                      "real_model_or_physical_device_verified": False}), flush=True)


def verify():
    check(_isolated(), "sealed private namespace required; no real device or endpoint")
    _scenario(success=False)
    _scenario(success=True)


if __name__ == "__main__":
    verify()
